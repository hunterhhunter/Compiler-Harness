"""End-to-end coverage of the public trial boundary and the feedback loop."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from harness.agent import Trial, records
from harness.runtime import Runtime
from tests.test_alive2_oracle import ALIVE_TV
from tests.test_validation import SHIFT, IDENTITY, MASK


def finish(*ids, decision="none", version=None):
    return {"name": "finish", "arguments": {"decision": decision, "evidence": list(ids),
                                            "summary": "test", "candidate_version": version}}


class Trials(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)

    def create(self, mode="C", **kwargs):
        return Trial.create(Runtime(self.base / mode), mode, ir=SHIFT, **kwargs)

    def test_same_start_except_guidance_and_random_reference(self):
        starts = []
        for mode in "ABC":
            session = self.create(mode, case_id="private-case")
            obs = session.start()
            self.assertNotIn("private-case", json.dumps(obs))
            self.assertNotIn("mode", obs)
            self.assertEqual(len(obs["tools"]), 15)
            self.assertFalse(session.allowed & {"search_llvm_source", "compile_model", "list_ir_artifacts"})
            obs.pop("guidance")
            obs["input"].pop("artifact_id")
            starts.append(obs)
        self.assertEqual(starts[0], starts[1])
        self.assertEqual(starts[0], starts[2])

    def test_model_offers_compile_but_restricts_files(self):
        model = Path(__file__).resolve().parents[1] / "examples/dense.mlir"
        trial = Trial.create(Runtime(self.base), "C", model=model)
        obs = trial.start()
        self.assertEqual(len(obs["tools"]), 17)
        self.assertEqual([d["id"] for d in obs["guidance"]], ["common", "compile.entry"])
        reply = trial.step({"name": "compile_model", "arguments": {"model": "unknown", "compiler": "iree"}})
        self.assertEqual(reply["response"]["status"], "invalid_input")

    def test_budget_applies_to_hidden_tools_start_is_idempotent(self):
        t = self.create(budget=1)
        with self.assertRaises(ValueError):
            t.step(finish())
        t.start()
        obs = t.step({"name": "search_llvm_source", "arguments": {"revision": "HEAD", "query": "or"}})
        self.assertEqual(obs["response"]["status"], "invalid_input")
        again = Trial(Runtime(t.root))
        self.assertEqual(again.start(), obs)
        self.assertEqual(obs["state"]["calls_left"], 0)
        with self.assertRaises(ValueError):
            again.step({"name": "read_ir", "arguments": {}})
        self.assertEqual(again.step(finish())["stop_reason"], "budget_exhausted")
        self.assertEqual(len(list(records(t.root / "calls.jsonl"))), 1)
        with self.assertRaises(ValueError):
            t.step(finish())
        with self.assertRaises(ValueError):
            self.create()

    def test_cross_session_evidence_and_unknown_candidates_rejected(self):
        a, b = self.create("A"), self.create("B")
        artifact = a.start()["input"]["artifact_id"]
        b.start()
        call = {"name": "read_ir", "arguments": {"artifact_id": artifact}}
        ref = a.step(call)["response"]["call_id"]
        self.assertEqual(b.step(call)["response"]["status"], "invalid_input")
        with self.assertRaises(ValueError):
            b.step(finish(ref))
        with self.assertRaises(ValueError):
            a.step(finish(ref, version="invented"))
        self.assertEqual(a.step(finish(ref))["stop_reason"], "agent_finish")

    def test_cli_resume_after_arbitrary_first_tool(self):
        cli = [sys.executable, "-m", "harness.agent", "--root", str(self.base)]
        def run(*args, payload=None):
            return json.loads(subprocess.check_output(cli + list(args), text=True,
                                                      input=json.dumps(payload) if payload else None))
        input_path = Path(__file__).parent / "fixtures/example.ll"
        run("init", "--ir", str(input_path), "--mode", "C")
        initial = run("start")
        spec = {"name": "verify_ir", "arguments": {"ir": {"artifact_id": initial["input"]["artifact_id"]}}}
        result = run("step", payload=spec)
        self.assertEqual(result["response"]["status"], "ok")
        self.assertIn("validation.structure", [d["id"] for d in result["guidance"]])
        self.assertEqual(run("start"), result)
        self.assertEqual(run("step", payload=spec)["guidance"], [])

    @unittest.skipUnless(ALIVE_TV, "Set ALIVE_TV to test the live counterexample loop")
    def test_correct_a_counterexample_then_reject_existing_optimization(self):
        t = Trial.create(Runtime(self.base, alive_tv=ALIVE_TV), "C", ir=SHIFT, stage="before_o3")
        src = {"artifact_id": t.start()["input"]["artifact_id"]}
        def verify(target, parent=None):
            return t.step({"name": "verify_transform", "arguments": {
                "source": src, "target": target, "parent": parent}})
        wrong = verify(IDENTITY)
        self.assertEqual(wrong["response"]["status"], "counterexample")
        self.assertIn("validation.counterexample", [d["id"] for d in wrong["guidance"]])
        correct = verify(MASK, wrong["response"]["data"]["candidate_version"])
        self.assertEqual(correct["response"]["status"], "verified")
        self.assertIn("validation.verified", [d["id"] for d in correct["guidance"]])
        self.assertEqual(len(correct["state"]["attempts"]), 2)
        baseline = t.step({"name": "run_opt", "arguments": {
            "ir": src, "revision": t.rt.revision, "passes": "default<O3>"}})
        self.assertIn("and i8 %x, 127", "\n".join(baseline["response"]["data"]["diff"]))
        done = t.step(finish(correct["response"]["call_id"], baseline["response"]["call_id"],
                             decision="reject", version=correct["response"]["data"]["candidate_version"]))
        self.assertEqual(done["calls"], 3)
        self.assertEqual(json.loads((t.root / "decision.json").read_text())["decision"], "reject")
