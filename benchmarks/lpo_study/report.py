"""Independent offline grading and audit of completed launcher and model sessions."""
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import datetime
import json
from pathlib import Path
import re
import statistics
import tempfile

from harness.agent import _file_hash, records
from harness.runtime import Runtime
from ..llvm_opt_mini import judge, runner
from ..llvm_opt_mini.alternatives import inspect
from .bridge import ISSUES, UPSTREAM, SOLVER, COMMIT, check_repo
from .checks import verify, verdict
from .study import digest, source


def read(path):
    return json.loads(path.read_text())


def write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def csv_rows(path, rows):
    with path.open("w", newline="") as file:
        w = csv.DictWriter(file, fieldnames=list(rows[0]), lineterminator="\n")
        w.writeheader()
        w.writerows(rows)


def strip(reply):
    # Same convention as upstream scripts/models/__init__.py.
    lines = reply.strip().split("\n")
    if lines[0].startswith("\x60\x60\x60") and lines[-1].startswith("\x60\x60\x60"):
        return "\n".join(lines[1:-1])
    return reply


def classify(rd):
    if strip(rd["reply"]) == "already optimal":
        return "already_optimal"
    if rd["opt_exit"]:
        return "syntax_error"
    if "tv_out" not in rd:
        return "not_cheaper"
    return verdict(rd["tv_out"], rd["tv_err"])


def launcher(root, expected):
    trace = read(root / "trace.json")
    saved = trace["status"] == "saved"
    rounds = trace["rounds"]
    artifact = root / "output/task$0.ll"
    if saved != artifact.exists() or trace["status"] not in ("saved", "not_saved"):
        raise ValueError(f"Incomplete launcher trial {root}")
    replies = [strip(rd["reply"]) for rd in rounds]
    if saved and (replies[-1] != artifact.read_text() or classify(rounds[-1]) != "verified"):
        raise ValueError("Saved file does not match the last verified response")
    for i, rd in enumerate(rounds):
        messages = rd["messages"]
        assert messages[1]["content"] == expected and len(messages) == 2 + 2*i
        assert [m["content"] for m in messages if m["role"] == "assistant"] == replies[:i]
    statuses = [classify(rd) for rd in rounds]
    return dict(accepted=saved, attempts=len(rounds), seconds=trace["elapsed"],
                statuses=statuses, tools=dict(opt=sum("opt_exit" in rd for rd in rounds),
                    alive_tv=sum("tv_out" in rd for rd in rounds)), replies=replies,
                feedback=[rd["messages"][-1]["content"] for rd in rounds[1:]],
                log=(root / "launcher.log").read_text())


def as_submission(text):
    if text == "already optimal":
        return dict(decision="none")
    return dict(decision="adopt", proposed_ir=text, preconditions=[])


def assess(rt, dataset, task, name, submission):
    """Known function, no localization score in any arm. Use the common judge unchanged."""
    if not submission.get("proposed_ir"):
        return dict(success=False, scoped_success=False, effect_match=False, status="none",
                    live23="not_checked", live23_match=False)
    proposed = submission["proposed_ir"]
    if not re.search(r"^define [^\n]*? @src\(", proposed, re.M):
        return dict(success=False, scoped_success=False, effect_match=False, status="wrong_name",
                    live23="not_checked", live23_match=False)
    converted = proposed.replace("@src(", f"@{name}(")
    answer = dict(submission, ranking=[name], selected_function=name, location="ret", proposed_ir=converted)
    result = judge.judge(rt, dataset, task, answer)
    if result["status"] in ("baseline_mismatch", "grading_error"):
        raise ValueError(result)
    result.update(live23="not_checked", live23_match=False)
    if result["abi_ok"] and result["status"] not in ("identity", "invalid_ir"):
        old, new = (judge._module(task, name, variant) for variant in (None, converted))
        proof = verify(old, new, name)
        result.update(live23=proof["status"], live23_verdict=proof,
                      live23_match=bool(result["effect_match"] and proof["status"] == "verified"
                        and not submission["preconditions"] and submission["decision"] == "adopt"))
    return result


