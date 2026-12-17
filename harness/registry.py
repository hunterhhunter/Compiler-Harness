"""Expose the same signatures to JSON callers and the Python dispatcher."""

import inspect
import types
import typing
from functools import lru_cache
from importlib import import_module

from .common import ToolError


_GROUPS = {
    "compile": ("compile_model", "list_ir_artifacts"),
    "search": ("read_ir", "search_ir", "analyze_patterns", "inspect_value", "inspect_cfg",
               "analyze_dominance", "analyze_liveness", "analyze_value_range",
               "inspect_dependencies", "extract_ir"),
    "validation": ("verify_ir", "verify_transform", "generate_variants"),
    "baseline": ("run_opt", "search_llvm_source", "compare_cost"),
}
TOOLS = {name: module for module, names in _GROUPS.items() for name in names}

_TYPES = {str: "string", int: "integer", bool: "boolean", list: "array",
          dict: "object", type(None): "null"}

_IR_INPUT = "LLVM IR text or {artifact_id, function?}. Use a bare function name."
_HINTS = {
    "source": _IR_INPUT,
    "target": _IR_INPUT,
    "ir": _IR_INPUT,
    "scope": "Optional {function, block?} using names from read_ir.",
    "point": "One of {before: instruction_ref}, {after: instruction_ref}, {edge: [from, to]}.",
    "root": "The value_ref of the last result. Include its definition in instructions.",
    "instructions": "Distinct instruction_ref values from the same function.",
    "conditions": "Integer constraints, e.g. [{argument: 'x', predicate: 'ult', constant: 128}].",
    "changes": "One edit object per variant. Keys: bit_width, constants, source_flags, "
               "target_flags, conditions. Constants map old decimal strings to integers.",
    "target_config": "Use {triple, cpu, features?}, e.g. x86_64-unknown-linux-gnu and haswell.",
    "passes": "LLVM pass pipeline, e.g. default<O3> or instcombine.",
    "cursor": "Use next_cursor from the previous page of the same query.",
}


def _schema(annotation):
    base = typing.get_origin(annotation)
    args = typing.get_args(annotation)
    if base in (typing.Union, types.UnionType):
        return {"anyOf": [_schema(option) for option in args]}
    schema = {"type": _TYPES[base or annotation]}
    if base is list:
        schema["items"] = _schema(args[0])
    return schema


def _matches(value, schema):
    if "anyOf" in schema:
        return any(_matches(value, option) for option in schema["anyOf"])
    if _TYPES.get(type(value)) != schema["type"]:
        return False
    return "items" not in schema or all(_matches(item, schema["items"]) for item in value)


@lru_cache(maxsize=len(TOOLS))
def resolve(name):
    if name not in TOOLS:
        raise ToolError("invalid_input", f"Unknown tool: {name}")
    module = import_module(f".tools.{TOOLS[name]}", package=__package__)
    function = getattr(module, name)
    signature = inspect.signature(function)
    hints = typing.get_type_hints(function)
    fields = list(signature.parameters.values())[1:]  # the runtime is injected
    schema = {
        "type": "object",
        "properties": {p.name: _schema(hints[p.name]) for p in fields},
        "required": [p.name for p in fields if p.default is inspect.Parameter.empty],
        "additionalProperties": False,
    }
    for field, value in schema["properties"].items():
        if field in _HINTS:
            value["description"] = _HINTS[field]
        if field == "scope" and name == "search_llvm_source":
            value["description"] = "A path relative to the LLVM Git checkout."
    return function, {"name": name, "description": inspect.getdoc(function), "input_schema": schema}


def bind(name, arguments):
    if not isinstance(name, str) or not isinstance(arguments, dict):
        raise ToolError("invalid_input", "Use a tool name and an arguments object")
    function, spec = resolve(name)
    schema = spec["input_schema"]
    missing = set(schema["required"]) - arguments.keys()
    unknown = arguments.keys() - schema["properties"].keys()
    if missing or unknown:
        raise ToolError("invalid_input", f"Missing {sorted(missing)}, unknown {sorted(unknown)}")
    for field, value in arguments.items():
        if not _matches(value, schema["properties"][field]):
            raise ToolError("invalid_input", f"Invalid type for {field}")
    return function
