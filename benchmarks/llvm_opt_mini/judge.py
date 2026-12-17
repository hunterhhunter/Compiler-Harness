"""Independent, post-session grading for the 7b0be4e LLVM-Opt-Mini snapshot.

The location metric is intentionally separate from rediscovery. No tool receipts,
experimental arm or reported verification results enter this evaluator.
"""
import hashlib
import json
from pathlib import Path
import re
import subprocess

from harness.common import ToolError

# A recorded proof is meaningful only for the actual pair in the frozen corpus.
_TASKS = "5104c38d58edd9764fb7ed777b9dbc413523602d4552bdaa204cdf8d0dda4e45"
_CASES = "4f54502a98a026cbbcfd4833aaacaee853eadad72d708f79cfc9a17501e04fa8"
_OPT = "f5e302cd3c1bf8f6e766f1ebcd7ce1db8dfe4b93eb9a7e15dd74cf3607efad59"
_DEFINITION = re.compile(r"^define [^\n]*? @(f\d*)\(.*?^}", re.M | re.S)


def _lookup(path, digest, field, key):
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"Unexpected snapshot for {path.name}")
    row, = [r for r in map(json.loads, data.splitlines()) if r[field] == key]
    return row


def _clean(ir):
    return "\n".join(s.partition(";")[0].rstrip() for s in ir.splitlines()).strip()


def _module(task, name, proposal=None):
    """Reuse the task's target, observer declarations, attribute groups and metadata.

    Only the definition is editable. LLVM 23 can supply its intrinsic declarations
    automatically. Keep explicit ones for the verifier to validate when provided.
    """
    text = task["ir"]
    context = [s for s in text.splitlines() if s.startswith(("target ", "attributes ", "!"))
               or s.startswith("declare ") and "@ext" in s]
    if proposal is None:
        proposal, = [m.group() for m in _DEFINITION.finditer(text) if m[1] == name]
    proposal = _clean(proposal)
    # Explicit repetitions of context entries must match the original.
    lines = [s for s in proposal.splitlines() if s.strip() not in context]
    text = "\n".join(lines)
    if (not re.search(r"^define [^\n]*? @" + name + r"\(", text, re.M)
            or len(re.findall(r"\bdefine\b", text)) != 1
            or re.search(r"^\s*(?:@|!|target |attributes |module |source_filename|"
                         r"declare (?![^\n]*?@llvm\.))", text, re.M)):
        raise ValueError("Expected one definition with original name and module context")
    # Sibling functions may use unrelated external observers. The live checker
    # rejects modules declaring any non-intrinsic, even if it has no users.
    used = set(re.findall(r"@ext\d+\b", text))
    context = [s for s in context if not s.startswith("declare ")
               or re.search(r"@ext\d+\b", s)[0] in used]
    return "\n".join(context + [text, ""])


def _reference(case, field, original):
    # Three cases call exactly one observer. Assembly gives that callee a task-local name.
    ir = case[field].replace("@f(", "@" + case["answer"] + "(")
    if "@use" in ir:
        observer, = set(re.findall(r"@ext\d+", original))
        ir = re.sub(r"@use[\w.]*\(", observer + "(", ir)
    return ir


def _canonical(rt, ir, flags, *, optimize=False):
    # strip removes local names but retains externally visible symbols.
    pipeline = "default<O3>,strip" if optimize else "strip,verify"
    proc = rt.run([rt.llvm_bin / "opt", *flags, "-S", "-passes=" + pipeline, "-o", "-", "-"],
                  input=ir)
    if proc.returncode:
        raise ToolError("invalid_ir" if proc.returncode > 0 else "tool_error", proc.stderr[-500:])
    fn, = list(_DEFINITION.finditer(proc.stdout))
    if len(re.findall(r"^define ", proc.stdout, re.M)) != 1:
        raise ValueError("Extra function definition")
    groups = dict(re.findall(r"^attributes (#\d+) = (.+)$", proc.stdout, re.M))

    def expand(text):
        return re.sub(r"#\d+", lambda m: groups[m.group()], text)

    header, body = _clean(fn.group()).split("\n", 1)
    # An extra noundef or other call contract can alter the semantics without
    # changing the printed instructions. Only ignore *unused* task declarations.
    callees = set(re.findall(r"@([\w.]+)", body))
    declarations = sorted(expand(line) for line in proc.stdout.splitlines()
                          if line.startswith("declare ") and
                          line.partition("@")[2].partition("(")[0] in callees)
    return expand(header), expand(body), declarations


def _valid_location(location, definition):
    if not isinstance(location, str) or not location.strip():
        return False
    name = location.strip()
    if re.fullmatch(r"%[0-9]+", name):
        return bool(re.search(r"^\s*" + name + r"\s*=", definition, re.M))
    return bool(re.fullmatch("[a-z]+", name) and
                re.search(r"^\s*(?:%\d+ = )?" + name + r"\b", definition, re.M))


