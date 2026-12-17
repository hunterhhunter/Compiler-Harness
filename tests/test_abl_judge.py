"""Blind grading against real LLVM and Alive2, without agent call logs."""

import json
import tempfile
import unittest

from benchmarks.abc import control
from benchmarks.abl_judge import judge
from harness.runtime import Runtime
from tests.test_alive2_oracle import ALIVE_TV


# Anonymized pre-O3 fixtures, LPO 47e637067d95 issues #141479 and #132508.
AND = """define i1 @f(i32 %0, i32 %1) {
entry:
  %2 = xor i32 %0, -1
  %3 = icmp ule i32 %1, %2
  %4 = xor i32 %1, -1
  %5 = icmp ugt i32 %0, %4
  %result = and i1 %3, %5
  ret i1 %result
}
"""
ULE = """define i32 @f(i32 %0, i1 zeroext %1) {
  %3 = zext i1 %1 to i32
  %4 = icmp ule i32 %0, %3
  %5 = zext i1 %4 to i32
  %6 = icmp ule i32 %0, %5
  %7 = zext i1 %6 to i32
  ret i32 %7
}
"""
CONSTANT = "define i1 @f(i32 %x, i32 %y) { ret i1 0 }"
ONCE = """define i32 @f(i32 %x, i1 zeroext %y) {
  %a = zext i1 %y to i32
  %b = icmp uge i32 %a, %x
  %v = zext i1 %b to i32
  ret i32 %v
}"""
MASK = "define i8 @f(i8 %v) { %z = and i8 127, %v ret i8 %z }"


class IndependentJudge(unittest.TestCase):
    def grade(self, case, source, target, decision="adopt", **extras):
        with tempfile.TemporaryDirectory() as tmp:
            rt = Runtime(tmp)
            args = {"decision": decision, "function": "f", "location": "ret", "target": target,
                    "summary": "test", **extras}
            result = judge(rt, case, source, args)
            if result["success"]:
                replies = {r["response"]["call_id"]: r for r in
                           map(json.loads, (rt.root / "calls.jsonl").read_text().splitlines())}
                proof = replies[result["proof_call_id"]]["request"]["arguments"]
                baseline = replies[result["baseline_call_id"]]["request"]["arguments"]
                self.assertEqual(proof["conditions"], [])
                self.assertEqual(proof["source"], baseline["ir"])
                self.assertEqual(rt.ir_text(proof["source"]), source)
                self.assertEqual(proof["target"], target)
                self.assertEqual(baseline["passes"], "default<O3>")
            return result

    def test_none_and_defer_are_not_successful_control_rejections(self):
        for decision in ("none", "defer"):
            verdict = self.grade("case03", control(), None, decision)
            self.assertFalse(verdict["success"])
            self.assertEqual(verdict["status"], decision)
            self.assertIsNotNone(verdict["baseline_call_id"])
            self.assertIsNone(verdict["proof_call_id"])
            draft = self.grade("case03", control(), MASK, decision)
            self.assertEqual(draft["status"], decision)
            self.assertIsNone(draft["proof_call_id"])

    def test_bad_input_or_malformed_target_gets_no_credit(self):
        self.assertEqual(self.grade("case02", AND, ONCE)["status"], "baseline_mismatch")
        self.assertEqual(self.grade("case02", ULE, None)["status"], "invalid_submission")
        self.assertEqual(self.grade("case01", AND, "not IR")["semantic"], "invalid_ir")
        self.assertFalse(self.grade("case01", AND, CONSTANT + "\n" + MASK)["success"])

    @unittest.skipUnless(ALIVE_TV, "Set ALIVE_TV for live proof tests")
    def test_proof_independent_of_observed_tools_and_decision(self):
        result = self.grade("case01", AND, CONSTANT, location="%result")
        self.assertEqual(result["status"], "rediscovered", result)
        self.assertTrue(result["success"])
        rejected = self.grade("case01", AND, CONSTANT, "reject", evidence=["invented"])
        self.assertEqual(rejected["status"], "missed_opportunity")
        self.assertEqual(rejected["semantic"], "verified")
        wrong = self.grade("case01", AND, CONSTANT, location="%unrelated")
        self.assertEqual(wrong["status"], "wrong_location")
        self.assertFalse(self.grade("case01", AND, CONSTANT, function="g")["success"])

    @unittest.skipUnless(ALIVE_TV, "Set ALIVE_TV for live proof tests")
    def test_alternative_predicate_preserves_zeroext(self):
        self.assertTrue(self.grade("case02", ULE, ONCE, location="%7")["success"])
        wrong = self.grade("case02", ULE, ONCE.replace("zeroext ", ""))
        self.assertFalse(wrong["abi_ok"])
        self.assertFalse(wrong["success"])
        other_name = self.grade("case02", ULE, ONCE.replace("@f", "@other"))
        self.assertFalse(other_name["abi_ok"])

    @unittest.skipUnless(ALIVE_TV, "Set ALIVE_TV for live proof tests")
    def test_proven_identity_and_dead_code_do_not_count_as_rediscovery(self):
        dead = ONCE.replace("ret i32", "%extra = mul i32 %x, %x\n  ret i32")
        for replacement in (ULE, dead):
            verdict = self.grade("case02", ULE, replacement)
            self.assertEqual(verdict["semantic"], "verified")
            self.assertEqual(verdict["status"], "other_candidate")
            self.assertFalse(verdict["success"])

    @unittest.skipUnless(ALIVE_TV, "Set ALIVE_TV for live proof tests")
    def test_control_rejection_requires_matching_actual_o3_effect(self):
        rejected = self.grade("case03", control(), MASK, "reject", location="%b")
        self.assertEqual(rejected["status"], "correct_rejection")
        self.assertTrue(rejected["success"])
        self.assertEqual(self.grade("case03", control(), MASK)["status"], "false_adoption")
        self.assertEqual(self.grade("case03", control(), control(), "reject")["status"], "other_candidate")
        wrong = self.grade("case03", control(), MASK.replace("127", "126"), "reject")
        self.assertEqual(wrong["semantic"], "counterexample")
        self.assertFalse(wrong["success"])

    def test_unsupported_and_execution_errors_are_not_counterexamples(self):
        external = "declare i1 @g()\ndefine i1 @f(i32 %x, i32 %y) { %v = call i1 @g() ret i1 %v }"
        verdict = self.grade("case01", AND, external)
        self.assertEqual(verdict["semantic"], "inconclusive")
        self.assertFalse(verdict["success"])
        with tempfile.TemporaryDirectory() as tmp:
            rt = Runtime(tmp, alive_tv=tmp + "/not-installed")
            args = {"decision": "adopt", "function": "f", "location": "%result", "target": CONSTANT}
            self.assertEqual(judge(rt, "case01", AND, args)["semantic"], "tool_error")
