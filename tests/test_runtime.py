"""The registry and the call log are shared by all eighteen tools."""

import json

from tests.support import HarnessCase, fixture


# Public signatures from docs/implementation-plan.md. A required field is
# different from a field an individual backend might ask for at run time.
REQUIRED = {
    "compile_model": ["model", "compiler"],
    "list_ir_artifacts": ["build_id"],
    "read_ir": ["artifact_id"],
    "search_ir": ["artifact_id"],
    "analyze_patterns": ["artifact_id"],
    "inspect_value": ["value_ref"],
    "inspect_cfg": ["function_ref"],
    "analyze_dominance": ["value_ref", "point"],
    "analyze_liveness": ["value_ref", "point"],
    "analyze_value_range": ["value_ref", "point", "signed"],
    "inspect_dependencies": ["root", "instructions"],
    "extract_ir": ["root", "instructions"],
    "verify_ir": ["ir"],
    "verify_transform": ["source", "target"],
    "run_opt": ["ir", "revision", "passes"],
    "search_llvm_source": ["revision", "query"],
    "generate_variants": ["candidate_version", "changes"],
    "compare_cost": ["source", "target", "target_config"],
}


class RuntimeTests(HarnessCase):
    def test_registry_exposes_each_tool_once_with_a_usable_schema(self):
        tools = self.runtime.list_tools()
        json.dumps(tools, allow_nan=False)
        names = [tool["name"] for tool in tools]
        self.assertEqual(len(names), len(set(names)))
        self.assertFalse(set(REQUIRED) - set(names))
        for tool in tools:
            name = tool["name"]
            if name in REQUIRED:
                with self.subTest(name=name):
                    self.assertTrue(tool["description"].strip())
                    schema = tool["input_schema"]
                    self.assertEqual(schema["type"], "object")
                    self.assertCountEqual(schema["required"], REQUIRED[name])
                    for key in REQUIRED[name]:
                        self.assertTrue(schema["properties"][key])

    def test_missing_arguments_fail_at_dispatch_even_without_external_tools(self):
        for name in REQUIRED:
            with self.subTest(name=name):
                self.invoke(name, {}, expected="invalid_input")

    def test_bad_arguments_never_become_a_broader_search(self):
        artifact = self.register(fixture("example.ll"))
        for extra in ({"producer_opcod": "udiv"}, {"opcode": ["mul"]},
                      {"limit": 0}, {"limit": True}, {"limit": -1}):
            with self.subTest(extra=extra):
                self.call("search_ir", artifact_id=artifact, expected="invalid_input", **extra)
        self.call("missing_tool", expected="invalid_input")
        self.assertEqual(self.call("search_ir", artifact_id=artifact, opcode="mul")["total"], 1)

    def test_invalid_candidate_can_return_to_search_and_every_reply_is_logged(self):
        artifact = self.register(fixture("example.ll"))
        requests = [
            ("search_ir", {"artifact_id": artifact, "opcode": "mul"}, "ok"),
            ("verify_ir", {"ir": "define i32 @bad() { ret i32 %absent }"}, "invalid_ir"),
            ("read_ir", {"artifact_id": artifact, "function": "example"}, "ok"),
            ("search_ir", {"artifact_id": artifact, "opcode": "mul"}, "ok"),
        ]
        replies = [self.invoke(name, args, expected=status) for name, args, status in requests]
        first, last = (reply["data"]["matches"][0] for reply in (replies[0], replies[-1]))
        self.assertEqual(first["instruction_ref"], last["instruction_ref"])
        # Internal operations must not add synthetic agent choices to the trace.
        lines = (self.root / "calls.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), len(requests))
        for line, (name, args, _), reply in zip(lines, requests, replies, strict=True):
            logged = json.loads(line)
            self.assertEqual(logged["request"]["name"], name)
            self.assertEqual(logged["request"]["arguments"], args)
            self.assertEqual(logged["response"], reply)

    def test_candidate_links_original_location_and_evidence_in_the_trace(self):
        artifact = self.register(fixture("example.ll"))
        found = self.invoke("search_ir", {"artifact_id": artifact, "opcode": "mul"})
        match = found["data"]["matches"][0]
        candidate = {
            "root": match["value_ref"],
            "hypothesis": "x - (x urem y)",
            "evidence": [found["call_id"]],
        }
        result = self.invoke("inspect_value", {"value_ref": match["operands"][0]["value_ref"]},
                             candidate=candidate)
        self.assertTrue(result["data"]["candidate_version"])
        lines = (self.root / "calls.jsonl").read_text(encoding="utf-8").splitlines()
        event = json.loads(lines[-1])
        self.assertEqual(event["request"]["candidate"], candidate)
        self.assertEqual(event["response"], result)
