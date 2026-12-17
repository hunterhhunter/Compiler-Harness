"""Agent-visible compile contracts with a recording adapter, no model SDK.

The private adapter protocol under test is inspect(model) followed, only if
the request is complete, by compile(model, entry, inputs, output_dir).
The adapter supplies files and provenance. The real harness must select the
entry, classify the pipeline, register builds and implement every lookup.
"""

import hashlib
from pathlib import Path

from tests.support import HarnessCase, fixture, opt_path


class RecordingCompiler:
    entries = ("decode",)
    requires_inputs = False
    pipeline = "default<O3>"
    failure = None

    def __init__(self):
        self.calls = []

    def inspect(self, model):
        return {
            "supported": Path(model).suffix == ".fixture",
            "entries": list(self.entries),
            "requires_inputs": self.requires_inputs,
        }

    def compile(self, model, entry, inputs, output_dir):
        self.calls.append((Path(model), entry, inputs))
        if self.failure:
            raise self.failure
        directory = Path(output_dir)
        directory.mkdir(parents=True, exist_ok=True)
        constant = Path(model).read_bytes()[0]
        artifacts = []
        # One invocation can produce several kernels and an unmapped module.
        for name, scope, mapped_entry in (
            ("first", "kernel", entry),
            ("second", "kernel", entry),
            ("shared", "module", None),
        ):
            path = directory / (name + ".optimized.ll")
            path.write_text(
                f"define i32 @{name}(i32 %x) {{\n"
                f"  %v = add i32 %x, {constant}\n  ret i32 %v\n}}\n",
                encoding="utf-8",
            )
            artifacts.append({
                "path": str(path), "functions": [name], "scope": scope,
                "entry": mapped_entry, "stage": "optimized",
            })
        return {
            "compiler_version": "fixture-2",
            "llvm_revision": "4d1df2b8",
            "target": "x86_64-unknown-linux-gnu",
            "codegen_opt_level": "O3",
            "llvm_pipeline": self.pipeline,
            "artifacts": artifacts,
        }


class LinkedCompiler(RecordingCompiler):
    """Emit a genuine pre-optimization module with a known O3 fold."""

    pipeline = None

    def compile(self, model, entry, inputs, output_dir):
        output = super().compile(model, entry, inputs, output_dir)
        path = Path(output_dir) / "shift.linked.ll"
        path.write_text(fixture("shift.ll").split("\n\n")[0], encoding="utf-8")
        output["artifacts"] = [{
            "path": str(path), "functions": ["src"], "scope": "kernel",
            "entry": entry, "stage": "linked",
        }]
        return output


