#!/usr/bin/env python3
"""Compiler parity for mixed positional + keyword effect arguments (GAP-034 #37).

Both ``solid(#ff0000, alpha: 0.5)`` and ``solid(alpha: 0.5, #ff0000)`` must
resolve exactly like ``solid(color: #ff0000, alpha: 0.5)``: a keyword binds its
own parameter, and each remaining positional fills the next still-unbound
parameter in spec order.
"""

import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile, lex, parse  # noqa: E402


def first_step(body, namespaces="synth"):
    result = compile("search %s\n%s.write(o0)\nrender(o0)" % (namespaces, body))
    return result["plans"][0]["chain"][0], [
        d["code"] for d in result.get("diagnostics", [])
    ]


class MixedEffectArgumentTests(unittest.TestCase):
    def test_solid_mixed_forms_match_named_form(self):
        named, named_diags = first_step("solid(color: #ff0000, alpha: 0.5)")
        self.assertEqual([], named_diags)
        self.assertEqual("synth.solid", named["op"])
        self.assertEqual([1, 0, 0, 1], named["args"]["color"])
        self.assertEqual(0.5, named["args"]["alpha"])

        for expression in (
            "solid(#ff0000, alpha: 0.5)",
            "solid(alpha: 0.5, #ff0000)",
            "solid(alpha: 0.5, color: #ff0000)",
        ):
            with self.subTest(expression=expression):
                step, diags = first_step(expression)
                self.assertEqual([], diags)
                self.assertEqual("synth.solid", step["op"])
                self.assertEqual(named["args"], step["args"])

    def test_positional_slot_skips_keyword_bound_parameter(self):
        # alpha is taken by keyword, so the lone positional still lands on color.
        step, diags = first_step("solid(color: #00ff00, alpha: 0.25)")
        self.assertEqual([], diags)
        self.assertEqual([0, 1, 0, 1], step["args"]["color"])
        self.assertEqual(0.25, step["args"]["alpha"])

    def test_mixed_binder_skips_keyword_filled_slots(self):
        # octaves is taken by keyword, so the second positional lands on scaleX
        # (first free slot after type), not on octaves.
        step, diags = first_step("noise(simplex, octaves: 3, 45)")
        self.assertEqual([], diags)
        self.assertEqual(3, step["args"]["octaves"])
        self.assertEqual(45, step["args"]["scaleX"])

        # min is taken positionally, max by keyword; neither collapses to 1.
        step, diags = first_step("noise(octaves: osc(oscKind.sine, 0.25, max: 0.75))")
        self.assertEqual([], diags)
        oscillator = step["args"]["octaves"]
        self.assertEqual(0.25, oscillator["min"])
        self.assertEqual(0.75, oscillator["max"])

    def test_nested_oscillator_mixed_arguments(self):
        body = "noise(octaves: osc(oscKind.sine, 1, max: 4))"
        step, diags = first_step(body)
        self.assertEqual([], diags)
        oscillator = step["args"]["octaves"]
        self.assertEqual("Oscillator", oscillator["type"])
        self.assertEqual(0, oscillator["oscType"])
        self.assertEqual(1, oscillator["min"])
        # Pre.27 clamps osc() max to [0,1] like the engine, so max: 4 -> 1.
        self.assertEqual(1, oscillator["max"])

    def test_plain_call_after_let_keeps_index_rule(self):
        # No mixed call: the let's own call and a(3, 45) both bind by index,
        # so colorMode stays 1 instead of taking 45.
        step, diags = first_step("let a = perlin(dimensions: 3, octaves: 45)\na(3, 45)")
        self.assertEqual("synth.perlin", step["op"])
        self.assertEqual(1, step["args"]["colorMode"])
        self.assertIn("S002", diags)

    def test_mixed_keywords_leave_seed_slot_to_the_positional_cursor(self):
        # scaleY and scaleX are bound by keyword, so the four positionals fill
        # type, octaves, seed and wrap in spec order. Per pre.27 seed therefore
        # takes the third positional (12) rather than the seed 7 declared
        # before the call, and rather than the index rule's value.
        result = compile(
            "search synth\nseed 7\n"
            "noise(scaleY: simplex, scaleX: simplex, 4, simplex, 12, 4).write(o0)\n"
            "render(o0)"
        )
        step = result["plans"][0]["chain"][0]
        self.assertEqual("synth.noise", step["op"])
        self.assertEqual(12, step["args"]["seed"])

    def test_overfull_mixed_call_reports_first_leftover_positional(self):
        # alpha is bound by keyword, so the first leftover positional is the
        # second one, at column 16.
        result = compile("search synth\nsolid(#ff0000, 0, alpha: 0).write(o0)\nrender(o0)")
        codes = [(d["code"], (d.get("location") or {}).get("line"), (d.get("location") or {}).get("column"))
                 for d in result.get("diagnostics", [])]
        self.assertEqual([("S009", 2, 16)], codes)

    def test_genuine_invalid_calls_are_preserved(self):
        # Unknown keyword still reported, positional still binds in order.
        step, diags = first_step("noise(scaleX: 1, vendor: 2)")
        self.assertEqual(["S001"], diags)
        self.assertEqual(1, step["args"]["scaleX"])
        self.assertNotIn("vendor", step["args"])

        # Too many positionals still reported.
        _, diags = first_step("noise(1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14)")
        self.assertEqual(["S009"], diags)

        # Malformed arguments still fail in the parser, with the original codes:
        # P001 (missing expression) and P002 (missing comma), not a call-shape code.
        for source, code, message in (
            ("search synth\nsolid(#ff0000, alpha: )", "P001", "Expected expression after '=' at line 2 col 23"),
            # Column 15 is the `alpha` token: the missing comma is reported there,
            # not at the closing paren after 0.5.
            ("search synth\nsolid(#ff0000 alpha: 0.5)", "P002", "Expect ')' at line 2 col 15"),
        ):
            with self.subTest(source=source):
                with self.assertRaises(SyntaxError) as cm:
                    parse(lex(source))
                self.assertEqual(code, cm.exception.diagnostic["code"])
                self.assertEqual(message, str(cm.exception))

    def test_duplicate_keyword_last_value_wins(self):
        step, _ = first_step("solid(color: #ff0000, color: #00ff00, alpha: 0.5)")
        self.assertEqual([0, 1, 0, 1], step["args"]["color"])
        step, _ = first_step("solid(alpha: 0.5, alpha: 0.25)")
        self.assertEqual(0.25, step["args"]["alpha"])

    def test_midi_and_use_forms_unaffected(self):
        step, _ = first_step(
            'noise(scaleX: midi(name: "Launch Control XL", id: "port-2", 2, 0, 0.25, 0.75, 3))'
        )
        descriptor = step["args"]["scaleX"]
        self.assertEqual(2, descriptor["channel"])
        self.assertEqual(0.25, descriptor["min"])
        self.assertEqual(0.75, descriptor["max"])

        with self.assertRaisesRegex(SyntaxError, "keyword-only"):
            compile('search synth\nnoise(scaleX: midi(2, 0, 0.25, 0.75, 3, "controller"))')

        with self.assertRaisesRegex(SyntaxError, r"use\(\) takes one part"):
            compile("search synth\nnoise().use(o0, o1)")


if __name__ == "__main__":
    unittest.main()
