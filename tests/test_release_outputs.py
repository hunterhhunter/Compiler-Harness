"""Reproduction scripts must not overwrite their published results."""
from contextlib import ExitStack, redirect_stderr, redirect_stdout
import csv
import importlib.util
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]


def load_script(name, path):
    spec = importlib.util.spec_from_file_location(name, ROOT / path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ReleaseOutputTests(unittest.TestCase):
    def setUp(self):
        self.recount = load_script("recount", "experiments/lpo-study/published/recount.py")
        self.extraction = load_script("extraction", "experiments/lpo-study/extraction/run.py")

    def test_help_does_not_require_opt_or_external_checkouts(self):
        for script in (self.recount, self.extraction):
            with self.subTest(script=script.__name__), patch.dict("os.environ", {}, clear=True):
                with redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as error:
                    script.main(["--help"])
                self.assertEqual(error.exception.code, 0)

    def test_existing_output_is_rejected_before_external_work(self):
        with TemporaryDirectory() as directory:
            marker = Path(directory) / "coverage.csv"
            marker.write_text("published\n")
            for script in (self.recount, self.extraction):
                with self.subTest(script=script.__name__), patch("subprocess.check_output") as command:
                    with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                        script.main(["--out", directory])
                    self.assertEqual(error.exception.code, 2)
                    command.assert_not_called()
                    self.assertEqual(marker.read_text(), "published\n")

    def test_recount_csv_writer_refuses_to_replace_a_file(self):
        with TemporaryDirectory() as directory:
            output = Path(directory)
            self.recount.write_csv(output, "summary.csv", [{"count": 1}])
            with self.assertRaises(FileExistsError):
                self.recount.write_csv(output, "summary.csv", [{"count": 2}])
            self.assertEqual((output / "summary.csv").read_text(), "count\n1\n")

    def test_extraction_saves_csv_beside_logs_for_default_and_explicit_output(self):
        for explicit in (False, True):
            with self.subTest(explicit=explicit), TemporaryDirectory() as directory, ExitStack() as stack:
                root = Path(directory)
                search = root / "search"
                search.mkdir()
                tasks = [{"id": f"task{index:02d}"} for index in range(20)]
                labels = [{**task, "case_id": task["id"], "answer": "f0"} for task in tasks]
                for name, rows in (("tasks", tasks), ("labels", labels)):
                    (search / f"{name}.jsonl").write_text("".join(json.dumps(row) + "\n" for row in rows))
                published = root / "published"
                published.mkdir()
                (published / "coverage.csv").write_text("published\n")
                stack.enter_context(patch.multiple(self.extraction, SEARCH=search, WORK=root / "work", HERE=published))
                stack.enter_context(patch.dict("os.environ", {"OPT": "/unused/opt"}))
                stack.enter_context(patch.object(self.extraction, "compile_extractor", return_value=root / "extractor"))

                def run_task(binary, base, task, stage, opt):
                    (base / stage / task["id"]).mkdir(parents=True)
                    return dict(stage=stage, task_id=task["id"], snippets=1, verified_ir=1,
                                duplicates=0, parse_failed=0, covered_functions=1, f0=1)

                worker = stack.enter_context(patch.object(self.extraction, "run_task", side_effect=run_task))
                stack.enter_context(redirect_stdout(io.StringIO()))
                self.extraction.main(["--out", str(root / "output")] if explicit else [])
                output = Path((root / "work/last-run.txt").read_text().strip())
                self.assertEqual(output.parent, root if explicit else root / "work")
                self.assertEqual(worker.call_count, 40)
                with (output / "coverage.csv").open(newline="") as stream:
                    rows = list(csv.DictReader(stream))
                self.assertEqual(len(rows), 40)
                self.assertEqual({row["answer_snippets"] for row in rows}, {"1"})
                self.assertEqual((published / "coverage.csv").read_text(), "published\n")
