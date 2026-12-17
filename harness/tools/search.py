"""Read immutable LLVM indexes and follow their real SSA operand edges."""

from collections import defaultdict

from ..common import ToolError
from ..store import new_id


def _invalid(message):
    raise ToolError("invalid_input", message)


def _page(rows, key, limit, cursor):
    if limit <= 0 or cursor < 0 or cursor > len(rows):
        _invalid("Expected a positive limit and a valid nonnegative cursor")
    end = cursor + limit
    return {key: rows[cursor:end], "total": len(rows),
            "next_cursor": end if end < len(rows) else None}


def _scope(index, scope):
    if scope is None:
        scope = {}
    if scope.keys() - {"function", "block"} or not all(
            isinstance(name, str) and name for name in scope.values()):
        _invalid("scope may specify a function and a block name")
    name = scope.get("function")
    block = scope.get("block")
    if block and not name:
        _invalid("A block needs a containing function")
    functions = [f for f in index["functions"] if not name or f["name"] == name]
    if name and not functions:
        _invalid(f"Unknown function: {name}")
    if block and not any(b["name"] == block for b in functions[0]["blocks"]):
        _invalid(f"Unknown block: {block}")
    return functions, block


def _rows(fn, block=None):
    for bb in fn["blocks"]:
        if block is None or bb["name"] == block:
            for row in bb["instructions"]:
                yield {**row, "function": fn["name"], "block": bb["name"]}


def _function(rt, ref):
    artifact, sep, local = ref.partition(":")
    if not sep:
        _invalid("Expected an artifact-scoped reference")
    function_ref = artifact + ":" + local.partition(":")[0]
    for fn in rt.index(artifact)["functions"]:
        if fn["function_ref"] == function_ref:
            return artifact, fn
    _invalid("Unknown function reference")


def _definitions(fn):
    return {r["value_ref"]: r for r in _rows(fn) if r["value_ref"]}


def _value(rt, ref):
    artifact, fn = _function(rt, ref)
    definition = next((v for v in fn["arguments"] if v["value_ref"] == ref), None)
    if definition is None:
        definition = next((r for r in _rows(fn) if r["value_ref"] == ref), None)
    if definition is None:
        _invalid("Unknown SSA value")
    return artifact, fn, definition


def read_ir(rt, artifact_id: str, function: str | None = None, block: str | None = None,
            limit: int = 200, cursor: int = 0):
    """List defined functions or read instructions by bare function and block names."""
    index = rt.index(artifact_id)
    names = {k: v for k, v in (("function", function), ("block", block)) if v is not None}
    functions, block = _scope(index, names)
    if function is None:
        summaries = [{"name": f["name"], "function_ref": f["function_ref"],
                      "signature": f["signature"],
                      "block_count": len(f["blocks"]),
                      "instruction_count": sum(len(b["instructions"]) for b in f["blocks"])}
                     for f in functions]
        return {"artifact_id": artifact_id, "target_triple": index["target_triple"],
                "data_layout": index["data_layout"], **_page(summaries, "functions", limit, cursor)}
    fn = functions[0]
    return {"artifact_id": artifact_id, "function_ref": fn["function_ref"],
            "arguments": fn["arguments"], "function": function, "signature": fn["signature"],
            **_page(list(_rows(fn, block)), "instructions", limit, cursor)}


def _consumers(rt, artifact_id, scope):
    """Scope applies to consumers. A definition may be in any block of that function."""
    functions, block = _scope(rt.index(artifact_id), scope)
    for fn in functions:
        producers = {ref: row["opcode"] for ref, row in _definitions(fn).items()}
        for row in _rows(fn, block):
            slots = defaultdict(list)
            for operand in row["operands"]:
                producer = producers.get(operand["value_ref"])
                if producer:
                    slots[producer].append(operand["operand_index"])
            yield row, slots


