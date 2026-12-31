"""Discrete integer exact f32 range, Math.round coercion, S016, and std140 packing tests."""

from __future__ import annotations

import math
import os
import struct
import sys
import unittest

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_BLENDER_DIR = os.path.join(_REPO, "blender")
if _BLENDER_DIR not in sys.path:
    sys.path.insert(0, _BLENDER_DIR)

from noisemaker_blender.backend import std140
from noisemaker_blender.runtime.func_expr import FuncExpressionError, evaluate
from noisemaker_blender.runtime.pipeline import (
    _resolve_pass_uniforms,
    default_engine,
    resolve_uniform_value,
)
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

        # An evaluated frame value is checked after clamping, because only the
        # clamped result is uploaded.
        self.assertEqual(
            coerce_discrete_int(-DISCRETE_INT_LIMIT, -10, None, True), (True, -10, True)
        )
        self.assertEqual(
            coerce_discrete_int(DISCRETE_INT_LIMIT, None, None, True), (False, None, False)
        )
        self.assertEqual(
            coerce_discrete_int(float("inf"), None, 10, True), (False, None, False)
        )

    def test_exact_limit_endpoints_and_fractional_near_limit(self):
        # Both endpoints of (-2**24, 2**24) are excluded; one step inside is accepted.
        self.assertEqual(coerce_discrete_int(16777215, None, None), (True, 16777215, False))
        self.assertEqual(coerce_discrete_int(-16777215, None, None), (True, -16777215, False))
        self.assertEqual(coerce_discrete_int(16777216.0, None, None), (False, None, False))
        self.assertEqual(coerce_discrete_int(-16777216.0, None, None), (False, None, False))
        # A fractional value inside one ulp of the limit still rounds into range and passes.
        self.assertEqual(coerce_discrete_int(16777215.4, None, None), (True, 16777215, False))
        self.assertEqual(coerce_discrete_int(-16777215.4, None, None), (True, -16777215, False))
        self.assertEqual(coerce_discrete_int(16777215.6, None, None), (False, None, False))
        self.assertEqual(coerce_discrete_int(-16777215.6, None, None), (False, None, False))
        # non-numeric / non-finite inputs are rejected, not coerced to 0.
        for bad in (None, "3", [], {}, object()):
            self.assertEqual(coerce_discrete_int(bad), (False, None, False), repr(bad))
        for bad in (float("nan"), float("inf"), float("-inf"), 1e308):
            self.assertEqual(coerce_discrete_int(bad), (False, None, False), repr(bad))

    def test_python_ints_beyond_the_double_range_never_leak_overflow_error(self):
        # Python ints are unbounded, so a value larger than the binary64 range
        # (10**400) cannot go through float()/math.isfinite() at all. The
        # contract is still "outside the exact range", reported the same way as
        # any other out-of-range value -- never an OverflowError out of a
        # predicate, a coercion, a pack, or a frame resolution.
        huge = 10 ** 400
        for value in (huge, -huge):
            with self.subTest(value="huge" if value > 0 else "-huge"):
                self.assertIs(is_valid_discrete_int_bound(value), False)
                self.assertEqual(coerce_discrete_int(value), (False, None, False))
                with self.assertRaises(ValueError):
                    std140.pack([("INT", "a")], {"a": value})
                with self.assertRaises(ValueError):
                    std140.pack([("IVEC2", "v")], {"v": [value, 1]})
        # Only the clamped result is uploaded for a frame value. A Python int
        # past the binary64 range is an infinity in Number terms, so it is
        # rejected exactly like an authored Infinity frame value.
        binding = {"fn": {"_state": "frame"}, "min": 1, "max": 10}
        with self.assertRaises(ValueError):
            resolve_uniform_value(binding, 0, {"type": "int", "min": 1, "max": 10},
                                  frame_state={"frame": huge})

    def test_bounds_beyond_the_double_range_clamp_without_overflow(self):
        # The same unbounded-int trap sits in the clamp path: converting an
        # authored min/max to float raises OverflowError for 10**400. A bound
        # that large is not a clamp target the result could ever satisfy, so it
        # must fall out of the existing exact-range check as (False, None,
        # False) -- never an OverflowError out of a coercion.
        huge = 10 ** 400
        self.assertEqual(coerce_discrete_int(5, huge, None), (False, None, False))
        self.assertEqual(coerce_discrete_int(5, None, -huge), (False, None, False))
        # A bound beyond the range on the other side is simply inert.
        self.assertEqual(coerce_discrete_int(5, None, huge), (True, 5, False))
        self.assertEqual(coerce_discrete_int(5, -huge, None), (True, 5, False))
        # Finite bounds keep the documented rounding rule.
        self.assertEqual(coerce_discrete_int(0, 0.6, None), (True, 1, True))
        self.assertEqual(coerce_discrete_int(9, None, 4.5), (True, 5, True))
        # An infinite bound is the same trap one step in: int(inf) raises.
        self.assertEqual(
            coerce_discrete_int(5, float("inf"), None), (False, None, False))
        self.assertEqual(
            coerce_discrete_int(5, None, float("-inf")), (False, None, False))

    def test_non_numeric_bounds_are_inert_like_the_reference_clamp(self):
        # reference/02-validator.md §2.1: min/max "are only applied when they
        # are numbers". A string/list/dict/bool authored where a bound belongs
        # must leave the value unclamped, not raise TypeError out of the
        # coercion (which then escapes the pipeline's frame-function path).
        for bound in ("10", "4", [], [4], {}, {"min": 1}, True, False):
            with self.subTest(bound=bound):
                self.assertEqual(coerce_discrete_int(5, bound, None), (True, 5, False))
                self.assertEqual(coerce_discrete_int(5, None, bound), (True, 5, False))
                self.assertEqual(
                    coerce_discrete_int(5, bound, bound, True), (True, 5, False))
        # A usable number on the other side still clamps.
        self.assertEqual(coerce_discrete_int(5, "1", 4), (True, 4, True))
        self.assertEqual(coerce_discrete_int(5, 6, "9"), (True, 6, True))

    def test_inverted_bounds_follow_the_reference_clamp_early_return(self):
        # reference/02-validator.md §2.1: clamp tests min first and returns it,
        # so max is never reached when min already fires (and vice versa).
        # Applying both bounds in sequence instead silently lands on the wrong
        # end: min=10/max=2 would return 2 for every input below max.
        self.assertEqual(coerce_discrete_int(5, 10, 2), (True, 10, True))
        self.assertEqual(coerce_discrete_int(0, 10, 2), (True, 10, True))
        self.assertEqual(coerce_discrete_int(-4, 10, 2), (True, 10, True))
        # Above min: min is inert, so max applies normally.
        self.assertEqual(coerce_discrete_int(11, 10, 2), (True, 2, True))
        self.assertEqual(coerce_discrete_int(1, 10, 2), (True, 10, True))
        # With inverted bounds some bound always fires, so the reference never
        # returns the value untouched: 6 > max 5 fires; 5 is already min.
        self.assertEqual(coerce_discrete_int(6, 7, 5), (True, 7, True))
        self.assertEqual(coerce_discrete_int(5, 7, 5), (True, 7, True))

    def test_clamp_flags_only_when_the_rounded_value_moves(self):
        # Negative half rounds toward +infinity, so -0.5 needs no clamp at min 0.
        self.assertEqual(coerce_discrete_int(-0.5, 0, None), (True, 0, False))
        self.assertEqual(coerce_discrete_int(-0.6, 0, None), (True, 0, True))
        # -0.0 canonicalizes to 0 and is not reported as clamped.
        self.assertEqual(coerce_discrete_int(-0.0, 0, None), (True, 0, False))
        self.assertEqual(coerce_discrete_int(0.0, None, None), (True, 0, False))
        # A fractional bound is rounded with the same Math.round rule before clamping.
        self.assertEqual(coerce_discrete_int(0, 0.6, None), (True, 1, True))
        self.assertEqual(coerce_discrete_int(5, None, 4.5), (True, 5, False))
        self.assertEqual(coerce_discrete_int(9, None, 4.5), (True, 5, True))
        # Boolean input coerces to 0/1 rather than raising.
        self.assertEqual(coerce_discrete_int(False), (True, 0, False))
        self.assertEqual(coerce_discrete_int(True), (True, 1, False))

    def test_fractional_bounds_round_with_math_round_like_the_value(self):
        # A bound is rounded by the same Math.round as the value, so it can
        # name the excluded endpoint 2**24 or a plain integer. A bound that
        # lands on 2**24 is not a transportable target, so a clamp onto it is
        # refused; a fractional bound that rounds inside the range is exact.
        self.assertEqual(coerce_discrete_int(8388608, None, 8388607.5), (True, 8388608, False))
        self.assertEqual(coerce_discrete_int(9, None, 8388607.5), (True, 9, False))
        self.assertEqual(coerce_discrete_int(5, None, -16777215.5), (True, -16777215, True))
        self.assertEqual(coerce_discrete_int(5, 16777215.5, None), (False, None, False))

    def test_signed_zero_bounds_are_indistinguishable_from_zero(self):
        self.assertEqual(coerce_discrete_int(-0.5, -0.0, None), (True, 0, False))
        self.assertEqual(coerce_discrete_int(0.0, None, -0.0), (True, 0, False))
        self.assertEqual(round_discrete_canonical(-0.0), 0)
        self.assertEqual(repr(coerce_discrete_int(-0.0)[1]), "0")

    def test_nan_bound_is_inert_on_both_sides(self):
        # The reference applies min/max only "when they are numbers"; NaN is
        # not a usable clamp target and must not refuse a value it cannot clamp.
        nan = float("nan")
        for flags in (False, True):
            with self.subTest(validate_clamped_result=flags):
                self.assertEqual(coerce_discrete_int(5, nan, None, flags), (True, 5, False))
                self.assertEqual(coerce_discrete_int(5, None, nan, flags), (True, 5, False))
        self.assertEqual(coerce_discrete_int(9, nan, 4), (True, 4, True))
        self.assertEqual(coerce_discrete_int(0, nan, 4), (True, 0, False))

    def test_bound_outside_the_transport_range_only_matters_when_it_fires(self):
        # _round_bound keeps an int past binary64 (or an infinite float) as-is.
        # Such a bound cannot be a transported clamp target, so a value it
        # actually clamps is refused; on the idle side the guard is never
        # reached and the value must survive untouched.
        refused, kept = (False, None, False), (True, 5, False)
        for flags in (False, True):
            with self.subTest(validate_clamped_result=flags):
                for high in (float("inf"), 1e300, 10 ** 400):
                    self.assertEqual(coerce_discrete_int(5, high, None, flags), refused)
                    self.assertEqual(coerce_discrete_int(5, None, high, flags), kept)
                for low in (float("-inf"), -1e300, -10 ** 400):
                    self.assertEqual(coerce_discrete_int(5, low, None, flags), kept)
                    self.assertEqual(coerce_discrete_int(5, None, low, flags), refused)

    def test_predicate_and_coercion_agree_on_exactly_representable_ints(self):
        # is_valid_discrete_int_bound is the manifest-side predicate; for every
        # value it accepts the coercion must accept the same value, and every
        # value it rejects must be refused. Fractional and boolean inputs are
        # checked separately because they are rounded, not transmitted.
        limit = DISCRETE_INT_LIMIT
        table = [0, 1, -1, limit - 1, -(limit - 1), limit, -limit, limit + 1, -(limit + 1),
                 limit + 2, -(limit + 2), 2 ** 53, 10 ** 400, -10 ** 400, 1e20, -1e20]
        for value in table:
            with self.subTest(value=value):
                verdict = is_valid_discrete_int_bound(value)
                ok, coerced, clamped = coerce_discrete_int(value)
                self.assertEqual(ok, verdict)
                self.assertFalse(clamped)
                self.assertEqual(coerced, value if verdict else None)

    def test_bool_and_fractional_inputs_round_although_the_bound_predicate_rejects_them(self):
        # The predicate answers "is this exact transported value in range", so
        # it is False for 1.5 and True; the coercion rounds them instead. Both
        # halves of that asymmetry are load-bearing, so pin both.
        for value, expected in ((True, 1), (False, 0), (1.5, 2), (2.5, 3),
                                (-1.5, -1), (-2.5, -2)):
            with self.subTest(value=value):
                self.assertFalse(is_valid_discrete_int_bound(value))
                self.assertEqual(coerce_discrete_int(value), (True, expected, False))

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

        # Fractional authored values are checked against the signed exact-f32
        # limit before the [1, 8] octaves clamp. 16777215.5 rounds to
        # 16777216, which is the excluded endpoint 2**24, so it must fail with
        # S016 instead of passing a post-clamp check as 8.
        res_frac = compile_dsl("search synth\nnoise(octaves: 16777215.5).write(o0)\nrender(o0)\n")
        self.assertEqual([d["code"] for d in res_frac["diagnostics"]], ["S016"])
        self.assertIn(
            "must round to an exact integer within |value| < 16777216",
            res_frac["diagnostics"][0]["message"],
        )
        # -16777215.5 rounds to -16777215, strictly inside the limit, so the
        # pre-clamp check passes; only the octaves clamp applies, yielding a
        # single S002 clamped to 1 and no S016.
        res_neg_frac = compile_dsl("search synth\nnoise(octaves: -16777215.5).write(o0)\nrender(o0)\n")
        diags_neg_frac = res_neg_frac["diagnostics"]
        self.assertEqual([d["code"] for d in diags_neg_frac], ["S002"])
        self.assertIn("clamped to 1", diags_neg_frac[0]["message"])
        self.assertEqual(res_neg_frac["plans"][0]["chain"][0]["args"]["octaves"], 1)
        # One step further is the excluded endpoint.
        res_neg_limit = compile_dsl("search synth\nnoise(octaves: -16777216).write(o0)\nrender(o0)\n")
        self.assertEqual([d["code"] for d in res_neg_limit["diagnostics"]], ["S016"])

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


