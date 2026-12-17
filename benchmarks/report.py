"""Evidence checks specific to the three pinned single-function pilot cases."""

import argparse
import json
from pathlib import Path
import re
from statistics import mean

from harness.agent import PROTOCOL, TASK, records
from harness.guidance import Policy
from harness.runtime import Runtime
from harness.store import Store, encode
from .abc import CASES, LPO, ORDER, prepare


# Require the exact projected inputs. Other LLVM revisions can change the reference result.
INPUTS = {
    "case01": "424c1989675d82bdcbd35a071fa1b84de07874471e289f4c8bd6f12f3a219a3f",
    "case02": "0953a5768aea83eb6da88b0db946ccb050c3eeda200a267fc08eaae582cb3fc5",
    "case03": "a2a816a0ac0ea280d6839cedd10bc0ac031cf7f43e4f167f470ffc48c37b9031",
}


def operations(text):
    """Match the straight-line reference bodies, ignoring SSA names and labels."""
    lines = text.partition("{")[2].partition("}")[0].splitlines()
    return [line.split("=", 1)[-1].strip().split()[0] for line in lines
            if line.strip() and not line.strip().startswith(";") and not line.strip().endswith(":")]


def matches(case, target):
    if case == "case01":
        return operations(target) == ["ret"] and re.search(r"\bret i1 (false|0)\b", target) is not None
    if case == "case02":
        return (operations(target) == ["zext", "icmp", "zext", "ret"]
                and "icmp ule i32" in target and "i1 zeroext" in target)
    return operations(target) == ["and", "ret"] and ", 127" in target


def score(store, cfg, calls, final):
    case, ref = cfg["case_id"], cfg["input"]["artifact_id"]
    live = store.path(ref).read_text()
    if store.artifact(ref)["sha256"] != INPUTS[case] or cfg["input_sha256"] != INPUTS[case]:
        raise ValueError(f"{store.root.name}: unrecognized pilot input")
    baseline, proof = None, None
    for call in calls:
        request, reply = call["request"], call["response"]
        data, cid = reply["data"], reply["call_id"]
        if cid not in final["evidence"]:
            continue
        if request["name"] == "run_opt" and reply["status"] == "ok":
            ir = request["arguments"]["ir"]
            if (not isinstance(ir, dict) or ir.get("artifact_id") != ref or
                    data["passes"] != "default<O3>" or data["revision"] != cfg["baseline"]["revision"]):
                continue
            actual = store.path(data["artifact_id"]).read_text()
            if (matches(case, actual) if case == "case03" else operations(actual) == operations(live)):
                baseline = cid
        if request["name"] == "verify_transform" and reply["status"] == "verified":
            version = data["candidate_version"]
            candidate = store.candidate(version)
            if (candidate.get("source_artifact_id") == ref and not candidate["conditions"]
                    and data["direction"] == "src_to_tgt" and matches(case, candidate["target"])
                    and (case == "case03" or version == final.get("candidate_version"))):
                store.path(data["proof_artifact_id"])  # verifies the saved proof input hash
                proof = cid
    # A control can also reject a further fold with a counterexample, e.g. r12.
    if case in CASES:
        success = bool(baseline and proof and final["decision"] == "adopt")
    else:
        success = bool(baseline and final["decision"] in ("reject", "none"))
    return {"o3_call": baseline, "matched_proof_call": proof, "success": success}


