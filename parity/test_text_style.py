#!/usr/bin/env python3
"""Compiler parity for the font-family style selected by the text host."""

import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile  # noqa: E402


class TextStyleTests(unittest.TestCase):
    def test_text_style_survives_compilation(self):
        source = (
            'search synth, filter\n'
            'noise().text(text: "hello", style: "Extra Bold").write(o0)\n'
            'render(o0)'
        )

        result = compile(source)

        self.assertEqual([], result["diagnostics"])
        self.assertEqual("Extra Bold", result["plans"][0]["chain"][1]["args"]["style"])

    def test_text_style_falls_back_to_default_for_non_string_values(self):
        # `text.style` is a STRICT string param (allowlist `text.style`): a non-string
        # argument is an S001 error and the effect default ("") is kept, so a style the
        # host cannot render never reaches the plan.
        for literal in ("bold", "3"):
            with self.subTest(literal=literal):
                result = compile(
                    'search synth, filter\n'
                    f'noise().text(text: "hello", style: {literal}).write(o0)\n'
                    "render(o0)"
                )

                self.assertEqual(["S001"], [d["code"] for d in result["diagnostics"]])
                self.assertIn("style", result["diagnostics"][0]["message"])
                self.assertEqual("", result["plans"][0]["chain"][1]["args"]["style"])

    def test_text_style_keeps_raw_escape_sequences(self):
        # String escapes are not decoded (frontend rule 16): the host receives the
        # backslash and the following character, so no backend un-escapes a style.
        result = compile(
            'search synth, filter\n'
            'noise().text(text: "hello", style: "Semi\\tBold").write(o0)\n'
            "render(o0)"
        )

        self.assertEqual([], result["diagnostics"])
        self.assertEqual("Semi\\tBold", result["plans"][0]["chain"][1]["args"]["style"])


if __name__ == "__main__":
    unittest.main()
