"""Real frontend and LLVM compatibility check, independent of the harness."""

import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

from tests.support import opt_path


MODEL = """module {
  func.func @add(%x: tensor<8xi32>, %y: tensor<8xi32>) -> tensor<8xi32> {
    %sum = arith.addi %x, %y : tensor<8xi32>
    return %sum : tensor<8xi32>
  }
}
"""


class IreeOracleTests(unittest.TestCase):
    def run_command(self, *args):
        result = subprocess.run(args, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, f"{args!r}\n{result.stderr}")

    def test_llvm_cpu_emits_matched_dumps_and_accepts_separate_o3_replay(self):
        compiler = os.environ.get("IREE_COMPILE") or shutil.which("iree-compile")
        self.assertTrue(compiler, "Set IREE_COMPILE to an iree-compile executable")
        opt = opt_path()
        with tempfile.TemporaryDirectory(prefix="iree oracle ") as tmp:
            root = Path(tmp)
            source = root / "add.mlir"
            binary = root / "add.vmfb"
            source.write_text(MODEL, encoding="utf-8")
            self.run_command(
                compiler, source, "--iree-hal-target-backends=llvm-cpu",
                "--iree-llvmcpu-target-cpu=generic",
                f"--iree-hal-dump-executable-intermediates-to={root}", "-o", binary,
            )
            self.assertGreater(binary.stat().st_size, 0)
            linked = sorted(root.glob("*.linked.ll"))
            self.assertTrue(linked, "no pre-optimization LLVM IR")
            optimized = [p.with_suffix("").with_suffix(".optimized.ll") for p in linked]
            self.assertCountEqual(optimized, root.glob("*.optimized.ll"))
            for index, (before, native) in enumerate(zip(linked, optimized)):
                with self.subTest(module=before.name):
                    # The .optimized.ll filename does not identify a pass level.
                    replay = root / f"replay-{index}.ll"
                    self.run_command(opt, "-S", "-passes=default<O3>", before, "-o", replay)
                    for module in (before, native, replay):
                        self.run_command(opt, "-passes=verify", "-disable-output", module)
                        text = module.read_text(encoding="utf-8")
                        kernel = re.search(r"^define [^\n]*@add[^\n]*\{\n(.*?)^\}",
                                           text, flags=re.MULTILINE | re.DOTALL)
                        self.assertIsNotNone(kernel, module.name)
                        self.assertRegex(kernel[1], r"= add (?:<\d+ x i32>|i32) ", module.name)