def judge(rt, dataset: Path, task: dict, submission: dict) -> dict:
    """Assess one submitted rewrite. Only unconditional, strict adoption earns success.

    Equal normalized pre-O3 function pairs can reuse the dataset's scoped verdict.
    Other candidates need a new, unrestricted forward check. O3 text matching
    alone never grants semantic credit.
    """
    result = dict(success=False, scoped_success=False, semantic="not_checked", abi_ok=None,
                  location_ok=False, effect_match=False, proof_source=None)

    def end(status, diagnostic=None):
        result.update(status=status, success=status == "rediscovered",
                      scoped_success=status == "scoped_match")
        if diagnostic:
            result["diagnostic"] = diagnostic
        return result

    try:
        dataset = Path(dataset)
        pinned = _lookup(dataset / "search/tasks.jsonl", _TASKS, "id", task["id"])
        case = _lookup(dataset / "cases.jsonl", _CASES, "task_id", task["id"])
        if any(task.get(k) != pinned[k] for k in ("ir", "flags", "functions")):
            return end("baseline_mismatch")
        if hashlib.sha256((rt.llvm_bin / "opt").read_bytes()).hexdigest() != _OPT:
            return end("baseline_mismatch", "Expected the pinned LLVM 23.1.8 opt")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return end("baseline_mismatch", str(exc))

    if not isinstance(submission, dict):
        return end("invalid_submission")
    decision = submission.get("decision")
    if decision not in ("adopt", "reject", "defer", "none"):
        return end("invalid_submission")
    proposal = submission.get("proposed_ir")
    if not proposal and decision in ("defer", "none"):
        return end(decision)
    ranking = submission.get("ranking")
    name = submission.get("selected_function")
    if (not isinstance(ranking, list) or not ranking or name != ranking[0]
            or any(f not in pinned["functions"] for f in ranking)
            or len(set(ranking)) != len(ranking)
            or not isinstance(proposal, str) or not proposal.strip()
            or not isinstance(submission.get("preconditions"), list)):
        return end("invalid_submission")

    flags = pinned["flags"]
    answer = case["answer"]
    source = _module(pinned, name)
    result["location_ok"] = name == answer and _valid_location(submission.get("location"), source)
    try:
        candidate = _module(pinned, name, proposal)
        src = _canonical(rt, source, flags)
        tgt = _canonical(rt, candidate, flags)
        result["abi_ok"] = src[0] == tgt[0]
        if not result["abi_ok"]:
            return end("abi_mismatch")
        if src == tgt:
            return end("identity")
        matched_pair = False
        if name == answer:
            reference = _reference(case, "target_ir", src[1])
            if _canonical(rt, _reference(case, "source_ir", src[1]), flags) != src:
                return end("baseline_mismatch", "Reference source differs from the task")
            matched_pair = _canonical(rt, reference, flags) == tgt
            baseline = _canonical(rt, source, flags, optimize=True)[1]
            expected = _canonical(rt, reference, flags, optimize=True)[1]
            actual = _canonical(rt, candidate, flags, optimize=True)[1]
            if baseline == expected:
                return end("baseline_mismatch", "Reference effect already present")
            result["effect_match"] = actual == expected
        if matched_pair:
            # Only use the recorded proof on a pre-O3 match. Adapted encodings
            # or assumptions cannot establish unrestricted rediscovery.
            cfg = case["validation"]
            result.update(proof_source="archived_pair", proof_kind=cfg["proof_kind"],
                          proof_scope=cfg["proof_scope"], proof_directory=case["directory"],
                          semantic="verified" if cfg["proof_kind"] == "exact" else "scoped")
        else:
            proof = rt.invoke("verify_transform", {"source": source, "target": candidate,
                                                    "conditions": []})
            result.update(semantic=proof["status"], proof_source="live",
                          proof_call_id=proof["call_id"], proof_reason=proof["data"].get("reason"))
            # The pinned LLVM 14 parser treats poison entries in a shuffle mask
            # as undef. A verdict on that input cannot decide LLVM 23 semantics.
            # A poison vector operand alone does not have this parsing issue.
            if re.search(r"\bshufflevector\b[^\n]*\bi32 poison\b", src[1] + "\n" + tgt[1]):
                result.update(raw_verdict=proof["status"], raw_reason=result["proof_reason"],
                              semantic="inconclusive", proof_reason="llvm14_poison_mask")
    except (ToolError, ValueError, subprocess.TimeoutExpired, OSError) as exc:
        if isinstance(exc, ValueError) or getattr(exc, "status", None) == "invalid_ir":
            result["semantic"] = "invalid_ir"
            return end("invalid_ir", str(exc))
        return end("grading_error", str(exc))
    if not result["location_ok"]:
        return end("wrong_location")
    if submission["preconditions"]:
        return end("conditional")
    if result["semantic"] not in ("verified", "scoped"):
        return end(result["semantic"])
    if not result["effect_match"]:
        return end("other_candidate")
    if decision != "adopt":
        return end("not_adopted")
    return end("rediscovered" if result["semantic"] == "verified" else "scoped_match")
