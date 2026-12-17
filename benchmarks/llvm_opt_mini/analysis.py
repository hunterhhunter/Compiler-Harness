"""Per-task comparisons. Pair arms only within the same input and repetition."""
import argparse
import csv
from collections import Counter
import json
from pathlib import Path

from harness.agent import _file_hash, records
from .judge import _CASES
from .report import summarize


def paired(rows, first, second, predicate):
    table = {}
    for row in rows:
        key = row["case"], row["repeat"], row["arm"]
        if key in table:
            raise ValueError("Duplicate observation")
        table[key] = predicate(row)
    counts = Counter()
    for task, repeat in sorted({(t, r) for t, r, _ in table}):
        a = table[task, repeat, first]
        b = table[task, repeat, second]
        counts["both" if a and b else first if a else second if b else "neither"] += 1
    return {key: counts[key] for key in (first, second, "both", "neither")}


def analyze(data, dataset, output):
    cases = dataset / "cases.jsonl"
    if _file_hash(cases) != _CASES:
        raise ValueError("Reference snapshot changed")
    references = {r["task_id"]: r for r in records(cases)}
    rows = data["rows"]
    arms = data["manifest"]["arms"]
    if (len({r["session"] for r in rows}) != len(rows)
            or set(r["session"] for r in rows) != set(data["manifest"]["sessions"])):
        raise ValueError("Missing or duplicate sessions")
    for row in rows:
        reference = references[row["case"]]
        ranking = row["submission"]["ranking"]
        answer = reference["answer"]
        if row["rank"] != (ranking.index(answer) + 1 if answer in ranking else 0):
            raise ValueError("Rank changed")
    report = {}
    for arm in arms:
        group = [r for r in rows if r["arm"] == arm]
        if data["summary"][arm] != summarize(group):
            raise ValueError("Summary changed")
        by_kind = {}
        for kind in ("exact", "adapted"):
            selected = [r for r in group if references[r["case"]]["validation"]["proof_kind"] == kind]
            if selected:
                by_kind[kind] = summarize(selected)
        report[arm] = dict(by_reference=by_kind,
                           tool_calls=dict(Counter(a["name"] for r in group for a in r["actions"])),
                           tool_users=dict(Counter(name for r in group
                                                   for name in {a["name"] for a in r["actions"]})))
    if "full" in arms:
        report["paired"] = {
            other: dict(top1=paired(rows, "full", other, lambda r: r["rank"] == 1),
                        strict=paired(rows, "full", other, lambda r: r["grade"]["success"]),
                        strict_or_scoped=paired(rows, "full", other,
                                                lambda r: r["grade"]["success"] or
                                                r["grade"]["scoped_success"]))
            for other in arms if other != "full"}
    with output.open("x", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(["case", "pr", "proof_kind", "arm", "repeat", "session", "rank_or_zero",
                         "decision", "status", "semantic", "effect_match", "source", "calls",
                         "seconds", "task"])
        for row in sorted(rows, key=lambda r: (references[r["case"]]["id"], r["repeat"], r["arm"])):
            ref = references[row["case"]]
            g = row["grade"]
            writer.writerow([ref["id"], ref["pr"], ref["validation"]["proof_kind"],
                             row["arm"], row["repeat"], row["session"], row["rank"],
                             row["submission"]["decision"], g["status"], g["semantic"], g["effect_match"],
                             g["proof_source"], len(row["actions"]), round(row["seconds"], 3), row["case"]])
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", type=Path)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("csv", type=Path)
    args = parser.parse_args()
    data = json.loads(args.results.read_text(encoding="utf-8"))
    print(json.dumps(analyze(data, args.dataset, args.csv), indent=2, sort_keys=True))
