"""Recount published RQ1 logs and compare them to Xu et al. Table 2, p. 1144."""
import argparse
import csv
from pathlib import Path
import subprocess
import sys


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2] / "build/lpo-artifact"
PIN = "47e637067d95f696d8736f922ef722eb9266e4c7"
# Paper columns in order. Each pair is (without feedback, full LPO).
MODELS = {
    "gemma3": ((0.8, 1.2), (2, 3)),
    "llama3.3": ((5.2, 7.0), (6, 7)),
    "gemini-2.0-flash": ((5.8, 7.4), (7, 11)),
    "gemini-2.0-flash-low": ((10.4, 15.6), (14, 21)),
    "gpt-4.1": ((2.2, 7.4), (7, 12)),
    "o4-mini": ((10.0, 14.2), (14, 18)),
}


def write_csv(output, name, rows):
    with (output / name).open("x", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT.parent / "lpo-published-results",
                        help="New output directory (default: build/lpo-published-results)")
    output = parser.parse_args(argv).out
    if output.exists():
        parser.error(f"Output directory already exists: {output}")

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()

    if git("rev-parse", "HEAD") != PIN or git(
        "status", "--porcelain", "--", "previously_reported", "rq1_results_lpo", "parse_rq1_results.py"
    ):
        raise SystemExit(f"Need clean RQ1 files at {PIN}")
    raw = subprocess.check_output([sys.executable, "-B", "parse_rq1_results.py"], cwd=ROOT, text=True)
    raw = raw.replace(str(ROOT.resolve()), "build/lpo-artifact")
    paper = {}
    for line in (HERE / "table2.txt").read_text().splitlines():
        if not line or line.startswith("#"):
            continue
        issue, *pairs = line.split()
        assert len(pairs) == len(MODELS) and all(len(pair) == 2 for pair in pairs)
        paper[issue] = dict(zip(MODELS, pairs))
    inputs = {p.name.split("_")[1]: p.name for p in (ROOT / "previously_reported").glob("*.ll")}
    assert len(paper) == 25 and set(inputs) == set(paper) | {"123175"}
    logs = ROOT / "rq1_results_lpo"
    assert {p.name for p in logs.iterdir() if p.is_dir()} == set(MODELS)
    details, summary = [], []
    for model, (averages, totals) in MODELS.items():
        assert {p.name for p in (logs / model).glob("round*")} == {f"round{r}" for r in range(1, 6)}
        found = [logs / model / f"round{r}/found" for r in range(1, 6)]
        for issue, name in sorted(inputs.items()):
            hits = [i for i, d in enumerate(found) if (d / (name + ".orig")).is_file()]
            direct = [i for i in hits if not (found[i] / (name + "_prompt_history.txt")).exists()]
            undecided = [i for i in hits if (found[i] / (name + "_undecide")).exists()]
            assert all((found[i] / (name + "_eq")).exists() == (i not in undecided) for i in hits)
            if issue not in paper:
                assert not hits
                continue
            minus, full = map(int, paper[issue][model])
            details.append(dict(
                model=model, issue=issue, paper_minus=minus, archive_minus=len(direct),
                paper_lpo=full, archive_lpo=len(hits),
                found_rounds=" ".join(str(i+1) for i in hits),
                no_history_rounds=" ".join(str(i+1) for i in direct),
                undecide_rounds=" ".join(str(i+1) for i in undecided),
            ))
        rows = [row for row in details if row["model"] == model]
        for index, method in enumerate(("minus", "lpo")):
            counts = [row[f"archive_{method}"] for row in rows]
            printed = [row[f"paper_{method}"] for row in rows]
            summary.append(dict(
                model=model, method=method, issues=len(rows), rounds=5,
                archive_hits=sum(counts), archive_avg=sum(counts)/5,
                paper_avg=averages[index], paper_rows_avg=sum(printed)/5,
                archive_any=sum(bool(n) for n in counts), paper_total=totals[index],
                paper_rows_any=sum(bool(n) for n in printed),
                differing_issues=" ".join(row["issue"] for row in rows
                    if row[f"archive_{method}"] != row[f"paper_{method}"]),
            ))
    assert len(details) == 150
    for method, text in (("lpo", "Total successful solutions across all models and rounds"),
                         ("minus", "Total solutions WITHOUT prompt_history files")):
        hits = sum(row["archive_hits"] for row in summary if row["method"] == method)
        assert f"{text}: {hits}\n" in raw
    output.mkdir(parents=True, exist_ok=False)
    (output / "parse-rq1.txt").write_text(raw, encoding="utf-8")
    write_csv(output, "by-issue.csv", details)
    write_csv(output, "summary.csv", summary)
    print(output)


if __name__ == "__main__":
    main()