class CompileTests(HarnessCase):
    def setUp(self):
        super().setUp()
        self.model = self.root / "two kernels.fixture"
        self.model.write_bytes(b"A model")
        self.compiler = RecordingCompiler()
        self.new_runtime(compilers={"fixture": self.compiler})

    def build(self, *, expected="ok", **kwargs):
        return self.call("compile_model", model=str(self.model),
                         compiler="fixture", expected=expected, **kwargs)

    def listing(self, build_id, **kwargs):
        return self.call("list_ir_artifacts", build_id=build_id, **kwargs)["artifacts"]

    def test_compile_model_records_actual_identity_and_middle_end(self):
        data = self.build()
        self.assertEqual(self.compiler.calls, [(self.model, "decode", None)])
        self.assertIsInstance(data["build_id"], str)
        self.assertTrue(data["build_id"])
        self.assertEqual(data["entry"], "decode")
        self.assertEqual(data["model_sha256"], hashlib.sha256(b"A model").hexdigest())
        self.assertEqual(data["compiler_version"], "fixture-2")
        self.assertEqual(data["llvm_revision"], "4d1df2b8")
        self.assertEqual(data["target"], "x86_64-unknown-linux-gnu")
        self.assertEqual(data["llvm_pipeline"], "default<O3>")
        self.assertEqual(data["o3_source"], "native")
        ids = data["artifact_ids"]
        self.assertEqual(len(ids), 3)
        self.assertEqual(len(set(ids)), 3)
        self.assertTrue(all(isinstance(i, str) and i for i in ids))

    def test_compile_model_ambiguous_entry_waits_for_agent_choice(self):
        self.compiler.entries = ("encode", "decode")
        options = self.build(expected="needs_input")
        self.assertCountEqual(options["entries"], ["encode", "decode"])
        self.assertFalse(options.get("build_id"))
        self.assertEqual(self.compiler.calls, [])
        self.build(entry="missing", expected="invalid_input")
        self.assertEqual(self.compiler.calls, [])
        data = self.build(entry="encode")
        self.assertEqual(data["entry"], "encode")
        self.assertEqual(self.compiler.calls, [(self.model, "encode", None)])

    def test_compile_model_required_tensor_metadata_reaches_compiler(self):
        self.compiler.requires_inputs = True
        self.build(expected="needs_input")
        self.assertEqual(self.compiler.calls, [])
        self.build(inputs={"x": {"shape": [1, 32], "dtype": "i32"}})
        self.assertEqual(self.compiler.calls, [
            (self.model, "decode", {"x": {"shape": [1, 32], "dtype": "i32"}})
        ])

    def test_compile_model_invokes_only_the_selected_adapter(self):
        other = RecordingCompiler()
        other.entries = ("forward",)
        self.new_runtime(compilers={"fixture": self.compiler, "second": other})
        data = self.call("compile_model", compiler="second", model=str(self.model))
        self.assertEqual(self.compiler.calls, [])
        self.assertEqual(other.calls, [(self.model, "forward", None)])
        self.assertEqual(data["entry"], "forward")

    def test_compile_model_distinguishes_invalid_request_and_unsupported_format(self):
        unsupported = self.model.with_suffix(".other")
        unsupported.write_bytes(b"A model")
        for compiler, model, options, status in (
            ("unregistered", self.model, {}, "unsupported"),
            ("fixture", self.model, {"opt_level": "O0"}, "invalid_input"),
            ("fixture", unsupported, {}, "unsupported"),
            ("fixture", self.root / "absent.fixture", {}, "invalid_input"),
        ):
            with self.subTest(compiler=compiler, model=model, options=options):
                self.call("compile_model", compiler=compiler, model=str(model),
                          expected=status, **options)
        self.assertEqual(self.compiler.calls, [])

    def test_compile_model_codegen_o3_and_file_suffix_do_not_certify_middle_end(self):
        # There is no pre-optimization IR to replay through a separate opt.
        for pipeline in (None, "default<O2>"):
            with self.subTest(pipeline=pipeline):
                self.compiler.pipeline = pipeline
                self.model.write_bytes(str(pipeline).encode())
                data = self.build(expected="inconclusive")
                self.assertEqual(data["llvm_pipeline"], pipeline)
                self.assertEqual(data["o3_source"], "unconfirmed")

    def test_compile_model_failed_process_never_returns_a_successful_build(self):
        self.compiler.failure = OSError("fixture compiler unavailable")
        response = self.invoke("compile_model", {
            "model": str(self.model), "compiler": "fixture",
        }, expected="tool_error")
        self.assertIn("fixture compiler unavailable", str(response["diagnostics"]))
        self.assertFalse(response["data"].get("build_id"))
        self.assertFalse(response["data"].get("artifact_ids"))

    def test_compile_model_separate_o3_replay_keeps_linked_input_and_provenance(self):
        self.new_runtime(compilers={"fixture": LinkedCompiler()},
                         llvm_bin=opt_path().parent, revision="replay-llvm")
        data = self.build()
        self.assertEqual(data["o3_source"], "replay")
        rows = self.listing(data["build_id"])
        self.assertEqual(len(rows), 2)
        linked, = [row for row in rows if row["stage"] == "linked"]
        replay, = [row for row in rows if row["stage"] == "optimized"]
        self.assertNotEqual(linked["artifact_id"], replay["artifact_id"])
        self.assertEqual(replay["parent_artifact_id"], linked["artifact_id"])
        self.assertEqual(replay["llvm_revision"], "replay-llvm")
        self.assertEqual(replay["llvm_pipeline"], "default<O3>")
        self.assertIn("lshr i8", Path(linked["path"]).read_text())
        self.assertIn("and i8 %x, 127", Path(replay["path"]).read_text())

    def test_list_ir_artifacts_preserves_all_paths_names_scopes_and_ids(self):
        build = self.build()
        rows = self.listing(build["build_id"])
        self.assertCountEqual([row["artifact_id"] for row in rows], build["artifact_ids"])
        self.assertEqual(len({row["path"] for row in rows}), 3)
        self.assertCountEqual(
            [(row["functions"], row["scope"], row["entry"]) for row in rows],
            [(["first"], "kernel", "decode"), (["second"], "kernel", "decode"),
             (["shared"], "module", None)],
        )
        for row in rows:
            path = Path(row["path"])
            self.assertEqual(row["stage"], "optimized")
            self.assertEqual(path.suffix, ".ll")
            self.assertIn(f"@{row['functions'][0]}(", path.read_text(encoding="utf-8"))

    def test_list_ir_artifacts_ids_open_the_corresponding_functions_in_read_ir(self):
        rows = self.listing(self.build()["build_id"])
        self.assertEqual(len(rows), 3)
        for row in rows:
            function = row["functions"][0]
            with self.subTest(function=function):
                instructions = self.instructions(row["artifact_id"], function)
                self.assertEqual(instructions["%v"]["opcode"], "add")

    def test_list_ir_artifacts_filters_stored_rows_without_recompiling(self):
        build_id = self.build()["build_id"]
        before = self.listing(build_id)
        self.compiler.failure = AssertionError("listing invoked compiler")
        self.model.unlink()
        kernels = self.listing(build_id, entry="decode")
        self.assertEqual(len(kernels), 2)
        self.assertCountEqual(kernels, [r for r in before if r["entry"] == "decode"])
        self.assertEqual(self.listing(build_id, entry="encode"), [])
        self.assertCountEqual(self.listing(build_id), before)
        self.assertEqual(len(self.compiler.calls), 1)

    def test_list_ir_artifacts_rejects_unknown_build_and_artifact_id(self):
        artifact_id = self.build()["artifact_ids"][0]
        for invalid_id in ("nonexistent", artifact_id):
            with self.subTest(build_id=invalid_id):
                self.call("list_ir_artifacts", build_id=invalid_id, expected="invalid_input")
        self.assertEqual(len(self.compiler.calls), 1)

    def test_list_ir_artifacts_same_path_new_input_preserves_both_builds(self):
        original = self.build()
        rows = self.listing(original["build_id"])
        snapshots = {r["artifact_id"]: Path(r["path"]).read_bytes() for r in rows}
        self.model.write_bytes(b"B model")
        changed = self.build()
        self.assertNotEqual(original["build_id"], changed["build_id"])
        self.assertNotEqual(original["model_sha256"], changed["model_sha256"])
        self.assertTrue(set(snapshots).isdisjoint(changed["artifact_ids"]))
        changed_rows = self.listing(changed["build_id"])
        self.assertEqual(len(changed_rows), 3)
        self.assertCountEqual([r["artifact_id"] for r in changed_rows], changed["artifact_ids"])
        for row in changed_rows:
            self.assertIn(b"add i32 %x, 66", Path(row["path"]).read_bytes())
        old_rows = self.listing(original["build_id"])
        self.assertCountEqual(old_rows, rows)
        for row in old_rows:
            self.assertEqual(Path(row["path"]).read_bytes(), snapshots[row["artifact_id"]])
