// Probe the known fixtures directly with LLVM's value and analysis APIs.
#include "llvm/Analysis/LazyValueInfo.h"
#include "llvm/IR/ConstantRange.h"
#include "llvm/IR/Dominators.h"
#include "llvm/IR/Instructions.h"
#include "llvm/IR/ValueSymbolTable.h"
#include "llvm/IRReader/IRReader.h"
#include "llvm/Passes/PassBuilder.h"
#include "llvm/Support/SourceMgr.h"

using namespace llvm;

int main(int argc, char **argv) {
  if (argc != 3)
    return 1;
  LLVMContext ctx;
  SMDiagnostic error;
  auto module = parseIRFile(argv[1], error, ctx);
  if (!module) {
    error.print(argv[0], errs());
    return 1;
  }
  auto *fn = module->getFunction("branch_example");
  if (!fn || fn->empty())
    return 1;
  auto &names = *fn->getValueSymbolTable();
  auto *q = names.lookup("q");
  auto *d = names.lookup("d");
  auto *phi = dyn_cast_or_null<PHINode>(names.lookup("v"));
  auto *left = dyn_cast_or_null<BasicBlock>(names.lookup("left"));
  auto *right = dyn_cast_or_null<BasicBlock>(names.lookup("right"));
  if (!q || !d || !phi || !left || !right || !q->getType()->isIntegerTy(32))
    return 1;

  int index = phi->getBasicBlockIndex(left);
  auto *ret = phi->getParent()->getTerminator();
  if (index < 0 || phi->getIncomingValue(index) != d || !isa<ReturnInst>(ret))
    return 1;
  DominatorTree dt(*fn);
  outs() << "uses " << q->getNumUses() << '\n';
  outs() << "left_phi " << dt.dominates(d, phi->getOperandUse(index)) << '\n';
  outs() << "join_ret " << dt.dominates(d, ret) << '\n';

  FunctionAnalysisManager analyses;
  PassBuilder builder;
  builder.registerFunctionAnalyses(analyses);
  auto &lvi = analyses.getResult<LazyValueAnalysis>(*fn);
  auto *entry = &fn->getEntryBlock();
  for (auto *dest : {left, right}) {
    auto range = lvi.getConstantRangeOnEdge(q, entry, dest);
    outs() << dest->getName() << ' ' << range.getLower().getZExtValue() << ' '
           << range.getUpper().getZExtValue() << '\n';
  }

  // Walk forward from definitions. The public search instead starts at
  // consumers, so this independently checks which operand slots should match.
  auto search = parseIRFile(argv[2], error, ctx);
  if (!search) {
    error.print(argv[0], errs());
    return 1;
  }
  for (auto &f : *search)
    for (auto &bb : f)
      for (auto &def : bb)
        if (def.getOpcode() == Instruction::UDiv)
          for (auto &use : def.uses()) {
            auto *user = dyn_cast<Instruction>(use.getUser());
            if (user && user->getOpcode() == Instruction::Mul)
              outs() << "slot " << f.getName() << ' ' << user->getName() << ' '
                     << use.getOperandNo() << '\n';
          }
}
