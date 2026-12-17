"""Exercise the public start/step boundary and the separate offline audit."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from benchmarks.llvm_opt_mini import report, runner
from benchmarks.llvm_opt_mini.analysis import analyze
from benchmarks.llvm_opt_mini.baselines import run as text_baselines
from harness.agent import records
from tests.test_mini_judge import ALIVE, DATA, PINNED, rows, solution


def abstain():
    return {"name": "finish", "arguments": {"ranking": [], "decision": "none", "summary": "No proposal"}}


class SubmissionTests(unittest.TestCase):
    def test_no_implicit_proposal_or_unranked_choice(self):
        fields = dict(ranking=["f0", "f1"], selected_function="f0", location="ret",
                      proposed_ir="define void @f0() { ret void }", preconditions=[],
                      decision="adopt", summary="Check")
        runner.validate(fields, ["f0", "f1"])
        for change in (dict(ranking=["f0", "f0"]), dict(ranking=["f2"]),
                       dict(decision="none"), dict(selected_function="f1"), dict(grade=True),
                       dict(preconditions=True), dict(ranking=None), dict(location="")):
            with self.assertRaises(ValueError):
                runner.validate({**fields, **change}, ["f0", "f1"])

    def test_input_digest_required(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "search"
            p.mkdir()
            (p / "tasks.jsonl").write_text('{"id":"unknown"}\n')
            with self.assertRaisesRegex(ValueError, "snapshot|Expected"):
                runner.tasks(p.parent)


@unittest.skipUnless(PINNED and ALIVE and (DATA / "cases.jsonl").is_file(),
                     "Requires the pinned toolchain and LLVM-Opt-Mini")
class RunnerTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "run"

    def test_blind_start_and_forbidden_tool(self):
        plan = runner.prepare(self.root, DATA, pilot=True)
        self.assertEqual(len(plan["sessions"]), 9)
        for sid, item in plan["sessions"].items():
            s = runner.Session(self.root / sid)
            obs = s.start()
            self.assertEqual(obs, s.start())
            self.assertEqual(len(obs["tools"]), {"ir": 0, "cli": 4, "full": 15}[item["arm"]])
            self.assertNotRegex(json.dumps(obs), r"labels.jsonl|cases.jsonl|answer|[IV]C-\d{3}|" + item["case"])
            step = s.step({"name": "search_llvm_source", "arguments": {}})
            self.assertEqual(step["response"]["status"], "invalid_input")
            self.assertEqual(step["calls_left"], 9)
            self.assertEqual(s.step(abstain())["status"], "finished")
            with self.assertRaises(ValueError):
                s.step(abstain())
        out = self.root.parent / "grade"
        summary = report.evaluate(self.root, DATA, out)
        self.assertEqual(set(summary), set(runner.ARMS))
        for arm, result in summary.items():
            self.assertEqual((result["top1"], result["proposals"], result["sessions"]), (0, 0, 3))
            self.assertEqual(len(list(records(out / f"{arm}-1.jsonl"))), 3)
        f = s.root / "decision.json"
        f.write_text(f.read_text().replace("No proposal", "Changed"))
        with self.assertRaisesRegex(ValueError, "final submission"):
            report.evaluate(self.root, DATA, out.parent / "bad")

    def test_no_grading_incomplete_plan(self):
        runner.prepare(self.root, DATA, pilot=True)
        with patch.object(report, "judge") as spy, self.assertRaisesRegex(ValueError, "unfinished"):
            report.evaluate(self.root, DATA, self.root.parent / "out")
        spy.assert_not_called()

    def test_all_tasks_and_ablation(self):
        plan = runner.prepare(self.root, DATA, arms=["full", "no_run_opt"], repeats=2)
        self.assertEqual(len(plan["sessions"]), 80)
        sid = next(k for k, v in plan["sessions"].items() if v["arm"] == "no_run_opt")
        s = runner.Session(self.root / sid)
        self.assertTrue("run_opt" not in s.names and "verify_transform" in s.names)
        s.start()
        for _ in range(10):
            s.step({"name": "run_opt", "arguments": {}})
        with self.assertRaisesRegex(ValueError, "No more tools"):
            s.step({"name": "run_opt", "arguments": {}})
        self.assertEqual(s.step(abstain())["stop_reason"], "budget_exhausted")

    def test_guidance_and_character_limit(self):
        runner.prepare(self.root, DATA, arms=["full"], mode="C", pilot=True)
        s = runner.Session(self.root / "s001")
        obs = s.start()
        req = dict(name="read_ir", arguments=dict(artifact_id=obs["input"]["artifact_id"], function="f0"))
        reply = s.step(req)
        self.assertTrue(reply["guidance"])
        self.assertFalse(s.step(req)["guidance"])
        req["arguments"]["text"] = "x" * runner.BUDGET["action_chars"]
        self.assertEqual(s.step(req)["stop_reason"], "limit_exceeded")

    def test_all_inputs_against_published_scorer(self):
        refs = {r["task_id"]: r for r in rows("cases.jsonl")}
        plan = runner.prepare(self.root, DATA, agent="Synthetic test fixture")
        for sid, assignment in plan["sessions"].items():
            s = runner.Session(self.root / sid)
            s.start()
            submit = abstain()
            if assignment["arm"] == "full":
                submit["arguments"] = solution(refs[assignment["case"]])
            elif assignment["arm"] == "ir":
                submit["arguments"]["ranking"] = list(s.cfg["functions"])
            s.step(submit)
        out = self.root.parent / "grade"
        summary = report.evaluate(self.root, DATA, out)
        for arm, result in summary.items():
            scores = json.loads(subprocess.check_output(
                [sys.executable, "-B", DATA / "scripts/score_search.py", out / f"{arm}-1.jsonl"]))
            for field in ("top1", "top3", "mrr"):
                self.assertEqual(result[field], scores[field])
        self.assertEqual(summary["full"]["rediscovered"], 10)
        self.assertEqual(summary["full"]["scoped_matches"], 10)
        paired = analyze(json.loads((out / "results.json").read_text()), DATA, out / "tasks.csv")
        self.assertEqual(paired["paired"]["cli"]["strict"]["full"], 10)
        counts = text_baselines(DATA, out / "baseline")
        self.assertEqual(counts["target_and_own_control"], 20)
