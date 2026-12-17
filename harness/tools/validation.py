"""LLVM structural checks and one-way Alive2 refinement checks."""

import re
import subprocess

from ..common import Result, ToolError


def _verify(rt, text, *, side=None):
    proc = rt.run([rt.llvm_bin / "opt", "-passes=verify", "-disable-output", "-"], input=text)
    if proc.returncode:
        message = proc.stderr.strip() or "opt did not produce a diagnostic"
        if proc.returncode < 0:
            raise ToolError("tool_error", message, returncode=proc.returncode)
        where = re.search(r"<stdin>:(\d+):(\d+): error:", message)
        fields = {"side": side} if side else {}
        if where:
            fields.update(line=int(where[1]), column=int(where[2]), reason="parse")
        elif "broken!" in message or "Broken module" in message:
            fields["reason"] = "verify"
        else:
            raise ToolError("tool_error", message, returncode=proc.returncode)
        raise ToolError("invalid_ir", message, **fields)


def verify_ir(rt, ir: str | dict):
    """Parse and structurally verify LLVM text or an artifact_id using the selected opt."""
    _verify(rt, rt.ir_text(ir))
    return {"valid": True, "revision": rt.revision}


def _value(text):
    # Preserve poison, undef, vectors and other forms as printed. Scalar
    # bit-vectors use unsigned JSON integers regardless of signed formatting.
    if match := re.match(r"#x([0-9a-fA-F]+)\b", text):
        return int(match[1], 16)
    if match := re.match(r"#b([01]+)\b", text):
        return int(match[1], 2)
    return text


def _counterexample(log):
    example = log.partition("Example:")[2].split("\n\n", 1)[0]
    data = {"input": {}}
    for line in example.splitlines():
        if match := re.fullmatch(r"(.*?) %([^ ]+) = (.+)", line):
            data["input"][match[2]] = {"type": match[1], "value": _value(match[3])}
    for side in ("Source", "Target"):
        if match := re.search(rf"^{side} value: (.+)$", log, re.MULTILINE):
            data[side.lower() + "_result"] = _value(match[1])
    return data


def _verdict(proc):
    """A zero exit code can accompany a counterexample. Require a single verdict."""
    log = proc.stdout + "\n" + proc.stderr
    verdicts = [line.strip() for line in log.splitlines() if line.startswith("Transformation ")]
    errors = [line for line in log.splitlines() if line.startswith("ERROR:")]
    diagnostic = log.strip()[-2000:] or "No output from alive-tv"
    if proc.returncode >= 0:
        for reason, pattern in (
            ("timeout", r"timeout|timed out"),
            ("unsupported", r"unsupported|not supported|not implemented|could not read bitcode"),
            ("empty_domain", r"precondition is always false"),
            ("solver_unknown", r"solver.*unknown|failed to prove|doesn't reach a return"),
        ):
            if re.search(pattern, "\n".join(errors) or proc.stderr, re.I):
                return Result("inconclusive", {"reason": reason}, [diagnostic])
    if proc.returncode == 0:
        if len(verdicts) == 1 and not errors and verdicts[0] in {
            "Transformation seems to be correct!",
            "Transformation seems to be correct! (syntactically equal)",
        }:
            return Result("verified", {})
        if verdicts == ["Transformation doesn't verify!"] and "Example:" in log:
            return Result("counterexample", _counterexample(log), errors)
    return Result("tool_error", {"reason": "solver_output", "returncode": proc.returncode},
                  [diagnostic])


