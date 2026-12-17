"""Unrestricted two-file refinement checks. Do not weaken unsupported inputs."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from harness.agent import _file_hash, records
from ..llvm_opt_mini.judge import _CASES
from .bridge import SOLVER


def verdict(out, err):
    counts = re.search(r"Summary:\s+(\d+) correct transformations\s+(\d+) incorrect "
                       r"transformations\s+(\d+) failed-to-prove transformations\s+(\d+) Alive2 errors", out)
    if counts and not err.strip():
        vector = tuple(map(int, counts.groups()))
        if vector == (1, 0, 0, 0) and "Transformation seems to be correct!" in out and "ERROR:" not in out:
            return "verified"
        if vector == (0, 1, 0, 0) and "Example:" in out:
            return "counterexample"
    text = (err + "\n" + out).lower()
    for token, reason in (("different target triples", "triple_mismatch"),
                          ("different data layouts", "layout_mismatch"),
                          ("timeout", "timeout"), ("unsupported", "unsupported"),
                          ("not supported", "unsupported"), ("could not read", "parse_error")):
        if token in text:
            return reason
    return "inconclusive"


def verify(src, tgt, name="src"):
    with tempfile.TemporaryDirectory() as td:
        left, right = [Path(td) / (side + ".ll") for side in ("original", "replacement")]
        left.write_text(src)
        right.write_text(tgt)
        try:
            p = subprocess.run([SOLVER, "--func=" + name, left, right], text=True,
                               capture_output=True, timeout=60)
        except subprocess.TimeoutExpired:
            return dict(status="timeout", diagnostic="60s subprocess limit")
        status = verdict(p.stdout, p.stderr)
        if p.returncode and status not in ("unsupported", "parse_error", "triple_mismatch", "layout_mismatch"):
            status = "tool_error"
        errors = [line for line in p.stdout.splitlines() if line.startswith("ERROR:")]
        fallback = p.stdout if status != "verified" else ""
        return dict(status=status, exit=p.returncode,
                    diagnostic=(p.stderr or "\n".join(errors) or fallback).replace(td, "<tmp>")[:500])


def controls(dataset):
    path = dataset / "cases.jsonl"
    if _file_hash(path) != _CASES:
        raise ValueError("Unexpected cases")
    def test(c):
        return dict(id=c["id"], reference=verify(c["source_ir"], c["target_ir"], "f"),
                    negative=verify(c["negative_ir"], c["negative_target_ir"], "f"))
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(test, records(path)))
    return dict(sha256=_file_hash(SOLVER), checks=results,
                counts={part: Counter(row[part]["status"] for row in results)
                        for part in ("reference", "negative")})


if __name__ == "__main__":
    print(json.dumps(controls(Path(sys.argv[1])), indent=2))