class StoredIntFrameFunctionTests(unittest.TestCase):
    """A stored int Func or seed binding resolves each frame (reference 50d8877f)."""

    spec = {"type": "int", "min": 1, "max": 10}

    def test_frame_binding_resolves_with_a_clamp_after_evaluation(self):
        binding = {"fn": {"_state": "frame"}, "min": 1, "max": 10}
        self.assertEqual(
            resolve_uniform_value(binding, 0, self.spec, frame_state={"frame": 3}), 3
        )
        # The evaluated value is clamped before the exact-range check.
        self.assertEqual(
            resolve_uniform_value(
                binding, 0, self.spec, frame_state={"frame": DISCRETE_INT_LIMIT}
            ),
            10,
        )
        self.assertEqual(binding, {"fn": {"_state": "frame"}, "min": 1, "max": 10})

    def test_authored_function_resolves_against_the_frame_state(self):
        cases = [
            ("() => frame + 0.5", {"frame": 3}, 4),
            ("seed", {"seed": 5}, 5),
            ("() => seed + 1", {"seed": 5}, 6),
        ]
        for source, state, expected in cases:
            binding = {"fn": {"_func_src": source}, "min": 1, "max": 10}
            self.assertEqual(
                resolve_uniform_value(binding, 0, self.spec, frame_state=state),
                expected,
                source,
            )

    def test_legacy_edition_keeps_the_stored_binding(self):
        binding = {"fn": {"_state": "frame"}, "min": 1, "max": 10}
        self.assertIs(
            resolve_uniform_value(binding, 0, self.spec, legacy=True,
                                  frame_state={"frame": 3}),
            binding,
        )

    def test_a_non_int_spec_keeps_the_stored_binding(self):
        wrapper = {"fn": {"_func_src": "zoom * 8"}, "min": 1, "max": 64}
        self.assertIs(
            resolve_uniform_value(wrapper, 0, {"type": "unit"}, frame_state={"zoom": 4}),
            wrapper,
        )

    def test_an_allocation_size_uniform_keeps_the_authored_value(self):
        wrapper = {"fn": {"_func_src": "128"}, "min": 1, "max": 4096}
        for extra in ({"inheritsStateSize": True},
                      {"scopedParams": {"stateSize": 128}}):
            render_pass = {
                "uniforms": {"stateSize": wrapper},
                "uniformSpecs": {"stateSize": {"type": "int", "min": 1, "max": 4096}},
            }
            render_pass.update(extra)
            effective = _resolve_pass_uniforms(
                render_pass, 0, {}, frame_state={"frame": 3}
            )
            self.assertIs(effective["uniforms"]["stateSize"], wrapper, extra)


