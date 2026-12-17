"""Run the actual solver independently of Runtime and its result parser."""

import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

from tests.test_validation import IDENTITY, MASK, SHIFT


ALIVE_TV = os.environ.get("ALIVE_TV") or shutil.which("alive-tv")


@unittest.skipUnless(ALIVE_TV, "Set ALIVE_TV to check the proof fixtures")
class Alive2Oracle(unittest.TestCase):
    def compare(self, src, tgt, *, valid):
        with tempfile.TemporaryDirectory(prefix="proof inputs ") as tmp:
            path = Path(tmp) / "pair.ll"
            path.write_text(src + "\n" + tgt, encoding="utf-8")
            run = subprocess.run([ALIVE_TV, path], capture_output=True, text=True, timeout=30)
        log = run.stdout + "\n" + run.stderr
        # A mismatch can exit with zero. Require one explicit, unambiguous verdict.
        verdicts = [line.strip() for line in log.splitlines() if line.startswith("Transformation ")]
        verdict = "Transformation seems to be correct!" if valid else "Transformation doesn't verify!"
        self.assertEqual(verdicts, [verdict], log)
        if valid:
            self.assertEqual(run.returncode, 0, log)
            self.assertNotIn("ERROR:", log)
        else:
            self.assertGreaterEqual(run.returncode, 0, log)
            self.assertIn("Example:", log)
        return log

    def test_replay_shift_counterexamples_and_check_repairs(self):
        for width, wrong in ((8, IDENTITY), (16, MASK)):
            with self.subTest(width=width):
                src = SHIFT.replace("i8", f"i{width}")
                target = wrong.replace("i8", f"i{width}")
                log = self.compare(src, target, valid=False)
                match = re.search(rf"i{width} %x = #x([a-fA-F0-9]+)", log)
                self.assertIsNotNone(match, log)
                value = int(match[1], 16)
                self.assertLess(value, 1 << width)
                mask = (1 << (width - 1)) - 1
                self.assertNotEqual(value & mask, value if width == 8 else value & 127)
                repaired = MASK.replace("i8", f"i{width}").replace("127", str(mask))
                self.compare(src, repaired, valid=True)

    def test_assumed_domain_is_strictly_narrower(self):
        guarded = "declare void @llvm.assume(i1)\n" + SHIFT.replace(
            "  %a =", "  %c = icmp ult i8 %x, 128\n  call void @llvm.assume(i1 %c)\n  %a =",
        )
        self.compare(guarded, IDENTITY, valid=True)
        self.compare(SHIFT, IDENTITY, valid=False)

    def test_refinement_direction_matters_for_signed_overflow(self):
        plain = "define i8 @src(i8 %x) { %a = add i8 %x, 1\n ret i8 %a }"
        nsw = plain.replace("add i8", "add nsw i8")
        self.compare(nsw, plain.replace("@src", "@tgt"), valid=True)
        failure = self.compare(plain, nsw.replace("@src", "@tgt"), valid=False)
        self.assertIn("poison", failure.lower())
