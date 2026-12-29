"""Tests for 2.x effect definition fields, inheritsSeed, and Portable v2 version validation."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "blender"))

from noisemaker_blender.compiler import (  # noqa: E402
    PortableEffectError,
    ops,
    register_portable_effect,
    registry,
)


def make_v2_def(func, overrides=None):
    raw = {
        "format": ops.PORTABLE_FORMAT,
        "version": ops.PORTABLE_VERSION,
        "namespace": "user",
        "name": func,
        "func": func,
        "loopLevel": "exact",
        "tiling": "overlap",
        "samplingRadius": {"param": "radius", "scale": 1.0},
        "includes": ["shared/hash.glsl"],
        "globals": {
            "radius": {"type": "float", "default": 2.0, "uniform": "radius", "displayOrder": 1},
            "noiseSeed": {"type": "int", "default": 1, "uniform": "noiseSeed", "inheritsSeed": True},
            "maskTex": {"type": "surface", "default": "none", "unset": "black"},
        },
        "passes": {
            "main": {
                "program": "main",
                "inputs": {},
                "outputs": {"fragColor": "outputTex"},
            }
        },
        "shaders": {
            "main": {"glsl": "#version 300 es\nvoid main() {}"},
        },
    }
    if overrides:
        raw.update(overrides)
    return raw


class DefinitionFieldsTests(unittest.TestCase):
    def tearDown(self):
        ops.rebuild()

    def test_portable_v2_fields_and_named_passes_register_cleanly(self):
        registered = register_portable_effect(make_v2_def("v2ValidEffect"))
        self.assertEqual(registered["loopLevel"], "exact")
        self.assertEqual(ops.effective_loop_level(registered), "exact")
        self.assertEqual(ops.effective_loop_level({}), "noise")
        self.assertEqual(registered["tiling"], "overlap")
        self.assertEqual(registered["includes"], ["shared/hash.glsl"])
        self.assertEqual(len(registered["passes"]), 1)
        self.assertEqual(registered["passes"][0]["name"], "main")
        self.assertEqual(registered["passes"][0]["program"], "main")

        self.assertTrue(ops.is_seed_param("seed"))
        self.assertTrue(ops.is_seed_param("noiseSeed", registered["globals"]["noiseSeed"]))
        self.assertFalse(ops.is_seed_param("radius", registered["globals"]["radius"]))

    def test_unsupported_format_version_and_package_version_fail_closed(self):
        invalid_versions = [
            make_v2_def("badVer3", {"version": 3}),
            make_v2_def("badVer1", {"version": 1}),
            make_v2_def("badVerStr", {"version": "2"}),
            make_v2_def("badVerBool", {"version": True}),
            make_v2_def("badFormat", {"format": "other-format"}),
            make_v2_def("badFmtVer3", {"formatVersion": 3}),
            make_v2_def("badFmtVer0", {"formatVersion": 0}),
            make_v2_def("badFmtVerBool", {"formatVersion": True}),
            make_v2_def("badFmtVerFloat", {"formatVersion": 2.5}),
        ]
        for raw in invalid_versions:
            with self.subTest(func=raw["func"]):
                with self.assertRaises(PortableEffectError):
                    register_portable_effect(raw)
                self.assertIsNone(registry.get_effect("user.%s" % raw["func"]))

        with self.assertRaises(ValueError):
            registry.validate_definition_version({"formatVersion": 3})
        with self.assertRaises(ValueError):
            registry.validate_definition_version({"format": ops.PORTABLE_FORMAT, "version": 3})

    def test_invalid_2x_metadata_fields_fail_closed(self):
        # Named passes without format marker fail closed.
        no_marker = make_v2_def("noMarkerPasses")
        del no_marker["format"]
        del no_marker["version"]
        with self.assertRaises(PortableEffectError):
            register_portable_effect(no_marker)

        bad_cases = [
            make_v2_def("badLoop", {"loopLevel": "periodic"}),
            make_v2_def("badTiling", {"tiling": "mirrored"}),
            make_v2_def("badOverlapNoRadius", {"tiling": "overlap", "samplingRadius": -1}),
            make_v2_def("badNoneNoReason", {"tiling": "none", "tilingReason": "   "}),
            make_v2_def("badExactReason", {"tiling": "exact", "tilingReason": "not allowed", "samplingRadius": 0}),
            make_v2_def("badIncludes", {"includes": ["../escape.glsl"]}),
            make_v2_def("badCoop", {"cooperatingGroups": [{"group": "g", "role": "bad", "resources": {"global_x": "read"}}]}),
            make_v2_def("badInheritsSeed", {
                "globals": {"s": {"type": "int", "default": 1, "inheritsSeed": False}},
            }),
            make_v2_def("badUnsetType", {
                "globals": {"x": {"type": "float", "default": 1.0, "unset": "black"}},
            }),
            make_v2_def("badUnsetVal", {
                "globals": {"x": {"type": "surface", "default": "none", "unset": "invalid"}},
            }),
        ]
        for raw in bad_cases:
            with self.subTest(func=raw["func"]):
                with self.assertRaises(PortableEffectError):
                    register_portable_effect(raw)
                self.assertIsNone(registry.get_effect("user.%s" % raw["func"]))

    def test_authoritative_sampling_radius_and_tiling_contradictions(self):
        good_cases = [
            make_v2_def("goodRadiusPx", {"samplingRadius": {"px": 8, "renderScale": True}}),
            make_v2_def("goodRadiusParam", {
                "samplingRadius": {"param": "radius", "scale": 2.0, "add": 1.0, "min": 0, "max": 32, "abs": True, "renderScale": False},
            }),
            make_v2_def("goodRadiusCombine", {
                "samplingRadius": {"max": [{"px": 4}, {"sum": [{"param": "radius"}, {"prod": [{"px": 2}, 3]}]}]},
            }),
            make_v2_def("goodTilingNoneState", {
                "tiling": "none",
                "tilingReason": "persistent simulation state",
                "textures": {"stateTex": {"width": "screen", "height": "screen", "persistent": True}},
            }),
        ]
        del good_cases[-1]["samplingRadius"]
        for raw in good_cases:
            with self.subTest(func=raw["func"]):
                registered = register_portable_effect(raw)
                self.assertEqual(registered["func"], raw["func"])

        nested_too_deep = {"px": 1}
        for _ in range(9):
            nested_too_deep = {"max": [nested_too_deep]}

        bad_cases = [
            make_v2_def("badExactBoolRadius", {"tiling": "exact", "samplingRadius": False}),
            make_v2_def("badRadiusMixedForm", {"samplingRadius": {"px": 2, "param": "radius"}}),
            make_v2_def("badRadiusUnknownPxKey", {"samplingRadius": {"px": 2, "extra": 1}}),
            make_v2_def("badRadiusUnknownParam", {"samplingRadius": {"param": "missingParam"}}),
            make_v2_def("badRadiusMinGtMax", {"samplingRadius": {"param": "radius", "min": 10, "max": 5}}),
            make_v2_def("badRadiusNegMin", {"samplingRadius": {"param": "radius", "min": -1}}),
            make_v2_def("badRadiusCombineExtraKey", {"samplingRadius": {"max": [{"px": 1}], "scale": 2}}),
            make_v2_def("badRadiusCombineEmpty", {"samplingRadius": {"sum": []}}),
            make_v2_def("badRadiusTooDeep", {"samplingRadius": nested_too_deep}),
            make_v2_def("badTilingPersistent", {
                "tiling": "exact",
                "samplingRadius": 0,
                "textures": {"stateTex": {"width": "screen", "height": "screen", "persistent": True}},
            }),
            make_v2_def("badTilingGlobalRef", {
                "tiling": "exact",
                "samplingRadius": 0,
                "textures": {"global_state": {"width": "screen", "height": "screen"}},
            }),
            make_v2_def("badTilingFeedback", {
                "tiling": "exact",
                "samplingRadius": 0,
                "passes": {
                    "main": {
                        "program": "main",
                        "inputs": {"prevTex": "feedback"},
                        "outputs": {"fragColor": "outputTex"},
                    }
                },
            }),
            make_v2_def("badTilingDrawMode", {
                "tiling": "exact",
                "samplingRadius": 0,
                "passes": {
                    "main": {
                        "program": "main",
                        "drawMode": "points",
                        "inputs": {},
                        "outputs": {"fragColor": "outputTex"},
                    }
                },
            }),
            make_v2_def("badTilingFrameHistory", {
                "tiling": "exact",
                "samplingRadius": 0,
                "textures": {"buf": {"width": "screen", "height": "screen"}},
                "passes": {
                    "step": {
                        "program": "main",
                        "inputs": {"prev": "buf"},
                        "outputs": {"fragColor": "buf"},
                    },
                    "out": {
                        "program": "main",
                        "inputs": {"src": "buf"},
                        "outputs": {"fragColor": "outputTex"},
                    },
                },
            }),
        ]
        for raw in bad_cases:
            with self.subTest(func=raw["func"]):
                with self.assertRaises(PortableEffectError):
                    register_portable_effect(raw)
                self.assertIsNone(registry.get_effect("user.%s" % raw["func"]))

    def test_sampling_radius_nesting_depth_boundary(self):
        # Depth 8 is the documented limit; depth 9 must fail closed.
        shallow = {"px": 1}
        for _ in range(8):
            shallow = {"max": [shallow]}
        self.assertEqual(
            register_portable_effect(
                make_v2_def("depthEight", {"samplingRadius": shallow}))["func"],
            "depthEight",
        )

        too_deep = {"px": 1}
        for _ in range(9):
            too_deep = {"max": [too_deep]}
        with self.assertRaises(PortableEffectError):
            register_portable_effect(
                make_v2_def("depthNine", {"samplingRadius": too_deep}))
        self.assertIsNone(registry.get_effect("user.depthNine"))

    def test_non_finite_sampling_radius_fails_closed(self):
        for name, value in (("nanRadius", float("nan")),
                            ("infRadius", float("inf")),
                            ("negInfRadius", float("-inf"))):
            with self.subTest(func=name):
                with self.assertRaises(PortableEffectError):
                    register_portable_effect(
                        make_v2_def(name, {"samplingRadius": value}))
                self.assertIsNone(registry.get_effect("user.%s" % name))

    def test_oversized_integer_literal_fails_closed(self):
        # A JSON number with more digits than a float can hold parses to an
        # int that math.isfinite cannot convert; validation must report it
        # instead of letting OverflowError escape.
        huge = int("9" * 400)
        cases = (
            ("bigRadius", {"samplingRadius": huge}),
            ("bigPx", {"samplingRadius": {"px": huge}}),
            ("bigScale", {"samplingRadius": {"param": "radius", "scale": huge}}),
            ("bigOrder", {"globals": {
                "radius": {"type": "float", "default": 2.0, "uniform": "radius",
                           "displayOrder": huge}}}),
        )
        for name, overrides in cases:
            with self.subTest(func=name):
                with self.assertRaises(PortableEffectError):
                    register_portable_effect(make_v2_def(name, overrides))
                self.assertIsNone(registry.get_effect("user.%s" % name))


if __name__ == "__main__":
    unittest.main()