class FrameBoundTypeTests(unittest.TestCase):
    """A malformed bound in the spec must not escape the frame resolution stage."""

    def test_non_numeric_spec_bounds_still_resolve_the_frame_value(self):
        # The compressor builds uniformSpecs from manifest min/max, but a
        # hand-authored graph (or a JSON round-trip) can put a string where a
        # bound belongs. The reference clamp treats that as "no bound"; the
        # pipeline resolved it by raising TypeError out of _resolve_pass_uniforms.
        render_pass = {
            "uniforms": {"octaves": {"fn": {"_state": "frame"}}},
            "uniformSpecs": {"octaves": {"type": "int", "min": "1", "max": "10"}},
        }
        effective = _resolve_pass_uniforms(
            render_pass, 0, {}, frame_state={"frame": 5}
        )
        self.assertEqual(effective["uniforms"]["octaves"], 5)

    def test_numeric_spec_bounds_still_clamp_the_frame_value(self):
        render_pass = {
            "uniforms": {"octaves": {"fn": {"_state": "frame"}}},
            "uniformSpecs": {"octaves": {"type": "int", "min": 1, "max": 3}},
        }
        effective = _resolve_pass_uniforms(
            render_pass, 0, {}, frame_state={"frame": 9}
        )
        self.assertEqual(effective["uniforms"]["octaves"], 3)


