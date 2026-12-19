"""Run one unmodified LPO extractor process per LLVM-Opt-Mini task and input stage."""
from collections import Counter
from hashlib import sha256
from pathlib import Path
import argparse
import csv
import json
import os
import re
import shlex
import subprocess as sp
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
LPO = ROOT / "build/lpo-artifact"
WORK = ROOT / "build/lpo-extractor-study"
SEARCH = ROOT.parent / "LLVM-Opt-Mini/search"
CLONE = "47e637067d95f696d8736f922ef722eb9266e4c7"
PINS = {
    SEARCH / "tasks.jsonl": "5104c38d58edd9764fb7ed777b9dbc413523602d4552bdaa204cdf8d0dda4e45",
    SEARCH / "labels.jsonl": "aeb52169a7db7f2651427afc183dbafc632acc1b9c757f11ecf1d8296476a698",
}


def capture(*cmd):
    return sp.check_output(cmd, text=True).strip()


def compile_extractor(opt):
    config = opt.with_name("llvm-config")
    if (capture("git", "-C", LPO, "rev-parse", "HEAD") != CLONE
            or capture("git", "-C", LPO, "status", "--porcelain", "--", "include", "lib", "tools")):
        raise ValueError("Unrecognized lpo-artifact checkout or local source changes")
    pins = {opt: "f5e302cd3c1bf8f6e766f1ebcd7ce1db8dfe4b93eb9a7e15dd74cf3607efad59", **PINS}
    for file, pin in pins.items():
        if sha256(file.read_bytes()).hexdigest() != pin:
            raise ValueError(f"Digest mismatch for {file}")
    if capture(config, "--version") != "23.1.8":
        raise ValueError("Expected LLVM 23.1.8")
    binary = WORK / "lpo-extractor"
    # llvm-config supplies -fno-exceptions, while Extractor.cpp uses throw/catch.
    cmd = ["clang++", *shlex.split(capture(config, "--cxxflags")), "-fexceptions",
           "-std=c++2b", "-Iinclude", "tools/lpo-extractor.cpp", "lib/Extractor.cpp",
           "lib/Deduplicator.cpp", "lib/Utils.cpp",
           *shlex.split(capture(config, "--ldflags", "--link-shared", "--libs", "--system-libs")),
           "-o", binary]
    sp.run(cmd, cwd=LPO, check=True)
    return binary


def extract(binary, module, out):
    out.mkdir()
    p = sp.run([binary, "-j", "1", "-o", out, module], capture_output=True, text=True)
    (out.parent / (out.name + ".log")).write_text(p.stdout + p.stderr)
    p.check_returncode()
    # The tool may return 0 on malformed input. Confirm completion and copied input.
    original = out / ("original$" + module.name)
    if "File #1 complete:" not in p.stdout or original.read_bytes() != module.read_bytes():
        raise RuntimeError(f"Missing output for {module}")

    def counter(name):
        return int(re.findall(r"Total " + name + r": (\d+)", p.stdout)[-1])

    pieces = sorted(out.glob(module.stem + "$*.ll"))
    if counter("snippets successfully generated") != len(pieces):
        raise RuntimeError(f"Unexpected snippet file count for {module}")
    return pieces, counter("duplicate snippets eliminated"), counter("snippets failed to parse")


def verify(opt, ir, flags):
    return sp.run([opt, *flags, "-passes=verify", "-disable-output", "-"], input=ir,
                  capture_output=True, text=True)


def run_task(binary, base, task, stage, opt):
    task_id, flags = task["id"], task["flags"]
    path = base / stage / task_id
    path.mkdir(parents=True)
    module = path / task["module"]
    if stage == "original":
        module.write_text(task["ir"])
    else:
        source = base / "original" / task_id / module.name
        sp.run([opt, *flags, "-S", "-passes=default<O3>", source, "-o", module], check=True)
    content = module.read_text()
    verify(opt, content, flags).check_returncode()
    pieces, duplicates, parse_failed = extract(binary, module, path / "extracted")
    emitted, verified = Counter(), Counter()
    for piece in pieces:
        ir = piece.read_text()
        name = re.match(r"^; Extracted from (f\d+) function in ", ir)[1]
        if name not in task["functions"]:
            raise ValueError(f"Unknown source function {name}")
        emitted[name] += 1
        # launch_lpo.py's default preprocess_ir_pairs prepends the original module.
        check = verify(opt, content + ir, flags)
        if check.returncode == 0:
            verified[name] += 1
        else:
            (path / (piece.stem + ".stderr")).write_text(check.stderr)
    missing = {}
    for name in task["functions"]:
        if not emitted[name]:
            # Fresh process with only one function distinguishes cross-function deduplication.
            diag = path / "diagnose" / name
            diag.mkdir(parents=True)
            single = diag / module.name
            sp.run([opt.with_name("llvm-extract"), "-S", f"--func={name}", module,
                    "-o", single], check=True)
            alone, _, failed = extract(binary, single, diag / "extracted")
            missing[name] = "only_in_isolation" if alone else "parse_failed" if failed else "no_sequence"
    return dict(stage=stage, task_id=task_id, snippets=len(pieces), verified_ir=verified.total(),
                duplicates=duplicates, parse_failed=parse_failed, covered_functions=len(emitted),
                **{name: emitted[name] for name in task["functions"]},
                missing=" ".join(f"{name}={reason}" for name, reason in missing.items()))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path,
                        help="New output directory (default: a fresh build/lpo-extractor-study/run-* directory)")
    args = parser.parse_args(argv)
    if args.out is not None and args.out.exists():
        parser.error(f"Output directory already exists: {args.out}")
    if not os.environ.get("OPT"):
        parser.error("Set OPT to the pinned LLVM 23.1.8 opt binary")
    opt = Path(os.environ["OPT"]).resolve()
    WORK.mkdir(parents=True, exist_ok=True)
    binary = compile_extractor(opt)
    # The upstream CLI skips pre-existing files, so use a fresh directory every time.
    if args.out is None:
        base = Path(tempfile.mkdtemp(prefix="run-", dir=WORK))
    else:
        base = args.out.resolve()
        base.mkdir(parents=True, exist_ok=False)
    print(base, flush=True)
    tasks = [json.loads(line) for line in (SEARCH / "tasks.jsonl").read_text().splitlines()]
    if len(tasks) != 20 or len({t["id"] for t in tasks}) != 20:
        raise ValueError("Unexpected task count")
    rows = [run_task(binary, base, task, stage, opt)
            for stage in ("original", "o3") for task in tasks]
    # Label join is strictly after both rounds of extraction.
    labels = {row["id"]: row for row in map(json.loads, (SEARCH / "labels.jsonl").read_text().splitlines())}
    for row in rows:
        label = labels[row["task_id"]]
        row.update(case_id=label["case_id"], answer=label["answer"],
                   answer_snippets=row[label["answer"]])
    with (base / "coverage.csv").open("x", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    for stage in ("original", "o3"):
        group = [r for r in rows if r["stage"] == stage]
        totals = {key: sum(r[key] for r in group)
                  for key in ("snippets", "verified_ir", "duplicates", "parse_failed",
                              "covered_functions", "answer_snippets")}
        print(stage, totals, "answers covered", sum(r["answer_snippets"] > 0 for r in group))
    (WORK / "last-run.txt").write_text(str(base) + "\n")


if __name__ == "__main__":
    main()
