"""Hex colors and vector bounds in Blender's std140 packers."""
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))
from noisemaker_blender.backend import std140


class Std140ColorPackingTests(unittest.TestCase):
    def test_pack_hex_rgb_and_rgba_match_push_constant_components(self):
        rgb = std140.pack([("VEC3", "color"), ("FLOAT", "next")],
                          {"color": "#ff8040", "next": 0.25})
        self.assertAlmostEqual(rgb[0], 1.0)
        self.assertAlmostEqual(rgb[1], 128 / 255)
        self.assertAlmostEqual(rgb[2], 64 / 255)
        self.assertEqual(rgb[3], 0.0)
        self.assertEqual(rgb[4], 0.25)

        rgba = std140.pack([("VEC4", "color")], {"color": "#ff804080"})
        for actual, expected in zip(rgba, (1.0, 128 / 255, 64 / 255, 128 / 255)):
            self.assertAlmostEqual(actual, expected)
        opaque = std140.pack([("VEC4", "color")], {"color": "#ff8040"})
        self.assertEqual(opaque[3], 1.0)

    def test_pack_clamps_float_and_int_vectors_before_adjacent_fields(self):
        floats = std140.pack([("VEC2", "vector"), ("FLOAT", "next")],
                             {"vector": [1.0, 2.0, 99.0]})
        self.assertEqual(tuple(floats[:3]), (1.0, 2.0, 0.0))
        ints = std140.pack([("IVEC2", "vector"), ("INT", "next")],
                           {"vector": [1, 2, 99]})
        self.assertEqual(struct.unpack("<3i", ints.tobytes()[:12]), (1, 2, 0))
        vec3 = std140.pack([("VEC3", "vector")], {"vector": [1, 2, 3, 99]})
        self.assertEqual(tuple(vec3[:4]), (1.0, 2.0, 3.0, 0.0))

    def test_pack_with_layout_hex_and_overlength_values_respect_declared_width(self):
        layout = {
            "color": {"slot": 0, "components": "xyz"},
            "next": {"slot": 0, "components": "w"},
        }
        rgb = std140.pack_with_layout({"color": "#ff8040", "next": 0.25}, layout, 1)
        for actual, expected in zip(rgb, (1.0, 128 / 255, 64 / 255, 0.25)):
            self.assertAlmostEqual(actual, expected)
        rgba = std140.pack_with_layout({"color": "#ff804080"},
                                       {"color": {"slot": 0, "components": "xyzw"}}, 1)
        self.assertAlmostEqual(rgba[3], 128 / 255)
        overlength = std140.pack_with_layout({"color": [1, 2, 3, 99]}, layout, 1)
        self.assertEqual(tuple(overlength), (1.0, 2.0, 3.0, 0.0))

    def test_pack_with_layout_hex_honors_slot_and_first_component_offset(self):
        # A hex color written into the yzw tail of slot 1 must land at
        # slot*4 + 1..3 and leave the x lane and slot 0 untouched.
        layout = {"color": {"slot": 1, "components": "yzw"}}
        packed = std140.pack_with_layout({"color": "#FF804080"}, layout, 2)
        self.assertEqual(len(packed), 8)
        self.assertEqual(packed[:4].tolist(), [0.0, 0.0, 0.0, 0.0])
        self.assertEqual(packed[4], 0.0)
        for actual, expected in zip(packed[5:8], (1.0, 128 / 255, 64 / 255)):
            self.assertAlmostEqual(actual, expected)
        # RGB hex widened into a 4-component slot appends an opaque alpha.
        alpha = std140.pack_with_layout({"color": "#ff8040"},
                                        {"color": {"slot": 0, "components": "xyzw"}}, 1)
        self.assertAlmostEqual(alpha[3], 1.0)
        # Hex is refused for a 2-component slot (matches vector_components).
        with self.assertRaises(TypeError):
            std140.pack_with_layout({"color": "#ff8040"},
                                    {"color": {"slot": 0, "components": "xy"}}, 1)

    def test_pack_hex_respects_the_declared_component_width(self):
        # An 8-digit hex widened into VEC3 drops alpha instead of widening the slot.
        vec3 = std140.pack([("VEC3", "color"), ("FLOAT", "next")],
                           {"color": "#ff804080", "next": 0.5})
        for actual, expected in zip(vec3[:3], (1.0, 128 / 255, 64 / 255)):
            self.assertAlmostEqual(actual, expected)
        self.assertEqual(vec3[3], 0.0)
        self.assertEqual(vec3[4], 0.5)
        # Only the 6- and 8-digit forms are hex colors; the 3-digit shorthand the
        # DSL expands itself is refused here rather than silently misread.
        with self.assertRaises(TypeError):
            std140.pack([("VEC3", "color")], {"color": "#fff"})

    def test_pack_with_layout_refuses_components_past_the_buffer_end(self):
        # base = slot*4 + lane index. A run that starts late in the last slot
        # would write past the slots*4 buffer; that is a slots/layout mismatch,
        # so it must name the offending entry instead of raising a bare numpy
        # IndexError (and must not be silently truncated to zeros).
        with self.assertRaises(ValueError) as caught:
            std140.pack_with_layout({"color": [1, 2, 3, 4]},
                                    {"color": {"slot": 1, "components": "yzwx"}}, 2)
        message = str(caught.exception)
        self.assertIn("color", message)
        self.assertIn("slot 1", message)
        # A single-component entry in the last lane still packs, and one lane
        # further is the mismatch.
        last = std140.pack_with_layout({"value": 7},
                                       {"value": {"slot": 1, "components": "w"}}, 2)
        self.assertEqual(last[7], 7.0)
        self.assertEqual(last[:7].tolist(), [0.0] * 7)
        with self.assertRaises(ValueError):
            std140.pack_with_layout({"value": 7},
                                    {"value": {"slot": 2, "components": "w"}}, 2)

    def test_malformed_hex_strings_raise_type_error(self):
        with self.assertRaises(TypeError):
            std140.pack([("VEC3", "color")], {"color": "#not-a-color"})
        with self.assertRaises(TypeError):
            std140.pack_with_layout({"color": "#not-a-color"},
                                    {"color": {"slot": 0, "components": "xyz"}}, 1)
        with self.assertRaises(TypeError):
            std140.pack([("VEC3", "color")], {"color": 0.5})


if __name__ == "__main__":
    unittest.main()
