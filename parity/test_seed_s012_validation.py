"""_seed argument validation contracts in the 2.x Blender compiler.

S012 covers a ``_seed`` that is present but not a whole number in
[0, 4294967295]; S013 covers a random call used as the seed. Integer
literals compile cleanly and draw the same seed on every compile.
"""

import os
import sys
import unittest

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_BLENDER_DIR = os.path.join(_REPO, "blender")
if _BLENDER_DIR not in sys.path:
    sys.path.insert(0, _BLENDER_DIR)

from noisemaker_blender.compiler import CompilationError, compile_graph

HEADER = "search synth, filter\n"


def run(body):
    try:
        return {"graph": compile_graph(HEADER + body), "error": None}
    except CompilationError as error:
        return {"graph": None, "error": error.diagnostics}


def codes(result):
    return [d["code"] for d in result["error"]]


def seeds(result):
    return [p["uniforms"].get("seed") for p in result["graph"]["passes"]]


class SeedS012Tests(unittest.TestCase):
    """Non-integer and non-finite seeds are S012, never a silent default."""

    def assert_s012(self, body):
        result = run(body)
        self.assertIsNotNone(result["error"], body)
        self.assertEqual(codes(result), ["S012"], body)
        diag = result["error"][0]
        self.assertEqual(diag["severity"], "error")
        self.assertIn("_seed must be a whole number from 0 to 4294967295",
                      diag["message"])
        return diag

    def test_float_literal(self):
        diag = self.assert_s012("noise(_seed: 1.5).write(o0)\nrender(o0)")
        self.assertEqual(diag["identifier"], "1.5")
        self.assertEqual(diag["location"], {"line": 2, "column": 14})

    def test_negative_float_and_integer(self):
        self.assert_s012("noise(_seed: -0.5).write(o0)\nrender(o0)")
        diag = self.assert_s012("noise(_seed: -1).write(o0)\nrender(o0)")
        self.assertEqual(diag["identifier"], "-1")

    def test_non_finite_values(self):
        # A literal zero divisor is deferred by the parser and reported at that
        # deferred node; the seed check never folds it to inf/NaN.
        diag = self.assert_s012("noise(_seed: 1/0).write(o0)\nrender(o0)")
        self.assertEqual(diag["identifier"], "[Binary]")
        diag = self.assert_s012("noise(_seed: 0/0).write(o0)\nrender(o0)")
        self.assertEqual(diag["identifier"], "[Binary]")

    def test_out_of_range_integer(self):
        self.assert_s012("noise(_seed: 4294967296).write(o0)\nrender(o0)")

    def test_string_and_boolean(self):
        self.assert_s012('noise(_seed: "9").write(o0)\nrender(o0)')
        self.assert_s012("noise(_seed: true).write(o0)\nrender(o0)")

    def test_random_float_helper(self):
        self.assert_s012(
            "noise(_seed: randFloat(0, 1)).write(o0)\nrender(o0)")

    def test_let_bound_identifier(self):
        diag = self.assert_s012("let s = 2\nnoise(_seed: s).write(o0)\nrender(o0)")
        self.assertEqual(diag["location"], {"line": 3, "column": 1})

    def test_let_bound_copy_of_identifier(self):
        self.assert_s012("let s = 2\nlet t = s\nnoise(_seed: t).write(o0)\nrender(o0)")

    def test_inside_maybe_block(self):
        self.assert_s012(
            "noise().maybe(1) { .blur(_seed: 1.5) }.write(o0)\nrender(o0)")

    def test_second_chain_step(self):
        diag = self.assert_s012(
            "noise().write(o1)\nnoise().invert(_seed: 1.5).write(o0)\nrender(o0)")
        self.assertEqual(diag["location"], {"line": 3, "column": 23})

    def test_let_held_effect(self):
        self.assert_s012("let n = noise(_seed: 1.5)\nn().write(o0)\nrender(o0)")


