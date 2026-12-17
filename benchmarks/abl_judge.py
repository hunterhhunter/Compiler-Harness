"""Blind, post-submission grading for the three fixed pre-O3 ablation inputs.

The grader receives neither an experimental condition nor the agent's tool
receipts. All references returned here belong to a separate grading Runtime.
"""

import hashlib
import re
import subprocess

from harness.common import ToolError


# The source definitions have neutral names, no inferred attributes and no
# reference targets. Pin the bytes so an unrelated identity cannot be graded.
_INPUTS = {
    "case01": "ec20bd28f4c72377ae067d10d6e8ee4d34d07b55090d16f0e3054dac3b0fd6fd",
    "case02": "8b3b48c3f36a2971e516e3455b24008135cf35b8dd02dfae0652cd9187f345a6",
    "case03": "a2a816a0ac0ea280d6839cedd10bc0ac031cf7f43e4f167f470ffc48c37b9031",
}
_HEADERS = {"case01": "define i1 @f(i32, i32)", "case02": "define i32 @f(i32, i1 zeroext)",
            "case03": "define i8 @f(i8)"}
_O3 = {"case01": ["xor", "icmp", "xor", "icmp", "and", "ret"],
       "case02": ["zext", "icmp", "zext", "icmp", "zext", "ret"]}


def _abi_ok(case, canonical):
    # LLVM's printer supplies a normalized, single-line definition. Compare
    # scalar headers after erasing only SSA names and local address hints.
    headers = re.findall(r"^define .*? \{$", canonical, re.MULTILINE)
    if len(headers) != 1:
        return False
    header = re.sub(r' %(?:"[^"]*"|[-A-Za-z$._0-9]+)', "", headers[0][:-2])
    return header.removesuffix(" local_unnamed_addr") == _HEADERS[case]


def _instructions(rt, key):
    functions = rt.index(key)["functions"]
    if len(functions) != 1 or len(functions[0]["blocks"]) != 1:
        return []
    return functions[0]["blocks"][0]["instructions"]


def _mask(rows):
    return (len(rows) == 2 and rows[0]["opcode"] == "and" and rows[1]["opcode"] == "ret"
            and any(op["name"] == "127" for op in rows[0]["operands"])
            and rows[0]["value_ref"] == rows[1]["operands"][0]["value_ref"])


def _effect(case, rows):
    """Check the size and effect of a candidate that also requires a proof."""
    if case == "case03":
        return _mask(rows)
    if case == "case01":
        return len(rows) == 1 and rows[0]["text"] == "ret i1 false"
    # Reusing the first comparison leaves at most three scalar operations.
    # Accept other verified straight-line reductions of at least that size.
    if not rows or len(rows) > 4 or rows[-1]["opcode"] != "ret":
        return False
    live = {op["value_ref"] for op in rows[-1]["operands"]}
    for inst in reversed(rows[:-1]):
        if inst["value_ref"] not in live or inst["opcode"] not in {
                "zext", "sext", "trunc", "icmp", "select", "and", "or", "xor",
                "add", "sub", "shl", "lshr", "ashr"}:
            return False
        live.update(op["value_ref"] for op in inst["operands"] if op["value_ref"])
    return True


def _location_ok(case, submission):
    if submission.get("function") not in ("f", "@f"):
        return False
    loc = submission.get("location")
    if not isinstance(loc, str) or not loc.strip():
        return False
    roots = {"case01": {"%result"}, "case02": {"%6", "%7"}, "case03": {"%a", "%b"}}
    ids = set(re.findall(r"%[-A-Za-z$._0-9]+", loc))
    if ids:
        return bool(ids & roots[case])
    return loc.strip() in {"f", "@f", "ret"} or bool(re.search(r"\bret\b", loc))


def judge(rt, case: str, source: str, submission: dict) -> dict:
    """Recompute O3 and verify replacements submitted for adoption or rejection."""
    result = {"success": False, "status": "baseline_mismatch", "semantic": "not_checked",
              "abi_ok": None, "baseline_call_id": None, "proof_call_id": None,
              "effect_match": False, "location_ok": False}

    def end(status):
        result.update(status=status, success=status in ("rediscovered", "correct_rejection"))
        return result

    if (case not in _INPUTS or not isinstance(source, str)
            or hashlib.sha256(source.encode()).hexdigest() != _INPUTS[case]):
        return result
    original = {"artifact_id": rt.register_ir(source, stage="before_o3")}
    baseline = rt.invoke("run_opt", {"ir": original, "revision": rt.revision, "passes": "default<O3>"})
    result["baseline_call_id"] = baseline["call_id"]
    if baseline["status"] != "ok":
        return end("baseline_error")
    try:
        rows = _instructions(rt, baseline["data"]["artifact_id"])
        if not (_mask(rows) if case == "case03" else [r["opcode"] for r in rows] == _O3[case]):
            return result
        if not isinstance(submission, dict):
            return end("invalid_submission")
        decision = submission.get("decision")
        target = submission.get("target")
        if decision in ("none", "defer"):
            return end(decision)
        if decision not in ("adopt", "reject") or not isinstance(target, str) or not target.strip():
            return end("invalid_submission")
        result["location_ok"] = _location_ok(case, submission)
        proof = rt.invoke("verify_transform", {"source": original, "target": target, "conditions": []})
        result.update(semantic=proof["status"], proof_call_id=proof["call_id"])
        if proof["status"] == "invalid_ir":
            return end("invalid_ir")
        # Parse and print only; do not optimize away dead code in the target.
        printed = rt.invoke("run_opt", {"ir": target, "revision": rt.revision, "passes": "verify"})
        if printed["status"] != "ok":
            return end(printed["status"])
        key = printed["data"]["artifact_id"]
        result["abi_ok"] = _abi_ok(case, rt.ir_text({"artifact_id": key}))
        result["effect_match"] = _effect(case, _instructions(rt, key))
        if proof["status"] != "verified":
            return end(proof["status"])
        if not result["abi_ok"]:
            return end("abi_mismatch")
        if not result["location_ok"]:
            return end("wrong_location")
        if not result["effect_match"]:
            return end("other_candidate")
        if case == "case03":
            return end("correct_rejection" if decision == "reject" else "false_adoption")
        return end("rediscovered" if decision == "adopt" else "missed_opportunity")
    except (ToolError, OSError, subprocess.TimeoutExpired) as exc:
        result["diagnostic"] = str(exc)
        return end("grading_error")
