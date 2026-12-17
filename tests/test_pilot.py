"""Keep benchmark scoring isolated from tool availability and outcome hints."""

import json
import os
import shutil
import tempfile
import unittest

from benchmarks.abc import ORDER, ROOT, control
from benchmarks.report import evaluate, matches, summarize
from harness.agent import Trial, records
from harness.runtime import Runtime


class Pilot(unittest.TestCase):
    def test_rounds_are_balanced_and_control_has_no_solution(self):
        self.assertEqual(ORDER[:9], ORDER[9:][::-1])
        self.assertEqual(len(set(ORDER)), 9)
        self.assertNotIn("and i8", control())
        self.assertNotIn("@tgt", control())

    def test_control_requires_cited_baseline_and_trace_integrity(self):
        with tempfile.TemporaryDirectory() as root:
            rt = Runtime(root)
            t = Trial.create(rt, "C", ir=control(), case_id="case03", stage="before_o3")
            key = t.start()["input"]["artifact_id"]
            result = t.step({"name": "run_opt", "arguments": {
                "ir": {"artifact_id": key}, "revision": rt.revision, "passes": "default<O3>"}})
            t.step({"name": "finish", "arguments": {"decision": "reject", "summary": "folded by O3",
                                                      "evidence": [result["response"]["call_id"]]}})
            row = evaluate(rt.root, t.run)
            self.assertTrue(row["success"])
            self.assertIsNone(row["matched_proof_call"])
            decision = rt.root / "decision.json"
            changed = json.loads(decision.read_text())
            changed["evidence"] = []
            decision.write_text(json.dumps(changed))
            self.assertFalse(evaluate(rt.root, t.run)["success"])
            events = rt.root / "events.jsonl"
            changed = list(records(events))
            changed[1]["observation"]["guidance"] = []
            events.write_text("\n".join(map(json.dumps, changed)))
            with self.assertRaisesRegex(ValueError, "trace mismatch"):
                evaluate(rt.root, t.run)

    def test_expected_folds_are_distinct(self):
        self.assertTrue(matches("case01", "define i1 @f() {\n  ret i1 false\n}"))
        self.assertFalse(matches("case01", "define i1 @f() {\n  ret i1 true\n}"))
        self.assertFalse(matches("case02", "define i1 @f() {\n  ret i1 false\n}"))
        self.assertFalse(matches("case03", control()))

    def test_published_totals_are_reproducible_from_rows(self):
        report = json.loads((ROOT / "experiments/abc-pilot/results.json").read_text())
        self.assertEqual([(r["case"], r["mode"]) for r in report["runs"]], ORDER)
        for m in "ABC":
            rows = [r for r in report["runs"] if r["mode"] == m]
            self.assertEqual(summarize(rows), report["by_mode"][m])
            self.assertTrue(all(r["original_recheck"]["status"] == "verified" for r in rows))

    @unittest.skipUnless(os.environ.get("IREE_COMPILE") or shutil.which("iree-compile"), "Needs IREE")
    def test_model_guidance_reaches_real_replay_artifacts(self):
        with tempfile.TemporaryDirectory() as root:
            t = Trial.create(Runtime(root), "C", model=ROOT / "examples/dense.mlir")
            model = t.start()["input"]["model"]
            compiled = t.step({"name": "compile_model", "arguments": {"model": model, "compiler": "iree"}})
            self.assertEqual(compiled["response"]["status"], "ok", compiled)
            ids = compiled["response"]["data"]["o3_artifact_ids"]
            self.assertTrue(ids)
            self.assertEqual([d["id"] for d in compiled["guidance"]], ["compile.artifacts", "search.scope"])
            observed = t.step({"name": "read_ir", "arguments": {"artifact_id": ids[0]}})
            self.assertTrue(observed["response"]["data"]["functions"])