def previous(rt, entry, session, issue):
    """Report the launcher funnel and a separate stock-O3 comparison, not issue labels."""
    path, = (UPSTREAM / "previously_reported").glob(f"issue_{issue}_src*.ll")
    raw = path.read_text()
    assert digest(raw) == entry["definition_sha256"]
    row = dict(issue=issue, source=path.name, **launcher(session, raw))
    before = inspect(rt, raw)
    row["stock_count"] = before["instructions"]
    if row["accepted"]:
        candidate = row["replies"][-1]
        after = inspect(rt, candidate)
        row["candidate_count"] = after["instructions"]
        row["raw_proof"] = verify(raw, candidate)
        def body(text):
            ir = text.replace("@src(", "@f(")
            return judge._canonical(rt, ir, [], optimize=True)[1]
        row["same_o3_body"] = body(raw) == body(candidate)
    return row


def single(rt, case, task, session, entry, dataset):
    context, body = source(task, case["answer"])
    assert entry["module_sha256"] == digest(context + body)
    row = dict(case=case["id"], task_id=task["id"], arm=entry["arm"])
    if entry["arm"] == "lpo":
        row.update(launcher(session, body))
        grades = {}
        for text in dict.fromkeys(row["replies"]):
            grades[text] = assess(rt, dataset, task, case["answer"], as_submission(text))
        row["attempt_grades"] = [grades[reply] for reply in row["replies"]]
        if row["accepted"]:
            row["grade"] = row["attempt_grades"][-1]
        else:
            row["grade"] = assess(rt, dataset, task, case["answer"], {"decision": "none"})
    else:
        events = list(records(session / "events.jsonl"))
        assert events[0]["observation"]["input"]["ir"] == context + body
        decision = read(session / "decision.json")
        assert events[-1]["request"]["arguments"] == decision["submission"]
        diff = datetime.fromisoformat(decision["at"]) - datetime.fromisoformat(events[0]["at"])
        tools = Counter(e["request"]["name"] for e in events[1:-1])
        calls = [dict(name=e["request"]["name"], status=e["observation"]["response"]["status"])
                 for e in events[1:-1]]
        answer = decision["submission"]
        row.update(seconds=diff.total_seconds(), accepted=answer["decision"] == "adopt",
                   tools=tools, calls=calls, submission=answer, stop_reason=decision["stop_reason"])
        row["grade"] = assess(rt, dataset, task, case["answer"], answer)
    return row


def evaluate(root, dataset, output, aligned):
    check_repo()
    bank = runner.tasks(dataset)
    plan = read(root / "manifest.json")
    if plan["commit"] != COMMIT or plan["alive_sha256"] != _file_hash(SOLVER):
        raise ValueError("Study fingerprint mismatch")
    labels = {c["task_id"]: c for c in records(dataset / "cases.jsonl")}
    expected = {(case, arm) for case in bank for arm in ("ir", "full", "lpo")}
    expected |= {(issue, "lpo") for issue in ISSUES}
    assert len(plan["sessions"]) == len(expected)
    assert {(row["case"], row["arm"]) for row in plan["sessions"].values()} == expected
    with tempfile.TemporaryDirectory() as tmp:
        def process(item):
            sid, entry = item
            session = root / sid
            key = entry["case"]
            flags = bank[key]["flags"] if key in bank else []
            cfg = read(session / "run.json")
            assert cfg["flags"] == flags and cfg["arm"] == entry["arm"]
            rt = Runtime(Path(tmp) / sid, target_flags=flags)
            assert _file_hash(rt.llvm_bin / "opt") == runner.OPT_SHA
            assert _file_hash(rt.alive_tv) == runner.SOLVER_SHA
            if key in bank:
                data = single(rt, labels[key], bank[key], session, entry, dataset)
                if entry["arm"] == "lpo" and any(f.startswith("-mtriple=") for f in flags):
                    rerun = single(rt, labels[key], bank[key], aligned / sid, entry, dataset)
                    reused = read(aligned / sid / "reused.json")
                    assert reused[0] and data["replies"][0] == rerun["replies"][0]
                    data["aligned"] = dict(reused=reused, **rerun)
            else:
                data = previous(rt, entry, session, key)
            return dict(session=sid, **data)
        with ThreadPoolExecutor(max_workers=5) as pool:
            data = list(pool.map(process, plan["sessions"].items()))
    output.mkdir(parents=True, exist_ok=False)
    write(output / "manifest.json", plan)
    write(output / "results.json", data)
    return summarize(data, output)


