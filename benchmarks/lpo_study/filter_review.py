"""Post-hoc only. Test exactly the post-opt pairs that stopped at the line gate."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import tempfile

from harness.agent import _file_hash
from .bridge import UPSTREAM, SOLVER, check_repo
from .checks import verify
from .report import classify, read, strip


def review(root, results):
    check_repo()
    sys.path.insert(0, str((UPSTREAM / "scripts").resolve()))
    from check_fewer_line import get_line_num_in_function

    def probe(row):
        session = root / row["session"]
        cfg = read(session / "run.json")
        assert _file_hash(SOLVER) == cfg["alive_sha256"]
        rd = read(session / "trace.json")["rounds"][-1]
        assert classify(rd) == "not_cheaper" and "tv_out" not in rd
        src = session / "input" / cfg["filename"]
        assert _file_hash(src) == cfg["input_sha256"]
        context = session / "input/original$task.ll"
        old = (context.read_text() if context.exists() else "") + src.read_text()
        with tempfile.TemporaryDirectory() as d:
            reply = Path(d) / "reply.ll"
            reply.write_text(strip(rd["reply"]))
            actual = get_line_num_in_function(reply)
        n = get_line_num_in_function(src)
        assert n <= actual
        test = dict(session=row["session"], case=row.get("case", row.get("issue")),
                    source_lines=n, candidate_lines=actual, post_opt_proof=verify(old, rd["optimized"]))
        if "case" in row:
            test["raw_grade"] = row["attempt_grades"][-1]["status"]
        return test

    subset = [r for r in results if r.get("statuses", [None])[-1] == "not_cheaper"]
    with ThreadPoolExecutor(max_workers=4) as pool:
        return list(pool.map(probe, subset))


if __name__ == "__main__":
    print(json.dumps(review(Path(sys.argv[1]), read(Path(sys.argv[2]))), indent=2))
