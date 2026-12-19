"""Reference guards for surface-reference lexing and palette index shape."""

import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler.lexer import lex
from noisemaker_blender.compiler.palette_expansion import expand_palette


def token_types(src):
    return [(t["type"], t["lexeme"]) for t in lex(src) if t["type"] != "EOF"]


class SurfaceReferenceBoundaryTests(unittest.TestCase):
    def test_bare_references_lex_as_reference_tokens(self):
        cases = (
            ("o3", "OUTPUT_REF"),
            ("s2", "SOURCE_REF"),
            ("vol1", "VOL_REF"),
            ("geo4", "GEO_REF"),
            ("xyz5", "XYZ_REF"),
            ("vel6", "VEL_REF"),
            ("rgba7", "RGBA_REF"),
            ("mesh0", "MESH_REF"),
        )
        for src, expected in cases:
            with self.subTest(src=src):
                self.assertEqual(token_types(src), [(expected, src)])

    def test_identifier_that_starts_with_a_reference_stays_an_identifier(self):
        for name in ("o0foo", "s1bar", "vol1x", "geo2y", "xyz3z", "vel4w", "rgba5v", "mesh6u", "o0_1"):
            with self.subTest(name=name):
                self.assertEqual(token_types(name), [("IDENT", name)])


class PaletteIndexShapeTests(unittest.TestCase):
    def test_integer_index_expands(self):
        self.assertIsNotNone(expand_palette(1))
        self.assertIsNotNone(expand_palette(3.0))

    def test_non_integer_and_non_finite_indexes_return_none(self):
        for value in (float("nan"), float("inf"), float("-inf"), 1.5, "1", None, True, [], {}):
            with self.subTest(value=value):
                self.assertIsNone(expand_palette(value))

    def test_out_of_range_index_returns_none(self):
        self.assertIsNone(expand_palette(0))
        self.assertIsNone(expand_palette(-1))
        self.assertIsNone(expand_palette(56))

    def test_expanded_modes_are_integers(self):
        entry = expand_palette(1)
        self.assertEqual(entry["paletteMode"], 3)
        self.assertTrue(all(math.isfinite(c) for c in entry["paletteOffset"]))


if __name__ == "__main__":
    unittest.main()
