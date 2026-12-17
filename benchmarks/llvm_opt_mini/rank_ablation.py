"""Audit and score the paired LLVM-Opt-Mini tool removals without rejudging IR."""
import argparse
import csv
import json
from pathlib import Path
from statistics import mean

from harness.agent import _file_hash, records
from ..ablation import schedule
from .report import audit, LABELS_SHA
from .runner import ARMS, BUDGET, REVISION, TASKS_SHA, tasks

REMOVALS = ("no_run_opt", "no_verify_transform", "no_compare_cost")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def collect(root, plan, bank, arms):
    expected = schedule(list(bank), arms, plan["repeats"], plan["seed"])
    if (plan["sessions"] != expected or plan["arms"] != list(arms)
            or plan["task_ids"] != list(bank) or plan["budget"] != BUDGET
            or plan["dataset_revision"] != REVISION or plan["tasks_sha256"] != TASKS_SHA
            or plan["repeats"] != 1 or plan["pilot"] or plan["mode"] != "A"):
        raise ValueError(f"Incompatible plan: {root}")
    config = {k: plan[k] for k in ("mode", "agent", "environment", "budget")}
    rows = []
    for sid, entry in expected.items():
        session = root / sid
        rec = audit(session, bank[entry["case"]], {**config, **entry})
        setup = read(session / "run.json")
        started = next(iter(records(session / "events.jsonl")))["at"]
        closed = read(session / "decision.json")["at"]
        rows.append(dict(session=sid, **entry, **rec, tools=[t["name"] for t in setup["tools"]],
                         started=started, ended=closed, input_sha256=setup["input_sha256"]))
    return rows


def summaries(rows):
    groups = {}
    for row in rows:
        if row["case"] in groups.setdefault(row["arm"], {}):
            raise ValueError("Duplicate case in an arm")
        groups[row["arm"]][row["case"]] = row
    reference = groups["full"]
    result = []
    comparisons = []
    for arm, by_task in groups.items():
        if by_task.keys() != reference.keys():
            raise ValueError(f"Unpaired inputs for {arm}")
        n = len(by_task)
        stat = {"arm": arm, "tasks": n}
        for k in (1, 3):
            hit = {t for t, v in by_task.items() if 1 <= v["rank"] <= k}
            base = {t for t, v in reference.items() if 1 <= v["rank"] <= k}
            stat[f"top{k}_hits"] = len(hit)
            stat[f"top{k}"] = len(hit) / n
            if arm in REMOVALS:
                for case in sorted(base ^ hit):
                    comparisons.append(dict(arm=arm, metric=f"top{k}", case=by_task[case]["case_id"],
                                            full_rank=reference[case]["rank"], removed_rank=by_task[case]["rank"],
                                            full_session=reference[case]["session"],
                                            removed_session=by_task[case]["session"]))
        stat["mean_seconds"] = mean(row["seconds"] for row in by_task.values())
        result.append(stat)
    return result, comparisons


def write_csv(path, rows, keys):
    with path.open("x", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, keys, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def evaluate(baseline, experiment, dataset, output):
    bank = tasks(dataset)
    base, current = [read(root / "manifest.json") for root in (baseline, experiment)]
    for k in ("environment", "seed", "budget", "mode", "agent", "task_ids"):
        if base[k] != current[k]:
            raise ValueError(f"Baseline and ablations disagree: {k}")
    previous = collect(baseline, base, bank, ARMS)
    added = collect(experiment, current, bank, REMOVALS)
    full = {r["case"]: r for r in previous if r["arm"] == "full"}
    for row in added:
        ref = full[row["case"]]
        omitted = row["arm"].removeprefix("no_")
        if (row["input_sha256"] != ref["input_sha256"] or len(row["tools"]) != 14
                or row["tools"] != [t for t in ref["tools"] if t != omitted]):
            raise ValueError(f'{row["session"]}: invalid ablation')
    # No access to the key until the two batches have closed and passed audit.
    path = dataset / "search/labels.jsonl"
    if _file_hash(path) != LABELS_SHA:
        raise ValueError("Labels changed")
    labels = {label["id"]: label for label in records(path)}
    rows = previous + added
    for row in rows:
        key = labels[row["case"]]
        ranking = row["submission"]["ranking"]
        row["case_id"] = key["case_id"]
        row["rank"] = ranking.index(key["answer"]) + 1 if key["answer"] in ranking else 0
    stats, changes = summaries(rows)
    order = ARMS + REMOVALS
    stats.sort(key=lambda item: order.index(item["arm"]))
    changes.sort(key=lambda item: (order.index(item["arm"]), item["metric"], item["case"]))
    output.mkdir(parents=True, exist_ok=False)
    pred = output / "predictions"
    pred.mkdir()
    for stat in stats:
        with (pred / (stat["arm"] + ".jsonl")).open("x") as stream:
            for r in rows:
                if r["arm"] == stat["arm"]:
                    stream.write(json.dumps({"id": r["case"], "ranking": r["submission"]["ranking"]}) + "\n")
    write_csv(output / "summary.csv", stats, list(stats[0]))
    write_csv(output / "paired-changes.csv", changes, ["arm", "metric", "case", "full_rank",
                                                      "removed_rank", "full_session", "removed_session"])
    tab = []
    for r in rows:
        tab.append({**r, "ranking": " ".join(r["submission"]["ranking"]),
                    "decision": r["submission"]["decision"], "calls": len(r["actions"])})
    write_csv(output / "by-task.csv", sorted(tab, key=lambda r: (r["case_id"], order.index(r["arm"]))),
              ["case_id", "arm", "session", "ranking", "rank", "seconds", "decision", "calls",
               "stop_reason", "case", "started", "ended", "event_sha256"])
    result = dict(summary=stats, manifest=current, labels_sha256=LABELS_SHA,
                  scorer_sha256=_file_hash(Path(__file__)), rows=added)
    with (output / "results.json").open("x", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
        f.write("\n")
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("baseline", "experiment", "dataset", "output"):
        parser.add_argument(name, type=Path)
    print(json.dumps(evaluate(**vars(parser.parse_args())), indent=2))