class SeedS012PartUseTests(unittest.TestCase):
    """``use(part, _seed: ...)`` runs its own S012/S013 contract on the use node."""

    PART = "part p { noise() }\n"

    def assert_use_s012(self, tail):
        diag = SeedS012Tests.assert_s012(self, self.PART + tail)
        self.assertEqual(diag["identifier"], "[Use]")
        return diag

    def test_float_literal(self):
        diag = self.assert_use_s012("use(p, _seed: 1.5).write(o0)\nrender(o0)")
        self.assertEqual(diag["location"], {"line": 3, "column": 1})

    def test_negative_value(self):
        self.assert_use_s012("use(p, _seed: -1).write(o0)\nrender(o0)")
        self.assert_use_s012("use(p, _seed: -0.5).write(o0)\nrender(o0)")

    def test_string_literal(self):
        self.assert_use_s012('use(p, _seed: "9").write(o0)\nrender(o0)')

    def test_boolean_literal(self):
        self.assert_use_s012("use(p, _seed: true).write(o0)\nrender(o0)")

    def test_random_float_helper_is_s012_not_s013(self):
        self.assert_use_s012("use(p, _seed: randFloat(0,1)).write(o0)\nrender(o0)")

    def test_picked_part_seed(self):
        self.assert_use_s012("use(pick(p), _seed: 1.5).write(o0)\nrender(o0)")

    def test_non_finite_values(self):
        self.assert_use_s012("use(p, _seed: 1/0).write(o0)\nrender(o0)")
        self.assert_use_s012("use(p, _seed: 0/0).write(o0)\nrender(o0)")

    def test_out_of_range_integer(self):
        self.assert_use_s012("use(p, _seed: 4294967296).write(o0)\nrender(o0)")

    def test_let_bound_identifier(self):
        diag = self.assert_use_s012(
            "let z = 2\nuse(p, _seed: z).write(o0)\nrender(o0)")
        self.assertEqual(diag["location"], {"line": 4, "column": 1})

    def test_let_bound_negative_identifier(self):
        self.assert_use_s012(
            "let z = -1\nuse(p, _seed: z).write(o0)\nrender(o0)")

    def test_no_silent_default_seed(self):
        # A rejected part seed must not fall back to the program seed (1).
        result = run(self.PART + "use(p, _seed: 1.5).write(o0)\nrender(o0)")
        self.assertIsNone(result["graph"])

    def test_random_value_is_s013_not_s012(self):
        result = run(self.PART + "use(p, _seed: randInt(1,5)).write(o0)\nrender(o0)")
        self.assertEqual(codes(result), ["S013"])
        self.assertEqual(result["error"][0]["identifier"], "[Use]")


class SeedS013Tests(unittest.TestCase):
    """Random draws cannot supply _seed: the value must be authored."""

    def assert_s013(self, body):
        result = run(body)
        self.assertIsNotNone(result["error"], body)
        self.assertEqual(codes(result), ["S013"], body)
        diag = result["error"][0]
        self.assertEqual(diag["severity"], "error")
        self.assertIn("A random call cannot set _seed: it must be a literal",
                      diag["message"])
        return diag

    def test_rand_int(self):
        self.assert_s013("noise(_seed: randInt(1, 5)).write(o0)\nrender(o0)")

    def test_pick(self):
        self.assert_s013("noise(_seed: pick(1, 2, 3)).write(o0)\nrender(o0)")

    def test_rand_int_in_expression(self):
        self.assert_s013("noise(_seed: randInt(1,5)*2).write(o0)\nrender(o0)")

    def test_rand_int_with_its_own_seed(self):
        self.assert_s013(
            "noise(_seed: randInt(1,5, seed: 3)).write(o0)\nrender(o0)")

    def test_part_use_seed(self):
        diag = self.assert_s013(
            "part p { noise() }\nuse(p, _seed: randInt(1,5)).write(o0)\nrender(o0)")
        self.assertEqual(diag["identifier"], "[Use]")

    def test_random_let_is_not_a_seed_literal(self):
        result = run("let r = randInt(1,5)\nnoise(_seed: r).write(o0)\nrender(o0)")
        self.assertEqual(codes(result), ["S012"])


class ValidSeedTests(unittest.TestCase):
    """Whole-number literals compile cleanly and draw deterministically."""

    def assert_clean(self, body, expected):
        result = run(body)
        self.assertIsNone(result["error"], body)
        self.assertEqual(seeds(result)[0], expected)
        again = run(body)
        self.assertEqual(seeds(again)[0], expected)
        return result

    def test_zero(self):
        self.assert_clean("noise(_seed: 0).write(o0)\nrender(o0)", 86)

    def test_nine(self):
        self.assert_clean("noise(_seed: 9).write(o0)\nrender(o0)", 92)

    def test_nine_as_whole_float(self):
        self.assert_clean("noise(_seed: 9.0).write(o0)\nrender(o0)", 92)

    def test_negative_zero(self):
        self.assert_clean("noise(_seed: -0).write(o0)\nrender(o0)", 86)

    def test_upper_bound(self):
        self.assert_clean("noise(_seed: 4294967295).write(o0)\nrender(o0)", 17)

    def test_two_calls_keep_their_own_seeds(self):
        result = self.assert_clean(
            "noise(_seed: 9).write(o0)\nnoise(_seed: 0).write(o1)\nrender(o0)", 92)
        self.assertEqual([s for s in seeds(result) if s is not None], [92, 86])

    def test_program_seed_does_not_override_call_seed(self):
        self.assert_clean("seed 3\nnoise(_seed: 9).write(o0)\nrender(o0)", 92)

    def test_part_use_seed(self):
        result = run("part p { noise() }\nuse(p, _seed: 9).write(o0)\nrender(o0)")
        self.assertIsNone(result["error"])
        self.assertEqual(seeds(result)[0], 79)

    def test_part_use_seed_inside_pick(self):
        result = run("part p { noise() }\npart q { blur() }\n"
                     "use(pick(p,q), _seed: 9).write(o0)\nrender(o0)")
        self.assertIsNone(result["error"])
        self.assertEqual(seeds(result)[0], 79)


if __name__ == "__main__":
    unittest.main()
