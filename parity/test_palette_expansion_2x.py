#!/usr/bin/env python3
"""classicNoisedeck palette expansion parity for the 2.x port.

Reference: ``shaders/src/runtime/palette-expansion.js`` (rev in
``parity/reference-revision``), described in reference/03-expander.md sec. 7:
``expandPalette(index)`` takes a **1-based** index into a fixed 55-entry
``PALETTES`` array and returns ``{paletteOffset, paletteAmp, paletteFreq,
palettePhase, paletteMode}``; ``index <= 0 || index > 55`` returns null.  Each
entry's ``mode`` is already classicNoisedeck convention (1=hsv, 2=oklab,
3=rgb), i.e. the modern filter modes map rgb->3, hsv->1, oklab->2.

The expected constants are read from the checked-in classic palette shader
(``shaders/effects/filter/palette/palette.frag``), which carries the same
table as ``PALETTES_*`` const arrays, so this suite is a genuine two-source
check and not a restatement of the module under test.

Stdlib only; no pytest, no Blender imports, no NM_REFERENCE_ROOT.
"""

import re
import sys
import unittest
from pathlib import Path


PARITY = Path(__file__).resolve().parent
REPO = PARITY.parent
sys.path.insert(0, str(REPO / "blender"))

from noisemaker_blender.compiler import compile as compile_source  # noqa: E402
from noisemaker_blender.compiler import palette_expansion  # noqa: E402
from noisemaker_blender.compiler.expander import expand  # noqa: E402

EXPANDED_KEYS = ("paletteOffset", "paletteAmp", "paletteFreq", "palettePhase",
                 "paletteMode")
SHADER = (REPO / "blender" / "noisemaker_blender" / "shaders" / "effects"
          / "filter" / "palette" / "palette.frag")
# amp.w holds the classic mode id, where 0 encodes rgb (== classic 3).
HSV_INDICES = (12, 16)
OKLAB_INDICES = (40, 43, 50)


def shader_table():
    """PALETTES_{amp,freq,offset,phase} of palette.frag as list of vec4s."""
    text = SHADER.read_text()
    table = {}
    for name, body in re.findall(
            r"const vec4 PALETTES_(\w+)\[PALETTE_COUNT\]\s*=\s*"
            r"vec4\[PALETTE_COUNT\]\((.*?)\);", text, re.S):
        table[name] = [[float(v) for v in row.split(",")]
                       for row in re.findall(r"vec4\(([^)]*)\)", body)]
    return table


def expand_palette(index):
    return palette_expansion.expand_palette(index)


def color_lab_uniforms(palette):
    """Expand a DSL program and return colorLab's palette* uniforms."""
    source = ("search synth, classicNoisedeck\n"
              "noise(seed: 1, scaleX: 50, scaleY: 50).colorLab(palette: %s)"
              ".write(o0)\nrender(o0)\n" % palette)
    graph = expand(compile_source(source))
    asserts = [p for p in graph["passes"] if p.get("effectFunc") == "colorLab"]
    if len(asserts) != 1:
        raise AssertionError("expected one colorLab pass, got %d" % len(asserts))
    return asserts[0]["uniforms"]


class PaletteTableTests(unittest.TestCase):
    def test_table_has_55_one_based_entries(self):
        palettes = palette_expansion._PALETTES
        self.assertEqual(55, len(palettes))
        for entry in palettes:
            self.assertEqual({"amp", "freq", "offset", "phase", "mode"},
                             set(entry))
            for key in ("amp", "freq", "offset", "phase"):
                self.assertEqual(3, len(entry[key]))
                self.assertTrue(all(type(v) is float for v in entry[key]))

    def test_every_entry_matches_the_pinned_shader_table(self):
        table = shader_table()
        self.assertEqual(55, len(table["amp"]))
        palettes = palette_expansion._PALETTES
        for index in range(1, 56):
            with self.subTest(index=index):
                source = table["amp"][index - 1]
                expected_mode = int(source[3]) or 3
                self.assertEqual(source[:3], palettes[index - 1]["amp"])
                self.assertEqual(
                    table["freq"][index - 1][:3], palettes[index - 1]["freq"])
                self.assertEqual(
                    table["offset"][index - 1][:3], palettes[index - 1]["offset"])
                self.assertEqual(
                    table["phase"][index - 1][:3], palettes[index - 1]["phase"])
                self.assertEqual(expected_mode, palettes[index - 1]["mode"])

    def test_mode_mapping_is_rgb_3_hsv_1_oklab_2(self):
        modes = [entry["mode"] for entry in palette_expansion._PALETTES]
        for index in HSV_INDICES:
            self.assertEqual(1, modes[index - 1])
        for index in OKLAB_INDICES:
            self.assertEqual(2, modes[index - 1])
        self.assertEqual({1, 2, 3}, set(modes))
        others = [i for i in range(1, 56)
                  if i not in HSV_INDICES + OKLAB_INDICES]
        for index in others:
            self.assertEqual(3, modes[index - 1])
        self.assertEqual(50, len(others))


