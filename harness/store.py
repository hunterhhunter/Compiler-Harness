"""Persistent run-local records. References never resolve user-supplied paths."""

import hashlib
import json
import re
import uuid
from pathlib import Path

from .common import ToolError


def new_id(prefix):
    return f"{prefix}-{uuid.uuid4().hex}"


def encode(value):
    return json.dumps(value, allow_nan=False, ensure_ascii=False, sort_keys=True)


class Store:
    def __init__(self, root):
        self.root = Path(root).resolve()
        for directory in ("artifacts", "builds", "candidates", "logs"):
            (self.root / directory).mkdir(parents=True, exist_ok=True)

    def append(self, filename, record):
        with (self.root / filename).open("a", encoding="utf-8") as stream:
            stream.write(encode(record) + "\n")

    def _read(self, directory, key, prefix):
        if not isinstance(key, str) or not re.fullmatch(prefix + r"-[0-9a-f]{32}", key):
            raise ToolError("invalid_input", f"Invalid {prefix} reference: {key}")
        try:
            return json.loads((self.root / directory / f"{key}.json").read_text("utf-8"))
        except FileNotFoundError:
            raise ToolError("invalid_input", f"Unknown {prefix} reference: {key}") from None

    def save_ir(self, ir, *, artifact_id=None, **metadata):
        if not isinstance(ir, (str, bytes)):
            raise ToolError("invalid_input", "Expected LLVM text or bitcode bytes")
        raw = ir.encode("utf-8") if isinstance(ir, str) else ir
        binary = raw.startswith((b"BC\xc0\xde", b"\xde\xc0\x17\x0b"))
        key = artifact_id or new_id("ir")
        if not re.fullmatch(r"ir-[0-9a-f]{32}", key):
            raise ToolError("invalid_input", "Invalid artifact ID")
        path = self.root / "artifacts" / (key + (".bc" if binary else ".ll"))
        record = {**metadata, "artifact_id": key, "path": str(path),
                  "sha256": hashlib.sha256(raw).hexdigest(), "format": path.suffix[1:]}
        data = encode(record)
        with path.open("xb") as stream:
            stream.write(raw)
        path.with_suffix(".json").write_text(data, encoding="utf-8")
        return key

    def artifact(self, key):
        return self._read("artifacts", key, "ir")

    def path(self, key):
        info = self.artifact(key)
        path = self.root / "artifacts" / (key + (".bc" if info["format"] == "bc" else ".ll"))
        if hashlib.sha256(path.read_bytes()).hexdigest() != info["sha256"]:
            raise ToolError("tool_error", f"Artifact changed on disk: {key}")
        return path

    def save_build(self, data):
        key = new_id("build")
        (self.root / "builds" / f"{key}.json").write_text(
            encode({**data, "build_id": key}), encoding="utf-8")
        return key

    def build(self, key):
        return self._read("builds", key, "build")

    def save_candidate(self, data, parent=None):
        if parent is not None:
            self.candidate(parent)
        record = {**data, "parent": parent}
        digest = hashlib.sha256(encode(record).encode("utf-8")).hexdigest()
        key = f"candidate-{digest[:32]}"
        record["candidate_version"] = key
        path = self.root / "candidates" / f"{key}.json"
        if not path.exists():
            path.write_text(encode(record), encoding="utf-8")
        return key

    def candidate(self, key):
        return self._read("candidates", key, "candidate")
