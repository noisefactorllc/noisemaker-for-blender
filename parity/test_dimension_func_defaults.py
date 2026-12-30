"""Func-wrapper texture-dimension fallbacks (upstream ba20f72c).

Dimension lookup uses numeric defaults for any wrappers left after setup.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.runtime.pipeline import resolve_dimension  # noqa: E402


class DimensionFuncDefaultTests(unittest.TestCase):
    def test_func_texture_dimensions_use_authored_numeric_defaults(self):
        # Func wrappers are represented structurally (no closure) and must
        # never be executed while resolving texture dimensions.
        wrapper = {"fn": {"_func_src": "zoom * 8"}, "min": 1, "max": 64}
        cases = [
            ({"screenDivide": "zoom_chain_0", "default": 32}, {"zoom_chain_0": wrapper}, 8),
            ({"param": "stateSize_node_1", "default": 256}, {"stateSize_node_1": wrapper}, 256),
            ({"param": "volumeSize_chain_0", "default": 64}, {"volumeSize_chain_0": wrapper}, 64),
            ({"param": "volumeSize_chain_0", "power": 2, "default": 4096},
             {"volumeSize_chain_0": wrapper}, 4096),
            ({"param": "size", "paramDefault": 3, "multiply": 2, "power": 2},
             {"size": wrapper}, 36),
            ({"screenDivide": "zoom_chain_0", "default": 32}, {"zoom_chain_0": 16}, 16),
            ({"param": "stateSize_node_1", "default": 256}, {"stateSize_node_1": 128}, 128),
            ({"param": "volumeSize_chain_0", "power": 2, "default": 4096},
             {"volumeSize_chain_0": 16}, 256),
        ]
        for spec, uniforms, expected in cases:
            self.assertEqual(
                resolve_dimension(spec, 256, uniforms), expected,
                "dimension %r: expected %d" % (spec, expected))

    def test_wrapper_default_is_ignored_by_an_authored_numeric_uniform(self):
        # The resource keys (volumeSize/stateSizeChain/zoomChain) are uniform
        # *names*: a numeric value already bound in the uniform dict wins over
        # the authored stand-in default, and no transform is applied because
        # the wrapper is structural, never executed.
        wrapper = {"fn": {"_func_src": "zoom * 8"}, "min": 1, "max": 64}
        cases = [
            ({"screenDivide": "zoom_chain_0", "default": 32}, {"zoom_chain_0": 4}, 64),
            ({"screenDivide": "zoom_chain_0", "default": 32}, {"zoom_chain_0": 2}, 128),
            ({"param": "stateSize_node_1", "default": 256},
             {"stateSize_node_1": 512}, 512),
            ({"param": "volumeSize_chain_0", "power": 2, "default": 4096},
             {"volumeSize_chain_0": 3}, 9),
        ]
        for spec, uniforms, expected in cases:
            self.assertEqual(
                resolve_dimension(spec, 256, uniforms), expected,
                "dimension %r: expected %d" % (spec, expected))

    def test_absent_or_non_numeric_uniform_still_yields_the_numeric_default(self):
        # A boolean is not a dimension number (_finite_dimension_number
        # rejects bool), and an object wrapper is a legacy non-numeric
        # uniform; both leave the authored numeric default in charge.
        self.assertEqual(
            resolve_dimension({"param": "x", "default": 96}, 256, {"x": True}), 96)
        self.assertEqual(
            resolve_dimension({"param": "x", "paramDefault": 48}, 256,
                              {"x": {"fn": "x"}}), 48)
        self.assertEqual(
            resolve_dimension({"screenDivide": "d", "default": 4}, 256,
                              {"d": {"fn": "d"}}), 64)

    def test_null_uniform_falls_through_to_the_authored_default(self):
        # `divisor = uniforms[d] ?? default ?? 1` — `??` is nullish, so a null
        # uniform is *absent*, not "surface the screen size". An absent key and
        # an explicit None must agree, and both must beat the final `?? 1`.
        for uniforms in ({}, {"d": None}):
            with self.subTest(uniforms=uniforms):
                self.assertEqual(
                    resolve_dimension({"screenDivide": "d", "default": 4}, 256,
                                      uniforms), 64)
                self.assertEqual(
                    resolve_dimension({"screenDivide": "d", "default": 8}, 64,
                                      uniforms), 8)
                # No authored default at all: `?? 1` keeps the screen size.
                self.assertEqual(
                    resolve_dimension({"screenDivide": "d"}, 256, uniforms), 256)
                # A transform is not part of the divisor contract; it must not
                # resurrect the screen size for a nullish uniform.
                self.assertEqual(
                    resolve_dimension({"screenDivide": "d", "power": 2,
                                       "default": 4}, 256, uniforms), 64)
                # Same nullish rule on the `param` branch: `?? paramDefault`.
                self.assertEqual(
                    resolve_dimension({"param": "x", "paramDefault": 64}, 256,
                                      uniforms | {"x": None}), 64)

    def test_null_param_default_takes_the_built_in_64_like_an_absent_key(self):
        # Reference: `value = uniforms[param] ?? (paramDefault ?? 64)`. The
        # inner `??` is nullish, so an authored `paramDefault: null` is
        # *absent* and resolves to the built-in 64 — not to the 1px floor,
        # which is what treating the key's presence as the default would do.
        for spec in ({"param": "x"}, {"param": "x", "paramDefault": None}):
            with self.subTest(spec=spec):
                self.assertEqual(resolve_dimension(spec, 256, {}), 64)
        # The 64 default is not a bypass for the authored transforms: they
        # still apply to it, exactly as they would to an absent key.
        self.assertEqual(
            resolve_dimension({"param": "x", "paramDefault": None, "multiply": 2},
                              256, {}), 128)
        self.assertEqual(
            resolve_dimension({"param": "x", "paramDefault": None, "power": 2},
                              256, {}), 4096)  # 64 ** 2, same as an absent key
        # A nullish paramDefault also loses to an authored numeric `default`,
        # and a bound uniform still wins over both.
        self.assertEqual(
            resolve_dimension({"param": "x", "paramDefault": None, "default": 16},
                              256, {}), 16)
        self.assertEqual(
            resolve_dimension({"param": "x", "paramDefault": None}, 256, {"x": 32}), 32)

    def test_zero_param_default_is_present_not_nullish_and_clamps_to_the_floor(self):
        # The mirror of the case above: `??` treats only None as absent, so a
        # 0/False paramDefault is an *authored* value and must reach the floor
        # instead of being replaced by the built-in 64. Collapsing the two with
        # a falsy check (`or 64`) would silently turn 0px into 64px here while
        # still passing the None cases, so pin both halves of the boundary.
        for value in (0, False):
            spec = {"param": "x", "paramDefault": value}
            with self.subTest(paramDefault=value):
                self.assertEqual(resolve_dimension(spec, 256, {}), 1)
                # A bound uniform outranks even an authored 0.
                self.assertEqual(resolve_dimension(spec, 256, {"x": 8}), 8)
                # A nullish uniform still falls through to that authored 0.
                self.assertEqual(resolve_dimension(spec, 256, {"x": None}), 1)
        # An authored numeric `default` wins over the zero paramDefault, exactly
        # as it does over the built-in 64.
        self.assertEqual(
            resolve_dimension({"param": "x", "paramDefault": 0, "default": 16}, 256, {}), 16)
        # ...and the floor is a *clamp*, not a rewrite: a larger minimum keeps
        # the same 0-derived value from exceeding it.
        self.assertEqual(
            resolve_dimension({"param": "x", "paramDefault": 0}, 256, {}, minimum=4), 4)

    def test_zero_and_false_divisors_degrade_to_one_not_to_the_default(self):
        # 0 is a *present* value, so it never reaches the authored default;
        # `?? 1` takes it to a 1 divisor and the screen size passes through
        # (0 is a parity hazard: nullish, not falsy). A bool is not a number
        # and takes the legacy non-numeric path, which prefers the authored
        # default; a degenerate authored default still lands on 1.
        self.assertEqual(
            resolve_dimension({"screenDivide": "d", "default": 4}, 256, {"d": 0}), 256)
        self.assertEqual(
            resolve_dimension({"screenDivide": "d", "default": 4}, 256, {"d": False}), 256)
        self.assertEqual(
            resolve_dimension({"screenDivide": "d", "default": 4}, 256, {"d": True}), 64)
        self.assertEqual(
            resolve_dimension({"screenDivide": "d", "default": 0}, 256, {"d": None}), 256)

    def test_screendivide_rounds_half_up_like_js_math_round(self):
        # The reference calls Math.round(screenSize / divisor): half-up.
        # Python's round() is half-to-even and returns 8 for 17/2, so an odd
        # screen size is the case that separates the two.
        cases = [(17, 2, 9), (9, 2, 5), (5, 2, 3), (25, 2, 13), (33, 2, 17),
                 (255, 2, 128), (13, 4, 3), (7, 2, 4), (1, 2, 1)]
        for screen, div, expected in cases:
            with self.subTest(screen=screen, div=div):
                self.assertEqual(
                    resolve_dimension({"screenDivide": "d"}, screen, {"d": div}),
                    expected)


if __name__ == "__main__":
    unittest.main()
