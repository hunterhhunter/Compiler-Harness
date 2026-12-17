"""Exercise pinned task profiles through the real CLI and harness dispatchers."""

import json

from benchmarks import abl_cli
from harness.common import ToolError
from tests.support import HarnessCase
from tests.test_validation import SHIFT


PROFILES = [
    [], ["-data-layout=e-n32:64"], ["-mtriple=aarch64-linux-gnu"],
    ["-mtriple=x86_64--", "-mcpu=x86-64"], ["-mtriple=x86_64", "-mcpu=haswell"],
    ["-mtriple=x86_64--", "-mattr=+avx2"],
]


class MiniFlags(HarnessCase):
    def commands(self, reply):
        log = self.root / "logs" / reply["call_id"] / "commands.jsonl"
        return [json.loads(line)["argv"] for line in log.read_text().splitlines()]

    def test_target_is_identical_in_both_arms(self):
        for profile in PROFILES:
            flags = list(profile)
            rt = self.new_runtime(target_flags=flags)
            flags.append("-invalid")
            for pipeline in ("default<O3>", "vector-combine", "instcombine"):
                with self.subTest(profile=profile, pipeline=pipeline):
                    full = self.invoke("run_opt", {"ir": SHIFT, "revision": rt.revision,
                                                   "passes": pipeline})
                    cli = abl_cli.invoke(rt, "opt", {"args": ["-passes=" + pipeline],
                                                     "stdin": SHIFT})
                    self.assertEqual(cli["data"]["exit_code"], 0, cli)
                    self.assertEqual(self.commands(full), [full["data"]["argv"]])
                    for reply in (full, cli):
                        argv, = self.commands(reply)
                        self.assertEqual([a for a in argv if a.startswith(("-m", "-data-layout="))],
                                         profile)
                        self.assertIn("-passes=" + pipeline, argv)
            verify = self.invoke("verify_ir", {"ir": SHIFT})
            self.assertEqual(self.commands(verify)[0][1:-3], profile)

    def test_reject_untrusted_or_mixed_target_flags(self):
        for bad in (["-load-pass-plugin=bad"], ["@file"], "-mcpu=haswell", {}, [[]],
                    ["-mcpu=haswell"], ["-data-layout=e-n32:64"] * 2,
                    ["-mtriple=aarch64-linux-gnu", "-mcpu=x86-64"]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.new_runtime(target_flags=bad)
            with self.assertRaises(ValueError):
                abl_cli.schemas(target_flags=bad)

    def test_cli_overrides_rejected_and_legacy_catalog_preserved(self):
        def choices(flags):
            opt = next(t for t in abl_cli.schemas(flags) if t["name"] == "opt")
            return opt["input_schema"]["properties"]["args"]["items"]["enum"]

        self.assertIn("-mcpu=haswell", choices(None))
        self.assertNotIn("-passes=vector-combine", choices(None))
        for flags in ([], PROFILES[-1]):
            rt = self.new_runtime(target_flags=flags)
            self.assertIn("-passes=vector-combine", choices(flags))
            self.assertNotIn("-mcpu=haswell", choices(flags))
            for tool in ("opt", "llvm-mca", "llc"):
                reply = abl_cli.invoke(rt, tool, {"stdin": SHIFT, "args": ["-mcpu=haswell"]})
                self.assertEqual(reply["status"], "invalid_input")
            with self.assertRaises(ToolError):
                rt.run([rt.llvm_bin / "opt", "--mcpu=haswell"])
            self.call("compare_cost", source=SHIFT, target=SHIFT, target_config={"cpu": "haswell"},
                      expected="invalid_input")

    def test_codegen_excludes_opt_only_layout(self):
        for profile in (PROFILES[1], PROFILES[4], PROFILES[5]):
            rt = self.new_runtime(target_flags=profile)
            asm = abl_cli.invoke(rt, "llc", {"stdin": SHIFT})
            self.assertEqual(asm["data"]["exit_code"], 0, asm)
            mca = abl_cli.invoke(rt, "llvm-mca", {"stdin": asm["data"]["stdout"]})
            self.assertEqual(mca["data"]["exit_code"], 0, mca)
            for reply in (asm, mca):
                argv, = self.commands(reply)
                self.assertEqual(argv[1:-3], [] if profile == PROFILES[1] else profile)
