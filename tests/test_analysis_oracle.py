"""Check the branch fixture directly against the LLVM linked with the probe."""

import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest

from tests.support import FIXTURES, opt_path


class AnalysisOracle(unittest.TestCase):
    def test_branch_and_operand_analysis_with_llvm(self):
        config = opt_path().with_name("llvm-config")
        flags = subprocess.check_output(
            [config, "--cxxflags", "--ldflags", "--libs", "passes", "irreader",
             "analysis", "--system-libs"], text=True, timeout=15,
        )
        compiler = shlex.split(os.environ.get("CXX", "c++"))
        source = Path(__file__).with_name("llvm_analysis.cpp")
        with tempfile.TemporaryDirectory() as root:
            exe = Path(root) / "probe"
            subprocess.run(
                [*compiler, source, "-o", exe, *shlex.split(flags)], check=True, timeout=120,
            )
            actual = subprocess.check_output(
                [exe, FIXTURES / "branch.ll", FIXTURES / "search.ll"], text=True, timeout=15,
            )
        # LLVM uses half-open bounds. The public JSON contract uses inclusive bounds.
        self.assertCountEqual(actual.splitlines(), [
            "uses 4", "left_phi 1", "join_ret 0", "left 0 16", "right 16 256",
            "slot first p 0", "slot first other 1", "slot repeated p 0",
            "slot repeated p 1", "slot twins p 0", "slot twins p 1",
        ])
