"""Independent validation inputs and direct LLVM checks for the stage 3 tests."""

import re
import subprocess
import unittest

from tests.support import fixture, opt_path


MALFORMED = "define i32 @bad(i32 %x) {\n  ret i32 %nope\n}"
BAD_DOMINANCE = fixture("branch.ll").replace("ret i32 %v", "ret i32 %d")
ORIGINAL = fixture("example.ll")
REPLACEMENT = ORIGINAL.replace(
    "%p = mul i32 %q, %y",
    "%m = urem i32 %x, %y\n  %p = sub i32 %x, %m",
)
X86 = {"triple": "x86_64-unknown-linux-gnu", "cpu": "haswell", "features": []}


def static_cost(ir):
    """Use the whole single-block function, including the remaining division."""
    bindir = opt_path().resolve().parent
    flags = [f"-mtriple={X86['triple']}", f"-mcpu={X86['cpu']}"]
    asm = subprocess.run(
        [bindir / "llc", *flags, "-o", "-", "-"], input=ir, text=True,
        check=True, capture_output=True, timeout=10,
    ).stdout
    report = subprocess.run(
        [bindir / "llvm-mca", *flags, "-"], input=asm, text=True,
        check=True, capture_output=True, timeout=10,
    ).stdout
    match = re.search(r"^Block RThroughput:\s+([\d.]+)", report, re.MULTILINE)
    if not match:
        raise AssertionError(report)
    return asm, float(match[1])


class ValidationOracle(unittest.TestCase):
    def test_parser_and_verifier_reject_different_defects(self):
        for ir, reason in [
            (MALFORMED, "undefined value '%nope'"),
            (BAD_DOMINANCE, "does not dominate all uses"),
        ]:
            with self.subTest(reason=reason):
                result = subprocess.run(
                    [opt_path(), "-passes=verify", "-disable-output", "-"],
                    input=ir, text=True, capture_output=True, timeout=10,
                )
                self.assertGreater(result.returncode, 0)
                self.assertIn(reason, result.stderr)

    def test_quotient_needed_in_both_x86_functions(self):
        self.assertIn("mul i32", ORIGINAL)
        self.assertIn("urem i32", REPLACEMENT)
        for ir in (ORIGINAL, REPLACEMENT):
            with self.subTest(ir=ir):
                asm, throughput = static_cost(ir)
                self.assertRegex(asm, r"(?m)^\s*divl?\s")
                self.assertGreater(throughput, 0)
