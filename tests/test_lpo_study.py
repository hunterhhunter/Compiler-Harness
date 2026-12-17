"""No external model access. Test the additional launcher and offline checks."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from benchmarks.lpo_study import bridge, checks, report, study
from benchmarks.llvm_opt_mini import runner
from harness.agent import _file_hash


class LPOProtocol(unittest.TestCase):
    def test_single_definition_excludes_siblings(self):
        task = {"ir": "declare void @ext1(i8)\nattributes #0 = { nounwind }\n"
                "define i8 @f0(i8 %x) {\n ret i8 %x\n}\n"
                "define i8 @f1(i8 %x) #0 {\n call void @ext1(i8 %x)\n ret i8 %x\n}\n"}
        context, body = study.source(task, "f0")
        self.assertEqual("", context)
        self.assertEqual("define i8 @src(i8 %x) {\n ret i8 %x\n}\n", body)
        context, body = study.source(task, "f1")
        self.assertIn("declare void @ext1", context)
        self.assertIn("attributes #0", context)
        self.assertNotIn("@f0", body)
        self.assertNotIn("@f1", body)

    def test_fail_closed(self):
        output = ("Transformation seems to be correct!\nSummary:\n 1 correct transformations\n"
                  " 0 incorrect transformations\n 0 failed-to-prove transformations\n 0 Alive2 errors\n")
        self.assertEqual("verified", checks.verdict(output, ""))
        for other in ("", output.replace("1 correct", "0 correct"), output.replace("0 Alive2", "1 Alive2"),
                      "ERROR: bad\n" + output, "Transformation seems to be correct!"):
            self.assertNotEqual("verified", checks.verdict(other, ""))
        self.assertNotEqual("verified", checks.verdict(output, "fatal"))
        self.assertEqual("triple_mismatch", checks.verdict("Modules have different target triples", ""))

    def test_exit_reasons(self):
        self.assertEqual("already_optimal", report.classify(dict(reply="already optimal")))
        self.assertEqual("syntax_error", report.classify(dict(reply="bad", opt_exit=1)))
        self.assertEqual("not_cheaper", report.classify(dict(reply="ir", opt_exit=0)))
        self.assertEqual("timeout", report.classify(dict(reply="ir", opt_exit=0,
                                                        tv_out="ERROR: Timeout", tv_err="")))

    def test_issue_set(self):
        self.assertEqual(25, len(set(bridge.ISSUES)))
        self.assertNotIn("123175", bridge.ISSUES)
        self.assertIn("108559", bridge.ISSUES)

    def test_known_location_still_checks_function_name(self):
        grade = report.assess(None, None, None, "f2",
                              report.as_submission("define i8 @tgt(i8 %0) {\nret i8 %0\n}"))
        self.assertFalse(grade["success"])
        self.assertEqual("wrong_name", grade["status"])


@unittest.skipUnless(bridge.SOLVER.exists() and bridge.UPSTREAM.exists() and os.environ.get("OPT")
                     and _file_hash(Path(os.environ["OPT"])) == runner.OPT_SHA,
                     "source build/mini-env.sh and prepare the LPO checkout and LLVM 23 Alive2")
class LauncherSmoke(unittest.TestCase):
    original = "define i32 @src(i32 %x) {\n %z = add i32 %x, 0\n %y = mul i32 %z, 2\n ret i32 %y\n}\n"
    good = "define i32 @src(i32 %x) {\n %v = shl i32 %x, 1\n ret i32 %v\n}"
    bad = "define i32 @src(i32 %x) {\n ret i32 %x\n}"

    def launch(self, *answers):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "input").mkdir()
            (root / "input/task$0.ll").write_text(self.original)
            cfg = dict(filename="task$0.ll", flags=[], opt_sha256=runner.OPT_SHA,
                       alive_sha256=_file_hash(bridge.SOLVER), input_sha256=study.digest(self.original))
            (root / "run.json").write_text(json.dumps(cfg))
            subprocess.run([sys.executable, "-B", "-m", "benchmarks.lpo_study", d, "lpo"],
                           input="".join(ans + "\nEND\n" for ans in answers), check=True,
                           text=True, capture_output=True, timeout=40)
            return report.launcher(root, self.original)

    def test_feedback(self):
        trial = self.launch("not an IR function", self.bad, self.good)
        self.assertTrue(trial["accepted"])
        self.assertEqual(["syntax_error", "counterexample", "verified"], trial["statuses"])
        self.assertIn("Example:", trial["feedback"][-1])

    def test_line_gate_and_abstention(self):
        for answer, reason in [(self.original.rstrip(), "not_cheaper"),
                               ("already optimal", "already_optimal")]:
            trial = self.launch(answer)
            self.assertFalse(trial["accepted"])
            self.assertEqual([reason], trial["statuses"])
            self.assertEqual(0, trial["tools"]["alive_tv"])

    def test_retry_limit(self):
        trial = self.launch(self.bad, self.bad, self.bad)
        self.assertFalse(trial["accepted"])
        self.assertEqual(["counterexample"] * 3, trial["statuses"])
