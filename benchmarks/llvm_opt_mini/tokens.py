"""Recompute the token summary from exported per-session client counters."""
import argparse
import csv
import io
from pathlib import Path
import sys


COUNTERS = ("input_tokens", "cached_input_tokens", "uncached_input_tokens",
            "output_tokens", "reasoning_output_tokens", "total_tokens")


def summarize(rows):
    groups = {}
    sessions = set()
    cases = set()
    for row in rows:
        arm = row["arm"]
        session = (row["batch"], row["session"])
        case = (arm, row["case_id"])
        if not all((*session, *case)) or arm == "all":
            raise ValueError("Missing or reserved session identity")
        if session in sessions or case in cases:
            raise ValueError("Duplicate session or case in an arm")
        sessions.add(session)
        cases.add(case)
        counts = {name: int(row[name]) for name in COUNTERS}
        if (any(value < 0 for value in counts.values())
                or counts["input_tokens"] != counts["cached_input_tokens"] + counts["uncached_input_tokens"]
                or counts["output_tokens"] < counts["reasoning_output_tokens"]
                or counts["total_tokens"] != counts["input_tokens"] + counts["output_tokens"]):
            raise ValueError(f"Inconsistent token counters: {session}")
        groups.setdefault(arm, []).append(counts)
    if not groups:
        raise ValueError("No sessions")
    groups["all"] = [row for group in groups.values() for row in group]
    summary = []
    for arm, group in groups.items():
        totals = {name: sum(row[name] for row in group) for name in COUNTERS}
        summary.append(dict(
            arm=arm, sessions=len(group), **totals,
            mean_total_tokens=round(totals["total_tokens"] / len(group), 2),
            mean_uncached_input_tokens=round(totals["uncached_input_tokens"] / len(group), 2),
            mean_output_tokens=round(totals["output_tokens"] / len(group), 2),
            cached_input_pct=round(100 * totals["cached_input_tokens"] / totals["input_tokens"], 2)
            if totals["input_tokens"] else 0.0,
        ))
    return summary


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sessions", type=Path)
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--out", type=Path, help="Write to a new CSV file instead of stdout")
    output.add_argument("--check", type=Path, help="Compare with an existing summary without writing")
    args = parser.parse_args(argv)
    try:
        with args.sessions.open(encoding="utf-8", newline="") as stream:
            rows = summarize(csv.DictReader(stream))
        buffer = io.StringIO(newline="")
        writer = csv.DictWriter(buffer, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
        result = buffer.getvalue()
        if args.check is not None:
            if args.check.read_bytes() != result.encode("utf-8"):
                raise ValueError(f"Summary differs: {args.check}")
            print(f"{rows[-1]['sessions']} sessions: summary matches")
        elif args.out is not None:
            with args.out.open("x", encoding="utf-8", newline="") as stream:
                stream.write(result)
        else:
            sys.stdout.write(result)
    except (KeyError, TypeError, ValueError, OSError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
