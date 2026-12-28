#!/usr/bin/env python3
"""Mixed positional + keyword effect arguments bind sequentially (2.x DSL).

Pinned here, through the real ``compile`` entry point and the real effect
catalog (stdlib ``unittest`` only; no bpy, no pytest):

* a positional prefix keeps the slots it filled once keywords follow, and a
  keyword only claims its own parameter -- it never shifts or overwrites a
  value already bound positionally;
* a positional that has no free slot left after the keywords claimed theirs
  (``solid(color: #ff0000, alpha: 0.5, 1)``) is rejected with ``S009`` at the
  first leftover positional instead of silently rebinding ``color``;
* keywords in any order after the positional prefix resolve to exactly the
  same parameters and diagnostics as the all-keyword form, and a duplicated
  keyword resolves to its last value with no extra diagnostic.
"""

import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile, lex, parse  # noqa: E402


def source(body, namespace="synth"):
    return "search %s\n%s.write(o0)\nrender(o0)" % (namespace, body)


def resolved(body, namespace="synth"):
    result = compile(source(body, namespace))
    codes = [d["code"] for d in result.get("diagnostics", [])]
    return result["plans"][0]["chain"][0]["args"], codes


def diagnostics(body, namespace="synth"):
    result = compile(source(body, namespace))
    return [
        (d["code"], d["location"]["line"], d["location"]["column"])
        for d in result.get("diagnostics", [])
    ]


class PositionalPrefixTests(unittest.TestCase):
    def test_positional_prefix_survives_trailing_keywords(self):
        args, codes = resolved("noise(7, type: 10, seed: 3)")
        self.assertEqual([], codes)
        self.assertEqual(7, args["octaves"])
        self.assertEqual(10, args["type"])
        self.assertEqual(3, args["seed"])

    def test_keyword_claims_its_own_slot_only(self):
        # 'octaves' is keyword-bound; the positional fills 'type' and no more.
        args, codes = resolved("noise(7, octaves: 4)")
        self.assertEqual([], codes)
        self.assertEqual(7, args["type"])
        self.assertEqual(4, args["octaves"])

    def test_two_positionals_keep_both_slots(self):
        args, codes = resolved("noise(7, 3, seed: 5)")
        self.assertEqual([], codes)
        self.assertEqual(7, args["type"])
        self.assertEqual(3, args["octaves"])
        self.assertEqual(5, args["seed"])

    def test_positional_prefix_matches_all_keyword_form(self):
        mixed, mixed_codes = resolved("noise(7, 3, seed: 5)")
        named, named_codes = resolved("noise(type: 7, octaves: 3, seed: 5)")
        self.assertEqual([], mixed_codes)
        self.assertEqual([], named_codes)
        self.assertEqual(named, mixed)


class KeywordOrderTests(unittest.TestCase):
    def test_keyword_order_is_irrelevant(self):
        one, one_codes = resolved("noise(7, type: 10, seed: 3)")
        two, two_codes = resolved("noise(7, seed: 3, type: 10)")
        self.assertEqual([], one_codes)
        self.assertEqual([], two_codes)
        self.assertEqual(one, two)

    def test_mixed_matches_all_keyword_form(self):
        mixed, mixed_codes = resolved("noise(7, seed: 3, type: 10)")
        named, named_codes = resolved("noise(octaves: 7, type: 10, seed: 3)")
        self.assertEqual([], mixed_codes)
        self.assertEqual([], named_codes)
        self.assertEqual(named, mixed)

    def test_mixed_matches_all_keyword_form_for_other_effects(self):
        pairs = [
            # type, octaves and seed are claimed, so the positional takes scaleX.
            ("noise(3, octaves: 4, type: 10, seed: 5)",
             "noise(scaleX: 3, octaves: 4, type: 10, seed: 5)"),
            ("solid(#ff0000, alpha: 0.5)",
             "solid(alpha: 0.5, color: #ff0000)"),
        ]
        for mixed_body, named_body in pairs:
            with self.subTest(mixed=mixed_body):
                mixed, mixed_codes = resolved(mixed_body)
                named, named_codes = resolved(named_body)
                self.assertEqual([], mixed_codes)
                self.assertEqual([], named_codes)
                self.assertEqual(named, mixed)

    def test_trailing_comma_keeps_mixed_binding(self):
        args, codes = resolved("noise(7, type: 10, seed: 3,)")
        self.assertEqual([], codes)
        self.assertEqual(7, args["octaves"])
        self.assertEqual(3, args["seed"])


