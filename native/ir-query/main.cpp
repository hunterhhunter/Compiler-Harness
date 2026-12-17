// One module per process. Only artifact-scoped ordinals cross the JSON
// boundary.
#include "llvm/ADT/DenseMap.h"
#include "llvm/ADT/SetVector.h"
#include "llvm/ADT/StringMap.h"
#include "llvm/Analysis/LazyValueInfo.h"
#include "llvm/IR/CFG.h"
#include "llvm/IR/ConstantRange.h"
#include "llvm/IR/Dominators.h"
#include "llvm/IR/IRBuilder.h"
#include "llvm/IR/ModuleSlotTracker.h"
#include "llvm/IR/Verifier.h"
#include "llvm/IRReader/IRReader.h"
#include "llvm/Passes/PassBuilder.h"
#include "llvm/Support/JSON.h"
#include "llvm/Support/MemoryBuffer.h"
#include "llvm/Support/SourceMgr.h"

using namespace llvm;
using json::Array;
using json::Object;

Object preparePair(Module &source, const Object &request);

namespace {

Object ok(Object data) {
  return Object{{"status", "ok"}, {"data", std::move(data)}};
}

Object fail(StringRef status, StringRef message, Object data = {}) {
  return Object{{"status", status.str()},
                {"message", json::fixUTF8(message)},
                {"data", std::move(data)}};
}

Object invalid(StringRef message) { return fail("invalid_input", message); }

std::string typeText(const Type *type) {
  std::string text;
  raw_string_ostream out(text);
  type->print(out);
  return text;
}

std::string operandText(const Value &value, ModuleSlotTracker &slots) {
  std::string text;
  raw_string_ostream out(text);
  value.printAsOperand(out, false, slots);
  return text;
}

// Compilation only needs an inventory. Avoid building an instruction index
// for every dump when the agent has not chosen a module to inspect yet.
Object functions(Module &m) {
  ModuleSlotTracker slots(&m);
  Array names;
  for (auto &fn : m)
    if (!fn.isDeclaration())
      names.push_back(operandText(fn, slots).substr(1));
  return ok(Object{{"functions", std::move(names)}});
}

// References deliberately do not use printed SSA names. LLVM renumbers
// unnamed values per function and prints void instructions without a name.
class References {
  DenseMap<const Value *, std::string> ids;
  StringMap<Value *> values;

  void bind(Value &v, std::string id) {
    values[id] = &v;
    ids[&v] = std::move(id);
  }

public:
  References(Module &m, StringRef artifact) {
    unsigned fi = 0;
    for (auto &fn : m) {
      if (fn.isDeclaration())
        continue;
      auto prefix = artifact.str() + ":f" + std::to_string(fi++);
      bind(fn, prefix);
      for (auto &arg : fn.args())
        bind(arg, prefix + ":a" + std::to_string(arg.getArgNo()));
      unsigned bi = 0;
      for (auto &bb : fn) {
        auto block = prefix + ":b" + std::to_string(bi++);
        unsigned ii = 0;
        for (auto &inst : bb)
          bind(inst, block + ":i" + std::to_string(ii++));
      }
    }
  }

  std::string id(const Value *v) const { return ids.lookup(v); }
  Value *lookup(StringRef id) const { return values.lookup(id); }

  json::Value local(const Value *v) const {
    if (!v || v->getType()->isVoidTy() ||
        !(isa<Argument>(v) || isa<Instruction>(v)))
      return nullptr;
    return id(v);
  }
};

class Index {
  const References &refs;
  ModuleSlotTracker slots;

  std::string name(const Value &value) { return operandText(value, slots); }

  std::string blockName(const BasicBlock *bb) { return name(*bb).substr(1); }

