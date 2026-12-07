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


if __name__ == "__main__":
    unittest.main()
