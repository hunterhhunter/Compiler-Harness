"""Protocol, isolation and reporting checks for the tool ablation study."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from benchmarks.abc import control
from benchmarks.ablation import BUDGET, DEFAULT_ARMS, Session, catalog, prepare, schedule
from benchmarks.abl_report import grade, report, summarize
from harness.runtime import Runtime
from harness.store import encode
from tests.test_abl_judge import AND, ULE, CONSTANT, ONCE, MASK
from tests.test_alive2_oracle import ALIVE_TV


SOURCES = {"case01": AND, "case02": ULE, "case03": control()}
TARGETS = {"case01": CONSTANT, "case02": ONCE, "case03": MASK}


def send(session, name, **args):
    return session.step({"name": name, "arguments": args})


def draft(session, target):
    return send(session, "draft", target=target, location="ret", function="f")["candidate_version"]


class TrialTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "runs"
        self.out = self.root.parent / "out"

    def init(self, *arms):
        with patch("benchmarks.ablation.inputs", return_value=SOURCES):
            return prepare(self.root, Path("unused"), arms=arms)

    def test_catalog_is_exactly_one_drop(self):
        rt = Runtime(self.root)
        names = lambda arm: {t["name"] for t in catalog(rt, arm)}
        self.assertEqual(names("ir"), set())
        self.assertEqual(names("cli"), {"opt", "alive-tv", "llc", "llvm-mca"})
        self.assertEqual(len(names("full")), 15)
        for arm in DEFAULT_ARMS[3:]:
            self.assertEqual(names(arm), names("full") - {arm[3:]})
        with self.assertRaises(ValueError):
            names("no_unknown")

    def test_schedule_balanced_and_reproducible(self):
        plan = schedule(SOURCES, DEFAULT_ARMS, 2, 1216)
        self.assertEqual(plan, schedule(SOURCES, DEFAULT_ARMS, 2, 1216))
        self.assertEqual(len(plan), 60)
        self.assertEqual(len({tuple(row.values()) for row in plan.values()}), 60)
        with self.assertRaises(ValueError):
            schedule(SOURCES, ["ir", "ir"], 2, 0)

    def test_hidden_tool_cannot_execute_but_drafts_can_seed_variants(self):
        plan = self.init("no_verify_transform")
        sid = next(k for k, v in plan["sessions"].items() if v["case"] == "case03")
        session = Session(self.root / sid)
        prompt = session.start()
        self.assertEqual(prompt["input"]["ir"], control())
        self.assertNotIn("case", prompt)
        self.assertNotIn("arm", prompt)
        vid = draft(session, MASK)
        result = send(session, "verify_transform", source=control(), target=MASK, conditions=[])
        self.assertEqual(result["response"]["status"], "invalid_input")
        self.assertEqual(result["calls_left"], 9)
        self.assertEqual(Session(session.root).start(), result)
        variant = send(session, "generate_variants", candidate_version=vid, changes=[{"bit_width": 16}])
        self.assertEqual(variant["response"]["status"], "ok", variant)

    def test_budget_no_feedback_and_terminal_decision(self):
        self.init("ir")
        session = Session(self.root / "s001")
        with self.assertRaises(ValueError):
            send(session, "finish", decision="none", summary="x")
        self.assertEqual(session.start()["tools"], [])
        for left in reversed(range(BUDGET["tools"])):
            self.assertEqual(send(session, "run_opt")["calls_left"], left)
        with self.assertRaises(ValueError):
            send(session, "run_opt")
        reply = send(session, "draft", target="bad IR", location="ret", function="f")
        self.assertEqual(set(reply), {"candidate_version", "calls_left"})
        for vid in (None, "candidate-" + "0" * 32):
            with self.assertRaises(ValueError):
                send(session, "finish", decision="adopt", summary="x", candidate_version=vid)
        stop = send(session, "finish", decision="defer", summary="x")
        self.assertEqual(stop["stop_reason"], "budget_exhausted")
        with self.assertRaises(ValueError):
            session.start()

    def test_report_refuses_missing_trials_and_changed_records(self):
        plan = self.init("full")
        with self.assertRaisesRegex(ValueError, "Unfinished"):
            report(self.root, self.out)
        for sid in plan["sessions"]:
            session = Session(self.root / sid)
            session.start()
            send(session, "verify_ir", ir=control())
            send(session, "finish", decision="none", summary="none")
        first = self.root / "s001"
        path = first / "decision.json"
        original = path.read_text()
        record = json.loads(original)
        record["submission"]["decision"] = "adopt"
        path.write_text(encode(record))
        with self.assertRaisesRegex(ValueError, "submission"):
            report(self.root, self.out)
        path.write_text(original)
        log = first / "calls.jsonl"
        request = json.loads(log.read_text())
        request["response"]["status"] = "fabricated"
        log.write_text(encode(request))
        with self.assertRaisesRegex(ValueError, "tool trace"):
            report(self.root, self.out)
        self.assertFalse(self.out.exists())

    def test_mid_trial_environment_and_prompt_changes_refused(self):
        self.init("full")
        path = self.root / "s001" / "run.json"
        original = json.loads(path.read_text())
        for updates in ({"tools": []}, {"environment": {}}, {"input_sha256": "x"}):
            path.write_text(encode({**original, **updates}))
            with self.assertRaises(ValueError):
                Session(path.parent)

    @unittest.skipUnless(ALIVE_TV, "Set ALIVE_TV for offline grading")
    def test_grades_are_independent_of_tools_and_do_not_promote_deferral(self):
        plan = self.init("ir", "full", "no_verify_transform", "no_run_opt")
        for sid, row in plan["sessions"].items():
            session = Session(self.root / sid)
            session.start()
            case = row["case"]
            if case == "case02":
                draft(session, "not LLVM IR")
            vid = draft(session, TARGETS[case])
            decision = {"case01": "defer", "case02": "adopt", "case03": "reject"}[case]
            send(session, "finish", decision=decision, candidate_version=vid, summary="done")
        result = report(self.root, self.out)
        for metrics in result["summary"].values():
            self.assertEqual(metrics["rediscovered"], 1)
            self.assertEqual(metrics["correct_rejection"], 1)
            self.assertEqual(metrics["first_valid_positive"], 1)
            self.assertEqual(metrics["selected_valid_positive"], 2)
            self.assertEqual(metrics["sessions_with_revisions"], 1)
            self.assertEqual(metrics["calls"], 0)
        self.assertFalse(list(self.root.glob("*/calls.jsonl")))
        self.assertEqual(len(list(self.out.glob("*/grades.json"))), 12)
        with self.assertRaises(FileExistsError):
            report(self.root, self.out)

    @unittest.skipUnless(ALIVE_TV, "Set ALIVE_TV to replay the published pilot")
    def test_published_pilot_replays_from_anonymous_inputs(self):
        """Replay proposals, not the agent conversations or tool traces."""
        path = Path(__file__).resolve().parents[1] / "experiments/tool-ablation/results.json"
        data = json.loads(path.read_text())
        if Runtime(self.root).revision != data["environment"]["revision"]:
            self.skipTest("Use the pinned LLVM revision to reproduce these O3 effects")
        plan = schedule(SOURCES, DEFAULT_ARMS, 1, data["seed"])
        self.assertEqual(list(plan), [r["session"] for r in data["runs"]])
        for row in data["runs"]:
            sid = row["session"]
            drafts = [{k: d[k] for k in ("function", "location", "target")} for d in row["drafts"]]
            selected = row["selected"]
            chosen = drafts[selected - 1] if selected else {}
            closed = {"submission": {**chosen, "decision": row["decision"]},
                      "stop_reason": row["stop_reason"]}
            result = grade(Runtime(self.out / sid), row["case"], SOURCES[row["case"]], drafts,
                           selected, closed, row["actions"])
            self.assertEqual(row, {"session": sid, **plan[sid], **result})
        for arm in DEFAULT_ARMS:
            subset = [r for r in data["runs"] if r["arm"] == arm]
            self.assertEqual(summarize(subset), data["summary"][arm])
