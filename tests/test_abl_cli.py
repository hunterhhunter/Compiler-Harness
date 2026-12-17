"""CLI baseline contract with live, unparsed tool output."""

import json
import unittest

from benchmarks.abl_cli import invoke, schemas
from tests.support import HarnessCase
from tests.test_alive2_oracle import ALIVE_TV
from tests.test_validation import SHIFT, IDENTITY, MASK


class RawCliTests(HarnessCase):
    def run_cli(self, name, args):
        result = invoke(self.runtime, name, args)
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(set(result["data"]), {"exit_code", "stdout", "stderr"})
        self.assertEqual(self.runtime._call_id, None)
        record = json.loads((self.root / "calls.jsonl").read_text().splitlines()[-1])
        self.assertEqual(record["request"], {"name": name, "arguments": args})
        self.assertEqual(record["response"], result)
        directory = self.root / "logs" / result["call_id"]
        log = json.loads((directory / "commands.jsonl").read_text())
        self.assertEqual(log["returncode"], result["data"]["exit_code"])
        for stream in ("stdout", "stderr"):
            path = directory / (log["log"] + "." + stream)
            self.assertEqual(path.read_text(), result["data"][stream])
        return result["data"]

    def test_public_interface_rejects_unknown_tools_and_non_flag_arguments(self):
        self.assertEqual({spec["name"] for spec in schemas()}, {"opt", "alive-tv", "llc", "llvm-mca"})
        for name, args in [
            ("verify_transform", {"stdin": SHIFT}), ("other", {}), (None, []),
            ("llc", {"stdin": SHIFT, "cwd": "elsewhere"}),
            ("opt", {"stdin": SHIFT, "args": ["-o", "output.ll"]}),
            ("opt", {"stdin": SHIFT, "args": ["-load-pass-plugin=other"]}),
            ("opt", {"stdin": SHIFT, "args": ["-passes=verify", "-passes=instcombine"]}),
            ("opt", {"stdin": SHIFT, "args": ["-S", "-S"]}),
            ("opt", {"stdin": SHIFT, "args": ["@other"]}),
            ("opt", {"stdin": SHIFT, "args": [{}]}),
            ("opt", {"stdin": None}), ("opt", {"stdin": "ir\x00"}),
            ("alive-tv", {"stdin": SHIFT, "args": ["other.ll"]}),
            ("llvm-mca", {"stdin": '.include "other.s"'}),
        ]:
            with self.subTest(name=name, args=args):
                result = invoke(self.runtime, name, args)
                self.assertEqual(result["status"], "invalid_input")
                self.assertTrue(result["diagnostics"])
                self.assertFalse((self.root / "logs" / result["call_id"]).exists())

    def test_opt_outputs_ir_and_nonzero_exit_without_interpreting_it(self):
        for flags in (["-S", "-passes=default<O3>"], ["-passes=instcombine"]):
            result = self.run_cli("opt", {"stdin": SHIFT, "args": flags})
            self.assertEqual(result["exit_code"], 0)
            self.assertIn("and i8 %x, 127", result["stdout"])
        syntax = self.run_cli("opt", {"stdin": "define i8 @invalid( {"})
        self.assertNotEqual(syntax["exit_code"], 0)
        self.assertIn("error:", syntax["stderr"])

    @unittest.skipUnless(ALIVE_TV, "Set ALIVE_TV for raw solver checks")
    def test_alive_tv_returns_verified_and_counterexample_text(self):
        for target, verdict in [(MASK, "seems to be correct"), (IDENTITY, "doesn't verify")]:
            result = self.run_cli("alive-tv", {"stdin": SHIFT + "\n" + target})
            self.assertIn("Transformation " + verdict, result["stdout"])
        self.assertFalse((self.root / "attempts.jsonl").exists())

    def test_llc_assembly_can_feed_llvm_mca_directly(self):
        target = ["-mtriple=x86_64-unknown-linux-gnu", "-mcpu=haswell"]
        assembly = self.run_cli("llc", {"stdin": SHIFT, "args": target})
        self.assertEqual(assembly["exit_code"], 0)
        analysis = self.run_cli("llvm-mca", {"stdin": assembly["stdout"], "args": target})
        self.assertEqual(analysis["exit_code"], 0)
        self.assertIn("Block RThroughput:", analysis["stdout"])

    def test_missing_tool_is_not_a_solver_verdict(self):
        self.new_runtime(alive_tv=self.root / "absent-solver")
        error = invoke(self.runtime, "alive-tv", {"stdin": SHIFT + "\n" + MASK})
        self.assertEqual(error["status"], "tool_error")
        self.assertEqual(error["data"]["reason"], "process_or_file")
