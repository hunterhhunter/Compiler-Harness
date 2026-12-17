"""The only bridge from the tests to the proposed harness runtime."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path


FIXTURES = Path(__file__).parent / "fixtures"


def fixture(name):
    return (FIXTURES / name).read_text(encoding="utf-8")


def opt_path():
    if "OPT" in os.environ:
        path = shutil.which(os.environ["OPT"])
    else:
        path = shutil.which("opt") or shutil.which("opt-14")
    if not path:
        raise AssertionError("Set OPT to a working LLVM opt executable.")
    return Path(path).resolve()


def make_runtime(root, **config):
    # Delayed import keeps test discovery and the LLVM oracles independent.
    try:
        from harness.runtime import Runtime
    except ModuleNotFoundError as exc:
        if exc.name not in {"harness", "harness.runtime"}:
            raise
        raise AssertionError(
            "Missing harness.runtime.Runtime. These are pre-implementation "
            "contract tests. Run the independent oracle tests separately."
        ) from None
    return Runtime(root=root, **config)


class HarnessCase(unittest.TestCase):
    """Exercise the public JSON interface, never a simulated tool result."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="harness tests ")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self._call_ids = set()
        self.new_runtime()

    def new_runtime(self, **config):
        self.runtime = make_runtime(self.root, **config)
        return self.runtime

    def register(self, ir):
        artifact_id = self.runtime.register_ir(ir)
        self.assertIsInstance(artifact_id, str)
        self.assertTrue(artifact_id.strip())
        return artifact_id

    def invoke(self, name, arguments, *, expected="ok", candidate=None):
        # Cross a real JSON boundary. NaN and unserializable Python objects
        # should fail here, even if a direct Python invocation accepts them.
        request = json.loads(json.dumps(
            {"name": name, "arguments": arguments, "candidate": candidate},
            allow_nan=False,
        ))
        response = self.runtime.invoke(**request)
        self.assertIsInstance(response, dict)
        self.assertEqual(response, json.loads(json.dumps(response, allow_nan=False)))
        self.assertEqual(response["status"], expected, response)
        self.assertIsInstance(response["data"], dict)
        self.assertIsInstance(response["diagnostics"], list)
        if expected not in {"ok", "verified", "counterexample"}:
            self.assertTrue(response["diagnostics"], response)
        call_id = response["call_id"]
        self.assertIsInstance(call_id, str)
        self.assertTrue(call_id.strip())
        self.assertNotIn(call_id, self._call_ids)
        self._call_ids.add(call_id)
        return response

    def call(self, name, *, expected="ok", **arguments):
        return self.invoke(name, arguments, expected=expected)["data"]

    def function(self, artifact_id, function):
        result = self.call("read_ir", artifact_id=artifact_id, function=function)
        self.assertTrue(result["function_ref"])
        self.assertIsInstance(result["instructions"], list)
        return result

    def instructions(self, artifact_id, function):
        rows = self.function(artifact_id, function)["instructions"]
        named = [row for row in rows if row.get("name")]
        result = {row["name"]: row for row in named}
        self.assertEqual(len(result), len(named), "duplicate local names")
        return result
