"""Audit all closed sessions, then present only inputs and proposals to the judge."""
from collections import Counter
from datetime import datetime
import json
from pathlib import Path
from statistics import mean

from harness.agent import _file_hash, _save, records
from harness.runtime import Runtime
from harness.store import encode
from ..ablation import schedule
from .judge import judge
from .runner import BUDGET, REVISION, TASKS_SHA, Session, tasks, validate

LABELS_SHA = "aeb52169a7db7f2651427afc183dbafc632acc1b9c757f11ecf1d8296476a698"


def audit(path, task, expected):
    def check(ok, label):
        if not ok:
            raise ValueError(f"{path.name}: inconsistent {label}")

    if not (path / "decision.json").exists():
        raise ValueError(f"{path.name}: unfinished session")
    candidate = Session(path)
    cfg = candidate.cfg
    check(all(cfg[k] == v for k, v in expected.items()), "assignment")
    check(candidate.text == task["ir"] and cfg["flags"] == task["flags"]
          and cfg["functions"] == task["functions"], "task")
    events = list(records(path / "events.jsonl"))
    calls = list(records(path / "calls.jsonl"))
    close = json.loads((path / "decision.json").read_text())
    check(2 <= len(events) == len(calls) + 2 <= BUDGET["tools"] + 2, "event count")
    check(events[0]["request"] is None and events[0]["observation"] == candidate.initial(), "start")
    times = [datetime.fromisoformat(e["at"]) for e in events]
    check(times == sorted(times), "timestamps")
    delivered = {h["id"] for h in events[0]["observation"]["guidance"]}
    actions = []
    for i, (event, call) in enumerate(zip(events[1:-1], calls, strict=True)):
        req, obs = event["request"], event["observation"]
        name, args = req["name"], req["arguments"]
        if cfg["arm"] == "cli" and name in ("opt", "llc") and args.get("stdin") == "$input":
            args = {**args, "stdin": task["ir"]}
        check(call["request"] == dict(name=name, arguments=args)
              and call["response"] == obs["response"], "call log")
        reply = obs["response"]
        check(name != "finish" and (name in candidate.names or reply["status"] == "invalid_input"),
              "tool permissions")
        check(obs["calls_left"] == BUDGET["tools"] - i - 1, "budget")
        hints = candidate.policy.after(name, args, reply, delivered)
        check(obs["guidance"] == hints, "guidance")
        delivered.update(h["id"] for h in hints)
        actions.append(dict(name=name, status=reply["status"], exit_code=reply["data"].get("exit_code")))
    last = events[-1]
    submission = close["submission"]
    validate(submission, task["functions"])
    check(last["request"] == {"name": "finish", "arguments": submission}
          and last["observation"] == {"status": "finished", "stop_reason": close["stop_reason"]},
          "final submission")
    elapsed = (datetime.fromisoformat(close["at"]) - times[0]).total_seconds()
    chars = sum(len(encode(e["request"])) for e in events[1:])
    if close["stop_reason"] == "limit_exceeded":
        check(submission == dict(decision="defer", ranking=[], summary="Limit exceeded"), "timeout")
    else:
        check(close["stop_reason"] == ("budget_exhausted" if len(calls) == BUDGET["tools"]
                                      else "agent_finish"), "termination")
        check(chars <= BUDGET["action_chars"] and 0 <= elapsed <= BUDGET["seconds"] + 0.01,
              "action or time limit")
    return dict(submission=submission, actions=actions, seconds=elapsed, action_chars=chars,
                event_sha256=_file_hash(path / "events.jsonl"), stop_reason=close["stop_reason"])


def summarize(rows):
    proposed = [row for row in rows if row["submission"].get("proposed_ir")]
    return dict(
        sessions=len(rows), unique_tasks=len({row["case"] for row in rows}),
        top1=mean(row["rank"] == 1 for row in rows),
        top3=mean(1 <= row["rank"] <= 3 for row in rows),
        mrr=mean(1 / row["rank"] if row["rank"] else 0 for row in rows),
        rediscovered=sum(row["grade"]["success"] for row in rows),
        rediscovery_rate=mean(row["grade"]["success"] for row in rows),
        scoped_matches=sum(row["grade"]["scoped_success"] for row in rows),
        proposals=len(proposed),
        semantic_counts=dict(Counter(row["grade"]["semantic"] for row in proposed)),
        verified_per_proposal=(mean(row["grade"]["semantic"] == "verified" for row in proposed)
                               if proposed else None),
        statuses=dict(Counter(row["grade"]["status"] for row in rows)),
        mean_calls=mean(len(row["actions"]) for row in rows),
        mean_seconds=mean(row["seconds"] for row in rows),
        mean_action_chars=mean(row["action_chars"] for row in rows),
        token_usage=None)


def evaluate(root, dataset, out):
    root, dataset, out = map(Path, (root, dataset, out))
    plan = json.loads((root / "manifest.json").read_text())
    bank = tasks(dataset)
    ids = list(bank)[:3] if plan["pilot"] else list(bank)
    expected = schedule(ids, plan["arms"], plan["repeats"], plan["seed"])
    if (plan["sessions"] != expected or plan["task_ids"] != ids or plan["budget"] != BUDGET
            or plan["dataset_revision"] != REVISION or plan["tasks_sha256"] != TASKS_SHA):
        raise ValueError("Study manifest changed")
    common = {k: plan[k] for k in ("mode", "agent", "environment", "budget")}
    rows = []
    # No answer file is opened before every session is closed and audited.
    for sid, assignment in expected.items():
        record = audit(root / sid, bank[assignment["case"]], {**common, **assignment})
        rows.append(dict(session=sid, **assignment, **record))
    path = dataset / "search/labels.jsonl"
    if _file_hash(path) != LABELS_SHA:
        raise ValueError("Answer key changed")
    labels = {row["id"]: row["answer"] for row in records(path)}
    out.mkdir(parents=True, exist_ok=False)
    for row in rows:
        task = bank[row["case"]]
        ranking = row["submission"]["ranking"]
        answer = labels[task["id"]]
        row["rank"] = ranking.index(answer) + 1 if answer in ranking else 0
        rt = Runtime(out / "checks" / row["session"], target_flags=task["flags"])
        row["grade"] = judge(rt, dataset, task, row["submission"])
        if row["grade"]["status"] in ("baseline_mismatch", "grading_error"):
            raise ValueError(f"Grading failed for {row['session']}: {row['grade']}")
    summary = {}
    for arm in plan["arms"]:
        group = [row for row in rows if row["arm"] == arm]
        summary[arm] = summarize(group)
        for rep in range(1, plan["repeats"] + 1):
            path = out / f"{arm}-{rep}.jsonl"
            with path.open("x", encoding="utf-8") as stream:
                for row in group:
                    if row["repeat"] == rep:
                        stream.write(encode(dict(id=row["case"], ranking=row["submission"]["ranking"])) + "\n")
    _save(out / "results.json", dict(
        manifest=plan, labels_sha256=LABELS_SHA, summary=summary, rows=rows,
        grader_sha256={p.name: _file_hash(p) for p in (Path(__file__), Path(__file__).with_name("judge.py"))}))
    return summary
