"""Reproducible text-only controls. Generate every prediction before reading labels."""
import argparse
from difflib import SequenceMatcher
from itertools import combinations
import json
from pathlib import Path
import re

from harness.agent import _file_hash, records
from .runner import tasks
from .report import LABELS_SHA


def rank(task):
    functions = task["functions"]
    body = {f: b.split() for f, b in re.findall(
        r"^define [^\n]*? @(f\d+)\([^\n]*\{\n(.*?)^}", task["ir"], re.M | re.S)}
    if list(body) != functions:
        raise ValueError("Unexpected function order")
    pair = max(combinations(functions, 2), key=lambda p: SequenceMatcher(
        None, body[p[0]], body[p[1]], autojunk=False).ratio())
    return dict(order=functions, longest=sorted(functions, key=lambda f: -len(body[f])),
                similar=[*pair, *(f for f in functions if f not in pair)])


def run(dataset, out):
    bank = tasks(dataset)
    predictions = {tid: rank(task) for tid, task in bank.items()}
    out.mkdir(parents=True, exist_ok=False)
    for name in ("order", "longest", "similar"):
        with (out / f"{name}.jsonl").open("x") as file:
            for tid, ranking in predictions.items():
                print(json.dumps(dict(id=tid, ranking=ranking[name])), file=file)
    key = dataset / "search/labels.jsonl"
    if _file_hash(key) != LABELS_SHA:
        raise ValueError("Unexpected answer file")
    matches = 0
    for row in records(key):
        pair = predictions[row["id"]]["similar"][:2]
        matches += (row["answer"] in pair and
                    any(row["controls"].get(f) == row["case_id"] for f in pair))
    return dict(modules=len(bank), target_and_own_control=matches)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dataset", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    print(json.dumps(run(args.dataset, args.out)))
