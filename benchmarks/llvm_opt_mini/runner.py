"""Expose one anonymous module per session. Only the offline grader reads labels."""
from datetime import datetime
import hashlib
import json
from pathlib import Path
from time import monotonic

from harness.agent import _file_hash, _fingerprint, _save, records
from harness.guidance import Policy
from harness.native import query_binary
from harness.runtime import Runtime
from harness.store import encode
from .. import abl_cli, ablation

REVISION = "7b0be4edf6b60cb372cd947d1a1a13c9f2a56030"
TASKS_SHA = "5104c38d58edd9764fb7ed777b9dbc413523602d4552bdaa204cdf8d0dda4e45"
OPT_SHA = "f5e302cd3c1bf8f6e766f1ebcd7ce1db8dfe4b93eb9a7e15dd74cf3607efad59"
SOLVER_SHA = "770339e29e24de8e75f0c8bcf979d40264134cfc5d3d3e4df37a6db4a8db3267"
ARMS = ("ir", "cli", "full")
BUDGET = {"tools": 10, "seconds": 300, "action_chars": 20000}
TASK = (
    "주어진 최적화 전 LLVM IR에서 기준 O3가 놓치는 국소 최적화 기회를 조사해라. "
    "다섯 함수 중 조사할 우선순위를 정하고, 가장 유망한 한 함수의 구체적인 개선을 제안해라. "
    "조사 위치, 도구 사용 여부, 호출 순서, 종료 시점은 직접 고른다. "
    "명령 감소 외에 플래그 추론이나 벡터 연산 개선도 가능하다."
)
PROTOCOL = (
    '허용된 도구만 {"name":"도구명","arguments":{...}} 형태로 호출한다. '
    '종료할 때 {"name":"finish","arguments":{"ranking":["f2","f0"],"selected_function":"f2",'
    '"location":"%7","proposed_ir":"define ... @f2(...) { ... }","preconditions":[],'
    '"decision":"adopt","summary":"관찰 근거 및 한계"}} 형식으로 제출한다. '
    '예시는 형식만 보여준다. ranking은 중복 없는 함수명 순위이며 일부만 제출해도 된다. '
    '가장 선호하는 첫 함수에 대해 원본의 SSA 결과 하나 또는 ret, store, switch 같은 연산을 location으로 쓴다. '
    'proposed_ir에는 함수명, 타입과 속성을 유지한 대체 함수 정의 전체를 넣는다. 원래 모듈의 선언과 메타데이터는 재사용한다. '
    '추가 가정만 preconditions에 넣고 원본에 있는 조건은 summary에 쓴다. '
    'decision은 adopt, reject, defer, none 중 하나다. 후보가 없으면 defer 또는 none을 쓰고 ranking과 summary만 함께 낸다. '
    '검증 도구를 쓸 수 없어도 최선의 판단을 제출하고 검증 여부를 명시한다. 채점은 종료 후에만 수행한다.'
)


def tasks(dataset):
    file = Path(dataset) / "search/tasks.jsonl"
    if _file_hash(file) != TASKS_SHA:
        raise ValueError(f"Expected LLVM-Opt-Mini {REVISION} search/tasks.jsonl")
    return {t["id"]: t for t in records(file)}


def environment(rt):
    env = ablation.environment(rt)
    if env["opt_sha256"] != OPT_SHA or env["alive_sha256"] != SOLVER_SHA:
        raise ValueError("Use the pinned LLVM 23.1.8 opt and Alive2 from LLVM-Opt-Mini")
    env.update(driver_sha256=_fingerprint([env["driver_sha256"], _file_hash(Path(__file__))]),
               prompt_sha256=_fingerprint([TASK, PROTOCOL, Policy("A").catalog()]),
               query_sha256=_file_hash(query_binary(rt)),
               cli_sha256={name: _file_hash(rt.llvm_bin / name)
                           for name in ("llc", "llvm-mca", "llvm-extract")})
    return env


def catalog(rt, arm):
    if arm == "cli":
        return abl_cli.schemas(target_flags=rt.target_flags)
    return ablation.catalog(rt, arm)


def prepare(root, dataset, *, pilot=False, arms=ARMS, mode="A", seed=1216, repeats=1,
            agent=ablation.DEFAULT_AGENT):
    bank = tasks(dataset)
    ids = list(bank)[:3] if pilot else list(bank)
    if mode not in "ABC" or len(mode) != 1 or (mode != "A" and tuple(arms) != ("full",)):
        raise ValueError("B/C are for a full-only guidance comparison")
    schedule = ablation.schedule(ids, arms, repeats, seed)
    root = Path(root)
    if root.exists():
        raise ValueError("Use a fresh output directory")
    root.mkdir(parents=True)
    env = environment(Runtime(root / next(iter(schedule))))
    plan = dict(dataset_revision=REVISION, tasks_sha256=TASKS_SHA, task_ids=ids,
                pilot=pilot, arms=list(arms), mode=mode, agent=agent, seed=seed, repeats=repeats,
                sessions=schedule, budget=BUDGET, environment=env)
    for sid, assignment in schedule.items():
        task = bank[assignment["case"]]
        rt = Runtime(root / sid, target_flags=task["flags"])
        key = rt.register_ir(task["ir"], stage="before_o3")
        cfg = dict(**assignment, agent=agent, mode=mode, flags=task["flags"],
                   functions=task["functions"], artifact_id=key,
                   input_sha256=rt.store.artifact(key)["sha256"], budget=BUDGET,
                   environment=env, tools=catalog(rt, assignment["arm"]))
        _save(rt.root / "run.json", cfg)
    _save(root / "manifest.json", plan)
    return plan