def verify_transform(rt, source: str | dict, target: str | dict,
                     conditions: list | None = None, parent: str | None = None):
    """Check source → target refinement. Conditions are {argument, predicate, constant}."""
    original = rt.ir_id(source)
    candidate = {"source": rt.ir_text({"artifact_id": original}), "target": rt.ir_text(target),
                 "conditions": conditions or []}
    for name, value in (("source", source), ("target", target)):
        if isinstance(value, dict):
            candidate[name + "_artifact_id"] = value["artifact_id"]
            if "function" in value:
                candidate[name + "_function"] = value["function"]
    version = rt.store.save_candidate(candidate, parent)
    context = {"candidate_version": version, "parent": parent, "conditions": conditions or [],
               "solver": str(rt.alive_tv) if rt.alive_tv else None, "timeout_s": rt.timeout_s,
               "direction": "src_to_tgt", "revision": rt.revision}
    try:
        _verify(rt, candidate["source"], side="source")
        _verify(rt, candidate["target"], side="target")
        pair = rt.query(original, "pair", target=candidate["target"],
                        conditions=candidate["conditions"])
        proof_id = rt.register_ir(pair["ir"], stage="proof", parent_artifact_id=original,
                                  candidate_version=version)
        context["proof_artifact_id"] = proof_id
        if not rt.alive_tv:
            raise ToolError("tool_error", "Set ALIVE_TV to the alive-tv executable")
        info = rt.run([rt.alive_tv, "--version"])
        if info.returncode == 0:
            context["solver_version"] = info.stdout.strip()[:500]
        proc = rt.run([rt.alive_tv, rt.store.path(proof_id)])
        result = _verdict(proc)
    except ToolError as exc:
        result = Result(exc.status, exc.data, [str(exc)])
    except subprocess.TimeoutExpired as exc:
        result = Result("inconclusive", {"reason": "timeout"}, [str(exc)])
    except OSError as exc:
        result = Result("tool_error", {"reason": "process_or_file"}, [str(exc)])
    result.data.update(context)
    rt.record_candidate(version, result.status, proof_artifact_id=context.get("proof_artifact_id"),
                        reason=result.data.get("reason"))
    return result


def _check_change(edit):
    supported = {"bit_width", "constants", "source_flags", "target_flags", "conditions"}
    if not isinstance(edit, dict) or not edit or edit.keys() - supported:
        raise ToolError("invalid_input", "Expected a non-empty integer variant edit")
    if "bit_width" in edit:
        width = edit["bit_width"]
        if type(width) is not int or not 1 <= width <= (1 << 23):
            raise ToolError("invalid_input", "Invalid LLVM integer bit width")
    values = edit.get("constants", {})
    if not isinstance(values, dict) or any(
        type(v) is not int or not -(1 << 63) <= v < (1 << 63) for v in values.values()
    ):
        raise ToolError("invalid_input", "Constant replacements require signed 64-bit JSON integers")
    for side in ("source_flags", "target_flags"):
        flags = edit.get(side, {})
        if not isinstance(flags, dict) or any(not isinstance(v, list) for v in flags.values()):
            raise ToolError("invalid_input", "Flags must map SSA names to lists")
    if "conditions" in edit and not isinstance(edit["conditions"], list):
        raise ToolError("invalid_input", "Expected a list of preconditions")


def generate_variants(rt, candidate_version: str, changes: list):
    """Edit scalar bit_width, constants, source_flags, target_flags or conditions independently."""
    parent = rt.store.candidate(candidate_version)
    if not changes or not all(isinstance(parent.get(k), str) for k in ("source", "target")):
        raise ToolError("invalid_input", "Expected a candidate IR pair and one or more edits")
    for edit in changes:
        _check_change(edit)
    _verify(rt, parent["source"], side="source")
    _verify(rt, parent["target"], side="target")
    source_id = rt.register_ir(parent["source"])
    variants = []
    for edit in changes:
        conditions = edit.get("conditions", parent.get("conditions", []))
        pair = rt.query(source_id, "pair", target=parent["target"],
                        conditions=conditions, change=edit)
        variants.append({"source": pair["source"], "target": pair["target"],
                         "conditions": conditions})
    # Delay registration until every requested variant is structurally valid.
    rows = []
    for variant, edit in zip(variants, changes, strict=True):
        version = rt.store.save_candidate(variant, candidate_version)
        rows.append({**variant, "candidate_version": version, "parent": candidate_version,
                     "changes": edit, "status": "unverified"})
    return {"variants": rows}
