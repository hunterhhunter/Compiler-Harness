"""IREE LLVM CPU adapter for textual and bytecode MLIR inputs."""

import os
import re
from pathlib import Path

from harness.common import ToolError


# Only inspect canonical MLIR printed by IREE's input phase. Restrict matching to
# public functions directly inside the module, not functions in nested regions.
_PUBLIC = re.compile(r'^  util\.func public @("(?:[^"\\]|\\.)*"|[\w.$-]+)\(')


class IREECompiler:
    def __init__(self, run, directory):
        self.run = run
        self.directory = directory
        self.executable = os.environ.get("IREE_COMPILE") or "iree-compile"
        self.flags = ["--iree-hal-target-backends=llvm-cpu", "--iree-llvmcpu-target-cpu=generic",
                      "--iree-hal-link-executables=false"]
        self.lowered = directory / "input.mlir"

    def _invoke(self, args):
        result = self.run([self.executable, *args])
        if result.returncode:
            raise ToolError("tool_error", result.stderr.strip() or "IREE compilation failed",
                            returncode=result.returncode)
        return result.stdout

    def inspect(self, model):
        if Path(model).suffix.lower() not in {".mlir", ".mlirbc"}:
            return {"supported": False}
        self._invoke([model, *self.flags, "--compile-to=input", "-o", self.lowered])
        with self.lowered.open(encoding="utf-8") as ir:
            entries = [m[1].strip('"') for line in ir if (m := _PUBLIC.match(line))]
        if not entries:
            raise ToolError("unsupported", "No public util.func entry in the IREE input phase")
        return {"supported": True, "entries": entries, "requires_inputs": False}

    def compile(self, model, entry, inputs, output_dir):
        if inputs:
            raise ToolError("unsupported", "IREE reads tensor signatures from MLIR")
        # Preserving definitions lets the selected export call a different
        # function that also happened to be public in the original module.
        selected = self.directory / "selected.mlir"
        with self.lowered.open(encoding="utf-8") as ir, selected.open("w", encoding="utf-8") as out:
            for line in ir:
                match = _PUBLIC.match(line)
                if match and match[1].strip('"') != entry:
                    line = line.replace("util.func public", "util.func private", 1)
                out.write(line)
        version = self._invoke(["--version"])
        self._invoke([selected, *self.flags, "--compile-from=input",
                      f"--iree-hal-dump-executable-intermediates-to={output_dir}",
                      "-o", output_dir / "model.vmfb"])

        artifacts = []
        target = None
        for stage in ("codegen", "linked", "optimized"):
            for path in sorted(output_dir.glob(f"*.{stage}.ll")):
                if target is None:
                    with path.open(encoding="utf-8") as ir:
                        for line in ir:
                            if line.startswith("target triple = "):
                                target = line.split('"')[1]
                                break
                artifacts.append({"path": str(path), "entry": entry, "scope": "kernel",
                                  "kernel": path.name.removesuffix(f".{stage}.ll"),
                                  "stage": stage})
        return {
            "compiler_version": version.strip(),
            "target": target,
            "compiler_flags": self.flags,
            # --version reports an LLVM version, not necessarily its revision.
            # The .optimized suffix alone also cannot establish default<O3>.
            "llvm_revision": None,
            "llvm_pipeline": None,
            "artifacts": artifacts,
        }