def validate(args, functions):
    required = {"ranking", "decision", "summary"}
    proposal = {"selected_function", "location", "proposed_ir", "preconditions"}
    if set(args) not in (required, required | proposal):
        raise ValueError("Supply ranking, decision, summary and optionally one complete proposal")
    ranking = args["ranking"]
    if (not isinstance(ranking, list) or any(f not in functions for f in ranking)
            or len(set(ranking)) != len(ranking)):
        raise ValueError("Rank distinct eligible functions or submit []")
    if (args["decision"] not in ("adopt", "reject", "none", "defer")
            or not isinstance(args["summary"], str) or not args["summary"].strip()):
        raise ValueError("Invalid decision or empty summary")
    if "proposed_ir" not in args:
        if args["decision"] in ("adopt", "reject"):
            raise ValueError("Supply a proposal for adopt/reject")
        return
    if not ranking or args["selected_function"] != ranking[0] or args["decision"] == "none":
        raise ValueError("Submit a proposal for the first ranked function")
    if not all(isinstance(args[k], str) and args[k].strip() for k in ("location", "proposed_ir")):
        raise ValueError("Supply a location and replacement function")
    cond = args["preconditions"]
    if not isinstance(cond, list) or any(not isinstance(v, str) or not v.strip() for v in cond):
        raise ValueError("Use a list of additional preconditions")


class Session(ablation.Session):
    """Reuse session locking, event logging and the tool dispatch allowlist."""

    def __init__(self, root):
        self.root = Path(root)
        self.cfg = cfg = json.loads((self.root / "run.json").read_text())
        self.rt = Runtime(root, target_flags=cfg["flags"])
        self.policy = Policy(cfg["mode"])
        if (cfg["environment"] != environment(self.rt) or cfg["budget"] != BUDGET
                or cfg["tools"] != catalog(self.rt, cfg["arm"])):
            raise ValueError("Trial environment changed")
        self.text = self.rt.store.path(cfg["artifact_id"]).read_text()
        if hashlib.sha256(self.text.encode()).hexdigest() != cfg["input_sha256"]:
            raise ValueError("Input changed")
        self.names = {t["name"] for t in cfg["tools"]}

    def initial(self):
        cfg = self.cfg
        hints = ""
        if cfg["arm"] == "cli":
            hints = ' opt와 llc에 원본 모듈을 넣으려면 stdin에 "$input"을 쓴다.'
        elif "compare_cost" in self.names:
            hints = " compare_cost에는 target_config={}를 쓴다."
        return dict(task=TASK, protocol=PROTOCOL + hints, guidance=self.policy.initial(),
                    input=dict(ir=self.text, functions=cfg["functions"], stage="before_o3",
                               artifact_id=cfg["artifact_id"]),
                    baseline=dict(revision=self.rt.revision, passes="default<O3>",
                                  automatic_target_flags=cfg["flags"]),
                    tools=cfg["tools"], budget=cfg["budget"])

    def start(self):
        with self._lock() as events:
            return events[-1]["observation"] if events else self._emit(None, self.initial())

    def finish(self, args, reason):
        validate(args, self.cfg["functions"])
        closed = dict(submission=args, stop_reason=reason, at=ablation._now().isoformat())
        _save(self.root / "decision.json", closed)
        return self._emit({"name": "finish", "arguments": args},
                          {"status": "finished", "stop_reason": reason})

    def step(self, request):
        with self._lock() as events:
            if not events:
                raise ValueError("Use start first")
            if (not isinstance(request, dict) or set(request) != {"name", "arguments"}
                    or not isinstance(request["name"], str) or not isinstance(request["arguments"], dict)):
                raise ValueError("Supply name and arguments")
            elapsed = (ablation._now() - datetime.fromisoformat(events[0]["at"])).total_seconds()
            used = sum(len(encode(e["request"])) for e in events[1:])
            if elapsed > BUDGET["seconds"] or used + len(encode(request)) > BUDGET["action_chars"]:
                return self.finish(dict(decision="defer", ranking=[], summary="Limit exceeded"),
                                   "limit_exceeded")
            left = BUDGET["tools"] - len(events) + 1
            name, args = request["name"], request["arguments"]
            if name == "finish":
                return self.finish(args, "agent_finish" if left else "budget_exhausted")
            if not left:
                raise ValueError("No more tools, submit finish")
            if self.cfg["arm"] == "cli" and name in ("opt", "llc") and args.get("stdin") == "$input":
                args = {**args, "stdin": self.text}
            start = monotonic()
            reply = self._tool(name, args)
            delivered = {item["id"] for e in events for item in e["observation"]["guidance"]}
            hints = self.policy.after(name, args, reply, delivered)
            obs = {"response": reply, "calls_left": left - 1, "guidance": hints}
            return self._emit(request, obs, monotonic() - start)