class MisbindingTests(unittest.TestCase):
    def test_positional_after_keywords_with_no_free_slot_is_rejected(self):
        # color and alpha are both claimed, so the third argument has nowhere
        # sequential to go: S009, never a silent overwrite of color.
        self.assertEqual([("S009", 2, 35)],
                         diagnostics("solid(color: #ff0000, alpha: 0.5, 1)"))

    def test_rejected_call_keeps_the_keyword_values(self):
        args, codes = resolved("solid(color: #ff0000, alpha: 0.5, 1)")
        self.assertEqual(["S009"], codes)
        self.assertEqual([1, 0, 0, 1], args["color"])
        self.assertEqual(0.5, args["alpha"])

    def test_positional_prefix_leaves_first_leftover_positional(self):
        # alpha is the one free slot, so the stray positional is the second.
        self.assertEqual([("S009", 2, 16)],
                         diagnostics("solid(#ff0000, 1, alpha: 0.5)"))
        args, codes = resolved("solid(#ff0000, 1, alpha: 0.5)")
        self.assertEqual(["S009"], codes)
        self.assertEqual([1, 0, 0, 1], args["color"])
        self.assertEqual(0.5, args["alpha"])

    def test_excess_positional_diagnosed_in_either_keyword_order(self):
        for body in ("solid(alpha: 0.5, color: #ff0000, 1)",
                     "solid(color: #ff0000, alpha: 0.5, 1)"):
            with self.subTest(body=body):
                self.assertEqual(["S009"], resolved(body)[1])


class DuplicateKeywordTests(unittest.TestCase):
    def test_duplicate_keyword_last_value_wins_with_positional_prefix(self):
        args, codes = resolved("noise(7, type: 10, seed: 3, seed: 5)")
        self.assertEqual([], codes)
        self.assertEqual(7, args["octaves"])
        self.assertEqual(10, args["type"])
        self.assertEqual(5, args["seed"])

    def test_duplicate_keyword_last_value_wins_alone(self):
        args, codes = resolved("solid(color: #ff0000, color: #00ff00, alpha: 0.5)")
        self.assertEqual([], codes)
        self.assertEqual([0, 1, 0, 1], args["color"])
        self.assertEqual(0.5, args["alpha"])

    def test_duplicate_keyword_equals_single_final_keyword(self):
        dup, dup_codes = resolved("solid(color: #ff0000, color: #00ff00, 0)")
        single, single_codes = resolved("solid(color: #00ff00, alpha: 0)")
        self.assertEqual([], dup_codes)
        self.assertEqual([], single_codes)
        self.assertEqual(single, dup)

    def test_duplicate_keyword_emits_no_extra_diagnostic(self):
        self.assertEqual([], diagnostics("solid(color: #ff0000, color: #00ff00)"))

    def test_duplicate_keyword_keeps_one_ast_entry(self):
        node = parse(lex(source("solid(color: #ff0000, color: #00ff00, alpha: 0.5)")))
        node = node["plans"][0]["chain"][0]
        self.assertEqual(["alpha", "color"], sorted(node["kwargs"]))


class ArgumentShapeTests(unittest.TestCase):
    def test_ast_keeps_positional_prefix_and_kwargs_apart(self):
        node = parse(lex(source("noise(4, type: simplex, seed: 3)")))
        node = node["plans"][0]["chain"][0]
        self.assertEqual(1, len(node["args"]))
        self.assertEqual(["seed", "type"], sorted(node["kwargs"]))
        self.assertTrue(node.get("_mixedArgs"))

    def test_all_keyword_ast_has_no_positionals(self):
        node = parse(lex(source("noise(octaves: 4, type: simplex)")))
        node = node["plans"][0]["chain"][0]
        self.assertEqual([], node["args"])
        self.assertFalse(node.get("_mixedArgs"))


if __name__ == "__main__":
    unittest.main()
