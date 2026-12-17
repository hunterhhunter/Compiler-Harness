"""Rebuild the two-round trial matrix using pinned LPO sources and a local control."""

import argparse
import hashlib
from pathlib import Path
import subprocess

from harness.agent import Trial
from harness.runtime import Runtime


ROOT = Path(__file__).resolve().parents[1]
LPO = "47e637067d95f696d8736f922ef722eb9266e4c7"
TARGET = "x86_64-unknown-linux-gnu"
CASES = {
    "case01": (141479, "4984541fbd88b33dd357d155146f86fc5da8a1239dfddde1ea17d7cfa52ce9a1"),
    "case02": (132508, "27758d2571252a25507d39e5a59956931a395bac4b19f5022b2fb067a03f9de1"),
}
# This is a pilot of the same three inputs twice, with the second order reversed.
ORDER = [(case, mode) for case, order in zip(("case01", "case02", "case03"), ("BCA", "CAB", "ABC"))
         for mode in order]
ORDER = ORDER + ORDER[::-1]


def neutral(text):
    return text.replace("@src", "@f").replace("common.ret.op", "result").replace("common.ret:", "entry:")


def control():
    return neutral((ROOT / "tests/fixtures/shift.ll").read_text().split("\n\n")[0]) + "\n"


def prepare(rt, lpo_dir):
    """Keep pre-O3 inputs, profiling instructions and labels outside of trial roots."""
    def optimize(source):
        return subprocess.check_output([rt.llvm_bin / "opt", "-S", "-passes=default<O3>",
                                        "-mtriple=" + TARGET, "-o", "-", "-"], input=source, text=True)

    result = {"case03": control()}
    if "and i8 %x, 127" not in optimize(result["case03"]):
        raise ValueError("Reassess the negative control for this LLVM build")
    for case, (issue, digest) in CASES.items():
        source = (lpo_dir / f"issue_{issue}_src.ll").read_bytes()
        if hashlib.sha256(source).hexdigest() != digest:
            raise ValueError(f"Unexpected input for {case}. Use previously_reported at {LPO}")
        baseline = neutral(optimize(source.decode()))
        # LLVM 14's Alive2 parser cannot consume some inferred LLVM 23 attributes.
        body = baseline[baseline.index("define "):].split("}")[0] + "}\n"
        public = body.replace(" #0", "").replace("range(i32 0, 2) ", "")
        if optimize(public) != baseline:
            raise ValueError(f"O3 did not restore the original normalized module for {case}")
        expected = (5, 2)
        if (public.count(" = "), public.count("icmp ")) != expected:
            raise ValueError(f"Review the surviving opportunity for {case}")
        result[case] = public
        (rt.root / f"{case}.before.ll").write_bytes(source)
        (rt.root / f"{case}.o3.ll").write_text(baseline)
    return result


def initialize(root, lpo_dir, agent):
    root.mkdir(parents=True, exist_ok=False)
    inputs = prepare(Runtime(root / "evaluator"), lpo_dir)
    for n, (case, mode) in enumerate(ORDER, 1):
        trial = Trial.create(Runtime(root / f"r{n:02}"), mode, ir=inputs[case], case_id=case,
                             stage="before_o3" if case == "case03" else "after_o3",
                             agent=agent, budget=10, target=TARGET + " (opt default; cost CPU haswell)")
        print(trial.root.name, "ready")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--lpo-dir", type=Path, required=True)
    parser.add_argument("--agent", required=True)
    args = parser.parse_args()
    initialize(args.root, args.lpo_dir, args.agent)
