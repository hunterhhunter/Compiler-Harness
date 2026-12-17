"""JSON entry point for local callers and agent tool adapters."""

import argparse
import json
from pathlib import Path
import sys

from .common import ToolError
from .runtime import Runtime
from .store import encode


def _invalid(message):
    return {"status": "invalid_input", "data": {}, "diagnostics": [str(message)]}


def _parse(text):
    def invalid_number(literal):
        raise ValueError(f"Non-finite number: {literal}")

    return json.loads(text, parse_constant=invalid_number)


def serve(rt):
    """One JSON request and response per line. The caller selects the next tool."""
    for line in sys.stdin:
        try:
            req = _parse(line)
            if (not isinstance(req, dict) or not {"name", "arguments"} <= req.keys()
                    or req.keys() - {"name", "arguments", "candidate"}):
                raise ValueError("Expected name, arguments and optional candidate")
            result = rt.invoke(**req)
        except ValueError as exc:
            result = _invalid(exc)
        print(encode(result), flush=True)


def main():
    parser = argparse.ArgumentParser(description="Agent-directed LLVM fold tools")
    parser.add_argument("--root", type=Path, default=Path(".harness"))
    parser.add_argument("--timeout", type=float, default=60)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("tools", help="Print tool schemas and selected toolchain")
    sub.add_parser("serve", help="Read one tool request per line from stdin")
    register = sub.add_parser("register", help="Import an LLVM .ll or .bc file")
    register.add_argument("path", type=Path)
    call = sub.add_parser("call", help="Invoke one tool")
    call.add_argument("name")
    call.add_argument("arguments", nargs="?", help="JSON object (defaults to stdin)")
    args = parser.parse_args()
    try:
        rt = Runtime(args.root, timeout_s=args.timeout)
        if args.command == "tools":
            result = {"revision": rt.revision, "llvm_bin": str(rt.llvm_bin),
                      "compilers": sorted(rt.compilers), "tools": rt.list_tools()}
        elif args.command == "register":
            path = args.path.resolve()
            key = rt.register_ir(path.read_bytes(), source=str(path), stage="input")
            result = rt.store.artifact(key)
        elif args.command == "serve":
            serve(rt)
            return 0
        else:
            payload = args.arguments if args.arguments is not None else sys.stdin.read()
            result = rt.invoke(args.name, _parse(payload))
    except ToolError as exc:
        result = {"status": exc.status, "data": exc.data, "diagnostics": [str(exc)]}
    except OSError as exc:
        result = {"status": "tool_error", "data": {}, "diagnostics": [str(exc)]}
    except ValueError as exc:
        result = _invalid(exc)
    print(encode(result))
    return int(result.get("status", "ok") not in ("ok", "verified", "counterexample"))


if __name__ == "__main__":
    raise SystemExit(main())
