"""Check semantic verdicts end-to-end with a real solver when available."""

import unittest
from pathlib import Path

from tests.support import HarnessCase
from tests.test_alive2_oracle import ALIVE_TV
from tests.test_validation import IDENTITY, LOW_HALF, MASK, SHIFT

# Use concrete inputs for counterexample replay and when an assumption
# consumes an extra use of %x.
SHIFT_INPUT, IDENTITY_INPUT, MASK_INPUT = (
    ir.replace("(i8 %x)", "(i8 noundef %x)") for ir in (SHIFT, IDENTITY, MASK)
)


@unittest.skipUnless(ALIVE_TV, "Set ALIVE_TV for integration with a real solver")
class Alive2Integration(HarnessCase):
    def setUp(self):
        super().setUp()
        self.new_runtime(alive_tv=Path(ALIVE_TV).resolve(), timeout_s=30)

    def test_counterexample_replays_and_mask_repairs_it(self):
        bad = self.call("verify_transform", source=SHIFT_INPUT, target=IDENTITY_INPUT,
                        expected="counterexample")
        x = bad["input"]["x"]["value"]
        self.assertIs(type(x), int)
        self.assertTrue(128 <= x <= 255)
        self.assertEqual((bad["source_result"], bad["target_result"]), (x & 127, x))
        repaired = self.call("verify_transform", source=SHIFT_INPUT, target=MASK_INPUT,
                             parent=bad["candidate_version"], expected="verified")
        self.assertNotEqual(bad["candidate_version"], repaired["candidate_version"])

    def test_assumption_does_not_leak_into_unconditional_proof(self):
        self.call("verify_transform", source=SHIFT_INPUT, target=IDENTITY_INPUT,
                  conditions=LOW_HALF, expected="verified")
        self.call("verify_transform", source=SHIFT_INPUT, target=IDENTITY_INPUT,
                  expected="counterexample")

    def test_removing_nsw_refines_but_adding_it_can_introduce_poison(self):
        add = "define i8 @f(i8 %x) { %a = add i8 %x, 1\n ret i8 %a }"
        nsw = add.replace("add i8", "add nsw i8")
        self.call("verify_transform", source=nsw, target=add, expected="verified")
        self.call("verify_transform", source=add, target=nsw, expected="counterexample")
