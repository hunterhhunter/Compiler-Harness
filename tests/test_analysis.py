"""Agent-visible contracts for CFG, point queries and candidate extraction.

Blocks use names without '%'. Edges are ordered pairs of block names. Range
bounds are inclusive in the requested signedness. Extraction maps original
value refs to refs in the new artifact. Lists of uses retain operand slots.
"""

import re

from tests.support import HarnessCase, fixture


class ControlFlowTests(HarnessCase):
    def setUp(self):
        super().setUp()
        self.artifact = self.register(fixture("branch.ll"))
        self.fn = self.function(self.artifact, "branch_example")
        self.rows = self.instructions(self.artifact, "branch_example")
        self.q = self.rows["%q"]["value_ref"]
        self.d = self.rows["%d"]["value_ref"]

    def test_cfg_preserves_branch_targets_and_phi_origins(self):
        cfg = self.call("inspect_cfg", function_ref=self.fn["function_ref"])
        blocks = {b["name"]: b for b in cfg["blocks"]}
        self.assertEqual(len(cfg["blocks"]), 4)
        for name, preds, succs in (
            ("entry", [], ["left", "right"]),
            ("left", ["entry"], ["join"]),
            ("right", ["entry"], ["join"]),
            ("join", ["left", "right"], []),
        ):
            self.assertCountEqual(blocks[name]["predecessors"], preds)
            self.assertCountEqual(blocks[name]["successors"], succs)
        self.assertEqual(blocks["entry"]["condition_ref"], self.rows["%small"]["value_ref"])
        self.assertCountEqual(
            [(u["edge"], u["value_ref"]) for u in blocks["join"]["phi_inputs"]],
            [(["left", "join"], self.d), (["right", "join"], self.q)],
        )
        selected = self.call("inspect_cfg", function_ref=self.fn["function_ref"], block="join")
        self.assertEqual(selected["blocks"], [blocks["join"]])

    def test_cfg_missing_block_is_diagnostic(self):
        self.call("inspect_cfg", expected="invalid_input",
                  function_ref=self.fn["function_ref"], block="missing")

    def test_dominance_on_phi_edge_differs_from_dominance_at_join(self):
        ret = next(r for r in self.fn["instructions"] if r["opcode"] == "ret")
        for point, expected in (
            ({"edge": ["left", "join"]}, True),
            ({"edge": ["right", "join"]}, False),
            ({"before": ret["instruction_ref"]}, False),
            ({"before": self.rows["%d"]["instruction_ref"]}, False),
        ):
            with self.subTest(point=point):
                data = self.call("analyze_dominance", value_ref=self.d, point=point)
                self.assertEqual(data["point"], point)
                self.assertIs(data["dominates"], expected)
                self.assertTrue(data["reason"])

    def test_liveness_attaches_phi_uses_to_the_incoming_edge(self):
        for source, live, dead in (("left", self.d, self.q), ("right", self.q, self.d)):
            with self.subTest(source=source):
                point = {"edge": [source, "join"]}
                data = self.call("analyze_liveness", value_ref=live, point=point)
                self.assertEqual(data["point"], point)
                self.assertIs(data["live"], True)
                self.assertEqual(
                    [(u["instruction_ref"], u["edge"]) for u in data["uses"]],
                    [(self.rows["%v"]["instruction_ref"], point["edge"])],
                )
                other = self.call("analyze_liveness", value_ref=dead, point=point)
                self.assertIs(other["live"], False)
                self.assertEqual(other["uses"], [])

    def test_liveness_at_last_use_is_sensitive_to_the_side_of_the_instruction(self):
        last = self.rows["%d"]["instruction_ref"]
        before = self.call("analyze_liveness", value_ref=self.q, point={"before": last})
        after = self.call("analyze_liveness", value_ref=self.q, point={"after": last})
        self.assertIs(before["live"], True)
        self.assertCountEqual(
            [(u["instruction_ref"], u["operand_index"]) for u in before["uses"]],
            [(last, 0), (last, 1)],
        )
        self.assertIs(after["live"], False)
        self.assertEqual(after["uses"], [])

    def test_loop_backedge_propagates_next_iteration_uses_but_stops_at_definitions(self):
        loop = self.register(fixture("analysis.ll"))
        rows = self.instructions(loop, "countdown")
        for value, source, dest, expected in (
            ("%step", "body", "loop", True),  # used next iteration
            ("%step", "loop", "exit", False),
            ("%seed", "entry", "loop", True),
            ("%seed", "body", "loop", False),
            ("%dec", "body", "loop", True),
            ("%dec", "loop", "body", False),  # next definition kills this value
        ):
            with self.subTest(value=value, source=source, dest=dest):
                result = self.call("analyze_liveness", value_ref=rows[value]["value_ref"],
                                   point={"edge": [source, dest]})
                self.assertIs(result["live"], expected)

    def test_ranges_keep_the_condition_local_to_its_edge(self):
        for point, lo, hi in (
            ({"edge": ["entry", "left"]}, 0, 15),
            ({"edge": ["entry", "right"]}, 16, 255),
            ({"before": self.rows["%small"]["instruction_ref"]}, 0, 255),
        ):
            with self.subTest(point=point):
                data = self.call("analyze_value_range", value_ref=self.q, point=point, signed=False)
                self.assertEqual(data["point"], point)
                self.assertIs(data["signed"], False)
                self.assertEqual((data["bits"], data["lower"], data["upper"]), (32, lo, hi))

    def test_range_converts_wrapped_upper_bound_and_keeps_unknown_distinct(self):
        artifact = self.register(fixture("analysis.ll"))
        rows = self.instructions(artifact, "signed_branch")
        value = rows["%v"]["value_ref"]
        for signed, lo, hi in ((True, -128, -1), (False, 128, 255)):
            with self.subTest(signed=signed):
                result = self.call("analyze_value_range", value_ref=value, signed=signed,
                                   point={"edge": ["entry", "negative"]})
                self.assertIs(result["signed"], signed)
                self.assertEqual((result["bits"], result["lower"], result["upper"]), (8, lo, hi))
        self.call("analyze_value_range", expected="inconclusive", value_ref=value, signed=True,
                  point={"before": rows["%neg"]["instruction_ref"]})

    def test_integer_range_query_rejects_non_integer_without_losing_the_session(self):
        artifact = self.register(fixture("analysis.ll"))
        fn = self.function(artifact, "float_value")
        neg, ret = fn["instructions"]
        self.call("analyze_value_range", expected="unsupported", value_ref=neg["value_ref"],
                  signed=False, point={"before": ret["instruction_ref"]})
        live = self.call("analyze_liveness", value_ref=neg["value_ref"],
                         point={"before": ret["instruction_ref"]})
        self.assertIs(live["live"], True)

    def test_nonexistent_edge_and_foreign_location_are_never_valid_points(self):
        other = self.register(fixture("example.ll"))
        foreign = self.instructions(other, "example")["%p"]["instruction_ref"]
        for tool in ("analyze_liveness", "analyze_dominance", "analyze_value_range"):
            extras = {"signed": False} if tool == "analyze_value_range" else {}
            for point in ({"edge": ["entry", "join"]}, {"before": foreign}):
                with self.subTest(tool=tool, point=point):
                    self.call(tool, expected="invalid_input", value_ref=self.q, point=point, **extras)


