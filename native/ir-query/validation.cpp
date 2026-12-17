// Prepare a complete LLVM module for single-file alive-tv refinement checks.
#include "llvm/ADT/DenseMap.h"
#include "llvm/AsmParser/Parser.h"
#include "llvm/IR/ConstantRange.h"
#include "llvm/IR/IRBuilder.h"
#include "llvm/IR/Module.h"
#include "llvm/IR/NoFolder.h"
#include "llvm/IR/Verifier.h"
#include "llvm/Linker/Linker.h"
#include "llvm/Support/JSON.h"
#include "llvm/Support/SourceMgr.h"
#include <map>
#include <set>
#include <vector>

using namespace llvm;

namespace {

json::Object unsupported(StringRef reason) {
  return json::Object{{"status", "inconclusive"},
                      {"message", reason.str()},
                      {"data", json::Object{{"reason", "unsupported"}}}};
}

json::Object invalid(StringRef side, StringRef message) {
  return json::Object{{"status", "invalid_ir"},
                      {"message", message.str()},
                      {"data", json::Object{{"side", side.str()}}}};
}

Function *onlyDefinition(Module &m) {
  Function *def = nullptr;
  for (Function &fn : m) {
    if (fn.isDeclaration())
      continue;
    if (def)
      return nullptr;
    def = &fn;
  }
  return def;
}

Argument *findArgument(Function &fn, StringRef name) {
  name.consume_front("%");
  for (Argument &arg : fn.args()) {
    if (!name.empty() && arg.getName() == name)
      return &arg;
    if (!arg.hasName()) {
      std::string printed;
      raw_string_ostream stream(printed);
      arg.printAsOperand(stream, false);
      if (StringRef(printed).drop_front() == name)
        return &arg;
    }
  }
  return nullptr;
}

// Rebuild a straight-line scalar expression rather than doing textual
// substitutions that could also change SSA names, labels or attributes.
std::string rewrite(Function *&fn, const json::Object &edit, StringRef flagKey,
                    std::set<std::string> &editedConstants) {
  auto *flags = edit.getObject(flagKey);
  auto *constants = edit.getObject("constants");
  auto width = edit.getInteger("bit_width");
  if (!flags && !constants && !width)
    return {};
  Type *oldType = fn->getReturnType();
  if (!oldType->isIntegerTy() || fn->size() != 1 || fn->isVarArg() ||
      !fn->use_empty() || fn->hasMetadata())
    return "Variants require a self-contained scalar integer expression";
  auto bits = oldType->getIntegerBitWidth();
  auto newBits = width ? static_cast<unsigned>(*width) : bits;
  if (newBits == 0 || newBits > IntegerType::MAX_INT_BITS)
    return "Invalid integer width";
  IntegerType *ty = IntegerType::get(fn->getContext(), newBits);
  std::vector<Type *> args(fn->arg_size(), ty);
  auto *copy = Function::Create(FunctionType::get(ty, args, false),
                                fn->getLinkage(), "", fn->getParent());
  copy->copyAttributesFrom(fn);
  DenseMap<Value *, Value *> values;
  for (auto &arg : fn->args()) {
    if (arg.getType() != oldType)
      return "Arguments must have the same integer type as the result";
    auto *newArg = copy->getArg(arg.getArgNo());
    newArg->setName(arg.getName());
    values[&arg] = newArg;
  }
  IRBuilder<NoFolder> builder(BasicBlock::Create(
      fn->getContext(), fn->getEntryBlock().getName(), copy));
  size_t flagEdits = 0;
  for (auto &inst : fn->getEntryBlock()) {
    if ((!isa<ReturnInst>(inst) &&
         (!isa<BinaryOperator>(inst) || inst.getType() != oldType)) ||
        inst.hasMetadata())
      return "Only scalar integer binary operations and a return can be edited";
    SmallVector<Value *, 2> operands;
    for (Value *input : inst.operands()) {
      if (auto *c = dyn_cast<ConstantInt>(input)) {
        auto v = c->getValue();
        if (constants && v.isSignedIntN(64)) {
          auto key = std::to_string(v.getSExtValue());
          if (auto replacement = constants->getInteger(key)) {
            v = APInt(64, *replacement);
            editedConstants.insert(key);
          }
        }
        if (!(v.isNegative() ? v.isSignedIntN(newBits) : v.isIntN(newBits)))
          return "Constant does not fit the requested width";
        operands.push_back(
            ConstantInt::get(fn->getContext(), v.sextOrTrunc(newBits)));
      } else if (auto *mapped = values.lookup(input)) {
        operands.push_back(mapped);
      } else {
        return "Unsupported integer operand";
      }
    }
    if (isa<ReturnInst>(inst)) {
      builder.CreateRet(operands.front());
      continue;
    }
    auto op = cast<BinaryOperator>(&inst)->getOpcode();
    auto *bin = cast<BinaryOperator>(
        builder.CreateBinOp(op, operands[0], operands[1], inst.getName()));
    bin->copyIRFlags(&inst);
    values[&inst] = bin;
    if (!flags)
      continue;
    std::string name;
    raw_string_ostream os(name);
    inst.printAsOperand(os, false);
    if (auto *requested = flags->getArray(name)) {
      ++flagEdits;
      bool nuw = false, nsw = false, exact = false;
      for (auto &flag : *requested) {
        if (flag == "nuw")
          nuw = true;
        else if (flag == "nsw")
          nsw = true;
        else if (flag == "exact")
          exact = true;
        else
          return "Unknown integer flag";
      }
      if (isa<OverflowingBinaryOperator>(bin) && !exact) {
        bin->setHasNoUnsignedWrap(nuw);
        bin->setHasNoSignedWrap(nsw);
      } else if (isa<PossiblyExactOperator>(bin) && !nuw && !nsw) {
        bin->setIsExact(exact);
      } else {
        return "Flags do not apply to the selected instruction";
      }
    }
  }
  if (flags && flags->size() != flagEdits)
    return "Unknown instruction in flag edits";
  copy->takeName(fn);
  fn->eraseFromParent();
  fn = copy;
  return {};
}

// A precondition restricts the original domain. Adding it to the target alone
// could introduce undefined behavior for inputs that the source accepts.
std::string addAssumptions(Function &src, const json::Array &conditions) {
  auto &entry = src.getEntryBlock();
  IRBuilder<> builder(&entry, entry.getFirstInsertionPt());
  std::map<Argument *, ConstantRange> ranges;
  for (const auto &value : conditions) {
    auto *item = value.getAsObject();
    if (!item || item->size() != 3 || !item->getString("argument") ||
        !item->getString("predicate") || !item->getInteger("constant"))
      return "Expected an integer argument, predicate and constant";
    auto *arg = findArgument(src, *item->getString("argument"));
    if (!arg || !arg->getType()->isIntegerTy())
      return "Precondition requires an integer source argument";
    auto pred = ICmpInst::BAD_ICMP_PREDICATE;
    for (int i = ICmpInst::FIRST_ICMP_PREDICATE;
         i <= ICmpInst::LAST_ICMP_PREDICATE; ++i) {
      auto candidate = static_cast<ICmpInst::Predicate>(i);
      if (ICmpInst::getPredicateName(candidate) ==
          *item->getString("predicate"))
        pred = candidate;
    }
    if (pred == ICmpInst::BAD_ICMP_PREDICATE)
      return "Unsupported integer predicate";
    int64_t number = *item->getInteger("constant");
    unsigned width = arg->getType()->getIntegerBitWidth();
    APInt integer(64, number);
    bool signedValue = number < 0 || ICmpInst::isSigned(pred);
    if ((number < 0 && ICmpInst::isUnsigned(pred)) ||
        !(signedValue ? integer.isSignedIntN(width) : integer.isIntN(width)))
      return "Constant is out of range for the predicate";
    auto bits =
        signedValue ? integer.sextOrTrunc(width) : integer.zextOrTrunc(width);
    auto &range =
        ranges.try_emplace(arg, ConstantRange::getFull(width)).first->second;
    range = range.intersectWith(ConstantRange::makeExactICmpRegion(pred, bits));
    if (range.isEmptySet())
      return "Empty precondition would give a vacuous proof";
    auto *bound = ConstantInt::get(src.getContext(), bits);
    builder.CreateAssumption(builder.CreateICmp(pred, arg, bound, "guard"));
  }
  return {};
}

// LLVM 14 returns a string, newer LLVM versions return a Triple.
bool emptyTriple(const std::string &triple) { return triple.empty(); }
template <class T> bool emptyTriple(const T &triple) {
  return triple.str().empty();
}

} // namespace

