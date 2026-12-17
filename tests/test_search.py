"""Agent-facing read, search, aggregate and def-use contracts."""

import subprocess
from collections import Counter

from tests.support import HarnessCase, fixture, opt_path


class SearchTests(HarnessCase):
    def setUp(self):
        super().setUp()
        self.ir = self.register(fixture("search.ll"))

    def search(self, **kwargs):
        return self.call("search_ir", artifact_id=self.ir, **kwargs)

    def test_read_ir_counts_and_unnamed_locals_are_scoped(self):
        summary = self.call("read_ir", artifact_id=self.ir)["functions"]
        counts = [(f["name"], f["block_count"], f["instruction_count"]) for f in summary]
        self.assertCountEqual(counts, [
            ("first", 1, 6), ("repeated", 1, 3), ("twins", 1, 4),
            ("decoy", 1, 2), ("unnamed", 1, 2), ("also_unnamed", 1, 2),
        ])
        refs = []
        for fn, opcode in (("unnamed", "xor"), ("also_unnamed", "sub")):
            row = self.instructions(self.ir, fn)["%2"]
            self.assertIn(f"%2 = {opcode} i32 %0, 1", row["text"])
            ref = row["value_ref"]
            refs.append(ref)
            definition = self.call("inspect_value", value_ref=ref)["definition"]
            self.assertEqual(definition["instruction_ref"], row["instruction_ref"])
            self.assertEqual(definition["opcode"], opcode)
        self.assertNotEqual(*refs)

    def test_read_ir_block_and_unknown_locations(self):
        ir = self.register(fixture("branch.ll"))
        data = self.call("read_ir", artifact_id=ir, function="branch_example", block="left")
        self.assertEqual([i["opcode"] for i in data["instructions"]], ["add", "br"])
        for args in ({"artifact_id": "missing"}, {"artifact_id": ir, "function": "first"},
                     {"artifact_id": ir, "function": "branch_example", "block": "gone"}):
            with self.subTest(args=args):
                self.call("read_ir", **args, expected="invalid_input")

    def test_search_ir_level_three_matches_direct_producers_only(self):
        hits = self.search(opcode="mul", producer_opcode="udiv")
        self.assertEqual(hits["total"], 4)
        self.assertCountEqual(
            [(m["function"], m["name"], tuple(sorted(m["matched_operand_indices"])))
             for m in hits["matches"]],
            [("first", "%p", (0,)), ("first", "%other", (1,)),
             ("repeated", "%p", (0, 1)), ("twins", "%p", (0, 1))],
        )
        for hit in hits["matches"]:
            self.assertEqual(hit["block"], "entry")
            self.assertIn("mul", hit["text"])
            for index in hit["matched_operand_indices"]:
                ref = hit["operands"][index]["value_ref"]
                value = self.call("inspect_value", value_ref=ref)
                self.assertEqual(value["definition"]["opcode"], "udiv")
                self.assertIn((hit["instruction_ref"], index),
                              [(u["instruction_ref"], u["operand_index"]) for u in value["uses"]])

    def test_search_ir_filters_intersect_and_empty_is_success(self):
        self.assertEqual(self.search(opcode="mul")["total"], 6)
        hits = self.search(opcode="mul", result_type="i32", producer_opcode="udiv")
        self.assertCountEqual([h["function"] for h in hits["matches"]],
                              ["first", "first", "twins"])
        empty = self.search(opcode="mul", result_type="i64", scope={"function": "first"})
        self.assertEqual((empty["total"], empty["matches"]), (0, []))
        self.search(opcode="mul", scope={"function": "missing"}, expected="invalid_input")
        self.search(opcode="mul", scope={"function": "first", "block": "gone"},
                    expected="invalid_input")

    def test_search_ir_scope_is_the_consumer_even_for_phi(self):
        ir = self.register(fixture("branch.ll"))
        for block, producer, opcode, n in (
            ("entry", "and", "add", 0), ("left", "and", "add", 1),
            ("join", "and", "phi", 1), ("join", "add", "phi", 1),
        ):
            with self.subTest(block=block, producer=producer, opcode=opcode):
                hits = self.call("search_ir", artifact_id=ir, producer_opcode=producer,
                                 opcode=opcode, scope={"function": "branch_example", "block": block})
                self.assertEqual(hits["total"], n)
                self.assertEqual([m["block"] for m in hits["matches"]], [block] * n)

    def test_search_ir_pagination_is_lossless(self):
        whole = self.search(opcode="mul")
        page = self.search(opcode="mul", limit=2)
        refs = []
        for i in range(3):
            self.assertEqual(page["total"], 6)
            self.assertEqual(len(page["matches"]), 2)
            refs.extend(row["instruction_ref"] for row in page["matches"])
            if i < 2:
                self.assertIsNotNone(page["next_cursor"])
                page = self.search(opcode="mul", limit=2, cursor=page["next_cursor"])
        self.assertIsNone(page["next_cursor"])
        self.assertEqual(len(set(refs)), 6)
        self.assertCountEqual(refs, [h["instruction_ref"] for h in whole["matches"]])

    def test_analyze_patterns_counts_consumers_not_slots_or_producers(self):
        data = self.call("analyze_patterns", artifact_id=self.ir)
        rows = {(p["producer_opcode"], p["opcode"]): p for p in data["patterns"]}
        self.assertEqual(len(rows), len(data["patterns"]))
        pair = rows["udiv", "mul"]
        self.assertEqual((pair["count"], pair["function_count"]), (4, 3))
        self.assertEqual(rows["mul", "add"]["count"], 1)
        self.assertEqual(rows["add", "mul"]["count"], 1)
        for (producer, opcode), row in rows.items():
            with self.subTest(producer=producer, opcode=opcode):
                hits = self.search(opcode=opcode, producer_opcode=producer)
                self.assertEqual(row["count"], hits["total"])
                self.assertEqual(row["function_count"], len({m["function"] for m in hits["matches"]}))
                self.assertTrue(row["examples"])
                found = {h["instruction_ref"] for h in hits["matches"]}
                self.assertTrue({m["instruction_ref"] for m in row["examples"]} <= found)

    def test_analyze_patterns_restricts_scope(self):
        ir = self.register(fixture("branch.ll"))
        scope = {"function": "branch_example", "block": "left"}
        rows = self.call("analyze_patterns", artifact_id=ir, scope=scope)["patterns"]
        self.assertEqual([(r["producer_opcode"], r["opcode"], r["count"]) for r in rows],
                         [("and", "add", 1)])
        self.call("analyze_patterns", artifact_id=ir, scope={"function": "missing"},
                  expected="invalid_input")

    def test_inspect_value_separates_same_user_slots_and_phi_edge(self):
        ir = self.register(fixture("branch.ll"))
        rows = self.instructions(ir, "branch_example")
        value = self.call("inspect_value", value_ref=rows["%q"]["value_ref"])
        self.assertEqual(value["use_count"], 4)
        self.assertCountEqual(
            [(u["instruction_ref"], u["operand_index"], u.get("edge")) for u in value["uses"]],
            [(rows["%small"]["instruction_ref"], 0, None),
             (rows["%d"]["instruction_ref"], 0, None),
             (rows["%d"]["instruction_ref"], 1, None),
             (rows["%v"]["instruction_ref"], 1, ["right", "join"])],
        )
        self.call("inspect_value", value_ref="missing", expected="invalid_input")

    def test_inspect_value_can_check_divisor_identity_with_other_uses_visible(self):
        ir = self.register(fixture("example.ll"))
        rows = self.instructions(ir, "example")
        q = self.call("inspect_value", value_ref=rows["%q"]["value_ref"])
        p = self.call("inspect_value", value_ref=rows["%p"]["value_ref"])
        self.assertEqual(q["operands"][1]["value_ref"], p["operands"][1]["value_ref"])
        self.assertNotEqual(q["operands"][0]["value_ref"], p["operands"][1]["value_ref"])
        self.assertCountEqual([u["instruction_ref"] for u in q["uses"]],
                              [rows[k]["instruction_ref"] for k in ("%p", "%r")])

    def test_bitcode_and_text_have_identical_hits_with_distinct_references(self):
        bitcode = subprocess.run([opt_path(), "-passes=verify", "-o", "-", "-"],
                                 input=fixture("search.ll").encode(), capture_output=True,
                                 check=True, timeout=15).stdout
        self.assertTrue(bitcode.startswith(b"BC\xc0\xde"))
        bitcode_id = self.register(bitcode)
        self.assertNotEqual(bitcode_id, self.ir)
        def hits(artifact):
            return self.call("search_ir", artifact_id=artifact, opcode="mul",
                             producer_opcode="udiv")["matches"]
        before, after = hits(self.ir), hits(bitcode_id)
        self.assertEqual(len(before), 4)
        self.assertEqual(Counter((m["function"], m["name"]) for m in before),
                         Counter((m["function"], m["name"]) for m in after))
        self.assertTrue({m["instruction_ref"] for m in before}.isdisjoint(
            m["instruction_ref"] for m in after))
