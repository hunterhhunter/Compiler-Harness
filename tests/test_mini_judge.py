"""Pinned, post-session grading tests. Source build/mini-env.sh for LLVM 23.1.8."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import unittest
from unittest.mock import patch

from benchmarks.llvm_opt_mini import judge as evaluator
from harness.runtime import Runtime

DATA = Path(os.getenv("LLVM_OPT_MINI", Path(__file__).resolve().parents[2] / "LLVM-Opt-Mini"))
OPT = shutil.which(os.getenv("OPT", "opt"))
ALIVE = shutil.which(os.getenv("ALIVE_TV", "alive-tv"))
PINNED = OPT and hashlib.sha256(Path(OPT).read_bytes()).hexdigest() == evaluator._OPT


def rows(path):
    return map(json.loads, (DATA / path).read_text().splitlines())


def solution(case):
    fn = case["answer"]
    # The published blind modules rename the single observer and attribute group.
    proposal = case["target_ir"].replace("@f(", f"@{fn}(").replace("#3", "#0")
    proposal = re.sub(r"@use[\w.]*\(", "@ext0(", proposal)
    return dict(ranking=[fn], selected_function=fn, location="ret", decision="adopt",
                proposed_ir=proposal, preconditions=[], summary="fixture")


@unittest.skipUnless(PINNED and (DATA / "cases.jsonl").is_file(),
                     "Set OPT and LLVM_OPT_MINI to the pinned release and dataset")
class MiniJudgeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = {row["id"]: row for row in rows("cases.jsonl")}
        cls.tasks = {q["id"]: q for q in rows("search/tasks.jsonl")}

    def grade(self, key="IC-004", *, override=None, **values):
        case = self.cases[key]
        task = {**self.tasks[case["task_id"]], **(override or {})}
        with tempfile.TemporaryDirectory() as tmp:
            rt = Runtime(tmp, target_flags=case["flags"])
            return evaluator.judge(rt, DATA, task, {**solution(case), **values})

    def test_20_exact_reference_submissions_do_not_all_earn_unrestricted_credit(self):
        counts = [0, 0]
        self.assertEqual(len(self.cases), 20)
        for key, case in self.cases.items():
            with self.subTest(key=key):
                result = self.grade(key)
                exact = case["validation"]["proof_kind"] == "exact"
                self.assertEqual(result["status"], "rediscovered" if exact else "scoped_match", result)
                self.assertEqual(result["proof_source"], "archived_pair")
                self.assertTrue(result["effect_match"])
                self.assertEqual(result["success"], exact)
                self.assertEqual(result["scoped_success"], not exact)
                counts[int(exact)] += 1
        self.assertEqual(counts, [10, 10])

    def test_no_credit_for_arbitrary_claims_or_mismatched_function(self):
        for extras in ({"location": "%888"}, {"decision": "defer"}, {"decision": "reject"},
                       {"ranking": ["f1", "f3"]}, {"ranking": ["f3", "f3"]},
                       {"preconditions": ["assume x > 0"]}, {"proposed_ir": "wrong"},
                       {"proposed_ir": "define i64 @f3(i32 %0) { ret i64 0 }\n"
                                       "define void @extra() { ret void }"}):
            with self.subTest(extras=extras):
                self.assertFalse(self.grade(**extras)["success"])
        self.assertEqual(self.grade(proposed_ir="define i64 @f3(i16 %0) { ret i64 0 }")
                         ["status"], "abi_mismatch")
        self.assertEqual(self.grade(proposed_ir="define i64 @f3(i32 noundef %0) { ret i64 0 }")
                         ["status"], "abi_mismatch")
        self.assertEqual(self.grade(override={"flags": ["-mcpu=haswell"]})["status"],
                         "baseline_mismatch")
        self.assertEqual(self.grade(override={"ir": ""})["status"], "baseline_mismatch")
        original = self.cases["IC-004"]["source_ir"].replace("@f(", "@f3(")
        self.assertEqual(self.grade(proposed_ir=original)["status"], "identity")

    def test_unproven_variant_cannot_borrow_the_reference_proof(self):
        proposal = "define i64 @f3(i32 %x) { %a = sext i32 %x to i64 %b = add i64 %a, 0 ret i64 %b }"
        with patch.object(Runtime, "invoke", return_value={
                "status": "inconclusive", "call_id": "live", "data": {"reason": "timeout"}}):
            result = self.grade(proposed_ir=proposal)
            self.assertTrue(result["effect_match"])
            self.assertEqual(result["status"], "inconclusive")
            self.assertFalse(result["success"])
            # An extra contract at the call site needs independent verification.
            altered = solution(self.cases["IC-008"])["proposed_ir"].replace(
                "@llvm.umin.i8(i8 %v0", "@llvm.umin.i8(i8 noundef %v0")
            self.assertFalse(self.grade("IC-008", proposed_ir=altered)["success"])

    def test_only_referenced_observers_enter_solver(self):
        case = self.cases["VC-004"]
        task = self.tasks[case["task_id"]]
        self.assertIn("declare void @ext0", task["ir"])
        self.assertNotIn("@ext0", evaluator._module(task, case["answer"]))
        case = self.cases["VC-008"]
        self.assertIn("declare void @ext", evaluator._module(
            self.tasks[case["task_id"]], case["answer"]))

    def test_llvm14_poison_mask_is_not_a_decisive_live_verdict(self):
        proposal = solution(self.cases["VC-006"])["proposed_ir"].replace("i32 poison>", "i32 7>")
        for status in ("counterexample", "verified"):
            with patch.object(Runtime, "invoke", return_value={
                    "status": status, "call_id": "live", "data": {}}):
                result = self.grade("VC-006", proposed_ir=proposal)
                self.assertEqual(result["raw_verdict"], status)
                self.assertEqual(result["proof_reason"], "llvm14_poison_mask")
                self.assertEqual(result["status"], "inconclusive")

    @unittest.skipUnless(ALIVE, "Set ALIVE_TV to test new candidates")
    def test_new_candidates_get_independent_live_proofs(self):
        wrong = self.grade(proposed_ir="define i64 @f3(i32 %x) { ret i64 0 }")
        self.assertEqual(wrong["semantic"], "counterexample", wrong)
        self.assertFalse(wrong["success"])
        other = self.grade(proposed_ir="define i64 @f3(i32 %x) { %a = sext i32 %x to i64 "
                                       "%b = add i64 %a, 0 ret i64 %b }")
        self.assertEqual(other["proof_source"], "live")
        self.assertTrue(other["success"], other)
