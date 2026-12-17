"""Describe verified rewrites outside the designated function after grading."""
import argparse
from collections import Counter
import json
from pathlib import Path
import tempfile

from harness.agent import _file_hash, records
from harness.runtime import Runtime
from .judge import _module
from .report import LABELS_SHA
from .runner import OPT_SHA, tasks


def inspect(rt, ir):
    # Index the full optimized module for actual instruction counts. Text line
    # counts can include labels, wrapping and the lines of a switch statement.
    answer = rt.invoke("run_opt", dict(ir=ir, passes="default<O3>", revision=rt.revision))
    if answer["status"] != "ok":
        raise ValueError(answer["diagnostics"])
    artifact = answer["data"]["artifact_id"]
    fn, = rt.index(artifact)["functions"]
    count = sum(len(b["instructions"]) for b in fn["blocks"])
    lines = rt.ir_text({"artifact_id": artifact}).splitlines()
    module = "\n".join(line for line in lines if not line.startswith(("; ModuleID", "source_filename")))
    return {"module": module.strip() + "\n", "instructions": count}


def review(data, dataset):
    bank = tasks(dataset)
    key = dataset / "search/labels.jsonl"
    if _file_hash(key) != LABELS_SHA:
        raise ValueError("Unexpected answer file")
    labels = {row["id"]: row for row in records(key)}
    checked = []
    with tempfile.TemporaryDirectory() as root:
        for row in data["rows"]:
            grade = row["grade"]
            if grade["status"] != "wrong_location" or grade["semantic"] != "verified":
                continue
            task = bank[row["case"]]
            proposal = row["submission"]
            selected = proposal["selected_function"]
            label = labels[task["id"]]
            if selected == label["answer"]:
                continue
            rt = Runtime(Path(root) / row["session"], target_flags=task["flags"])
            if _file_hash(rt.llvm_bin / "opt") != OPT_SHA:
                raise ValueError("Expected pinned opt")
            before, after = (inspect(rt, _module(task, selected, ir))
                             for ir in (None, proposal["proposed_ir"]))
            checked.append(dict(session=row["session"], task=task["id"], arm=row["arm"],
                                case=label["case_id"], function=selected,
                                control=label["controls"][selected], flags=task["flags"],
                                before=before, after=after))
    return {"records": checked, "by_control": dict(Counter(r["control"] for r in checked))}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("results", type=Path)
    parser.add_argument("dataset", type=Path)
    args = parser.parse_args()
    print(json.dumps(review(json.loads(args.results.read_text()), args.dataset), indent=2))
