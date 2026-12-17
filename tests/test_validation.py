"""Stage 3 contracts. Only the external solver process is simulated here."""

import subprocess
from pathlib import Path

from tests.support import HarnessCase, fixture, opt_path
from tests.test_validation_oracle import (
    BAD_DOMINANCE, MALFORMED, ORIGINAL, REPLACEMENT, X86, static_cost,
)


SHIFT, IDENTITY = fixture("shift.ll").split("\n\n")
MASK = IDENTITY.replace("ret i8 %x", "%m = and i8 %x, 127\n  ret i8 %m")
LOW_HALF = [{"predicate": "ult", "argument": "x", "constant": 128}]
# Synthetic solver transcripts. These exercise response handling, never proof.
# See https://github.com/AliveToolkit/alive2/blob/master/llvm_util/compare.cpp
SUCCESS = "Transformation seems to be correct!"
MISMATCH = """Transformation doesn't verify!

ERROR: Value mismatch

Example:
i8 %x = #x81 (129, -127)

Source:
i8 %a = #x02 (2)
i8 %b = #x01 (1)

Target:

Source value: #x01 (1)
Target value: #x81 (129, -127)
"""


class VerifyIR(HarnessCase):
    def test_valid_phi_and_multiple_functions_are_well_formed(self):
        self.call("verify_ir", ir=fixture("branch.ll"))
        self.call("verify_ir", ir=fixture("shift.ll"))

    def test_undefined_local_reports_parse_location(self):
        result = self.invoke("verify_ir", {"ir": MALFORMED}, expected="invalid_ir")
        self.assertEqual(result["data"]["reason"], "parse")
        self.assertEqual(result["data"]["line"], 2)
        self.assertIn("%nope", str(result["diagnostics"]))

    def test_dominance_is_structural_failure(self):
        result = self.invoke("verify_ir", {"ir": BAD_DOMINANCE}, expected="invalid_ir")
        self.assertEqual(result["data"]["reason"], "verify")
        self.assertIn("%d", str(result["diagnostics"]))