def search_ir(rt, artifact_id: str, opcode: str | None = None, result_type: str | None = None,
              producer_opcode: str | None = None, scope: dict | None = None,
              limit: int = 50, cursor: int = 0):
    """Match opcode, LLVM result type and direct producer opcode in a function/block scope."""
    if any(x == "" for x in (opcode, result_type, producer_opcode)):
        _invalid("Search filters must be nonempty")
    matches = []
    for row, slots in _consumers(rt, artifact_id, scope):
        if opcode and opcode != row["opcode"]:
            continue
        if result_type and result_type != row["result_type"]:
            continue
        if producer_opcode and producer_opcode not in slots:
            continue
        matches.append({**row, "matched_operand_indices": slots.get(producer_opcode, [])})
    return _page(matches, "matches", limit, cursor)


def analyze_patterns(rt, artifact_id: str, scope: dict | None = None,
                     limit: int = 50, cursor: int = 0):
    """Count direct opcode pairs once per consumer, retaining sample instruction references."""
    counts = {}
    for row, slots in _consumers(rt, artifact_id, scope):
        for producer in slots:
            key = (producer, row["opcode"])
            entry = counts.setdefault(key, {"count": 0, "functions": set(), "examples": []})
            entry["count"] += 1
            entry["functions"].add(row["function"])
            if len(entry["examples"]) < 3:
                entry["examples"].append({k: row[k] for k in
                                          ("function", "block", "instruction_ref", "text")})
    rows = [{"producer_opcode": p, "opcode": c, "count": info["count"],
             "function_count": len(info["functions"]), "examples": info["examples"]}
            for (p, c), info in counts.items()]
    rows.sort(key=lambda item: (-item["count"], item["producer_opcode"], item["opcode"]))
    return _page(rows, "patterns", limit, cursor)


def _uses(fn):
    for row in _rows(fn):
        for op in row["operands"]:
            if op["value_ref"]:
                yield {**op, "instruction_ref": row["instruction_ref"],
                       "block": row["block"], "text": row["text"]}


def inspect_value(rt, value_ref: str, limit: int = 100, cursor: int = 0):
    """Follow a local SSA value to its definition and each use, including phi edges."""
    _, fn, definition = _value(rt, value_ref)
    uses = [u for u in _uses(fn) if u["value_ref"] == value_ref]
    return {"function_ref": fn["function_ref"], "definition": definition,
            "operands": definition.get("operands", []), "use_count": len(uses),
            **_page(uses, "uses", limit, cursor)}


def inspect_cfg(rt, function_ref: str, block: str | None = None):
    """Inspect a function's branch conditions, successor order and incoming phi values."""
    _, fn = _function(rt, function_ref)
    if function_ref != fn["function_ref"]:
        _invalid("Expected a function_ref")
    blocks = [{k: v for k, v in b.items() if k != "instructions"}
              for b in fn["blocks"] if block is None or b["name"] == block]
    if not blocks:
        _invalid("Unknown block")
    return {"function_ref": function_ref, "blocks": blocks}


def _point(fn, point):
    blocks = {bb["name"]: bb for bb in fn["blocks"]}
    if len(point) == 1:
        kind, loc = next(iter(point.items()))
        if kind == "edge" and isinstance(loc, list) and len(loc) == 2:
            if (all(isinstance(b, str) for b in loc) and loc[0] in blocks
                    and loc[1] in blocks[loc[0]]["successors"]):
                return blocks, loc[1], 0
        if kind in ("before", "after"):
            for name, bb in blocks.items():
                for pos, row in enumerate(bb["instructions"]):
                    if row["instruction_ref"] == loc:
                        return blocks, name, pos + int(kind == "after")
    _invalid("Expected before/after an instruction or an existing edge in this function")


def _analyze(rt, op, value_ref, point, **params):
    artifact, fn, _ = _value(rt, value_ref)
    _point(fn, point)
    try:
        data = rt.query(artifact, op, value_ref=value_ref, point=point, **params)
    except ToolError as exc:
        exc.data.update(value_ref=value_ref, point=point)
        raise
    return {**data, "value_ref": value_ref, "point": point}


def analyze_dominance(rt, value_ref: str, point: dict):
    """Check availability before or after an instruction or on a specific incoming edge."""
    return _analyze(rt, "dominance", value_ref, point)