def summarize(data, output):
    issues = [r for r in data if "issue" in r]
    mix = [r for r in data if "case" in r]
    pack = {arm: {x["case"]: x for x in mix if x["arm"] == arm}
            for arm in ("ir", "full", "lpo")}
    lpo = list(pack["lpo"].values())
    order = sorted(pack["ir"])
    rows = {}
    for arm in ("ir", "full", "lpo", "lpo_first", "lpo_first_raw", "lpo_last_raw", "lpo_aligned"):
        group = pack[arm] if arm in pack else pack["lpo"]
        scores = {}
        for key, entry in group.items():
            grade = entry["grade"]
            if arm == "lpo_aligned":
                grade = entry.get("aligned", entry)["grade"]
            if arm == "lpo_first" and entry["attempts"] > 1:
                grade = dict(status="none")
            if arm in ("lpo_first_raw", "lpo_last_raw"):
                grade = entry["attempt_grades"][0 if arm == "lpo_first_raw" else -1]
            scores[key] = grade
        rows[arm] = scores
    stats = {arm: {metric: sum(bool(g.get(metric)) for g in grades.values()) for metric in
                  ("success", "scoped_success", "effect_match", "live23_match")}
             for arm, grades in rows.items()}
    paired = {}
    for arm in ("ir", "lpo", "lpo_last_raw"):
        paired[arm] = {label: [k for k in order if
            (rows["full"][k]["success"], rows[arm][k]["success"]) == match]
            for label, match in zip(("both", "full_only", "comparison_only", "neither"),
                                    ((True, True), (True, False), (False, True), (False, False)))}
    totals = {}
    for arm, group in pack.items():
        totals[arm] = dict(accepted=sum(x["accepted"] for x in group.values()),
                           mean_seconds=round(statistics.mean(x["seconds"] for x in group.values()), 2),
                           tools=sum((Counter(x["tools"]) for x in group.values()), Counter()))
    def funnel(group):
        return dict(n=len(group), first_accepted=sum(x["accepted"] and x["attempts"] == 1 for x in group),
                    accepted=sum(x["accepted"] for x in group),
                    retried=sum(x["attempts"] > 1 for x in group),
                    attempts=sum(x["attempts"] for x in group),
                    outcomes=Counter(s for x in group for s in x["statuses"]),
                    final=Counter(x["statuses"][-1] for x in group))
    previous_stats = funnel(issues)
    previous_stats.update(stock_equal=sum(bool(x.get("same_o3_body")) for x in issues),
                          reduced=sum(x["accepted"] and x["candidate_count"] < x["stock_count"]
                                      for x in issues))
    stats_all = dict(metrics=stats, paired_with_full=paired, work=totals, mini_launcher=funnel(lpo),
                     aligned_launcher=funnel([x.get("aligned", x) for x in lpo]),
                     official_inputs=previous_stats)
    write(output / "summary.json", stats_all)
    table = []
    for key in order:
        row = dict(case=key)
        for arm, grades in rows.items():
            row[arm] = grades[key]["status"]
            row[arm + "_effect"] = int(grades[key].get("effect_match", False))
            row[arm + "_tv23"] = grades[key].get("live23", "not_checked")
        for arm in pack:
            row[arm + "_session"] = pack[arm][key]["session"]
        row["launcher"] = ",".join(pack["lpo"][key]["statuses"])
        row["after_alignment"] = ",".join(pack["lpo"][key].get("aligned", {}).get("statuses", []))
        row["full_tools"] = sum(pack["full"][key]["tools"].values())
        table.append(row)
    csv_rows(output / "mini.csv", table)
    csv_rows(output / "issues.csv", [dict(issue=row["issue"], session=row["session"],
               accepted=int(row["accepted"]), attempts=row["attempts"], outcomes=",".join(row["statuses"]),
               stock_count=row["stock_count"], candidate_count=row.get("candidate_count", ""),
               same_o3_body=row.get("same_o3_body", ""), raw_verdict=row.get("raw_proof", {}).get("status", ""))
               for row in issues])
    return stats_all


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    for name in ("root", "dataset", "output", "aligned"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    print(json.dumps(evaluate(args.root, args.dataset, args.output, args.aligned), indent=2))
