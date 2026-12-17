"""Integration of the JSON entry point with persisted, versioned artifacts."""

import json
from pathlib import Path
import subprocess
import sys

from tests.support import HarnessCase, fixture


class SessionTests(HarnessCase):
    def command(self, *args, input=None):
        run = subprocess.run([sys.executable, "-m", "harness", "--root", self.root, *args],
                             input=input, text=True, capture_output=True, timeout=240)
        self.assertEqual(run.returncode, 0, run.stderr + run.stdout)
        return [json.loads(line) for line in run.stdout.splitlines()]

    def test_cli_retains_refs_across_processes_and_a_malformed_request(self):
        source = self.root / "input source.ll"
        source.write_text(fixture("example.ll"))
        saved, = self.command("register", source)
        source.unlink()
        key = saved["artifact_id"]
        search, = self.command("call", "search_ir", json.dumps({
            "artifact_id": key, "opcode": "mul", "producer_opcode": "udiv",
        }))
        ref = search["data"]["matches"][0]["operands"][0]["value_ref"]
        request = json.dumps({"name": "inspect_value", "arguments": {"value_ref": ref}})
        invalid, valid = self.command("serve", input="{bad json\n" + request + "\n")
        self.assertEqual(invalid["status"], "invalid_input")
        self.assertEqual(valid["data"]["use_count"], 2)
        self.assertEqual(valid["data"]["definition"]["opcode"], "udiv")
        trace = (self.root / "calls.jsonl").read_text().splitlines()
        self.assertEqual([json.loads(row)["response"] for row in trace], [search, valid])

    def test_cached_index_cannot_be_modified_by_an_edit_to_a_past_reply(self):
        args = {"artifact_id": self.register(fixture("example.ll")), "opcode": "mul"}
        hit = self.call("search_ir", **args)["matches"][0]
        hit["operands"].clear()
        fresh = self.call("search_ir", **args)["matches"][0]
        self.assertEqual(len(fresh["operands"]), 2)

    def test_artifact_tampering_is_not_silently_accepted(self):
        key = self.register(fixture("example.ll"))
        self.call("read_ir", artifact_id=key)
        Path(self.runtime.store.path(key)).write_text(fixture("shift.ll"))
        self.call("read_ir", artifact_id=key, expected="tool_error")

    def test_single_function_projection_retains_original_module(self):
        key = self.register(fixture("shift.ll"))
        reference = {"artifact_id": key, "function": "src"}
        result = self.call("run_opt", ir=reference, revision=self.runtime.revision, passes="verify")
        metadata = self.runtime.store.artifact(result["parent_artifact_id"])
        self.assertEqual(metadata["parent_artifact_id"], key)
        self.assertEqual(metadata["function"], "src")
        definitions = self.call("read_ir", artifact_id=result["artifact_id"])["functions"]
        self.assertEqual([f["name"] for f in definitions], ["src"])
        self.assertEqual(len(self.call("read_ir", artifact_id=key)["functions"]), 2)
        self.call("verify_ir", ir={"artifact_id": key, "function": "missing"},
                  expected="invalid_input")

    def test_different_signatures_do_not_produce_comparable_costs(self):
        lhs = "define i8 @src(i8 %x) { ret i8 %x }"
        rhs = "define i16 @tgt(i16 %x) { ret i16 %x }"
        self.call("compare_cost", source=lhs, target=rhs, expected="invalid_input",
                  target_config={"triple": "x86_64-unknown-linux-gnu", "cpu": "haswell"})
