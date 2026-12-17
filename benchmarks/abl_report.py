"""Audit frozen tool ablation trials, then regrade all proposals offline."""

import argparse
from collections import Counter
from datetime import datetime
import hashlib
import json
from pathlib import Path

from harness.agent import _file_hash, _save, records
from harness.runtime import Runtime
from harness.store import encode
from . import abl_judge
from .abc import CASES, LPO, TARGET
from .ablation import BUDGET, Session, initial, schedule


def tool_action(session, req, response):
    """Keep observed O3 access separate from the offline decision grade."""
    name, args = req["name"], req["arguments"]
    action = {"name": name, "status": response["status"]}
    if session.cfg["arm"] == "cli":
        action["exit_code"] = response["data"].get("exit_code")
    if name == "run_opt" and response["status"] == "ok":
        original = {"artifact_id": session.cfg["artifact_id"]}
        # Each input has exactly one definition. The tool can extract it first.
        action["original_o3"] = (args["passes"] == "default<O3>" and
                                 args["ir"] in (session.text, original, {**original, "function": "f"}))
    elif name == "opt" and action.get("exit_code") == 0:
        action["original_o3"] = (args["stdin"] == session.text and
                                 "-passes=default<O3>" in args.get("args", []))
    return action


def audit(path, assignment, plan):
    """Check logs against each other before giving the independent judge any data."""
    session = Session(path)
    cfg = session.cfg
    events = list(records(path / "events.jsonl"))
    calls = list(records(path / "calls.jsonl"))
    closed = json.loads((path / "decision.json").read_text())

    def check(value, field):
        if not value:
            raise ValueError(f"{path.name}: inconsistent {field}")

    common = {k: plan[k] for k in ("environment", "agent", "budget")}
    check(all(cfg[k] == v for k, v in {**assignment, **common}.items()), "assignment")
    check(cfg["input_sha256"] == plan["inputs"][assignment["case"]], "input")
    check(len(events) >= 2 and events[0]["request"] is None and
          events[0]["observation"] == initial(cfg, session.text), "start")
    times = [datetime.fromisoformat(e["at"]) for e in events]
    check(times == sorted(times), "timestamps")
    drafts, actions = [], []
    used = 0
    for event in events[1:-1]:
        req, obs = event["request"], event["observation"]
        name, args = req["name"], req["arguments"]
        check(name != "finish", "premature finish")
        if name == "draft":
            record = {**args, "source": session.text, "conditions": [], "parent": None,
                      "source_artifact_id": cfg["artifact_id"]}
            vid = "candidate-" + hashlib.sha256(encode(record).encode()).hexdigest()[:32]
            check(obs.get("candidate_version") == vid and session.rt.store.candidate(vid) ==
                  {**record, "candidate_version": vid}, "draft")
            drafts.append((vid, args))
            actions.append({"name": "draft", "index": len(drafts)})
        else:
            check(used < len(calls) and calls[used]["request"] == req and
                  calls[used]["response"] == obs["response"], "tool trace")
            status = obs["response"]["status"]
            check(name in session.names or status == "invalid_input", "hidden tool")
            used += 1
            actions.append(tool_action(session, req, obs["response"]))
        check(obs["calls_left"] == BUDGET["tools"] - used, "remaining calls")
    check(used == len(calls) <= BUDGET["tools"] and len(drafts) <= BUDGET["drafts"], "budget")
    check(sum(len(encode(e["request"])) for e in events[1:-1]) <= BUDGET["action_chars"], "requests")
    last = events[-1]
    reason = closed["stop_reason"]
    expected = "budget_exhausted" if used == BUDGET["tools"] else "agent_finish"
    check(last["request"]["name"] == "finish" and reason in (expected, "limit_exceeded")
          and last["observation"] == {"status": "finished", "stop_reason": reason}, "finish")
    if reason != "limit_exceeded":
        check(sum(len(encode(e["request"])) for e in events[1:]) <= BUDGET["action_chars"],
              "final request")
    args = last["request"]["arguments"]
    vid = args.get("candidate_version")
    decision = args["decision"]
    check(decision in ("adopt", "reject", "defer", "none") and
          (vid in dict(drafts) or (vid is None and decision in ("defer", "none"))), "decision")
    choice = dict(drafts).get(vid, {"function": None, "target": None, "location": None})
    check(closed["candidate_version"] == vid and
          closed["submission"] == {**choice, "decision": decision, "summary": args["summary"]},
          "submission")
    selected = next((i for i, (ref, _) in enumerate(drafts, 1) if ref == vid), None)
    return session.text, [d for _, d in drafts], selected, closed, actions


