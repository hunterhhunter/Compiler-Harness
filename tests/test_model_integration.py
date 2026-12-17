"""Exercise the real IREE CPU adapter through the same interface used by agents."""

import os
import shutil
import unittest

from tests.support import HarnessCase, opt_path


MODEL = """module {
  func.func @add(%x: tensor<8xi32>, %y: tensor<8xi32>) -> tensor<8xi32> {
    %sum = arith.addi %x, %y : tensor<8xi32>
    return %sum : tensor<8xi32>
  }
  func.func @sub(%x: tensor<8xi32>, %y: tensor<8xi32>) -> tensor<8xi32> {
    %diff = arith.subi %x, %y : tensor<8xi32>
    return %diff : tensor<8xi32>
  }
}
"""


@unittest.skipUnless(os.environ.get("IREE_COMPILE") or shutil.which("iree-compile"),
                     "Set IREE_COMPILE to run IREE integration")
@unittest.skipUnless(os.environ.get("OPT") or shutil.which("opt") or shutil.which("opt-14"),
                     "Set OPT to a compatible LLVM opt executable")
class IreeIntegration(HarnessCase):
    def test_selected_entry_reaches_search_via_persisted_o3_replay(self):
        model = self.root / "multi entry.mlir"
        model.write_text(MODEL, encoding="utf-8")
        args = {"model": str(model), "compiler": "iree"}
        options = self.call("compile_model", expected="needs_input", **args)
        self.assertCountEqual(options["entries"], ["add", "sub"])
        build = self.call("compile_model", entry="sub", **args)
        self.assertEqual(build["entry"], "sub")
        self.assertEqual(build["o3_source"], "replay")
        self.assertEqual(build["llvm_pipeline"], "default<O3>")

        # Reopen the run after the original model and temporary compiler dumps are gone.
        model.unlink()
        self.new_runtime(llvm_bin=opt_path().parent)
        rows = self.call("list_ir_artifacts", build_id=build["build_id"], entry="sub")["artifacts"]
        ids = {row["artifact_id"]: row for row in rows}
        self.assertEqual(len(ids), len(rows))
        self.assertCountEqual(ids, build["artifact_ids"])
        self.assertTrue(build["o3_artifact_ids"])
        for key in build["o3_artifact_ids"]:
            replay = ids[key]
            self.assertEqual(replay["o3_source"], "replay")
            self.assertEqual(replay["llvm_revision"], self.runtime.revision)
            self.assertEqual(ids[replay["parent_artifact_id"]]["stage"], "linked")
            self.assertFalse(any(name.startswith("add_dispatch_") for name in replay["functions"]))
            dispatch, = [name for name in replay["functions"] if name.startswith("sub_dispatch_")]
            hits = self.call("search_ir", artifact_id=key, scope={"function": dispatch}, opcode="sub")
            self.assertGreater(hits["total"], 0)
            self.assertTrue(all(hit["function"] == dispatch for hit in hits["matches"]))