json::Object preparePair(Module &source, const json::Object &request) {
  auto targetIR = request.getString("target");
  auto *conditions = request.getArray("conditions");
  if (!targetIR || !conditions)
    return invalid("target", "Expected target IR and a list of conditions");
  SMDiagnostic error;
  auto target = parseAssemblyString(*targetIR, error, source.getContext());
  if (!target)
    return invalid("target", error.getMessage());
  auto *src = onlyDefinition(source);
  auto *tgt = onlyDefinition(*target);
  if (!src || !tgt)
    return invalid(!src ? "source" : "target",
                   "Expected one defined function per side");
  if (src->getFunctionType() != tgt->getFunctionType() ||
      src->getCallingConv() != tgt->getCallingConv())
    return invalid("signature", "Source and target signatures differ");

  // parseIRFile uses the temporary file path as its fallback identifier.
  // Retrying an identical edit must yield identical IR and candidate IDs.
  if (source.getSourceFileName() == source.getModuleIdentifier())
    source.setSourceFileName("source.ll");
  source.setModuleIdentifier("source.ll");

  // Avoid symbol interposition, coalescing globals or incompatible layouts.
  for (Module *m : {&source, target.get()}) {
    if (!m->global_empty() || !m->alias_empty() || !m->ifunc_empty() ||
        !m->getModuleInlineAsm().empty())
      return unsupported(
          "Extract a self-contained function before verification");
    for (Function &fn : *m)
      if (fn.isDeclaration() && !fn.isIntrinsic())
        return unsupported(
            "External declarations require a separate verification context");
  }
  if ((!target->getDataLayoutStr().empty() &&
       source.getDataLayoutStr() != target->getDataLayoutStr()) ||
      (!emptyTriple(target->getTargetTriple()) &&
       source.getTargetTriple() != target->getTargetTriple()))
    return unsupported("Source and target use different target settings");
  json::Object output;
  if (auto *change = request.getObject("change")) {
    std::set<std::string> constants;
    auto diagnostic = rewrite(src, *change, "source_flags", constants);
    if (diagnostic.empty())
      diagnostic = rewrite(tgt, *change, "target_flags", constants);
    if (auto *edits = change->getObject("constants"))
      if (edits->size() != constants.size() && diagnostic.empty())
        diagnostic = "Unknown integer constant";
    if (!diagnostic.empty())
      return json::Object{{"status", "invalid_input"}, {"message", diagnostic}};
    for (auto *fn : {src, tgt}) {
      std::string text;
      raw_string_ostream stream(text);
      if (verifyModule(*fn->getParent(), &stream))
        return invalid(fn == src ? "source" : "target", text);
      fn->getParent()->print(stream, nullptr);
      output[fn == src ? "source" : "target"] = std::move(text);
    }
  }
  target->setDataLayout(source.getDataLayout());
  target->setTargetTriple(source.getTargetTriple());
  src->setName("src");
  tgt->setName("tgt");
  src->setLinkage(GlobalValue::ExternalLinkage);
  tgt->setLinkage(GlobalValue::ExternalLinkage);
  bool existingAssume =
      source.getFunction("llvm.assume") || target->getFunction("llvm.assume");
  if (Linker::linkModules(source, std::move(target)))
    return unsupported("Cannot link the source and target modules");
  if (!conditions->empty()) {
    auto diagnostic = addAssumptions(*src, *conditions);
    if (!diagnostic.empty())
      return unsupported(diagnostic);
    // Print the freshly generated intrinsic in a version-neutral form. LLVM
    // restores its implicit attributes on parse. Never edit user attributes.
    if (!existingAssume)
      source.getFunction("llvm.assume")->setAttributes(AttributeList{});
  }
  std::string text;
  raw_string_ostream stream(text);
  if (verifyModule(source, &stream))
    return invalid("pair", text);
  source.print(stream, nullptr);
  output["ir"] = std::move(text);
  return json::Object{{"status", "ok"}, {"data", std::move(output)}};
}