class FuncExpressionTests(unittest.TestCase):
    """The stored-expression evaluator follows JavaScript numeric semantics."""

    def test_arithmetic_matches_javascript_numbers(self):
        self.assertEqual(evaluate("7 % 3", {}), 1.0)
        self.assertEqual(evaluate("-7 % 3", {}), -1.0)
        self.assertEqual(evaluate("7 / 2", {}), 3.5)
        self.assertTrue(math.isnan(evaluate("(-8) ** 0.5", {})))
        self.assertTrue(math.isnan(evaluate("() => 0 / 0", {})))
        self.assertEqual(evaluate("() => -1 / 0", {}), -math.inf)

    def test_comparisons_reject_non_numeric_operands(self):
        # Boolean operands are rejected by the numeric operators, and a string
        # literal is not part of the accepted grammar.
        for source in ("frame == true", "frame + true", "1 < 'a'"):
            with self.assertRaises(FuncExpressionError, msg=source):
                evaluate(source, {"frame": 3})

    def test_numeric_comparisons_return_booleans(self):
        self.assertIs(evaluate("frame > 2", {"frame": 3}), True)
        # Truthiness of a numeric operand is JavaScript truthiness.
        self.assertEqual(evaluate("frame && 1", {"frame": 3}), 1)
        self.assertEqual(evaluate("() => 0 || 5", {}), 5)
        self.assertEqual(evaluate("() => 2 && 5", {}), 5)
        self.assertEqual(evaluate("() => frame && 0", {"frame": 3}), 0)
        # JavaScript evaluates the right operand only when it can change the result.
        self.assertEqual(evaluate("() => 1 || missing", {}), 1)
        self.assertEqual(evaluate("() => 0 && missing", {}), 0)
        self.assertEqual(evaluate("() => 0 ? missing : 7", {}), 7)
        self.assertIs(evaluate("frame === 3", {"frame": 3.0}), True)
        self.assertIs(evaluate("frame !== 3", {"frame": 4}), True)

    def test_logical_operators_evaluate_the_reachable_operand(self):
        # Each of these must still read the operand that JavaScript evaluates.
        for source in ("() => 1 && missing", "() => 0 || missing", "() => 1 ? missing : 7"):
            with self.assertRaises(FuncExpressionError, msg=source):
                evaluate(source, {})

    def test_an_unknown_identifier_is_rejected(self):
        with self.assertRaises(FuncExpressionError):
            evaluate("zoom * 8", {"frame": 3})


