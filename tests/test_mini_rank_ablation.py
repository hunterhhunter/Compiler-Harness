"""Regression tests for localization scores over paired modules."""
import unittest

from benchmarks.llvm_opt_mini.rank_ablation import summaries


def entry(arm, case, rank, elapsed):
    return dict(arm=arm, case=case, case_id=case, rank=rank, seconds=elapsed, session=arm + case)


class RankAblationTests(unittest.TestCase):
    def test_paired_changes_are_matched_by_task_and_absence_is_failure(self):
        rows = [
            entry("full", "a", 1, 2.5), entry("full", "b", 3, 1.5),
            entry("no_run_opt", "b", 1, 8), entry("no_run_opt", "a", 0, 300),
        ]
        stats, changes = summaries(rows)
        self.assertEqual([(r["top1"], r["top3"], r["mean_seconds"]) for r in stats],
                         [(0.5, 1, 2), (0.5, 0.5, 154)])
        self.assertEqual([(r["case"], r["metric"]) for r in changes],
                         [("a", "top1"), ("b", "top1"), ("a", "top3")])

    def test_unbalanced_panels_and_duplicate_submissions_rejected(self):
        full = entry("full", "a", 2, 1)
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            summaries([full, full])
        with self.assertRaisesRegex(ValueError, "Unpaired"):
            summaries([full, entry("no_compare_cost", "b", 1, 2)])
