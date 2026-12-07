"""Discrete integer exact f32 range, Math.round coercion, S016, and std140 packing tests."""

from __future__ import annotations

import os
import struct
import sys
import unittest

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_BLENDER_DIR = os.path.join(_REPO, "blender")
if _BLENDER_DIR not in sys.path:
    sys.path.insert(0, _BLENDER_DIR)

from noisemaker_blender.backend import std140
from noisemaker_blender.compiler.compile import compile as compile_dsl
from noisemaker_blender.compiler.discrete_int import (
    DISCRETE_INT_LIMIT,
    coerce_discrete_int,
    is_valid_discrete_int_bound,
    round_discrete_canonical,
)


class DiscreteIntTests(unittest.TestCase):
    def test_bounds_and_math_round_semantics(self):
        self.assertEqual(DISCRETE_INT_LIMIT, 16777216)
        self.assertTrue(is_valid_discrete_int_bound(0))
        self.assertTrue(is_valid_discrete_int_bound(16777215))
        self.assertTrue(is_valid_discrete_int_bound(-16777215))
        self.assertFalse(is_valid_discrete_int_bound(16777216))
        self.assertFalse(is_valid_discrete_int_bound(-16777216))
        self.assertFalse(is_valid_discrete_int_bound(1.5))
        self.assertFalse(is_valid_discrete_int_bound(float("nan")))
        self.assertFalse(is_valid_discrete_int_bound(float("inf")))
        self.assertFalse(is_valid_discrete_int_bound(True))

        # Math.round semantics: half toward +infinity.
        self.assertEqual(round_discrete_canonical(-2.5), -2)
        self.assertEqual(round_discrete_canonical(2.5), 3)
        self.assertEqual(round_discrete_canonical(-0.5), 0)
        self.assertEqual(round_discrete_canonical(-0.0), 0)
        self.assertEqual(round_discrete_canonical(0.5), 1)

        # Rounding happens before clamping.
        self.assertEqual(coerce_discrete_int(-2.5, -10, 10), (True, -2, False))
        self.assertEqual(coerce_discrete_int(2.5, -10, 10), (True, 3, False))
        self.assertEqual(coerce_discrete_int(2.5, 0, 2), (True, 2, True))
        self.assertEqual(coerce_discrete_int(0.49999999999999994, 0, 10), (True, 0, False))
        self.assertEqual(coerce_discrete_int(-0.5000000000000001, -10, 10), (True, -1, False))
        self.assertEqual(coerce_discrete_int(16777215.5, -100, 100), (False, None, False))
        self.assertEqual(coerce_discrete_int(-16777215.5, -16777215, 100), (True, -16777215, False))
        self.assertEqual(coerce_discrete_int(16777216, -100, 100), (False, None, False))
        self.assertEqual(coerce_discrete_int(-16777216, -100, 100), (False, None, False))

    def test_validator_rounds_int_and_emits_s016_on_overflow(self):
        res_round = compile_dsl("search synth\nnoise(seed: 2.5, octaves: 3).write(o0)\nrender(o0)\n")
        self.assertEqual(res_round["diagnostics"], [])
        self.assertEqual(res_round["plans"][0]["chain"][0]["args"]["seed"], 3)

        res_overflow = compile_dsl("search synth\nnoise(seed: 16777216).write(o0)\nrender(o0)\n")
        codes = [d["code"] for d in res_overflow["diagnostics"]]
        self.assertIn("S016", codes)

        res_neg_overflow = compile_dsl("search synth\nnoise(seed: -16777216).write(o0)\nrender(o0)\n")
        codes_neg = [d["code"] for d in res_neg_overflow["diagnostics"]]
        self.assertIn("S016", codes_neg)

    def test_std140_packs_discrete_ints_with_math_round_and_refuses_overflow(self):
        fields = [("INT", "a"), ("INT", "b"), ("IVEC2", "v")]
        packed = std140.pack(fields, {"a": -2.5, "b": 2.5, "v": [-2.5, 2.5]})
        raw = packed.tobytes()
        entries, _ = std140.layout(fields)
        offs = {name: off for _t, name, off in entries}
        self.assertEqual(struct.unpack_from("<i", raw, offs["a"])[0], -2)
        self.assertEqual(struct.unpack_from("<i", raw, offs["b"])[0], 3)
        self.assertEqual(struct.unpack_from("<ii", raw, offs["v"]), (-2, 3))

        with self.assertRaises(ValueError):
            std140.pack([("INT", "a")], {"a": 16777215.5})
        with self.assertRaises(ValueError):
            std140.pack([("INT", "a")], {"a": 16777216})
        with self.assertRaises(ValueError):
            std140.pack([("INT", "a")], {"a": -16777216})


if __name__ == "__main__":
    unittest.main()
