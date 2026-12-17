"""A single run directory and one agent-selected tool call at a time."""

import copy
import json
import os
import re
import shutil
import subprocess
from collections import OrderedDict
from pathlib import Path
from time import monotonic

from . import registry
from .common import Result, ToolError
from .native import query_binary
from .store import Store, new_id


# Complete profiles accepted from the LLVM-Opt-Mini task file. An empty
# profile pins LLVM's defaults. None leaves target selection to the caller.
_TARGET_PROFILES = {
    (),
    ("-data-layout=e-n32:64",),
    ("-mtriple=aarch64-linux-gnu",),
    ("-mtriple=x86_64--", "-mcpu=x86-64"),
    ("-mtriple=x86_64", "-mcpu=haswell"),
    ("-mtriple=x86_64--", "-mattr=+avx2"),
}


def checked_target_flags(flags):
    if flags is None:
        return None
    if (not isinstance(flags, (tuple, list)) or not all(isinstance(f, str) for f in flags)
            or tuple(flags) not in _TARGET_PROFILES):
        raise ValueError("Unsupported LLVM target profile")
    return tuple(flags)


def _llvm_bin():
    opt = os.environ.get("OPT") or shutil.which("opt") or shutil.which("opt-14")
    if not opt:
        raise ToolError("tool_error", "Set OPT or supply llvm_bin")
    return Path(shutil.which(opt) or opt).resolve().parent


def _revision(directory):
    header = directory.parent / "include/llvm/Support/VCSRevision.h"
    if header.is_file():
        match = re.search(r'LLVM_REVISION\s+.*?([0-9a-f]{40})', header.read_text())
        if match:
            return match[1]
    try:
        return "llvm-" + subprocess.check_output(
            [directory / "llvm-config", "--version"], text=True, timeout=5).strip()
    except (OSError, subprocess.SubprocessError):
        return "unknown"


