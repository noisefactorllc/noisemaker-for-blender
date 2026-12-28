"""vec3/vec4 color args keep authored precision (no 8-bit hex quantization).

Shipped noisemaker 2.x contract (29a16c15 / b1972b6f): ``vec3(...)`` /
``vec4(...)`` passed to a ``color`` parameter carries its components into the
plan (stage 1 ``compile``) and uniforms (stage 2 ``compile_graph``) unchanged.
8-bit quantization moves 0.1 to 26/255 = 0.101960784..., while float32 packing
errs by ~7e-9, so near-exact equality separates them. Hex literals still
quantize by design: that is the control against vacuous assertions.
"""

import struct
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "blender"))

from noisemaker_blender.backend import std140  # noqa: E402
from noisemaker_blender.compiler import compile, compile_graph  # noqa: E402

SEARCH = "search synth, filter\n"
VEC3 = (0.1, 0.25, 0.75)
VEC4 = (0.1, 0.25, 0.75, 0.5)
HDR3 = (2.5, 0.1, 4.0)
HDR4 = (2.5, 0.1, 4.0, 1.5)
Q8_01 = round(0.1 * 255) / 255.0  # 0.10196078..., the pre-fix value
F32 = 1e-7


def literal(values):
    return "%s(%s)" % ("vec3" if len(values) == 3 else "vec4",
                       ", ".join(repr(v) for v in values))


def program(expr, op="solid(color: %s)"):
    return SEARCH + (op % expr) + ".write(o0)\nrender(o0)\n"


def stage1(source):
    result = compile(source)
    errors = [d for d in result["diagnostics"] if d.get("severity") == "error"]
    if errors:
        raise AssertionError("unexpected diagnostics: %r" % (errors,))
    return result["plans"][0]["chain"]


def step_args(source, suffix="solid"):
    steps = [s for s in stage1(source) if s["op"].endswith(suffix)]
    if not steps:
        raise AssertionError("no %r step in plan" % suffix)
    return steps[0]["args"]


def uniforms(source, func):
    graph = compile_graph(source)
    passes = [p for p in graph["passes"] if p.get("func") == func]
    if not passes:
        raise AssertionError("no %r pass compiled: %r"
                             % (func, [p.get("func") for p in graph["passes"]]))
    return [p.get("uniforms") or {} for p in passes]


def packed_vec3(color):
    return [float(c) for c in std140.pack([("VEC3", "color")], {"color": color})[:3]]


class ColorVectorPrecisionTest(unittest.TestCase):
    def assert_precise(self, actual, expected):
        self.assertEqual(len(actual), len(expected))
        for got, want in zip(actual, expected):
            self.assertAlmostEqual(got, want, places=12)
            quantized = round(want * 255) / 255.0
            if abs(want - quantized) > 1e-3:
                self.assertGreater(abs(got - quantized), 1e-3,
                                   "%r looks 8-bit quantized as %r" % (want, got))

    def test_quantized_value_is_observably_different(self):
        self.assertAlmostEqual(Q8_01, 0.10196078, places=8)
        self.assertGreater(abs(0.1 - Q8_01), 1e-3)
        self.assertLess(abs(struct.unpack("<f", struct.pack("<f", 0.1))[0] - 0.1), F32)
        with self.assertRaises(AssertionError):
            self.assertAlmostEqual(Q8_01, 0.1, places=12)

    def test_vec3_plan_and_uniforms_are_not_quantized(self):
        self.assert_precise(step_args(program(literal(VEC3)))["color"], VEC3)
        for entry in uniforms(program(literal(VEC3)), "solid"):
            self.assert_precise(entry["color"], VEC3)
            self.assertNotEqual(entry["color"], [0.5, 0.5, 0.5])

    def test_vec3_survives_std140_packing(self):
        color = uniforms(program(literal(VEC3)), "solid")[0]["color"]
        for got, want in zip(packed_vec3(color), VEC3):
            self.assertLess(abs(got - want), F32)
            self.assertGreater(abs(got - Q8_01), 1e-3)

    def test_vec3_on_a_filter_color_parameter(self):
        source = SEARCH + "noise().bloom(tint: %s).write(o0)\nrender(o0)\n" % literal(VEC3)
        self.assert_precise(step_args(source, "bloom")["tint"], VEC3)
        for entry in uniforms(source, "bloom"):
            self.assert_precise(entry["tint"], VEC3)

    def test_vec4_keeps_all_four_components(self):
        self.assert_precise(step_args(program(literal(VEC4)))["color"], VEC4)
        entry = uniforms(program(literal(VEC4)), "solid")[0]
        self.assert_precise(entry["color"], VEC4)
        self.assertEqual(entry["alpha"], 1)

    def test_hdr_vec3_is_not_clamped_or_quantized(self):
        self.assert_precise(step_args(program(literal(HDR3)))["color"], HDR3)
        entry = uniforms(program(literal(HDR3)), "solid")[0]
        self.assert_precise(entry["color"], HDR3)
        self.assertGreater(entry["color"][0], 1.0)
        for got, want in zip(packed_vec3(entry["color"]), HDR3):
            self.assertLess(abs(got - want), F32)

    def test_hdr_vec4_is_not_clamped_or_quantized(self):
        self.assert_precise(step_args(program(literal(HDR4)))["color"], HDR4)
        entry = uniforms(program(literal(HDR4)), "solid")[0]
        self.assert_precise(entry["color"], HDR4)
        self.assertEqual(entry["color"][:2], [2.5, 0.1])

    def test_hex_control_still_quantizes_to_eighths_of_255(self):
        entry = uniforms(SEARCH + "solid(color: #ff8040).write(o0)\nrender(o0)\n",
                         "solid")[0]
        self.assertAlmostEqual(entry["color"][1], 128 / 255.0)
        self.assertGreater(abs(entry["color"][1] - 0.5), 1e-3)


if __name__ == "__main__":
    unittest.main()