def analyze_value_range(rt, value_ref: str, point: dict, signed: bool):
    """Ask LLVM for inclusive integer bounds at a program point using the requested signedness."""
    return _analyze(rt, "range", value_ref, point, signed=signed)


def analyze_liveness(rt, value_ref: str, point: dict):
    """Find reachable uses of this SSA instance before its next dynamic definition."""
    _, fn, _ = _value(rt, value_ref)
    blocks, start, offset = _point(fn, point)
    on_edge, at_instruction = defaultdict(list), defaultdict(list)
    for use in _uses(fn):
        if use["value_ref"] != value_ref:
            continue
        if "edge" in use:
            on_edge[tuple(use["edge"])].append(use)
        else:
            at_instruction[use["instruction_ref"]].append(use)

    # Traverse only until a redefinition. Phi inputs are consumed on the
    # traversed edge, before definitions in the successor. A visited block
    # offset suffices even for backedges into the starting block.
    found = {}
    def collect(uses):
        for use in uses:
            found[use["instruction_ref"], use["operand_index"]] = use

    if "edge" in point:
        collect(on_edge[tuple(point["edge"])])
    work = [(start, offset)]
    visited = set()
    while work:
        name, first = work.pop()
        if (name, first) in visited:
            continue
        visited.add((name, first))
        block = blocks[name]
        for row in block["instructions"][first:]:
            collect(at_instruction[row["instruction_ref"]])
            if row["value_ref"] == value_ref:
                break
        else:
            for succ in block["successors"]:
                collect(on_edge[name, succ])
                work.append((succ, 0))
    return {"live": bool(found), "uses": list(found.values()), "point": point, "value_ref": value_ref}


def _guards(fn, destination):
    """Report only binary branch edges whose removal makes the root unreachable."""
    blocks = {b["name"]: b for b in fn["blocks"]}
    start = fn["blocks"][0]["name"]

    def reachable(exclude=None):
        work, seen = [start], set()
        while work:
            node = work.pop()
            if node == destination:
                return True
            if node not in seen:
                seen.add(node)
                work.extend(s for s in blocks[node]["successors"] if (node, s) != exclude)
        return False

    if destination == start or not reachable():
        return
    for name, block in blocks.items():
        successors = block["successors"]
        if (block["condition_ref"] and block["instructions"][-1]["opcode"] == "br"
                and len(set(successors)) == 2):
            for i, succ in enumerate(successors):
                if not reachable((name, succ)):
                    yield {"condition_ref": block["condition_ref"], "edge": [name, succ],
                           "truth": i == 0}


def inspect_dependencies(rt, root: str, instructions: list[str]):
    """Describe live inputs, uses outside a proposed slice and branch guards on its root."""
    _, fn, definition = _value(rt, root)
    selected = set(instructions)
    rows = [r for r in _rows(fn) if r["instruction_ref"] in selected]
    if (len(rows) != len(instructions) or len(selected) != len(instructions)
            or definition.get("instruction_ref") not in selected):
        _invalid("Select distinct instructions from the root function, including the root")
    values = {r["value_ref"] for r in rows if r["value_ref"]}
    inputs = {}
    for row in rows:
        for operand in row["operands"]:
            ref = operand["value_ref"]
            if ref and ref not in values:
                inputs[ref] = {"value_ref": ref, "name": operand["name"]}
    outside = [u for u in _uses(fn)
               if u["value_ref"] in values and u["instruction_ref"] not in selected]
    return {"inputs": list(inputs.values()), "outside_uses": outside,
            "conditions": list(_guards(fn, definition["block"]))}


def extract_ir(rt, root: str, instructions: list[str]):
    """Clone a pure integer slice, preserving source references and external dependencies."""
    dependencies = inspect_dependencies(rt, root, instructions)
    source = root.partition(":")[0]
    key = new_id("ir")
    data = rt.query(source, "extract", root=root, instructions=instructions, new_id=key)
    rt.register_ir(data["ir"], artifact_id=key, stage="extracted", parent_artifact_id=source,
                   root=root, instructions=instructions, value_map=data["value_map"],
                   dependencies=dependencies)
    return {**data, "artifact_id": key, "parent_artifact_id": source, "dependencies": dependencies}
