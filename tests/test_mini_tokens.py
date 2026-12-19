"""Token aggregation uses exported counters without contacting a model."""
from contextlib import redirect_stderr, redirect_stdout
import csv
import io
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from benchmarks.llvm_opt_mini.tokens import main, summarize


PUBLISHED = Path(__file__).resolve().parents[1] / "experiments/mini-rank-ablation"


def session():
    return dict(case_id="case01", arm="ir", batch="batch01", session="s001",
                input_tokens="100", cached_input_tokens="80", uncached_input_tokens="20",
                output_tokens="10", reasoning_output_tokens="4", total_tokens="110")


class TokenSummaryTests(unittest.TestCase):
    def test_cached_and_reasoning_tokens_are_not_added_twice(self):
        rows = summarize([session()])
        self.assertEqual([row["arm"] for row in rows], ["ir", "all"])
        self.assertEqual(rows[0]["total_tokens"], 110)
        self.assertEqual(rows[0]["cached_input_pct"], 80.0)
        self.assertEqual(rows[0]["mean_total_tokens"], 110.0)

    def test_same_session_name_in_different_batches_is_allowed(self):
        other = {**session(), "batch": "batch02", "arm": "full"}
        rows = summarize([session(), other])
        self.assertEqual(rows[-1]["sessions"], 2)
        self.assertEqual(rows[-1]["total_tokens"], 220)

    def test_duplicates_empty_input_and_invalid_counts_are_rejected(self):
        cases = [[], [session(), session()]]
        for field, value in (("input_tokens", "99"), ("total_tokens", "190"),
                             ("reasoning_output_tokens", "11"), ("cached_input_tokens", "-1"),
                             ("output_tokens", "1.5"), ("arm", "all"), ("batch", "")):
            cases.append([{**session(), field: value}])
        cases.append([session(), {**session(), "session": "s002"}])
        for rows in cases:
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                summarize(rows)

    def test_zero_input_has_zero_cache_percentage(self):
        row = {**session(), "input_tokens": "0", "cached_input_tokens": "0",
               "uncached_input_tokens": "0", "total_tokens": "10"}
        self.assertEqual(summarize([row])[0]["cached_input_pct"], 0.0)

    def test_published_summary_matches_all_120_sessions(self):
        with (PUBLISHED / "tokens-by-session.csv").open(newline="", encoding="utf-8") as stream:
            rows = summarize(csv.DictReader(stream))
        self.assertEqual([row["sessions"] for row in rows], [20] * 6 + [120])
        self.assertEqual(rows[-1]["total_tokens"], 32461002)
        with redirect_stdout(io.StringIO()) as output:
            main([str(PUBLISHED / "tokens-by-session.csv"), "--check",
                  str(PUBLISHED / "token-summary.csv")])
        self.assertIn("120 sessions: summary matches", output.getvalue())

    def test_cli_writes_only_new_files_and_reports_mismatch(self):
        with TemporaryDirectory() as directory:
            output = Path(directory) / "summary.csv"
            source = str(PUBLISHED / "tokens-by-session.csv")
            main([source, "--out", str(output)])
            self.assertEqual(output.read_bytes(), (PUBLISHED / "token-summary.csv").read_bytes())
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                main([source, "--out", str(output)])
            self.assertEqual(error.exception.code, 2)
            output.write_text("different\n")
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                main([source, "--check", str(output)])
            self.assertEqual(error.exception.code, 2)
            self.assertEqual(output.read_text(), "different\n")
