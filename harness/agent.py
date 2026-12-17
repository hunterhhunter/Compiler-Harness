"""A resumable, single-agent experiment. Only the agent chooses actions."""

import argparse
import fcntl
import hashlib
import json
from pathlib import Path
import sys
from time import monotonic

from .common import ToolError
from .guidance import Policy
from .runtime import Runtime
from .store import encode, new_id


TASK = "주어진 입력에서 기준 O3 뒤에도 남는 LLVM peephole fold 기회를 조사하고 가장 중요한 결론 하나를 보고하라."
PROTOCOL = (
    '한 번에 {"name":"도구명","arguments":{...}} 하나를 제출한다. 호출 예산은 잘못된 도구 요청도 포함한다. '
    '종료는 예산에 포함되지 않는다. 남은 호출이 0이면 종료만 가능하다. '
    '종료 형식은 {"name":"finish","arguments":{"decision":"adopt|reject|defer|none",'
    '"candidate_version":null,"evidence":["call_id"],"summary":"확인한 근거와 결론"}}이다. '
    'decision은 순서대로 채택·기각·보류·무후보다. 후보 버전이 있으면 null 대신 해당 ID를 쓰고 근거로 그 호출을 포함하라.'
)


def _fingerprint(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


def _file_hash(path):
    if not path or not path.is_file():
        return None
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
        return digest.hexdigest()


def _code_hash():
    root = Path(__file__).resolve().parents[1]
    files = list((root / "harness").rglob("*.py")) + list((root / "native/ir-query").glob("*"))
    return _fingerprint({str(p.relative_to(root)): _file_hash(p) for p in files if p.is_file()})


def _save(path, record):
    with path.open("x", encoding="utf-8") as stream:
        stream.write(encode(record) + "\n")


def records(path):
    if path.exists():
        with path.open(encoding="utf-8") as stream:
            for line in stream:
                yield json.loads(line)


def _tools(rt, kind):
    hidden = {"search_llvm_source"}
    if kind == "ir":
        hidden.update(("compile_model", "list_ir_artifacts"))
    return [tool for tool in rt.list_tools() if tool["name"] not in hidden]


class Trial:
    """Use a new Runtime directory for each trial. start() and step() return public data only."""

    @classmethod
    def create(cls, rt, mode, *, ir=None, model=None, stage="unknown", budget=10,
               agent="unspecified", target="module/default", case_id=None):
        if (ir is None) == (model is None) or type(budget) is not int or budget < 1:
            raise ValueError("Supply one input and a positive integer budget")
        if any(p.is_file() for p in rt.root.rglob("*")):
            raise ValueError("Use an empty directory for each trial")
        kind = "ir" if ir is not None else "model"
        policy = Policy(mode, kind)
        if kind == "ir":
            if stage not in {"before_o3", "after_o3", "unknown"}:
                raise ValueError("Unknown input stage")
            key = rt.register_ir(ir, stage=stage)
            task_input = {"artifact_id": key, "stage": stage}
            sha = rt.store.artifact(key)["sha256"]
        else:
            path = Path(model).resolve(strict=True)
            task_input = {"model": str(path), "compilers": sorted(rt.compilers)}
            sha = _file_hash(path)
        tools = _tools(rt, kind)
        baseline = {"revision": rt.revision, "llvm_build": rt.llvm_build,
                    "passes": "default<O3>", "target": target}
        run = {"mode": mode, "agent": agent, "case_id": case_id, "input_kind": kind,
               "input": task_input, "input_sha256": sha, "budget": budget, "baseline": baseline,
               "timeout_s": rt.timeout_s, "tools": tools, "code_sha256": _code_hash(),
               "instructions_sha256": _fingerprint([TASK, PROTOCOL, policy.catalog()]),
               "opt_sha256": _file_hash(rt.llvm_bin / "opt"), "solver_sha256": _file_hash(rt.alive_tv)}
        _save(rt.root / "run.json", run)
        return cls(rt)

    def __init__(self, rt):
        self.rt = rt
        self.root = rt.root
        self.run = json.loads((self.root / "run.json").read_text("utf-8"))
        self.policy = Policy(self.run["mode"], self.run["input_kind"])
        baseline = self.run["baseline"]
        if (rt.revision != baseline["revision"] or rt.llvm_build != baseline["llvm_build"]
                or rt.timeout_s != self.run["timeout_s"]
                or self.run["instructions_sha256"] != _fingerprint([TASK, PROTOCOL, self.policy.catalog()])
                or self.run["code_sha256"] != _code_hash()
                or self.run["solver_sha256"] != _file_hash(rt.alive_tv)
                or self.run["opt_sha256"] != _file_hash(rt.llvm_bin / "opt")):
            raise ValueError("Trial environment changed")
        self.allowed = {tool["name"] for tool in self.run["tools"]}

    def _events(self):
        if (self.root / "decision.json").exists():
            raise ValueError("Trial already finished")
        return list(records(self.root / "events.jsonl"))

    def start(self):
        with (self.root / "run.json").open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            events = self._events()
            if events:
                return events[-1]["observation"]
            obs = {"task": TASK, "input": self.run["input"], "baseline": self.run["baseline"],
                   "guidance": self.policy.initial(), "protocol": PROTOCOL, "tools": self.run["tools"],
                   "state": {"calls_left": self.run["budget"], "attempts": []}}
            self.rt.store.append("events.jsonl", {"turn": 0, "observation": obs})
            return obs

    def step(self, request):
        with (self.root / "run.json").open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            events = self._events()
            if not events:
                raise ValueError("Call start before submitting an action")
            if not isinstance(request, dict) or request.keys() != {"name", "arguments"}:
                raise ValueError("Expected name and arguments")
            name, args = request["name"], request["arguments"]
            state = events[-1]["observation"]["state"]
            if name == "finish":
                return self._finish(args, events, state)
            if not state["calls_left"]:
                raise ValueError("Call budget exhausted. Submit finish.")
            start = monotonic()
            if (not isinstance(name, str) or name not in self.allowed or not isinstance(args, dict)
                    or (name == "compile_model" and args.get("model") != self.run["input"]["model"])):
                reply = {"status": "invalid_input", "data": {}, "call_id": new_id("call"),
                         "diagnostics": ["Use a listed tool, the assigned input and an arguments object."]}
                self.rt.store.append("calls.jsonl", {"request": request, "response": reply})
            else:
                reply = self.rt.invoke(name, args)
            duration = monotonic() - start
            delivered = {d["id"] for e in events for d in e["observation"]["guidance"]}
            guidance = self.policy.after(name, args, reply, delivered)
            state["calls_left"] -= 1
            if name == "verify_transform" and "candidate_version" in reply["data"]:
                state["attempts"].append({"call_id": reply["call_id"], "status": reply["status"],
                                          "candidate_version": reply["data"]["candidate_version"]})
            obs = {"response": reply, "guidance": guidance, "state": state}
            self.rt.store.append("events.jsonl", {"turn": len(events), "request": request,
                                                  "tool_seconds": duration, "observation": obs})
            return obs

    def _finish(self, args, events, state):
        keys = {"decision", "candidate_version", "evidence", "summary"}
        if (not isinstance(args, dict) or args.keys() - keys or
                args.get("decision") not in ("adopt", "reject", "defer", "none")
                or not isinstance(args.get("summary"), str) or not args["summary"].strip()):
            raise ValueError("Supply decision, evidence, summary and optional candidate_version")
        refs = args.get("evidence")
        seen = {e["observation"]["response"]["call_id"]: e["observation"]["response"] for e in events[1:]}
        if not isinstance(refs, list) or not all(isinstance(k, str) and k in seen for k in refs):
            raise ValueError("Cite only call IDs from this run")
        version = args.get("candidate_version")
        if version is not None and not any(seen[k]["data"].get("candidate_version") == version for k in refs):
            raise ValueError("Cite the call that returned this candidate_version")
        reason = "agent_finish" if state["calls_left"] else "budget_exhausted"
        _save(self.root / "decision.json", {**args, "stop_reason": reason, "calls": len(events) - 1})
        return {"status": "finished", "stop_reason": reason, "calls": len(events) - 1}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True)
    sub = parser.add_subparsers(dest="action", required=True)
    init = sub.add_parser("init")
    init.add_argument("--mode", choices="ABC", required=True)
    inputs = init.add_mutually_exclusive_group(required=True)
    inputs.add_argument("--ir", type=Path)
    inputs.add_argument("--model", type=Path)
    init.add_argument("--budget", type=int, default=10)
    init.add_argument("--stage", choices=("unknown", "before_o3", "after_o3"), default="unknown")
    init.add_argument("--agent", default="unspecified")
    init.add_argument("--case-id")
    init.add_argument("--target", default="module/default")
    sub.add_parser("start")
    sub.add_parser("step")
    args = parser.parse_args()
    rt = Runtime(args.root)
    if args.action == "init":
        Trial.create(rt, args.mode, ir=args.ir.read_bytes() if args.ir else None,
                     model=args.model, stage=args.stage, budget=args.budget,
                     agent=args.agent, case_id=args.case_id, target=args.target)
        return {"status": "ready"}
    trial = Trial(rt)
    return trial.start() if args.action == "start" else trial.step(json.load(sys.stdin))


if __name__ == "__main__":
    try:
        print(encode(main()))
    except (OSError, ToolError, ValueError) as exc:
        print(encode({"status": "error", "diagnostics": [str(exc)]}))
        sys.exit(1)
