"""seed / gamut / shaders header directives and P011/P012/P014 (Blender 2.x port).

Pins the port parser to the canonical noisemaker 2.x parser.js behavior for the
three header directives and their diagnostics. Stdlib unittest only.

Guard order pinned here for all directives (seed P011, gamut P012, migration
P013, shaders P014): duplicate check -> "must appear before other statements"
-> "must follow the search directive" -> value validation.

Line-break asymmetry pinned here (canonical parser.js): seed, gamut and
migration do NOT require a same-line value and do NOT reject same-line
trailing directives or statements, while shaders requires both.
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "blender"))

from noisemaker_blender.compiler.parser import SyntaxError_, parse_source  # noqa: E402

CHAIN = "noise().write(o0)\n"
SEED_MSG = "The seed must be a whole number from 0 to 4294967295"
MIGRATION_MSG = "The migration revision must be a whole number from 1 to 4294967295"
SHADERS_MSG = "must be a 1.x version"
SHADERS_ACCEPT = ("1", "1.0", "1.0.353")
# Whole NUMBER token, rejected by /^1(?:\.(?:0|[1-9][0-9]*)){0,2}$/.
SHADERS_REJECT = ("2", "0", "1.01", "1.0.0.1", "1.0.0.0")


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

    def assertLocation(self, diagnostic, line, column):
        self.assertEqual({"line": line, "column": column},
                         {k: diagnostic["location"][k] for k in ("line", "column")})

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
        self.assertLocation(d, 3, 1)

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

    # ---- guard order: duplicate -> after statements -> before search -> value ----
    def test_guard_order_duplicate_wins_over_value(self):
        # Second occurrence is invalid by value; the duplicate guard still wins.
        for name, code, src in (("seed", "P011", program("seed 5", "seed nope")),
                                ("gamut", "P012", program("gamut p3", "gamut srgb")),
                                ("shaders", "P014", program("shaders 1.0", "shaders 2")),
                                ("migration", "P013", program("migration 1", "migration 0"))):
            with self.subTest(name=name):
                self.assertDiag(self.diag(src), code,
                                f"Only one {name} directive is allowed per program")

    def test_guard_order_statements_win_over_search(self):
        # Body before search: "must appear before other statements" wins over
        # "must follow the search directive" for every directive.
        for name, code, value in (("seed", "P011", "1"), ("gamut", "P012", "p3"),
                                  ("shaders", "P014", "1.0"),
                                  ("migration", "P013", "1")):
            with self.subTest(name=name):
                d = self.diag(f"noise().write(o0)\n{name} {value}\n")
                self.assertDiag(d, code,
                                f"'{name}' directive must appear before other statements")
                self.assertLocation(d, 2, 1)

    def test_guard_order_statements_win_over_value(self):
        for name, code in (("seed", "P011"), ("gamut", "P012"),
                           ("shaders", "P014"), ("migration", "P013")):
            with self.subTest(name=name):
                source = "noise().write(o0)\n" + name + " bogus\n"
                self.assertDiag(self.diag(source), code,
                                f"'{name}' directive must appear before other statements")

    def test_each_directive_must_follow_search(self):
        for name, code, value in (("seed", "P011", "1"), ("gamut", "P012", "p3"),
                                  ("shaders", "P014", "1.0"),
                                  ("migration", "P013", "1")):
            with self.subTest(name=name):
                d = self.diag(f"{name} {value}\nsearch synth\n" + CHAIN)
                self.assertDiag(d, code,
                                f"'{name}' directive must follow the search directive")
                self.assertLocation(d, 1, 1)

    # ---- newline / trailer asymmetry: seed + gamut accept, shaders rejects ----
    def test_seed_accepts_value_on_following_line(self):
        self.assertEqual(self.value(program("seed", "3"), "seed"), 3)

    def test_gamut_accepts_value_on_following_line(self):
        self.assertEqual(self.value(program("gamut", "p3"), "gamut"), "p3")

    def test_migration_accepts_value_on_following_line(self):
        self.assertEqual(self.value(program("migration", "1"), "migration"), 1)

    def test_seed_missing_value_at_eof(self):
        # Value token is the chain ident, so the line number is the chain's.
        d = self.diag("search synth\nseed\n" + CHAIN)
        self.assertDiag(d, "P011", SEED_MSG)
        self.assertLocation(d, 3, 1)

    def test_seed_value_on_following_line_then_chain(self):
        source = "search synth\nseed\n7\n" + CHAIN
        self.assertEqual(self.value(source, "seed"), 7)
        self.assertEqual(len(parse_source(source)["plans"]), 1)

    def test_seed_accepts_same_line_trailing_directive(self):
        result = parse_source(program("seed 3 gamut p3"))
        self.assertEqual(result["seed"]["value"], 3)
        self.assertEqual(result["gamut"]["value"], "p3")

    def test_seed_accepts_same_line_trailing_statement(self):
        result = parse_source(program("seed 7 noise().write(o0)"))
        self.assertEqual(result["seed"]["value"], 7)
        self.assertEqual(len(result["plans"]), 2)

    def test_gamut_accepts_same_line_trailing_directive(self):
        result = parse_source(program("gamut p3 seed 5"))
        self.assertEqual(result["gamut"]["value"], "p3")
        self.assertEqual(result["seed"]["value"], 5)

    def test_gamut_same_line_trailing_token_is_not_a_header_diagnostic(self):
        # 'gamut p3 p3' is not rejected by the gamut directive: the header is
        # accepted and the remaining 'p3' becomes a chain statement (P001).
        d = self.diag(program("gamut p3 p3"))
        self.assertDiag(d, "P001", "Expect '('")
        self.assertLocation(d, 3, 1)

    def test_shaders_rejects_value_on_following_line(self):
        d = self.diag(program("shaders", "1.0"))
        self.assertDiag(d, "P014", SHADERS_MSG)
        self.assertLocation(d, 3, 1)

    def test_shaders_rejects_same_line_trailing_token(self):
        d = self.diag(program("shaders 1.0 extra"))
        self.assertDiag(d, "P014", "Unexpected token 'extra' in shaders directive")
        self.assertLocation(d, 2, 13)

    def test_shaders_requires_zero_gap_dotted_segments(self):
        d = self.diag(program("shaders 1 . 0"))
        self.assertDiag(d, "P014", "Unexpected token '.' in shaders directive")
        self.assertLocation(d, 2, 11)

    def test_shaders_rejects_dangling_dot(self):
        d = self.diag(program("shaders 1.0."))
        self.assertDiag(d, "P014", "Unexpected token '.' in shaders directive")
        self.assertLocation(d, 2, 12)

    def test_shaders_accepts_semicolon_and_comment_trailers(self):
        for src in ("shaders 1.0;", "shaders 1.0 // note"):
            with self.subTest(src=src):
                self.assertEqual(self.value(program(src), "shaders"), "1.0")

    def test_shaders_version_regex_boundaries(self):
        for version in SHADERS_ACCEPT:
            with self.subTest(version=version):
                self.assertEqual(self.value(program("shaders " + version), "shaders"), version)
        for version in SHADERS_REJECT:
            with self.subTest(version=version):
                d = self.diag(program("shaders " + version))
                self.assertDiag(d, "P014", SHADERS_MSG)

    def test_shaders_non_number_uses_bare_version_message(self):
        d = self.diag(program("shaders x"))
        self.assertDiag(d, "P014", SHADERS_MSG)
        self.assertNotIn("'x'", d["message"])

    def test_migration_value_and_duplicate(self):
        self.assertEqual(self.value(program("migration 1"), "migration"), 1)
        for src in ("migration 0", "migration 1.5"):
            with self.subTest(src=src):
                self.assertDiag(self.diag(program(src)), "P013", MIGRATION_MSG)
        self.assertDiag(self.diag(program("migration 1", "migration 2")), "P013",
                        "Only one migration directive is allowed per program")

    def test_header_directives_combine_in_any_order(self):
        result = parse_source(program("seed 2", "gamut p3", "shaders 1.0"))
        self.assertEqual(result["seed"]["value"], 2)
        self.assertEqual(result["gamut"]["value"], "p3")
        self.assertEqual(result["shaders"]["value"], "1.0")


if __name__ == "__main__":
    unittest.main()
