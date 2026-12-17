"""Build the LLVM-linked query executable on demand for the selected toolchain."""

import fcntl
import hashlib
import os
from pathlib import Path

from .common import ToolError


def query_binary(rt):
    if override := os.environ.get("IR_QUERY"):
        return Path(override).resolve()
    source = Path(__file__).resolve().parents[1] / "native" / "ir-query"
    config = rt.llvm_bin / "llvm-config"
    key = hashlib.sha256(str(config).encode()).hexdigest()[:12]
    build = source.parents[1] / "build" / f"ir-query-{key}"
    build.mkdir(parents=True, exist_ok=True)
    executable = build / "ir-query"

    def checked(command):
        result = rt.run(command, timeout=240)
        if result.returncode:
            raise ToolError("tool_error", (result.stderr or result.stdout)[-3000:])
        return result.stdout.strip()

    with (build / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        files = [config, *(p for p in source.iterdir() if p.is_file())]
        if executable.exists() and all(p.stat().st_mtime_ns <= executable.stat().st_mtime_ns
                                       for p in files):
            return executable
        cmake_dir = checked([config, "--cmakedir"])
        checked(["cmake", "-S", source, "-B", build, f"-DLLVM_DIR={cmake_dir}"])
        checked(["cmake", "--build", build, "--parallel", "2"])
    return executable