  Object blockInfo(BasicBlock &bb) {
    Array preds, succs, phis, instructions;
    for (auto *p : predecessors(&bb))
      preds.push_back(blockName(p));
    for (auto *s : successors(&bb))
      succs.push_back(blockName(s));
    auto *term = bb.getTerminator();
    Value *condition = nullptr;
    if (StringRef(term->getOpcodeName()) == "br" &&
        term->getNumSuccessors() == 2) {
      condition = term->getOperand(0);
    } else if (auto *sw = dyn_cast<SwitchInst>(term)) {
      condition = sw->getCondition();
    }

    std::string block = blockName(&bb);
    for (auto &inst : bb) {
      std::string text;
      raw_string_ostream out(text);
      inst.print(out, slots);
      Array operands;
      for (auto &use : inst.operands()) {
        unsigned i = use.getOperandNo();
        Object operand{{"name", name(*use.get())},
                       {"operand_index", i},
                       {"value_ref", refs.local(use.get())}};
        if (auto *phi = dyn_cast<PHINode>(&inst)) {
          operand["edge"] = Array{blockName(phi->getIncomingBlock(i)), block};
          Object input = operand;
          input["instruction_ref"] = refs.id(&inst);
          phis.push_back(std::move(input));
        }
        operands.push_back(std::move(operand));
      }
      Object row{{"instruction_ref", refs.id(&inst)},
                 {"value_ref", refs.local(&inst)},
                 {"opcode", inst.getOpcodeName()},
                 {"result_type", typeText(inst.getType())},
                 {"text", StringRef(text).trim().str()},
                 {"name", nullptr},
                 {"operands", std::move(operands)}};
      if (!inst.getType()->isVoidTy())
        row["name"] = name(inst);
      instructions.push_back(std::move(row));
    }
    return Object{{"name", block},
                  {"predecessors", std::move(preds)},
                  {"successors", std::move(succs)},
                  {"condition_ref", refs.local(condition)},
                  {"phi_inputs", std::move(phis)},
                  {"instructions", std::move(instructions)}};
  }

public:
  Index(Module &m, const References &refs) : refs(refs), slots(&m) {}

  Object read(Module &m) {
    Array functions;
    for (auto &fn : m) {
      if (fn.isDeclaration())
        continue;
      slots.incorporateFunction(fn);
      Array args, blocks;
      for (auto &arg : fn.args())
        args.push_back(Object{{"name", name(arg)},
                              {"value_ref", refs.id(&arg)},
                              {"result_type", typeText(arg.getType())}});
      for (auto &bb : fn)
        blocks.push_back(blockInfo(bb));
      functions.push_back(Object{{"name", name(fn).substr(1)},
                                 {"function_ref", refs.id(&fn)},
                                 {"signature", typeText(fn.getFunctionType())},
                                 {"arguments", std::move(args)},
                                 {"blocks", std::move(blocks)}});
    }
    return ok(Object{{"functions", std::move(functions)},
                     {"target_triple", Triple(m.getTargetTriple()).str()},
                     {"data_layout", m.getDataLayoutStr()}});
  }