class ProgramSeedPlumbingTests(unittest.TestCase):
    """The compiled program seed reaches the frame state the pipeline resolves against."""

    def test_the_frame_engine_carries_the_program_seed(self):
        engine = default_engine(256, 0.0, 3, seed=5)
        self.assertNotIn("seed", engine)
        self.assertEqual(engine["callSeed"], 5)
        binding = {"fn": {"_state": "seed"}, "min": 1, "max": 10}
        spec = {"type": "int", "min": 1, "max": 10}
        self.assertEqual(resolve_uniform_value(binding, 0, spec, frame_state=engine), 5)
        authored = {"fn": {"_func_src": "() => seed + 1"}, "min": 1, "max": 10}
        self.assertEqual(resolve_uniform_value(authored, 0, spec, frame_state=engine), 6)

    def test_frame_functions_bind_the_call_seed_unless_the_host_supplies_one(self):
        from noisemaker_blender.compiler import compile_graph
        for expression in ("() => seed", "seed"):
            for override, expected in (("", 7), (", _seed: 3", 3)):
                with self.subTest(expression=expression, override=override):
                    source = ("search synth\nseed 7\n"
                              f"noise(octaves: {expression}{override}).write(o0)\nrender(o0)\n")
                    graph, seed = compile_graph(source, with_seed=True)
                    render_pass = graph["passes"][0]
                    engine = default_engine(256, 0.0, 0, seed=seed)
                    for state, value in ((engine, expected), (dict(engine, seed=5), 5)):
                        resolved = _resolve_pass_uniforms(render_pass, 0, {}, frame_state=state)
                        self.assertEqual(resolved["uniforms"]["octaves"], value)
                    self.assertNotIn("seed", engine)

    def test_the_compiled_seed_reaches_the_program(self):
        import noisemaker_blender.api as api
        program = api.compile("search synth, filter\nseed 5\nsolid().seamless(repeat: seed).write(o0)\nrender(o0)\n")
        self.assertEqual(program.seed, 5)


    def test_compile_graph_yields_the_seed_for_the_bake_path(self):
        from noisemaker_blender.compiler import compile_graph
        source = ("search synth, filter\nseed 5\n"
                  "solid().seamless(repeat: seed).write(o0)\nrender(o0)\n")
        graph, seed = compile_graph(source, with_seed=True)
        self.assertEqual(seed, 5)
        self.assertEqual(graph, compile_graph(source))


if __name__ == "__main__":
    unittest.main()
