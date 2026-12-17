"""python3 -m benchmarks.llvm_opt_mini ROOT {init,start,step,grade}"""
import argparse
import json
from pathlib import Path
import sys

from harness.common import ToolError
from harness.store import encode
from .runner import ARMS, Session, prepare


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    sub = parser.add_subparsers(dest="action", required=True)
    init = sub.add_parser("init")
    init.add_argument("--dataset", type=Path, required=True)
    init.add_argument("--pilot", action="store_true")
    init.add_argument("--arms", nargs="+", default=ARMS)
    init.add_argument("--mode", choices=("A", "B", "C"), default="A")
    init.add_argument("--agent", required=True)
    init.add_argument("--seed", type=int, default=1216)
    init.add_argument("--repeats", type=int, default=1)
    sub.add_parser("start")
    sub.add_parser("step")
    grade = sub.add_parser("grade")
    grade.add_argument("--dataset", type=Path, required=True)
    grade.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    if args.action == "init":
        plan = prepare(args.root, args.dataset, pilot=args.pilot, arms=args.arms,
                       mode=args.mode, seed=args.seed, repeats=args.repeats, agent=args.agent)
        return {"sessions": list(plan["sessions"])}
    if args.action == "grade":
        from .report import evaluate
        return evaluate(args.root, args.dataset, args.out)
    session = Session(args.root)
    return session.start() if args.action == "start" else session.step(json.load(sys.stdin))


if __name__ == "__main__":
    try:
        print(encode(main()))
    except (ValueError, OSError, ToolError) as exc:
        print(encode({"status": "error", "diagnostics": [str(exc)]}))
        sys.exit(1)