  BasicBlock *findBlock(Function &fn, StringRef label) {
    slots.incorporateFunction(fn);
    for (auto &bb : fn)
      if (blockName(&bb) == label)
        return &bb;
    return nullptr;
  }
};

Object rangeInfo(const ConstantRange &range, bool isSigned) {
  unsigned bits = range.getBitWidth();
  Object data{{"bits", bits}, {"signed", isSigned}};
  if (range.isFullSet() || range.isEmptySet())
    return fail("inconclusive", "No constrained range at this point",
                std::move(data));
  if (bits > 64)
    return fail("unsupported", "Integer range exceeds 64 bits",
                std::move(data));
  if (isSigned ? range.isSignWrappedSet() : range.isWrappedSet())
    return fail("inconclusive",
                "Range requires two intervals in this signedness",
                std::move(data));
  if (isSigned) {
    data["lower"] = range.getSignedMin().getSExtValue();
    data["upper"] = range.getSignedMax().getSExtValue();
  } else {
    data["lower"] = range.getUnsignedMin().getZExtValue();
    data["upper"] = range.getUnsignedMax().getZExtValue();
  }
  return ok(std::move(data));
}

Object analyze(Module &m, const References &refs, const Object &request,
               bool range) {
  auto valueRef = request.getString("value_ref");
  auto *point = request.getObject("point");
  auto *value = valueRef ? refs.lookup(*valueRef) : nullptr;
  if (!value || value->getType()->isVoidTy() || !point || point->size() != 1)
    return invalid("Expected a local SSA value and one program point");
  Function *fn;
  if (auto *arg = dyn_cast<Argument>(value))
    fn = arg->getParent();
  else if (auto *def = dyn_cast<Instruction>(value))
    fn = def->getFunction();
  else
    return invalid("Value reference must be local to a function");

  Instruction *at = nullptr;
  BasicBlock *from = nullptr, *to = nullptr;
  if (auto *edge = point->getArray("edge")) {
    if (edge->size() != 2 || !(*edge)[0].getAsString() ||
        !(*edge)[1].getAsString())
      return invalid("Expected a pair of block names");
    Index index(m, refs);
    from = index.findBlock(*fn, *(*edge)[0].getAsString());
    to = index.findBlock(*fn, *(*edge)[1].getAsString());
    if (!from || !to || !is_contained(successors(from), to))
      return invalid("Edge does not exist in this function");
    at = from->getTerminator();
  } else {
    auto after = point->getString("after");
    auto ref = after ? after : point->getString("before");
    at = ref ? dyn_cast_or_null<Instruction>(refs.lookup(*ref)) : nullptr;
    if (!at || at->getFunction() != fn)
      return invalid("Point does not belong to the value's function");
    if (after) {
      at = at->getNextNode();
      if (!at)
        return invalid("Use an edge to describe the point after a terminator");
    }
  }

  DominatorTree tree(*fn);
  bool available = tree.dominates(value, at);
  if (to) {
    // A PHI consumes its input on one incoming edge, not in the join.
    if (auto *phi = dyn_cast<PHINode>(&to->front())) {
      auto slot = phi->getBasicBlockIndex(from);
      if (slot < 0)
        return invalid("Missing PHI input for edge");
      available = tree.dominates(value, phi->getOperandUse(slot));
    } else if (auto *invoke = dyn_cast<InvokeInst>(at)) {
      if (invoke == value)
        available = invoke->getNormalDest() == to;
    }
  }
  if (!range) {
    std::string reason;
    if (to)
      reason = "Availability on the outgoing edge of " + refs.id(at);
    else
      reason = "Availability immediately before " + refs.id(at);
    if (isa<Argument>(value))
      reason += " follows from the function argument";
    else
      reason += available ? " is guaranteed by the definition"
                          : " is not guaranteed on every incoming path";
    return ok(Object{{"dominates", available}, {"reason", reason}});
  }
  auto isSigned = request.getBoolean("signed");
  if (!isSigned)
    return invalid("Specify the signedness as a boolean");
  if (!value->getType()->isIntegerTy())
    return fail("unsupported", "Only scalar integer ranges are supported");
  if (!available)
    return invalid("Value does not dominate this point");
  FunctionAnalysisManager manager;
  PassBuilder builder;
  builder.registerFunctionAnalyses(manager);
  auto &lvi = manager.getResult<LazyValueAnalysis>(*fn);
  auto bounds = to ? lvi.getConstantRangeOnEdge(value, from, to)
                   : lvi.getConstantRange(value, at, false);
  return rangeInfo(bounds, *isSigned);
}

// Restrict cloning to scalar integer expressions with no memory accesses,
// implicit control flow, callee state or value-producing side effects.
bool canClone(const Instruction &inst) {
  if (!inst.getType()->isIntegerTy() || inst.hasMetadataOtherThanDebugLoc())
    return false;
  if (!isa<BinaryOperator, ICmpInst, SelectInst, ZExtInst, SExtInst, TruncInst>(
          inst))
    return false;
  for (auto &op : inst.operands())
    if (!op->getType()->isIntegerTy() ||
        !isa<Instruction, Argument, ConstantInt, UndefValue>(op.get()))
      return false;
  return true;
}

Object extract(Module &module, const References &refs, const Object &request) {
  auto rootRef = request.getString("root");
  auto newID = request.getString("new_id");
  auto *list = request.getArray("instructions");
  auto *root =
      rootRef ? dyn_cast_or_null<Instruction>(refs.lookup(*rootRef)) : nullptr;
  if (!root || !list || !newID || newID->empty())
    return invalid("Expected root, instructions and new_id");
  SmallPtrSet<Instruction *, 16> selected;
  for (auto &entry : *list) {
    auto ref = entry.getAsString();
    auto *inst =
        ref ? dyn_cast_or_null<Instruction>(refs.lookup(*ref)) : nullptr;
    if (!inst || inst->getFunction() != root->getFunction() ||
        !selected.insert(inst).second)
      return invalid("Expected distinct instructions in the root function");
    if (inst->getParent() != root->getParent() || !canClone(*inst))
      return fail(
          "unsupported",
          "Extraction requires pure scalar integer operations in one block",
          Object{{"instruction_ref", refs.id(inst)}});
  }
  if (!selected.count(root))
    return invalid("The root must be a member of the selection");

  // Reject unrelated operations. Keeping them could introduce a spurious
  // precondition, for example division by a value unrelated to the root.
  SmallVector<Instruction *, 16> work{root};
  SmallPtrSet<Instruction *, 16> visited;
  while (!work.empty()) {
    auto *cur = work.pop_back_val();
    if (!visited.insert(cur).second)
      continue;
    for (auto &op : cur->operands())
      if (auto *def = dyn_cast<Instruction>(op.get()))
        if (selected.count(def))
          work.push_back(def);
  }
  if (visited.size() != selected.size())
    return invalid("All selected instructions must contribute to the root");

  // Iterate in source order regardless of the order in the request. A
  // repeated external operand must become exactly one function parameter.
  SetVector<Value *> inputs;
  SmallVector<Instruction *, 16> body;
  for (auto &inst : *root->getParent()) {
    if (!selected.count(&inst))
      continue;
    body.push_back(&inst);
    for (auto &use : inst.operands()) {
      auto *operand = use.get();
      auto *def = dyn_cast<Instruction>(operand);
      if (!isa<Constant>(operand) && (!def || !selected.count(def)))
        inputs.insert(operand);
    }
  }

  Module slice("extracted", module.getContext());
  slice.setDataLayout(module.getDataLayout());
  slice.setTargetTriple(module.getTargetTriple());
  SmallVector<Type *, 8> types;
  for (auto *arg : inputs)
    types.push_back(arg->getType());
  auto *type = FunctionType::get(root->getType(), types, false);
  auto *fn = Function::Create(type, Function::ExternalLinkage, "src", slice);
  DenseMap<const Value *, Value *> copies;
  for (auto &arg : fn->args()) {
    auto *old = inputs[arg.getArgNo()];
    arg.setName(old->getName());
    copies[old] = &arg;
  }
  IRBuilder<> builder(BasicBlock::Create(slice.getContext(), "entry", fn));
  for (auto *inst : body) {
    auto *copy = inst->clone();
    copy->setDebugLoc(DebugLoc());
    for (auto &op : copy->operands())
      if (!isa<Constant>(op.get()))
        op.set(copies.lookup(op.get()));
    builder.Insert(copy, inst->getName());
    copies[inst] = copy;
  }
  builder.CreateRet(copies.lookup(root));
  std::string error;
  raw_string_ostream diag(error);
  if (verifyModule(slice, &diag))
    return fail("invalid_ir", error);

  References extracted(slice, *newID);
  Object mapping;
  for (auto &pair : copies)
    mapping[refs.id(pair.first)] = extracted.id(pair.second);
  std::string ir;
  raw_string_ostream out(ir);
  slice.print(out, nullptr);
  return ok(Object{{"ir", ir}, {"value_map", std::move(mapping)}});
}

Object query(StringRef path, StringRef artifact, const Object &request) {
  auto op = request.getString("op");
  if (!op)
    return invalid("Expected an operation name");
  LLVMContext ctx;
  SMDiagnostic parseError;
  auto m = parseIRFile(path, parseError, ctx);
  std::string error;
  raw_string_ostream diag(error);
  if (!m) {
    parseError.print("ir-query", diag);
    return fail("invalid_ir", error,
                Object{{"reason", "parse"}, {"line", parseError.getLineNo()}});
  }
  if (verifyModule(*m, &diag))
    return fail("invalid_ir", error, Object{{"reason", "verify"}});
  if (*op == "pair")
    return preparePair(*m, request);
  if (*op == "functions")
    return functions(*m);
  References refs(*m, artifact);
  if (*op == "index")
    return Index(*m, refs).read(*m);
  if (*op == "dominance" || *op == "range")
    return analyze(*m, refs, request, *op == "range");
  if (*op == "extract")
    return extract(*m, refs, request);
  return invalid("Unknown IR operation");
}

Object run(int argc, char **argv) {
  if (argc != 3)
    return invalid("Usage: ir-query PATH ARTIFACT_ID");
  auto input = MemoryBuffer::getSTDIN();
  if (!input)
    return invalid("Cannot read the query from standard input");
  auto request = json::parse((*input)->getBuffer());
  if (!request)
    return invalid(toString(request.takeError()));
  auto *object = request->getAsObject();
  if (!object)
    return invalid("Expected a JSON object");
  return query(argv[1], argv[2], *object);
}

} // namespace

int main(int argc, char **argv) {
  outs() << json::Value(run(argc, argv)) << '\n';
}
