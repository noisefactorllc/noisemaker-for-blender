"""Finite dimension fallbacks and scale clamps for authored texture specs."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.runtime.pipeline import resolve_dimension


class DimensionInvalidSpecsTests(unittest.TestCase):
    def test_invalid_param_transforms_use_authored_numeric_default(self):
        cases = [
            ({"param": "x", "power": 0.5, "default": 64}, {"x": -4}),
            ({"param": "x", "power": 400, "default": 64}, {"x": 10.0}),
            ({"param": "x", "power": -1, "default": 64}, {"x": 0}),
            ({"param": "x", "multiply": 1e10, "default": 64}, {"x": 1e300}),
        ]
        for spec, uniforms in cases:
            with self.subTest(spec=spec):
                self.assertEqual(resolve_dimension(spec, 256, uniforms), 64)

    def test_invalid_param_transform_uses_transformed_param_default(self):
        self.assertEqual(resolve_dimension(
            {"param": "x", "power": 0.5, "paramDefault": 9}, 256, {"x": -4}), 3)

    def test_scaled_dimensions_apply_authored_min_and_max(self):
        clamp = {"min": 200, "max": 300}
        self.assertEqual(resolve_dimension({"scale": 0.5, "clamp": clamp}, 256), 200)
        self.assertEqual(resolve_dimension({"scale": 2.0, "clamp": clamp}, 256), 300)
        self.assertEqual(resolve_dimension({"scale": 1.0, "clamp": clamp}, 256), 256)

    def test_inverted_scale_clamp_follows_the_reference_clamp_order(self):
        # reference/02-validator.md §2.1 clamp returns min as soon as it fires
        # and only then considers max, so an inverted {min:300,max:200} pair
        # resolves to min, not to the later max.
        self.assertEqual(
            resolve_dimension({"scale": 1.0, "clamp": {"min": 300, "max": 200}}, 256), 300)
        self.assertEqual(
            resolve_dimension({"scale": 0.1, "clamp": {"min": 300, "max": 200}}, 256), 300)
        # Min inert (value already >= min): max applies.
        self.assertEqual(
            resolve_dimension({"scale": 2.0, "clamp": {"min": 300, "max": 200}}, 256), 200)

    def test_unhashable_authored_uniform_name_is_treated_as_absent(self):
        # A malformed spec can author a list/dict where a uniform *name*
        # belongs. That is an absent uniform, not a TypeError escaping the
        # dimension stage, so the authored default still decides the size.
        cases = [
            ({"param": ["x"], "default": 48}, 48),
            ({"param": {"name": "x"}, "paramDefault": 32}, 32),
            ({"param": ["x"]}, 64),  # built-in paramDefault
            ({"screenDivide": ["d"], "default": 8}, 32),
            ({"screenDivide": {"d": 2}, "default": 2}, 128),
        ]
        for spec, expected in cases:
            with self.subTest(spec=spec):
                self.assertEqual(resolve_dimension(spec, 256, {}), expected)

    def test_out_of_range_transforms_fall_back_then_floor(self):
        # A transform that leaves the double range (pow(-4, 0.5) -> NaN,
        # pow(inf, -1) -> 0, multiply 0 -> 0) is not a size: the authored
        # numeric default takes over, matching the legacy-wrapper rule. When
        # that default is itself degenerate the result floors to 1px.
        recovered = [
            ({"param": "x", "power": 0.5, "default": 64}, {"x": -4}, 64),
            ({"param": "x", "power": 2, "default": 64}, {"x": float("inf")}, 64),
            ({"param": "x", "power": -1, "default": 64}, {"x": float("inf")}, 64),
            ({"param": "x", "power": 1e300, "default": 64}, {"x": 2}, 64),
        ]
        for spec, uniforms, expected in recovered:
            with self.subTest(spec=spec, uniforms=uniforms):
                self.assertEqual(resolve_dimension(spec, 256, uniforms), expected)
        floored = [
            ({"param": "x", "multiply": 0, "default": 64}, {"x": 256}),
            ({"param": "x", "power": 2, "default": 0}, {"x": float("nan")}),
            ({"param": "x", "power": 0.5, "paramDefault": -4}, {"x": "junk"}),
        ]
        for spec, uniforms in floored:
            with self.subTest(spec=spec, uniforms=uniforms):
                self.assertEqual(resolve_dimension(spec, 256, uniforms), 1)

    def test_overflowing_screendivide_quotient_stays_at_the_floor(self):
        # screenSize/divisor can leave the double range (1e308 / 1e-300 ->
        # inf) or underflow toward a huge int; the half-up round must not
        # raise OverflowError, and a non-finite screen size still floors.
        self.assertEqual(
            resolve_dimension({"screenDivide": "d"}, 1e308, {"d": 1e-300}), 1)
        self.assertEqual(
            resolve_dimension({"screenDivide": "d"}, float("inf"), {"d": 2}), 1)
        self.assertEqual(
            resolve_dimension({"screenDivide": "d"}, float("nan"), {"d": 2}), 1)

    def test_degenerate_minimum_and_clamp_bound_types(self):
        # resolve_region passes minimum=0 for authored x/y offsets, so the
        # floor argument itself can be zero, non-numeric, or non-finite and
        # must not reach int(math.floor()) or collapse the extent.
        self.assertEqual(resolve_dimension(0, 256, minimum=0), 0)
        self.assertEqual(resolve_dimension(-3, 256, minimum=0), 0)
        self.assertEqual(resolve_dimension(4, 256, minimum=10 ** 400), 4)
        self.assertEqual(resolve_dimension(4, 256, minimum=float("nan")), 4)
        self.assertEqual(resolve_dimension(4, 256, minimum="8"), 4)
        # A non-numeric/non-finite clamp bound is inert like the reference
        # clamp; a usable bound on the other side still applies.
        self.assertEqual(
            resolve_dimension({"scale": 0.5, "clamp": {"min": "200"}}, 256), 128)
        self.assertEqual(
            resolve_dimension({"scale": 0.5, "clamp": {"min": True}}, 256), 128)
        self.assertEqual(
            resolve_dimension({"scale": 2.0, "clamp": {"min": 10 ** 400}}, 256), 512)
        self.assertEqual(
            resolve_dimension({"scale": 0.5, "clamp": {"max": 10 ** 400}}, 256), 128)
        # A degenerate screen size lands on the floor, never a 0px buffer.
        for size in (0, -256, None, float("nan"), float("inf"), True):
            with self.subTest(size=size):
                self.assertEqual(resolve_dimension("screen", size), 1)

    def test_percent_specs_parse_their_numeric_prefix_like_parsefloat(self):
        # Reference: max(1, floor(screenSize * parseFloat(spec) / 100)).
        # parseFloat stops at the first character it cannot use, so a trailing
        # garbage suffix still yields a size instead of the screen fallback,
        # and a Python-only literal (underscores, hex) parses as its decimal
        # prefix, never as Python's own reading of the string.
        self.assertEqual(resolve_dimension("50abc%", 256), 128)   # parseFloat 50
        self.assertEqual(resolve_dimension("1_0%", 256), 2)       # parseFloat 1
        self.assertEqual(resolve_dimension("0x10%", 256), 1)      # parseFloat 0
        self.assertEqual(resolve_dimension(".5%", 256), 1)
        self.assertEqual(resolve_dimension("5.%", 256), 12)       # 12.8 -> 12
        self.assertEqual(resolve_dimension("1e%", 256), 2)        # parseFloat 1
        self.assertEqual(resolve_dimension("+50%", 256), 128)
        # parseFloat skips leading/trailing whitespace around the literal.
        self.assertEqual(resolve_dimension(" 40%", 256), 102)
        self.assertEqual(resolve_dimension("40 %", 256), 102)
        # A numeric spec past the binary64 range has no floor in int terms;
        # per GRAPH-JSON-SCHEMA.md it still obeys max(1, floor(..)) rather
        # than raising OverflowError out of the dimension stage.
        self.assertEqual(resolve_dimension(10 ** 400, 256), 1)

    def test_percent_specs_that_underflow_or_are_unparsable(self):
        self.assertEqual(resolve_dimension("0%", 256), 1)
        self.assertEqual(resolve_dimension("-50%", 256), 1)
        self.assertEqual(resolve_dimension("100%", 256), 256)
        # Unparsable/non-finite percentages keep the screen-size fallback.
        for spec in ("x%", "inf%", "nan%", "1e400%"):
            with self.subTest(spec=spec):
                self.assertEqual(resolve_dimension(spec, 256), 256)

    def test_non_string_divisors_and_nonfinite_divisors(self):
        # `divisor = uniforms[d] ?? default ?? 1` then `max(1, round(256/d))`.
        # A non-finite or non-numeric divisor is not a usable divisor: the
        # stage must not raise and must not divide by it, so the authored
        # default decides, and without one the screen size does.
        for bad in (float("inf"), float("-inf"), float("nan")):
            with self.subTest(divisor=bad):
                self.assertEqual(
                    resolve_dimension({"screenDivide": "d", "default": 4}, 256, {"d": bad}), 64)
        self.assertEqual(
            resolve_dimension({"screenDivide": "d"}, 256, {"d": float("inf")}), 256)
        self.assertEqual(
            resolve_dimension({"screenDivide": "d"}, 256, {"d": "2"}), 256)

    def test_percent_prefix_strips_js_whitespace_not_python_whitespace(self):
        # parseFloat skips exactly StrWhiteSpaceChar. Python's str.lstrip()
        # differs in both directions: it strips U+001C..U+001F and U+0085
        # (which leave parseFloat at NaN -> screen fallback) and keeps U+FEFF
        # (which parseFloat skips). Each case below is checked against the
        # reference rule max(1, floor(256 * parseFloat(s) / 100)).
        skipped = ("\t\n\x0b\x0c\r \xa0\u1680\u2003\u2028\u2029\u202f\u205f\u3000\ufeff")
        for prefix in skipped:
            with self.subTest(prefix=hex(ord(prefix))):
                self.assertEqual(resolve_dimension(prefix + "40%", 256), 102)
        not_skipped = ("\x1c", "\x1d", "\x1e", "\x1f", "\x85", "\u180e")
        for prefix in not_skipped:
            with self.subTest(prefix=hex(ord(prefix))):
                self.assertEqual(resolve_dimension(prefix + "40%", 256), 256)


if __name__ == "__main__":
    unittest.main()