class ExpandPaletteTests(unittest.TestCase):
    def test_all_55_entries_expand_to_five_uniforms(self):
        palettes = palette_expansion._PALETTES
        for index in range(1, 56):
            with self.subTest(index=index):
                expanded = expand_palette(index)
                self.assertEqual(set(EXPANDED_KEYS), set(expanded))
                entry = palettes[index - 1]
                self.assertEqual(entry["offset"], expanded["paletteOffset"])
                self.assertEqual(entry["amp"], expanded["paletteAmp"])
                self.assertEqual(entry["freq"], expanded["paletteFreq"])
                self.assertEqual(entry["phase"], expanded["palettePhase"])
                self.assertEqual(entry["mode"], expanded["paletteMode"])
                self.assertIs(type(expanded["paletteMode"]), int)

    def test_expanded_lists_are_copies(self):
        expanded = expand_palette(1)
        expanded["paletteAmp"][0] = 99.0
        expanded["paletteAmp"].append(1.0)
        fresh = expand_palette(1)
        self.assertEqual([0.76, 0.88, 0.37], fresh["paletteAmp"])
        self.assertIsNot(expanded["paletteAmp"], fresh["paletteAmp"])

    def test_out_of_range_indices_return_none(self):
        for index in (0, -1, -1000, 56, 999):
            with self.subTest(index=index):
                self.assertIsNone(expand_palette(index))

    def test_non_integer_indices_return_none(self):
        for index in (2.5, "3", None, [1], (1,), {"1": 1}, 1j):
            with self.subTest(index=repr(index)):
                self.assertIsNone(expand_palette(index))
        self.assertIsNone(expand_palette(True))


class ExpanderIntegrationTests(unittest.TestCase):
    def test_reference_entry_reaches_the_pass(self):
        uniforms = color_lab_uniforms(12)
        self.assertEqual(12, uniforms["palette"])
        self.assertEqual(1, uniforms["paletteMode"])
        self.assertEqual([0.0, 0.0, 0.51], uniforms["paletteAmp"])
        self.assertEqual([0.0, 0.0, 0.43], uniforms["paletteOffset"])
        self.assertEqual([1.0, 1.0, 1.0], uniforms["paletteFreq"])
        self.assertEqual([0.0, 0.0, 0.36], uniforms["palettePhase"])

    def test_every_index_agrees_with_expand_palette(self):
        for index in range(1, 56):
            with self.subTest(index=index):
                uniforms = color_lab_uniforms(index)
                expanded = expand_palette(index)
                for key in EXPANDED_KEYS:
                    self.assertEqual(expanded[key], uniforms[key])
                self.assertEqual(index, uniforms["palette"])

    def test_fractional_index_does_not_raise_or_expand(self):
        uniforms = color_lab_uniforms(2.5)
        self.assertEqual(2.5, uniforms["palette"])
        self.assertEqual(0, uniforms["paletteMode"])

    def test_out_of_range_index_leaves_defaults(self):
        uniforms = color_lab_uniforms(0)
        self.assertEqual(0, uniforms["palette"])
        self.assertEqual(0, uniforms["paletteMode"])


if __name__ == "__main__":
    unittest.main()
