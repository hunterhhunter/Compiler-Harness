"""Raw command access for the CLI arm. No optimization verdict is inferred."""

import re
import subprocess

from harness.common import ToolError
from harness.runtime import checked_target_flags
from harness.store import new_id


_TARGET = ("-mtriple=x86_64-unknown-linux-gnu", "-mcpu=haswell")
_FLAGS = {
    "opt": ("-S", "-passes=default<O3>", "-passes=instcombine", "-passes=verify", *_TARGET),
    "alive-tv": (),
    "llc": ("-filetype=asm", *_TARGET),
    "llvm-mca": ("-iterations=100", *_TARGET),
}
_HELP = {
    "opt": "LLVM IR to textual IR. -S is automatic. Use at most one -passes flag.",
    "alive-tv": "Supply one IR module defining @src and @tgt. Read the verdict in the output.",
    "llc": "Lower LLVM IR to assembly on stdout.",
    "llvm-mca": "Read assembly and report static scheduling estimates.",
}


def _allowed(name, target_flags):
    flags = _FLAGS[name]
    if target_flags is None:
        return flags
    permitted = tuple(f for f in flags if f not in _TARGET)
    return permitted + ("-passes=vector-combine",) if name == "opt" else permitted


def schemas(target_flags=None):
    target_flags = checked_target_flags(target_flags)
    specs = []
    for name in _FLAGS:
        allowed = _allowed(name, target_flags)
        hint = _HELP[name]
        if target_flags is not None and name != "alive-tv":
            hint += " Task target flags are automatic. Only opt receives data layout flags."
        flags = {"type": "array", "maxItems": len(allowed), "uniqueItems": True}
        if allowed:
            flags["items"] = {"type": "string", "enum": list(allowed)}
        specs.append({
            "name": name,
            "description": hint + " Return raw exit_code, stdout and stderr.",
            "input_schema": {
                "type": "object", "additionalProperties": False, "required": ["stdin"],
                "properties": {"stdin": {"type": "string", "minLength": 1}, "args": flags},
            },
        })
    return specs


def _run(rt, name, arguments):
    if not isinstance(name, str) or name not in _FLAGS:
        raise ToolError("invalid_input", "Unknown CLI tool")
    if not isinstance(arguments, dict) or arguments.keys() - {"stdin", "args"}:
        raise ToolError("invalid_input", "Use stdin and optional args only")
    source = arguments.get("stdin")
    args = arguments.get("args", [])
    if not isinstance(source, str) or not source or "\x00" in source:
        raise ToolError("invalid_input", "Supply nonempty text on stdin")
    allowed = _allowed(name, rt.target_flags)
    if (not isinstance(args, list) or any(a not in allowed for a in args)
            or len(set(args)) != len(args) or sum(a.startswith("-passes=") for a in args) > 1):
        raise ToolError("invalid_input", "Use distinct listed flags and at most one pass pipeline")
    # Assembly includes can read local files even when the command line has no file operands.
    if name in ("llvm-mca", "llc") and re.search(r"\.(?:include|incbin|macro)\b", source, re.I):
        raise ToolError("invalid_input", "File inclusion and assembler macros are unavailable")
    if name == "alive-tv":
        if rt.alive_tv is None:
            raise ToolError("tool_error", "Set ALIVE_TV to a working alive-tv executable")
        # This version of alive-tv treats '-' as a literal filename.
        argv = [rt.alive_tv, "/dev/stdin"]
    else:
        target = rt.codegen_flags if name in ("llc", "llvm-mca") else ()
        argv = [rt.llvm_bin / name, *target, *args]
        if name == "opt" and "-S" not in args:
            argv.append("-S")
        argv.extend(["-", "-o", "-"])
    proc = rt.run(argv, input=source, cwd=rt.root)
    return {"exit_code": proc.returncode, "stdout": proc.stdout, "stderr": proc.stderr}


def invoke(rt, name, arguments):
    """Log one action with Runtime's IDs and raw process logs, including nonzero exits."""
    previous = rt._call_id
    rt._call_id = call_id = new_id("call")
    status, diagnostics = "ok", []
    try:
        data = _run(rt, name, arguments)
    except ToolError as exc:
        status, data, diagnostics = exc.status, exc.data, [str(exc)]
    except subprocess.TimeoutExpired as exc:
        status, data = "inconclusive", {"reason": "timeout", "timeout_s": exc.timeout}
        diagnostics = [str(exc)]
    except OSError as exc:
        status, data, diagnostics = "tool_error", {"reason": "process_or_file"}, [str(exc)]
    finally:
        rt._call_id = previous
    reply = {"call_id": call_id, "status": status, "data": data, "diagnostics": diagnostics}
    rt.store.append("calls.jsonl", {
        "request": {"name": name, "arguments": arguments}, "response": reply,
        "revision": rt.revision, "llvm_bin": str(rt.llvm_bin), "llvm_build": rt.llvm_build,
    })
    return reply