class TransformContract(HarnessCase):
    def solver(self, message=SUCCESS, *, exit_code=0, delay=0):
        """Record the actual submitted IR, including when a tool should not run."""
        executable = self.root / "test alive-tv"
        first_run = not executable.exists()
        self.submission = self.root / "submitted.ll"
        executable.write_text(f"""#!/usr/bin/env python3
import sys, time
from pathlib import Path
if '--version' in sys.argv:
    print('test-alive-tv 1')
    sys.exit(0)
path, = [Path(a) for a in sys.argv[1:] if Path(a).is_file()]
Path({str(self.submission)!r}).write_bytes(path.read_bytes())
time.sleep({delay!r})
print({message!r})
sys.exit({exit_code})
""")
        executable.chmod(0o700)
        if first_run:
            self.new_runtime(alive_tv=executable, timeout_s=0.5 if delay else 10)

    def check(self, target=MASK, expected="verified", **kwargs):
        return self.call("verify_transform", expected=expected, source=SHIFT,
                         target=target, **kwargs)

    def test_preflight_identifies_bad_side_and_never_launches_solver(self):
        self.solver()
        for source, target, side in (
            (MALFORMED, MASK, "source"),
            (SHIFT, BAD_DOMINANCE, "target"),
            (SHIFT, IDENTITY.replace("i8", "i16"), "signature"),
        ):
            with self.subTest(side=side):
                data = self.call("verify_transform", expected="invalid_ir",
                                 source=source, target=target)
                self.assertEqual(data["side"], side)
                self.assertFalse(self.submission.exists())

    def test_counterexample_is_decoded_even_when_process_succeeds(self):
        self.solver(MISMATCH)
        data = self.check(IDENTITY, "counterexample")
        self.assertEqual(data["input"]["x"], {"type": "i8", "value": 129})
        self.assertEqual((data["source_result"], data["target_result"]), (1, 129))
        self.assertTrue(data["candidate_version"])

    def test_source_and_target_are_separate_and_in_the_correct_direction(self):
        self.solver()
        self.check()
        submitted = self.submission.read_text()
        self.assertEqual(submitted.count("define "), 2)
        for name, present, absent in (("src", "lshr", "and"), ("tgt", "and", "lshr")):
            body = submitted.split("@" + name + "(")[1].split("}")[0]
            self.assertIn(present + " i8", body)
            self.assertNotIn(absent + " i8", body)

    def test_extracted_candidate_counterexample_back_to_original_then_repair(self):
        self.solver(MISMATCH)
        artifact = self.register(SHIFT)
        found = self.call("search_ir", artifact_id=artifact, opcode="lshr",
                          producer_opcode="shl")
        self.assertEqual(found["total"], 1)
        hit = found["matches"][0]
        value = hit["operands"][0]["value_ref"]
        definition = self.call("inspect_value", value_ref=value)["definition"]
        clone = self.call("extract_ir", root=hit["value_ref"],
                          instructions=[definition["instruction_ref"], hit["instruction_ref"]])
        self.assertNotEqual(clone["artifact_id"], artifact)
        source = {"artifact_id": clone["artifact_id"]}
        failed = self.call("verify_transform", source=source, target=IDENTITY,
                           expected="counterexample")
        self.assertIn("lshr i8", self.submission.read_text())
        original = self.call("inspect_value", value_ref=value)
        self.assertEqual(original["definition"], definition)
        self.assertEqual([u["instruction_ref"] for u in original["uses"]],
                         [hit["instruction_ref"]])
        self.solver()
        repair = self.call("verify_transform", source=source, target=MASK,
                           parent=failed["candidate_version"], expected="verified")
        self.assertIn("and i8", self.submission.read_text())
        self.assertEqual(repair["parent"], failed["candidate_version"])
        self.assertNotEqual(repair["candidate_version"], repair["parent"])

    def test_unknown_assumption_must_not_be_silently_dropped(self):
        self.solver()
        unknown = [{"predicate": "unimplemented", "argument": "x", "constant": 128}]
        self.check(IDENTITY, expected="inconclusive", conditions=unknown)
        self.assertFalse(self.submission.exists())

    def test_assumption_is_checked_in_ir_and_has_its_own_version(self):
        self.solver(MISMATCH)
        original = self.check(IDENTITY, "counterexample")["candidate_version"]
        self.solver()
        checked = self.check(IDENTITY, conditions=LOW_HALF, parent=original)
        self.assertNotEqual(checked["candidate_version"], original)
        self.assertEqual(checked["parent"], original)
        self.assertEqual(checked["conditions"], LOW_HALF)
        ir = self.submission.read_text()
        src = ir.split("@src(")[1].split("}")[0]
        self.assertRegex(src, r"icmp ult i8 %x, -?128\b")
        self.assertIn("call void @llvm.assume", src)
        subprocess.run([opt_path(), "-passes=verify", "-disable-output", "-"],
                       input=ir, text=True, check=True, timeout=10)

    def test_version_is_stable_for_retry_and_changes_for_repair(self):
        self.solver(MISMATCH)
        first = self.check(IDENTITY, "counterexample")["candidate_version"]
        self.assertEqual(first, self.check(IDENTITY, "counterexample")["candidate_version"])
        self.solver()
        corrected = self.check(parent=first)
        self.assertNotEqual(first, corrected["candidate_version"])
        self.assertEqual(first, corrected["parent"])

    def test_timeout_is_inconclusive_even_if_late_output_would_be_success(self):
        self.solver(delay=2)
        self.assertEqual(self.check(expected="inconclusive")["reason"], "timeout")
        self.assertTrue(self.submission.is_file())

    def test_unsupported_is_not_a_counterexample(self):
        self.solver("ERROR: Unsupported instruction: mock.intrinsic", exit_code=1)
        self.assertEqual(self.check(expected="inconclusive")["reason"], "unsupported")

    def test_empty_unrecognized_and_failed_outputs_cannot_verify(self):
        for message, code in (("", 0), ("no verdict", 0), (SUCCESS, 17)):
            with self.subTest(message=message, code=code):
                self.solver(message, exit_code=code)
                self.check(expected="tool_error")

    def test_missing_verifier_is_an_execution_error(self):
        self.new_runtime(alive_tv=self.root / "not-installed")
        self.check(expected="tool_error")

    def test_width_changes_cannot_inherit_a_proof(self):
        self.solver()
        parent = self.check()["candidate_version"]
        changes = [{"bit_width": 16}, {"bit_width": 16, "constants": {"127": 32767}}]
        rows = self.call("generate_variants", candidate_version=parent,
                         changes=changes)["variants"]
        self.assertEqual(len(rows), 2)
        self.assertEqual(len({parent, *(row["candidate_version"] for row in rows)}), 3)
        masks = []
        for row in rows:
            self.assertEqual(row["parent"], parent)
            self.assertEqual(row["status"], "unverified")
            self.assertIn("shl i16 %x, 1", row["source"])
            self.assertIn("lshr i16", row["source"])
            self.assertIn("and i16 %x,", row["target"])
            masks.append(int(row["target"].split("and i16 %x,")[1].split()[0]))
            for side in ("source", "target"):
                subprocess.run([opt_path(), "-passes=verify", "-disable-output", "-"],
                               input=row[side], text=True, check=True, timeout=10)
        self.assertCountEqual(masks, [127, 32767])
        self.assertEqual(self.check()["candidate_version"], parent)

    def test_unknown_variant_parent_and_zero_bit_width_are_rejected(self):
        self.solver()
        parent = self.check()["candidate_version"]
        for version, bits in ((parent, 0), ("unknown", 16)):
            with self.subTest(version=version, bits=bits):
                self.call("generate_variants", expected="invalid_input",
                          candidate_version=version, changes=[{"bit_width": bits}])

    def test_variant_edits_are_isolated_to_the_requested_side(self):
        self.solver()
        parent = self.check()["candidate_version"]
        changes = [{"source_flags": {"%a": ["nuw"]}}, {"conditions": LOW_HALF}]
        variants = self.call("generate_variants", candidate_version=parent,
                             changes=changes)["variants"]
        self.assertEqual(len(variants), 2)
        by_condition = {bool(v["conditions"]): v for v in variants}
        self.assertEqual(by_condition[True]["conditions"], LOW_HALF)
        self.assertNotIn("nuw", by_condition[True]["source"])
        self.assertIn("shl nuw i8", by_condition[False]["source"])
        for row in variants:
            self.assertNotIn("nuw", row["target"])
            self.assertEqual(row["status"], "unverified")


