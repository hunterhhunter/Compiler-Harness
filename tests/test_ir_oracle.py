"""Establish ground truth for the checked-in inputs with real LLVM tools."""

import ctypes
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.support import FIXTURES, fixture, opt_path


class IROracle(unittest.TestCase):
    def test_all_positive_inputs_verify_in_text_and_bitcode_form(self):
        paths = sorted(FIXTURES.glob("*.ll"))
        self.assertTrue(paths)
        for path in paths:
            with self.subTest(file=path.name):
                bc = subprocess.check_output(
                    [opt_path(), "-passes=verify", "-o", "-", path], timeout=15,
                )
                self.assertTrue(bc.startswith(b"BC\xc0\xde"))
                subprocess.run([opt_path(), "-passes=verify", "-disable-output", "-"],
                               input=bc, check=True, timeout=15)

    def test_baseline_already_folds_both_shift_widths(self):
        for width, mask in ((8, 127), (16, 32767)):
            with self.subTest(width=width):
                ir = fixture("shift.ll").split("\n\n")[0].replace("i8", f"i{width}")
                result = subprocess.run(
                    [opt_path(), "-S", "-passes=default<O3>", "-o", "-", "-"],
                    input=ir, text=True, capture_output=True, check=True, timeout=15,
                )
                self.assertIn(f"and i{width} %x, {mask}", result.stdout)
                self.assertNotRegex(result.stdout, r"= (shl|lshr) ")

    def test_all_concrete_shift_inputs_and_the_wrong_mask(self):
        # Compile only this repository's tiny, self-contained integer examples.
        # Do not execute user models, solver output or external benchmark IR.
        for width, ctype in ((8, ctypes.c_uint8), (16, ctypes.c_uint16)):
            with self.subTest(width=width), tempfile.TemporaryDirectory() as tmp:
                so = Path(tmp) / "shift.so"
                ir = fixture("shift.ll").replace("i8", f"i{width}")
                subprocess.run(
                    [opt_path().with_name("clang"), "-shared", "-fPIC", "-O0",
                     "-Wno-override-module", "-x", "ir", "-", "-o", so],
                    input=ir, text=True, check=True, timeout=30,
                )
                library = ctypes.CDLL(str(so))
                for fn in (library.src, library.tgt):
                    fn.argtypes = [ctype]
                    fn.restype = ctype
                top_bit = 1 << (width - 1)
                for x in range(1 << width):
                    source, identity = library.src(x), library.tgt(x)
                    self.assertEqual(source, x & (top_bit - 1), x)
                    self.assertEqual(identity, x, x)
                    self.assertEqual(source != identity, x >= top_bit, x)
                if width == 16:
                    self.assertNotEqual(library.src(128), 128 & 127)
