"""Paired, known-location LLVM-Opt-Mini tasks, plus the 25 published LPO inputs."""
import hashlib
import json
import os
from pathlib import Path
import random

from harness.agent import _file_hash, _save
from harness.guidance import Policy
from harness.runtime import Runtime
from .. import ablation
from ..llvm_opt_mini import runner
from ..llvm_opt_mini.judge import _CASES, _module
from .bridge import COMMIT, ISSUES, SOLVER, UPSTREAM, check_repo

TASK = ("주어진 LLVM IR 함수 하나를 더 간단하거나 효율적으로 바꿀 수 있는지 조사하고, "
        "원본이 정의된 입력에서 동작을 보존하는 최선의 대체 함수 하나를 제출해라. "
        "명령 수 감소, 플래그 추론, 벡터 연산 개선이 가능하다. "
        "기준 O3가 놓치는 개선을 우선한다. 조사 방법과 종료 시점은 직접 정한다.")
PROTOCOL = ('허용된 도구만 {"name":"도구명","arguments":{...}}로 호출한다. 종료할 때 '
            '{"name":"finish","arguments":{"ranking":["src"],"selected_function":"src",'
            '"location":"ret","proposed_ir":"define ... @src(...) { ... }",'
            '"preconditions":[],"decision":"adopt","summary":"관찰 결과와 한계"}} 형태로 제출한다. '
            '함수명, 타입과 속성을 유지한 대체 함수 정의 전체를 넣는다. 모듈 문맥은 재사용한다. '
            'location에는 원본의 SSA 결과 또는 명령어 이름을 쓰고 추가 가정만 preconditions에 넣는다. '
            '후보가 없으면 ranking, decision(none 또는 defer), summary만 낸다. '
            '검증할 수 없어도 최선의 판단을 제출하라. 채점은 종료 후에만 진행한다.')


def digest(data):
    return hashlib.sha256(data.encode()).hexdigest()


def source(task, name):
    text = _module(task, name).replace(f"@{name}(", "@src(")
    prefix, sep, definition = text.partition("define ")
    context = "".join(line for line in prefix.splitlines(True)
                      if not line.startswith("attributes ") or line.split()[1] in definition)
    return context, sep + definition


def prepare(root, dataset):
    check_repo()
    bank = runner.tasks(dataset)
    if _file_hash(dataset / "cases.jsonl") != _CASES:
        raise ValueError("Changed labels")
    cases = {c["task_id"]: c for c in map(json.loads, (dataset / "cases.jsonl").read_text().splitlines())}
    plan = {}
    pins = dict(opt_sha256=_file_hash(Path(os.environ["OPT"])), alive_sha256=_file_hash(SOLVER))
    if pins["opt_sha256"] != runner.OPT_SHA:
        raise ValueError("Expected LLVM 23.1.8")
    root.mkdir(parents=True, exist_ok=False)
    jobs = [(task, arm) for task in bank for arm in ("lpo", "ir", "full")]
    random.Random(1216).shuffle(jobs)
    for i, (task_id, arm) in enumerate(jobs + [(i, "lpo") for i in ISSUES], 1):
        sid = f"s{i:03d}"
        session = root / sid
        session.mkdir()
        if task_id in bank:
            task = bank[task_id]
            context, body = source(task, cases[task_id]["answer"])
            flags = task["flags"]
        else:
            path, = (UPSTREAM / "previously_reported").glob(f"issue_{task_id}_src*.ll")
            context, body, flags = "", path.read_text(), []
        cfg = dict(arm=arm, flags=flags, **pins)
        plan[sid] = dict(arm=arm, case=task_id, definition_sha256=digest(body),
                         module_sha256=digest(context + body))
        if arm == "lpo":
            inp = session / "input"
            inp.mkdir()
            cfg.update(filename="task$0.ll", input_sha256=digest(body))
            (inp / cfg["filename"]).write_text(body)
            if context:
                (inp / "original$task.ll").write_text(context)
                cfg["context_sha256"] = digest(context)
        else:
            rt = Runtime(session, target_flags=flags, alive_tv=SOLVER)
            key = rt.register_ir(context + body, stage="before_o3")
            cfg.update(artifact_id=key, input_sha256=digest(context + body),
                       environment=ablation.environment(rt), tools=runner.catalog(rt, arm),
                       budget=runner.BUDGET, functions=["src"], mode="A")
        _save(session / "run.json", cfg)
    _save(root / "manifest.json", dict(sessions=plan, agent=ablation.DEFAULT_AGENT,
          mini=runner.REVISION, commit=COMMIT, seed=1216, solver="01a5ec45c8152995755f7331827407a9de19f262",
          prompt_sha256=digest(TASK + PROTOCOL), **pins))
    return {arm: [k for k, v in plan.items() if v["arm"] == arm] for arm in ("lpo", "ir", "full")}


class Single(runner.Session):
    def __init__(self, root):
        self.root = Path(root)
        self.cfg = cfg = json.loads((self.root / "run.json").read_text())
        self.rt = Runtime(root, target_flags=cfg["flags"], alive_tv=SOLVER)
        self.policy = Policy(cfg["mode"])
        if (cfg["environment"] != ablation.environment(self.rt) or cfg["budget"] != runner.BUDGET
                or cfg["tools"] != runner.catalog(self.rt, cfg["arm"])):
            raise ValueError("Trial environment changed")
        self.text = self.rt.store.path(cfg["artifact_id"]).read_text()
        if digest(self.text) != cfg["input_sha256"]:
            raise ValueError("Input changed")
        self.names = {t["name"] for t in cfg["tools"]}

    def initial(self):
        hints = " compare_cost에는 target_config={}를 쓴다." if "compare_cost" in self.names else ""
        return dict(super().initial(), task=TASK, protocol=PROTOCOL + hints)