class Baseline(HarnessCase):
    def setUp(self):
        super().setUp()
        self.new_runtime(llvm_bin=opt_path().parent, revision="fixture-llvm")

    def test_o3_rewrites_shift_but_does_not_mutate_registered_input(self):
        original = self.register(SHIFT)
        data = self.call("run_opt", ir={"artifact_id": original},
                         revision="fixture-llvm", passes="default<O3>")
        self.assertNotEqual(original, data["artifact_id"])
        self.assertEqual(data["parent_artifact_id"], original)
        self.assertEqual(data["revision"], "fixture-llvm")
        self.assertEqual(Path(data["argv"][0]).resolve(), opt_path())
        self.assertIn("default<O3>", " ".join(data["argv"]))
        before = self.function(original, "src")["instructions"]
        after = self.function(data["artifact_id"], "src")["instructions"]
        self.assertEqual([i["opcode"] for i in before], ["shl", "lshr", "ret"])
        self.assertEqual([i["opcode"] for i in after], ["and", "ret"])
        self.assertIn("and i8 %x, 127", after[0]["text"])

    def test_unknown_revision_cannot_fall_back_to_path(self):
        self.call("run_opt", ir=SHIFT, revision="never-configured",
                  passes="instcombine", expected="invalid_input")

    def test_single_pass_is_not_silently_replaced_by_o3(self):
        data = self.call("run_opt", ir=SHIFT, revision="fixture-llvm", passes="verify")
        rows = self.function(data["artifact_id"], "src")["instructions"]
        self.assertEqual([row["opcode"] for row in rows], ["shl", "lshr", "ret"])

    def test_static_cost_preserves_other_quotient_use(self):
        data = self.call("compare_cost", source=ORIGINAL, target=REPLACEMENT,
                         target_config=X86)
        self.assertEqual(data["target_config"], X86)
        self.assertIn("udiv", data["retained_opcodes"])
        self.assertNotIn("udiv", data["removed_opcodes"])
        self.assertIn("mul", data["removed_opcodes"])
        self.assertIn("urem", data["added_opcodes"])
        for side, ir in (("source", ORIGINAL), ("target", REPLACEMENT)):
            self.assertAlmostEqual(data[side]["block_rthroughput"], static_cost(ir)[1])

    def test_unequal_costs_are_reported_on_the_correct_side(self):
        # (x / y) * y + (x % y) == x for defined unsigned division.
        src = ORIGINAL.replace("%r = add i32 %p, %q",
                               "%m = urem i32 %x, %y\n  %r = add i32 %p, %m")
        tgt = "define i32 @example(i32 %x, i32 %y) { ret i32 %x }"
        expected = (static_cost(src)[1], static_cost(tgt)[1])
        self.assertNotEqual(*expected, "Fixture no longer distinguishes the two reports")
        data = self.call("compare_cost", source=src, target=tgt, target_config=X86)
        self.assertEqual((data["source"]["block_rthroughput"],
                          data["target"]["block_rthroughput"]), expected)

    def test_unknown_target_cannot_fall_back_to_host(self):
        self.call("compare_cost", source=ORIGINAL, target=REPLACEMENT,
                  target_config={**X86, "triple": "noarch-unknown-none"},
                  expected="unsupported")


