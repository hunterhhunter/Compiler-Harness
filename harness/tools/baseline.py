"""Replay the configured LLVM, inspect source history and estimate target costs."""

from collections import Counter
import difflib
from itertools import islice
from pathlib import PurePosixPath
import re

from ..common import ToolError


def optimize(rt, ir, passes):
    """Shared by run_opt and compiler adapters that replay a pre-optimization dump."""
    if not passes.strip() or "\x00" in passes:
        raise ToolError("invalid_input", "Specify an LLVM pass pipeline")
    parent = rt.ir_id(ir)
    proc = rt.run([rt.llvm_bin / "opt", "-S", f"-passes={passes}",
                   rt.store.path(parent), "-o", "-"])
    argv = proc.args  # Runtime applies the task's pinned target to every opt invocation.
    if proc.returncode:
        diagnostic = proc.stderr or f"opt exited with {proc.returncode}"
        if "unknown" in diagnostic and "pass" in diagnostic:
            raise ToolError("invalid_input", diagnostic, argv=argv)
        raise ToolError("invalid_ir" if "error:" in diagnostic else "tool_error",
                        diagnostic, argv=argv)
    if not proc.stdout.strip():
        raise ToolError("tool_error", "opt produced no module", argv=argv)
    meta = {"argv": argv, "parent_artifact_id": parent, "revision": rt.revision,
            "passes": passes, "stage": "optimized"}
    artifact_id = rt.register_ir(proc.stdout, **meta)
    return {**meta, "artifact_id": artifact_id}


def run_opt(rt, ir: str | dict, revision: str, passes: str):
    """Run a pass pipeline on IR text or an artifact_id object and return a new artifact."""
    if revision != rt.revision or revision == "unknown":
        raise ToolError("invalid_input", f"Configured LLVM is {rt.revision!r}")
    result = optimize(rt, ir, passes)
    parent, output = result["parent_artifact_id"], result["artifact_id"]
    before = rt.ir_text({"artifact_id": parent}).splitlines()
    after = rt.ir_text({"artifact_id": output}).splitlines()
    delta = difflib.unified_diff(before, after, parent, output, lineterm="")
    lines = list(islice(delta, 201))
    result.update(diff=lines[:200], diff_truncated=len(lines) > 200,
                  input_stage=rt.store.artifact(parent).get("stage", "input"))
    return result


def search_llvm_source(rt, revision: str, query: str, scope: str | None = None,
                       limit: int = 50, cursor: int = 0):
    """Find literal occurrences in an LLVM Git revision with adjacent lines and paths."""
    if not rt.llvm_source:
        raise ToolError("tool_error", "Configure LLVM_SOURCE or llvm_source")
    if not query or "\n" in query or not revision or "\x00" in query + revision:
        raise ToolError("invalid_input", "Specify a revision and one nonempty search string")
    if scope is not None and (not scope or PurePosixPath(scope).is_absolute()
                              or ".." in PurePosixPath(scope).parts):
        raise ToolError("invalid_input", "Use a repository-relative path")
    if limit < 1 or cursor < 0:
        raise ToolError("invalid_input", "Expected a positive limit and a nonnegative cursor")
    git = ["git", "-C", str(rt.llvm_source), "--literal-pathspecs"]
    commit = rt.run([*git, "rev-parse", "--verify", "--end-of-options", revision + "^{commit}"])
    if commit.returncode:
        raise ToolError("invalid_input", f"Unknown source revision: {revision}")
    sha = commit.stdout.strip()
    paths = [scope] if scope else ["llvm/lib", "llvm/include", "llvm/test"]
    result = rt.run([*git, "grep", "-n", "-z", "-I", "-F", "-C", "1", "-e", query,
                     sha, "--", *paths])
    if result.returncode not in (0, 1):
        raise ToolError("tool_error", result.stderr)
    lines = {}
    for row in result.stdout.split("\n"):
        if row.startswith(sha + ":"):
            path, number, text = row[len(sha) + 1:].split("\x00", 2)
            lines[path, int(number)] = text
    hits = [(p, n) for (p, n), text in lines.items() if query in text]
    matches = [{"path": p, "line": n, "text": lines[p, n],
                "before": lines.get((p, n - 1)), "after": lines.get((p, n + 1))}
               for p, n in hits[cursor:cursor + limit]]
    return {"revision": sha, "scope": scope or paths, "matches": matches, "query": query,
            "total": len(hits), "next_cursor": cursor + limit if cursor + limit < len(hits) else None}


def _cost_region(rt, artifact_id):
    index = rt.index(artifact_id)
    functions = index["functions"]
    if len(functions) != 1 or len(functions[0]["blocks"]) != 1:
        raise ToolError("unsupported", "Throughput estimate needs one single-block function")
    return functions[0]


def _cost(rt, artifact_id, flags):
    asm = rt.run([rt.llvm_bin / "llc", *flags, "-o", "-", "-"],
                 input=rt.ir_text({"artifact_id": artifact_id}))
    if asm.returncode or "not a recognized" in asm.stderr:
        raise ToolError("unsupported", asm.stderr or "llc failed for this target")
    report = rt.run([rt.llvm_bin / "llvm-mca", *flags, "-"], input=asm.stdout)
    throughput = re.search(r"^Block RThroughput:\s+([\d.]+)", report.stdout, re.MULTILINE)
    if report.returncode or not throughput or "not a recognized" in report.stderr:
        raise ToolError("unsupported", report.stderr or "No throughput estimate")
    return {"artifact_id": artifact_id, "block_rthroughput": float(throughput[1]),
            "warnings": (asm.stderr + report.stderr).splitlines()}


def compare_cost(rt, source: str | dict, target: str | dict, target_config: dict):
    """Compare single-block functions using llc and llvm-mca for one triple, cpu and features."""
    if rt.target_flags is not None:
        if target_config:
            raise ToolError("invalid_input", "Use target_config={} for the pinned task target")
        flags = rt.codegen_flags
        target_config = {"flags": list(flags)}
    else:
        triple, cpu = target_config.get("triple"), target_config.get("cpu")
        features = target_config.get("features", [])
        if (not all(isinstance(x, str) and x.strip() for x in (triple, cpu))
                or not isinstance(features, list) or not all(isinstance(f, str) for f in features)
                or target_config.keys() - {"triple", "cpu", "features"}):
            raise ToolError("invalid_input", "Expected triple, cpu and optional string array features")
        flags = [f"-mtriple={triple}", f"-mcpu={cpu}"]
        if features:
            flags.append("-mattr=" + ",".join(features))
    ids = [rt.ir_id(source), rt.ir_id(target)]
    regions = [_cost_region(rt, key) for key in ids]
    if regions[0]["signature"] != regions[1]["signature"]:
        raise ToolError("invalid_input", "Cost comparison requires matching function signatures")
    before, after = [Counter(i["opcode"] for i in f["blocks"][0]["instructions"]) for f in regions]
    return {"target_config": target_config, "source": _cost(rt, ids[0], flags),
            "target": _cost(rt, ids[1], flags),
            "slice_only": any(rt.store.artifact(key).get("stage") == "extracted" for key in ids),
            "kind": "static_single_block", "revision": rt.revision,
            "retained_opcodes": sorted((before & after).elements()),
            "removed_opcodes": sorted((before - after).elements()),
            "added_opcodes": sorted((after - before).elements())}
