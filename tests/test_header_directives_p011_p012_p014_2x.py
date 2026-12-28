"""seed / gamut / shaders header directives and P011/P012/P014 (Blender 2.x port).

Pins the port parser to the canonical noisemaker 2.x parser.js behavior for the
three header directives and their diagnostics. Stdlib unittest only.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "blender"))

from noisemaker_blender.compiler.parser import SyntaxError_, parse_source  # noqa: E402

CHAIN = "noise().write(o0)\n"
SEED_MSG = "The seed must be a whole number from 0 to 4294967295"
SHADERS_MSG = "must be a 1.x version"


def program(*lines):
    return "search synth\n" + "".join(line + "\n" for line in lines) + CHAIN


class HeaderDirectiveTests(unittest.TestCase):
    def diag(self, source):
        try:
            parse_source(source)
        except SyntaxError_ as exc:
            self.assertIsNotNone(exc.diagnostic, f"no diagnostic: {exc}")
            return exc.diagnostic
        self.fail(f"expected a diagnostic for {source!r}")

    def assertDiag(self, diagnostic, code, text):
        self.assertEqual(diagnostic["code"], code)
        self.assertEqual(diagnostic["stage"], "parser")
        self.assertEqual(diagnostic["severity"], "error")
        self.assertIn(text, diagnostic["message"])

    def value(self, source, field):
        return parse_source(source)[field]["value"]

    # ---- seed ----
    def test_seed_values(self):
        for src, expected in (("seed 0", 0), ("seed 42", 42), ("seed 4294967295", 4294967295)):
            with self.subTest(src=src):
                self.assertEqual(self.value(program(src), "seed"), expected)

    def test_seed_invalid(self):
        for src in ("seed -1", "seed 4294967296", "seed 1.5"):
            with self.subTest(src=src):
                self.assertDiag(self.diag(program(src)), "P011", SEED_MSG)

    def test_seed_duplicate(self):
        self.assertDiag(self.diag(program("seed 1", "seed 2")), "P011",
                        "Only one seed directive is allowed per program")

    def test_seed_misordered(self):
        d = self.diag("search synth\n" + CHAIN + "seed 1\n")
        self.assertDiag(d, "P011", "'seed' directive must appear before other statements")
        self.assertEqual({"line": 3, "column": 1},
                         {k: d["location"][k] for k in ("line", "column")})

    # ---- gamut ----
    def test_gamut_valid(self):
        self.assertEqual(self.value(program("gamut p3"), "gamut"), "p3")

    def test_gamut_invalid(self):
        for src in ("gamut srgb", "gamut bad"):
            with self.subTest(src=src):
                self.assertDiag(self.diag(program(src)), "P012", "The gamut must be p3")

    def test_gamut_duplicate(self):
        self.assertDiag(self.diag(program("gamut p3", "gamut p3")), "P012",
                        "Only one gamut directive is allowed per program")

    # ---- shaders ----
    def test_shaders_values(self):
        for src, expected in (("shaders 1", "1"), ("shaders 1.0", "1.0"),
                              ("shaders 1.0.353", "1.0.353")):
            with self.subTest(src=src):
                self.assertEqual(self.value(program(src), "shaders"), expected)

    def test_shaders_invalid_version(self):
        d = self.diag(program("shaders 2"))
        self.assertDiag(d, "P014", SHADERS_MSG)
        self.assertIn("'2'", d["message"])

    def test_shaders_duplicate(self):
        self.assertDiag(self.diag(program("shaders 1", "shaders 1.0")), "P014",
                        "Only one shaders directive is allowed per program")


if __name__ == "__main__":
    unittest.main()