class SourceSearch(HarnessCase):
    def setUp(self):
        super().setUp()
        self.repo = self.root / "llvm checkout"
        self.repo.mkdir()
        self.git("init", "-q")
        self.file = "llvm/lib/Transforms/InstCombine/fold.cpp"
        self.test_file = "llvm/test/Transforms/InstCombine/fold.ll"
        for name in (self.file, self.test_file):
            path = self.repo / name
            path.parent.mkdir(parents=True)
            path.write_text("before\nfoldCandidate(x)\nafter\n")
        self.git("add", "llvm")
        self.git("-c", "user.name=Test", "-c", "user.email=t@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-qm", "baseline")
        self.revision = self.git("rev-parse", "HEAD")
        (self.repo / self.file).write_text("uncommitted()\n")
        self.new_runtime(llvm_source=self.repo)

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, text=True,
                              capture_output=True, check=True, timeout=10).stdout.strip()

    def test_pinned_source_includes_tests_and_ignores_worktree(self):
        data = self.call("search_llvm_source", query="foldCandidate", revision=self.revision)
        self.assertEqual(data["revision"], self.revision)
        self.assertCountEqual([(m["path"], m["line"]) for m in data["matches"]],
                              [(self.file, 2), (self.test_file, 2)])
        for match in data["matches"]:
            self.assertIn("foldCandidate(x)", match["text"])

    def test_scope_and_empty_result_are_distinct_from_bad_revision(self):
        scope = "llvm/lib"
        for query, count in (("foldCandidate", 1), ("uncommitted", 0)):
            with self.subTest(query=query):
                data = self.call("search_llvm_source", query=query, scope=scope,
                                 revision=self.revision)
                self.assertEqual((data["scope"], data["query"]), (scope, query))
                self.assertEqual(len(data["matches"]), count)
                if count:
                    self.assertEqual(data["matches"][0]["path"], self.file)
        self.call("search_llvm_source", revision="unknown-rev", query="foldCandidate",
                  expected="invalid_input")