def region(rows, *names):
    return {
        "root": rows[names[-1]]["value_ref"],
        "instructions": [rows[name]["instruction_ref"] for name in names],
    }


class ExtractionTests(HarnessCase):
    def test_external_users_of_intermediate_and_root_keep_distinct_slots(self):
        artifact = self.register(fixture("example.ll"))
        rows = self.instructions(artifact, "example")
        selection = region(rows, "%q", "%p")
        deps = self.call("inspect_dependencies", **selection)
        self.assertCountEqual([v["name"] for v in deps["inputs"]], ["%x", "%y"])
        self.assertEqual(deps["conditions"], [])
        use = rows["%r"]["instruction_ref"]
        self.assertCountEqual(
            [(u["value_ref"], u["instruction_ref"], u["operand_index"])
             for u in deps["outside_uses"]],
            [(rows["%p"]["value_ref"], use, 0), (rows["%q"]["value_ref"], use, 1)],
        )
        result = self.call("extract_ir", **selection)
        for field in ("inputs", "outside_uses", "conditions"):
            self.assertCountEqual(result["dependencies"][field], deps[field])

    def test_selection_boundary_includes_branch_assumption_and_single_live_in(self):
        artifact = self.register(fixture("branch.ll"))
        rows = self.instructions(artifact, "branch_example")
        deps = self.call("inspect_dependencies", **region(rows, "%d"))
        self.assertEqual([v["value_ref"] for v in deps["inputs"]], [rows["%q"]["value_ref"]])
        self.assertEqual(len(deps["conditions"]), 1)
        guard = deps["conditions"][0]
        self.assertEqual(guard["edge"], ["entry", "left"])
        self.assertEqual(guard["condition_ref"], rows["%small"]["value_ref"])
        self.assertIs(guard["truth"], True)

    def test_extracted_artifact_has_usable_ref_mapping_and_preserves_flags(self):
        artifact = self.register(fixture("analysis.ll"))
        rows = self.instructions(artifact, "flags")
        result = self.call("extract_ir", **region(rows, "%sum", "%half"))
        cloned = result["artifact_id"]
        self.assertNotEqual(cloned, artifact)
        self.assertRegex(result["ir"], r"\badd (?:nuw nsw|nsw nuw) i32\b")
        self.assertRegex(result["ir"], r"\blshr exact i32 [^,]+, 1\b")
        self.assertNotRegex(result["ir"], r"\bxor i32\b")
        functions = self.call("read_ir", artifact_id=cloned)["functions"]
        self.assertEqual(len(functions), 1)
        body = self.function(cloned, functions[0]["name"])["instructions"]
        self.assertEqual([r["opcode"] for r in body], ["add", "lshr", "ret"])
        for original, copy in zip(("%sum", "%half"), body[:2], strict=True):
            old_ref = rows[original]["value_ref"]
            self.assertNotEqual(old_ref, copy["value_ref"])
            self.assertEqual(result["value_map"][old_ref], copy["value_ref"])
        returned = re.escape(body[1]["name"])
        self.assertRegex(body[-1]["text"], rf"\bret i32 {returned}(?:\s|$)")
        self.assertEqual(self.instructions(artifact, "flags"), rows)

    def test_extraction_refuses_unpreserved_control_and_effects(self):
        for file, function, names in (
            ("branch.ll", "branch_example", ("%q", "%d", "%v")),
            ("analysis.ll", "with_call", ("%v", "%r")),
        ):
            with self.subTest(function=function):
                rows = self.instructions(self.register(fixture(file)), function)
                data = self.call("extract_ir", expected="unsupported", **region(rows, *names))
                self.assertFalse(data.get("artifact_id"))
                self.assertIn(data["instruction_ref"], [rows[n]["instruction_ref"] for n in names])

    def test_boundary_queries_reject_mixed_artifacts_and_functions(self):
        artifact = self.register(fixture("analysis.ll"))
        rows = self.instructions(artifact, "flags")
        other = self.register(fixture("example.ll"))
        for tool in ("inspect_dependencies", "extract_ir"):
            for source, function, name in ((artifact, "countdown", "%step"), (other, "example", "%q")):
                with self.subTest(tool=tool, function=function):
                    selection = region(rows, "%sum", "%half")
                    foreign = self.instructions(source, function)[name]
                    selection["instructions"].append(foreign["instruction_ref"])
                    self.call(tool, expected="invalid_input", **selection)
