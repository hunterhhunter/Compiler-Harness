"""Select instructions without prescribing an agent's next action."""

import re
from pathlib import Path


_PROMPT = Path(__file__).resolve().parents[1] / "docs/agent-loop/01-system-prompt.md"
_VERDICTS = ("verified", "counterexample", "invalid_ir", "inconclusive", "tool_error")
_PAGES = {"read_ir": "instructions", "search_ir": "matches", "analyze_patterns": "patterns"}


def _fragments():
    """Split the four agent-facing blocks in document order, excluding reviewer notes."""
    source = _PROMPT.read_text(encoding="utf-8").split("\n## 설계 검토 메모", 1)[0]
    common, compile_stage, search, validation = re.findall(
        r"^```text\n(.*?)\n^```$", source, re.MULTILINE | re.DOTALL)
    entry, artifacts = compile_stage.split("\n\n")
    scope, context, candidate = search.split("\n\n")
    uses, conditions = context.split("\n", 1)
    hypothesis, extract = candidate.split("\n", 1)
    plan, feedback, evaluation = validation.split("\n\n")
    introduction, *outcomes, revise = feedback.splitlines()
    structure, response = re.split(r"(?<=\.) ", introduction)
    # The last bullet contains separate guidance for a timeout and a tool failure.
    outcomes[-1:] = re.split(r"(?<=\.) ", outcomes[-1])
    verdicts = {}
    for status, line in zip(_VERDICTS, outcomes, strict=True):
        if not line.removeprefix("- ").startswith(status):
            raise ValueError(f"Expected {status} guidance in {_PROMPT}")
        verdicts["validation." + status] = line
    baseline, cost, decision = evaluation.split("\n", 2)
    return {
        "common": common,
        "compile.entry": entry, "compile.artifacts": artifacts,
        "search.scope": scope, "search.uses": uses, "search.conditions": conditions,
        "search.hypothesis": hypothesis, "search.extract": extract,
        "validation.plan": plan, "validation.structure": structure,
        "validation.response": response, **verdicts, "validation.revise": revise,
        "validation.baseline": baseline, "validation.cost": cost, "validation.decision": decision,
    }


def _observed(name, arguments, response):
    """Match independent events on structured fields, never free-form IR or diagnostics."""
    status = response.get("status")
    data = response.get("data", {})
    if name == "compile_model" and status in ("ok", "inconclusive"):
        if data.get("artifact_ids") or data.get("o3_artifact_ids"):
            return {"compile.artifacts", "search.scope"}
    if name == "list_ir_artifacts" and status == "ok" and data.get("artifacts"):
        return {"compile.artifacts", "search.scope"}

    candidate = {"search.hypothesis", "validation.plan"}
    if name == "verify_transform" and status in _VERDICTS:
        hints = candidate | {"validation.response", "validation." + status}
        if status in ("verified", "counterexample", "invalid_ir"):
            hints.add("validation.revise")
        if status == "verified":
            hints.update(("validation.baseline", "validation.cost", "validation.decision"))
            if data.get("conditions", arguments.get("conditions")):
                hints.add("search.conditions")
        return hints
    if name == "verify_ir" and status in ("invalid_ir", "inconclusive", "tool_error"):
        return {"validation." + status}
    if status != "ok":
        return set()

    if name in _PAGES and data.get(_PAGES[name]):
        return {"search.uses", "search.hypothesis"}
    if name == "inspect_value":
        return candidate | {"search.uses"}
    if name in ("inspect_cfg", "analyze_dominance", "analyze_liveness", "analyze_value_range"):
        return {"search.conditions"}
    if name in ("inspect_dependencies", "extract_ir"):
        return candidate | {"search.uses", "search.conditions", "search.extract"}
    if name == "verify_ir":
        return candidate | {"validation.structure"}
    if name == "generate_variants":
        return candidate | {"validation.revise"}
    if name in ("run_opt", "search_llvm_source"):
        return {"validation.baseline", "validation.decision"}
    if name == "compare_cost":
        return candidate | {"validation.cost", "validation.decision"}
    return set()


class Policy:
    """A sends common instructions, B sends all, C sends fragments on observation.

    The caller owns the delivered IDs for the run. No candidate, stage or ordering
    state is kept here, so a replay with the same inputs gives the same messages.
    """

    def __init__(self, mode: str, input_kind: str = "ir"):
        if mode not in ("A", "B", "C"):
            raise ValueError("mode must be A, B, or C")
        if input_kind not in ("ir", "model"):
            raise ValueError("input_kind must be ir or model")
        self.mode = mode
        self.input_kind = input_kind
        self._texts = {key: value for key, value in _fragments().items()
                       if input_kind == "model" or not key.startswith("compile.")}

    def _select(self, ids):
        return [{"id": key, "text": value} for key, value in self._texts.items() if key in ids]

    def catalog(self) -> list[dict]:
        return self._select(self._texts)

    def initial(self) -> list[dict]:
        if self.mode == "B":
            return self.catalog()
        ids = {"common"}
        if self.mode == "C":
            ids.add("compile.entry" if self.input_kind == "model" else "search.scope")
        return self._select(ids)

    def after(self, name: str, arguments: dict, response: dict, delivered: set[str]) -> list[dict]:
        if self.mode != "C" or not isinstance(name, str):
            return []
        ids = _observed(name, arguments, response)
        if response.get("status") == "ok" and response.get("data", {}).get("candidate_version"):
            ids.update(("search.hypothesis", "validation.plan"))
        # A previous structural check may already have explained this error.
        if "validation.response" in ids and "validation." + response["status"] in delivered:
            ids.remove("validation.response")
        return self._select(ids - delivered)
