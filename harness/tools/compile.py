"""Compile models through interchangeable adapters and persist the IR inventory."""

import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory

from harness.adapters.iree import IREECompiler
from harness.common import Result, ToolError


O3 = "default<O3>"


def default_compilers():
    """An adapter may be an instance or a class constructed per invocation."""
    return {"iree": IREECompiler}


def _model_hash(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _select_entry(info, entry, inputs):
    if not info["supported"]:
        raise ToolError("unsupported", "This compiler does not support the model format")
    entries = info["entries"]
    if entry is None:
        if len(entries) > 1:
            raise ToolError("needs_input", "Choose an entry point", entries=entries)
        entry = entries[0] if entries else None
    elif entry not in entries:
        raise ToolError("invalid_input", "Unknown model entry point", entries=entries)
    if info.get("requires_inputs") and not inputs:
        raise ToolError("needs_input", "Supply tensor shapes and dtypes", entry=entry)
    return entry


def _describe(rt, artifact_id, metadata):
    record = rt.store.artifact(artifact_id)
    row = {**metadata, "artifact_id": artifact_id, "path": record["path"],
           "sha256": record["sha256"]}
    if "functions" not in row:
        row["functions"] = rt.query(artifact_id, "functions")["functions"]
    return row


def _collect(rt, artifacts, build):
    rows = []
    stages = {}
    for item in artifacts:
        path = Path(item["path"])
        if not path.is_file() or not path.stat().st_size:
            raise ToolError("tool_error", f"Missing or empty compiler output: {path.name}")
        fields = {k: v for k, v in item.items() if k != "path"}
        fields.setdefault("entry", None)
        fields.setdefault("target", build.get("target"))
        fields.setdefault("llvm_revision", build.get("llvm_revision"))
        fields["llvm_pipeline"] = (build.get("llvm_pipeline")
                                   if item["stage"] == "optimized" else None)
        fields["o3_source"] = "native" if fields["llvm_pipeline"] == O3 else "unconfirmed"
        # Connect consecutive dumps only when the adapter identified their
        # common kernel. Unknown entry relationships remain unknown.
        kernel = fields.get("kernel")
        previous = {"linked": "codegen", "optimized": "linked"}.get(item["stage"])
        if kernel and (kernel, previous) in stages:
            fields.setdefault("parent_artifact_id", stages[kernel, previous])
        fields.update(compiler=build["compiler"], model_sha256=build["model_sha256"])
        artifact_id = rt.register_ir(path.read_bytes(), **fields)
        stages[kernel, item["stage"]] = artifact_id
        rows.append(_describe(rt, artifact_id, fields))
    return rows


def _replay(rt, linked):
    from harness.tools.baseline import optimize

    result = optimize(rt, {"artifact_id": linked["artifact_id"]}, O3)
    inherited = ("scope", "kernel", "entry", "target", "model_sha256", "compiler")
    metadata = {key: linked[key] for key in inherited if key in linked}
    metadata.update(stage="optimized", llvm_revision=result["revision"], llvm_pipeline=O3,
                    parent_artifact_id=linked["artifact_id"], o3_source="replay",
                    argv=result["argv"])
    return _describe(rt, result["artifact_id"], metadata)


def compile_model(rt, model: str, compiler: str, entry: str | None = None,
                  inputs: dict | None = None):
    """Compile a model, preserving native IR and separately replayed LLVM O3 results."""
    adapter = rt.compilers.get(compiler)
    if adapter is None:
        raise ToolError("unsupported", "Unknown compiler", compilers=sorted(rt.compilers))
    if "\x00" in model:
        raise ToolError("invalid_input", "Invalid model file name")
    path = Path(model).expanduser().resolve()
    if not path.is_file() or not path.stat().st_size:
        raise ToolError("invalid_input", "Model must be a nonempty file")
    with TemporaryDirectory(dir=rt.root, prefix="compile-") as tmp:
        directory = Path(tmp)
        if isinstance(adapter, type):
            adapter = adapter(rt.run, directory)
        model_hash = _model_hash(path)
        entry = _select_entry(adapter.inspect(path), entry, inputs)
        output = adapter.compile(path, entry, inputs, directory)
        build = {k: v for k, v in output.items() if k != "artifacts"}
        build.update(compiler=compiler, model=str(path), model_sha256=model_hash,
                     entry=entry, inputs=inputs)
        rows = _collect(rt, output["artifacts"], build)

    if not rows:
        raise ToolError("inconclusive", "Compiler emitted no LLVM IR", **build)
    if not any(row["o3_source"] == "native" for row in rows):
        # Replay only the IR immediately before LLVM middle-end optimization.
        # Running O3 on the compiler's already optimized output would change the baseline.
        linked = [row for row in rows if row["stage"] == "linked"]
        rows.extend(_replay(rt, row) for row in linked)

    confirmed = [row for row in rows if row["o3_source"] in {"native", "replay"}]
    build["o3_source"] = confirmed[0]["o3_source"] if confirmed else "unconfirmed"
    if build["o3_source"] == "replay":
        build["native_llvm_revision"] = build.get("llvm_revision")
        build["native_llvm_pipeline"] = build.get("llvm_pipeline")
        build.update(llvm_revision=rt.revision, llvm_pipeline=O3)
    build["artifact_ids"] = [row["artifact_id"] for row in rows]
    build["o3_artifact_ids"] = [row["artifact_id"] for row in confirmed]
    build["build_id"] = rt.store.save_build({**build, "artifacts": rows})
    if not confirmed:
        return Result("inconclusive", build, ["No confirmed LLVM O3 output or linked IR to replay"])
    return build


def list_ir_artifacts(rt, build_id: str, entry: str | None = None):
    """List saved IR by build and optional entry, including extraction stage and O3 source."""
    rows = rt.store.build(build_id)["artifacts"]
    if entry is not None:
        rows = [row for row in rows if row["entry"] == entry]
    return {"build_id": build_id, "artifacts": rows, "total": len(rows)}