def grade(rt, case, source, drafts, selected, closed, actions):
    def evaluate(submission):
        result = abl_judge.judge(rt, case, source, submission)
        if result["status"] in ("baseline_error", "baseline_mismatch", "grading_error", "tool_error"):
            raise ValueError(f"Grader failed in {rt.root.name}: {result['status']}")
        return result

    # A deferred draft still deserves a semantic check. Scoring an expression
    # never promotes a defer/none into a successful decision.
    final = evaluate(closed["submission"])
    checks, proposals = [], []
    for i, draft in enumerate(drafts, 1):
        if selected == i and closed["submission"]["decision"] in ("adopt", "reject"):
            proof = final
        else:
            proof = evaluate({**draft, "decision": "adopt"})
        checks.append(proof)
        valid = (proof["semantic"] == "verified" and proof["abi_ok"] and
                 proof["effect_match"] and proof["location_ok"])
        checks_public = {k: proof[k] for k in ("semantic", "abi_ok", "effect_match", "location_ok")}
        proposals.append({**draft, **checks_public, "valid": bool(valid)})
    _save(rt.root / "grades.json", {"final": final, "draft_checks": checks})
    return {"actions": actions, "drafts": proposals, "selected": selected,
            "first_valid": proposals[0]["valid"] if proposals else None,
            "selected_valid": proposals[selected - 1]["valid"] if selected else None,
            "decision": closed["submission"]["decision"], "stop_reason": closed["stop_reason"],
            "status": final["status"], "success": final["success"],
            "calls": sum(a["name"] != "draft" for a in actions)}


def summarize(rows):
    positives = [r for r in rows if r["case"] in CASES]
    controls = [r for r in rows if r["case"] == "case03"]
    return {
        "positive_n": len(positives), "control_n": len(controls),
        "first_valid_positive": sum(r["first_valid"] is True for r in positives),
        "selected_valid_positive": sum(r["selected_valid"] is True for r in positives),
        "rediscovered": sum(r["status"] == "rediscovered" for r in positives),
        "correct_rejection": sum(r["status"] == "correct_rejection" for r in controls),
        "false_adoption": sum(r["decision"] == "adopt" for r in controls),
        "decisions": dict(Counter(r["decision"] for r in rows)),
        "statuses": dict(Counter(r["status"] for r in rows)),
        "sessions_with_revisions": sum(len(r["drafts"]) > 1 for r in rows),
        "sessions_without_drafts": sum(not r["drafts"] for r in rows),
        "sessions_with_original_o3": sum(any(a.get("original_o3") for a in r["actions"])
                                         for r in rows),
        "inconclusive_tool_calls": sum(a.get("status") == "inconclusive"
                                        for r in rows for a in r["actions"]),
        "calls": sum(r["calls"] for r in rows),
        "tool_sessions": dict(Counter(name for r in rows for name in
                                      {a["name"] for a in r["actions"] if a["name"] != "draft"})),
    }


def report(root, out):
    plan = json.loads((root / "manifest.json").read_text())
    expected = schedule([*CASES, "case03"], plan["arms"], plan["repeats"], plan["seed"])
    if (plan["sessions"] != expected or plan["inputs"] != abl_judge._INPUTS or
            plan["budget"] != BUDGET or plan["lpo_commit"] != LPO):
        raise ValueError("Inconsistent study plan")
    missing = [sid for sid in expected if not (root / sid / "decision.json").is_file()]
    if missing:
        raise ValueError(f"Unfinished sessions: {', '.join(missing)}")
    trials = {sid: audit(root / sid, row, plan) for sid, row in expected.items()}
    out.mkdir(parents=True, exist_ok=False)
    rows = []
    for sid, row in expected.items():
        result = grade(Runtime(out / sid), row["case"], *trials[sid])
        rows.append({"session": sid, **row, **result})
    summary = {arm: summarize([r for r in rows if r["arm"] == arm]) for arm in plan["arms"]}
    portable = {k: v for k, v in plan.items() if k != "sessions"}
    portable.update(target=TARGET, passes="default<O3>", judge_sha256=_file_hash(Path(abl_judge.__file__)),
                    report_sha256=_file_hash(Path(__file__)), summary=summary, runs=rows)
    (out / "results.json").write_text(json.dumps(portable, indent=2, sort_keys=True,
                                                 ensure_ascii=False) + "\n", encoding="utf-8")
    return portable


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    print(encode(report(args.root, args.out)["summary"]))