class Runtime:
    """Construct one instance per agent session. Reopen a root to resume its references."""

    def __init__(self, root, *, llvm_bin=None, revision=None, llvm_source=None,
                 alive_tv=None, timeout_s=60, compilers=None, target_flags=None):
        self.target_flags = checked_target_flags(target_flags)
        self.store = Store(root)
        self.root = self.store.root
        self.llvm_bin = Path(llvm_bin).resolve() if llvm_bin else _llvm_bin()
        self.llvm_build = _revision(self.llvm_bin)
        self.revision = revision or self.llvm_build
        source = llvm_source or os.environ.get("LLVM_SOURCE")
        self.llvm_source = Path(source).resolve() if source else None
        solver = alive_tv or os.environ.get("ALIVE_TV") or shutil.which("alive-tv")
        self.alive_tv = Path(shutil.which(solver) or solver).resolve() if solver else None
        self.timeout_s = timeout_s
        self._compilers = compilers
        self._indexes = OrderedDict()
        self._call_id = None
        self._binary = None

    @property
    def compilers(self):
        if self._compilers is None:
            from .tools.compile import default_compilers
            self._compilers = default_compilers()
        return self._compilers

    def list_tools(self):
        tools = [copy.deepcopy(registry.resolve(name)[1]) for name in registry.TOOLS]
        if self.target_flags is not None:
            cost = next(t for t in tools if t["name"] == "compare_cost")
            cost["input_schema"]["properties"]["target_config"]["description"] = (
                "Use {} to inherit the task target. The data layout option only applies to opt.")
        return tools

    @property
    def codegen_flags(self):
        """llc and llvm-mca accept CPU, architecture and features, not opt's layout flag."""
        return tuple(f for f in self.target_flags or () if not f.startswith("-data-layout="))

    def register_ir(self, ir, **metadata):
        metadata.setdefault("call_id", self._call_id)
        return self.store.save_ir(ir, **metadata)

    def ir_id(self, ir):
        if isinstance(ir, str):
            return self.register_ir(ir)
        if not isinstance(ir, dict) or "artifact_id" not in ir or ir.keys() - {"artifact_id", "function"}:
            raise ToolError("invalid_input", "Expected IR text or artifact_id with optional function")
        key = ir["artifact_id"]
        self.store.artifact(key)
        if "function" not in ir:
            return key
        # Let LLVM preserve the required declarations, types and attributes.
        name = ir["function"]
        if not isinstance(name, str) or name not in self.query(key, "functions")["functions"]:
            raise ToolError("invalid_input", f"Unknown function: {name}")
        proc = self.run([self.llvm_bin / "llvm-extract", "-S", f"--func={name}",
                         self.store.path(key), "-o", "-"])
        if proc.returncode:
            raise ToolError("unsupported", proc.stderr or "Cannot isolate function")
        return self.register_ir(proc.stdout, stage="function", function=name,
                                parent_artifact_id=key, revision=self.revision)

    def ir_text(self, ir):
        if isinstance(ir, str):
            return ir
        path = self.store.path(self.ir_id(ir))
        if path.suffix == ".ll":
            return path.read_text(encoding="utf-8")
        result = self.run([self.llvm_bin / "llvm-dis", path, "-o", "-"])
        if result.returncode:
            raise ToolError("invalid_ir", result.stderr)
        return result.stdout

    def run(self, argv, *, input=None, cwd=None, timeout=None):
        """Keep stdout, stderr and the exact argv separate from the agent's response."""
        args = [os.fspath(arg) for arg in argv]
        if any("\x00" in arg for arg in args):
            raise ToolError("invalid_input", "Unexpected NUL in command argument")
        if self.target_flags is not None and args[0] == str(self.llvm_bin / "opt"):
            supplied = tuple(a for a in args[1:] if a.lstrip("-").split("=", 1)[0] in
                             {"mtriple", "mcpu", "mattr", "data-layout"})
            if supplied and supplied != self.target_flags:
                raise ToolError("invalid_input", "Cannot override the task target")
            if not supplied:
                args[1:1] = self.target_flags
        limit = self.timeout_s if timeout is None else timeout
        call = self._call_id or "setup"
        folder = self.root / "logs" / call
        folder.mkdir(exist_ok=True)
        prefix = new_id("exec")
        record = {"argv": args, "cwd": str(cwd or Path.cwd()), "timeout_s": limit,
                  "log": prefix}
        start = monotonic()
        try:
            result = subprocess.run(args, input=input, cwd=cwd, timeout=limit,
                                    stdin=subprocess.DEVNULL if input is None else None,
                                    capture_output=True, text=True, encoding="utf-8",
                                    errors="replace", check=False)
            record["returncode"] = result.returncode
            return result
        except (OSError, subprocess.TimeoutExpired) as exc:
            result = exc
            record["error"] = str(exc)
            raise
        finally:
            if "returncode" in record or "error" in record:
                record["elapsed_s"] = monotonic() - start
                for stream in ("stdout", "stderr"):
                    raw = getattr(result, stream, None) or ""
                    (folder / f"{prefix}.{stream}").write_bytes(
                        raw if isinstance(raw, bytes) else raw.encode())
                self.store.append(folder / "commands.jsonl", record)

    def query(self, artifact_id, op, **params):
        path = self.store.path(artifact_id)
        if self._binary is None:
            self._binary = query_binary(self)
        response = self.run([self._binary, path, artifact_id],
                            input=json.dumps({"op": op, **params}, allow_nan=False))
        try:
            reply = json.loads(response.stdout)
        except json.JSONDecodeError:
            raise ToolError("tool_error", response.stderr[-2000:] or "No JSON from ir-query") from None
        if reply["status"] != "ok":
            raise ToolError(reply["status"], reply.get("message", "LLVM query failed"),
                            **reply.get("data", {}))
        if response.returncode:
            raise ToolError("tool_error", response.stderr or "LLVM query failed")
        return reply["data"]

    def index(self, artifact_id):
        self.store.artifact(artifact_id)
        if artifact_id not in self._indexes:
            self._indexes[artifact_id] = self.query(artifact_id, "index")
            if len(self._indexes) > 3:
                self._indexes.popitem(last=False)
        else:
            self.store.path(artifact_id)  # reject edits behind cached references
        self._indexes.move_to_end(artifact_id)
        return self._indexes[artifact_id]

    def record_candidate(self, version, verdict, **details):
        self.store.append("attempts.jsonl", {
            "call_id": self._call_id, "candidate_version": version,
            "status": verdict, **details,
        })

    def invoke(self, name, arguments, candidate=None):
        """Invoke exactly one public tool and persist the feedback sent to the agent."""
        call_id = new_id("call")
        self._call_id = call_id
        request = {"name": name, "arguments": arguments}
        if candidate is not None:
            request["candidate"] = candidate
        try:
            fn = registry.bind(name, arguments)
            if candidate is not None and not isinstance(candidate, dict):
                raise ToolError("invalid_input", "candidate must be an object")
            result = fn(self, **arguments)
            if isinstance(result, dict):
                result = Result("ok", result)
            if candidate is not None:
                version = self.store.save_candidate(candidate, parent=candidate.get("parent"))
                result.data.setdefault("candidate_version", version)
        except ToolError as exc:
            result = Result(exc.status, exc.data, [str(exc)])
        except subprocess.TimeoutExpired as exc:
            result = Result("inconclusive", {"reason": "timeout", "timeout_s": exc.timeout}, [str(exc)])
        except OSError as exc:
            result = Result("tool_error", {"reason": "process_or_file"}, [str(exc)])
        finally:
            self._call_id = None
        reply = {"call_id": call_id, "status": result.status, "data": result.data,
                 "diagnostics": result.diagnostics}
        self.store.append("calls.jsonl", {
            "request": request, "response": reply, "revision": self.revision,
            "llvm_bin": str(self.llvm_bin), "llvm_build": self.llvm_build,
        })
        # Python clients may freely modify results without mutating a cached index.
        return copy.deepcopy(reply)