def evaluate(path, cfg):
    events = list(records(path / "events.jsonl"))
    calls = list(records(path / "calls.jsonl"))
    final = json.loads((path / "decision.json").read_text())
    if (len(events) != len(calls) + 1 or not events or len(calls) != final["calls"]
            or len(calls) > cfg["budget"] or events[0]["observation"]["input"] != cfg["input"]
            or events[0]["observation"]["tools"] != cfg["tools"]):
        raise ValueError(f"{path.name}: incomplete trial")
    policy = Policy(cfg["mode"], cfg["input_kind"])
    start = events[0]["observation"]
    if (start["guidance"] != policy.initial() or start["task"] != TASK or start["protocol"] != PROTOCOL
            or start["baseline"] != cfg["baseline"] or start["state"] != {"calls_left": cfg["budget"], "attempts": []}):
        raise ValueError(f"{path.name}: unexpected initial observation")
    seen = {d["id"] for d in start["guidance"]}
    attempts = []
    for turn, (event, call) in enumerate(zip(events[1:], calls), 1):
        action, reply = call["request"], call["response"]
        expected = policy.after(action["name"], action["arguments"], reply, seen)
        seen.update(d["id"] for d in expected)
        if action["name"] == "verify_transform" and "candidate_version" in reply["data"]:
            attempts.append({"call_id": reply["call_id"], "status": reply["status"],
                             "candidate_version": reply["data"]["candidate_version"]})
        if (event["request"] != call["request"] or event["observation"]["response"] != call["response"]
                or event["observation"]["guidance"] != expected
                or event["observation"]["state"]["attempts"] != attempts
                or event["observation"]["state"]["calls_left"] != cfg["budget"] - turn):
            raise ValueError(f"{path.name}: trace mismatch at turn {turn}")
    if set(final["evidence"]) - {c["response"]["call_id"] for c in calls}:
        raise ValueError(f"{path.name}: unknown evidence")
    obs = [e["observation"] for e in events]
    texts = [d["text"] for o in obs for d in o["guidance"]]
    return {
        "run": path.name, "case": cfg["case_id"], "mode": cfg["mode"],
        "decision": final["decision"], "stop_reason": final["stop_reason"],
        "calls": len(calls), "guidance_chars": sum(map(len, texts)),
        "observation_chars": sum(len(encode(o)) for o in obs),
        "verification": [c["response"]["status"] for c in calls
                         if c["request"]["name"] == "verify_transform"],
        "tools": [c["request"]["name"] for c in calls],
        **score(Store(path), cfg, calls, final),
    }


def summarize(rows):
    def average(key):
        return round(mean(row[key] for row in rows), 2)
    positive = [r for r in rows if r["case"] in CASES]
    negative = [r for r in rows if r["case"] == "case03"]
    return {"rediscovered": sum(r["success"] for r in positive), "opportunities": len(positive),
            "control_correct": sum(r["success"] for r in negative), "controls": len(negative),
            "calls_total": sum(r["calls"] for r in rows), "calls_mean": average("calls"),
            "guidance_chars_mean": average("guidance_chars"),
            "observation_chars_mean": average("observation_chars"),
            "budget_exhausted": sum(r["stop_reason"] == "budget_exhausted" for r in rows)}


def report(root):
    rows, shared = [], None
    for n, (case, mode) in enumerate(ORDER, 1):
        path = root / f"r{n:02}"
        cfg = json.loads((path / "run.json").read_text())
        setup = {k: v for k, v in cfg.items() if k not in ("case_id", "input", "input_sha256", "mode")}
        if shared is None:
            shared = setup
        stage = "before_o3" if case == "case03" else "after_o3"
        if (setup != shared or cfg["case_id"] != case or cfg["mode"] != mode
                or cfg["input"]["stage"] != stage):
            raise ValueError(f"{path.name}: mismatched conditions")
        rows.append(evaluate(path, cfg))
    shared["tools"] = [t["name"] for t in shared["tools"]]
    return {"setup": shared, "input_sha256": INPUTS, "lpo_commit": LPO,
            "by_mode": {m: summarize([r for r in rows if r["mode"] == m]) for m in "ABC"},
            "runs": rows}


def recheck(root, results, lpo_dir, destination):
    """Re-verify each cited reference fold against the unprojected single-function source."""
    destination.mkdir(parents=True, exist_ok=False)
    rt = Runtime(destination)
    if rt.revision != results["setup"]["baseline"]["revision"]:
        raise ValueError("Recheck requires the pilot LLVM revision")
    inputs = prepare(rt, lpo_dir)
    for row in results["runs"]:
        path, case = root / row["run"], row["case"]
        if not row["matched_proof_call"]:
            continue
        src = (destination / f"{case}.before.ll").read_text() if case in CASES else inputs[case]
        reply = next(c["response"] for c in records(path / "calls.jsonl")
                     if c["response"]["call_id"] == row["matched_proof_call"])
        candidate = Store(path).candidate(reply["data"]["candidate_version"])
        result = rt.invoke("verify_transform", {"source": src, "target": candidate["target"]})
        row["original_recheck"] = {"status": result["status"], "call_id": result["call_id"]}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--lpo-dir", type=Path)
    parser.add_argument("--recheck-dir", type=Path)
    args = parser.parse_args()
    result = report(args.root)
    if args.recheck_dir or args.lpo_dir:
        if not (args.recheck_dir and args.lpo_dir):
            parser.error("Use --lpo-dir and --recheck-dir together")
        recheck(args.root, result, args.lpo_dir, args.recheck_dir)
    print(json.dumps(result, ensure_ascii=False, indent=2))
