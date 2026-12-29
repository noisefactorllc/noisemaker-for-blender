#!/usr/bin/env python3
"""Compiler parity for selected audio inputs and nested automation."""

import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile  # noqa: E402


def compile_scale_x(expression):
    source = "search synth\nnoise(scaleX: %s).write(o0)\nrender(o0)" % expression
    result = compile(source)
    return result, result["plans"][0]["chain"][0]["args"]["scaleX"]


class SelectedAudioCompilerTests(unittest.TestCase):
    def test_selected_raw_audio_preserves_dense_positionals_and_identity(self):
        _, descriptor = compile_scale_x(
            'audio(name: "Studio \\"Input\\"", id: "device\\\\2", '
            'channel: 2, audioBand.raw, 0.25, 0.75)'
        )

        self.assertEqual(4, descriptor["band"])
        self.assertEqual(0.25, descriptor["min"])
        self.assertEqual(0.75, descriptor["max"])
        self.assertEqual(2, descriptor["channel"])
        self.assertEqual('Studio "Input"', descriptor["name"])
        self.assertEqual(r"device\2", descriptor["id"])
        self.assertFalse(descriptor["_invalid"])

    def test_invalid_selected_audio_forms_are_rejected(self):
        cases = {
            'audio(band: audioBand.low, id: "device")': "requires readable 'name'",
            'audio(band: audioBand.low, name: "Input")': "requires both 'name' and 'channel'",
            'audio(band: audioBand.low, channel: 1, name: "")': "must not be empty",
            'audio(band: audioBand.low, channel: 1, name: inputName)': "requires a quoted string",
            'audio(audioBand.low, 0, 1, 2)': "keyword-only",
            'audio(band: audioBand.low, vendor: "Noise Factor")': "unknown parameter 'vendor'",
        }

        for expression, message in cases.items():
            with self.subTest(expression=expression):
                with self.assertRaisesRegex(SyntaxError, message):
                    compile_scale_x(expression)

    def test_invalid_audio_fields_fail_closed_with_diagnostics(self):
        result, descriptor = compile_scale_x(
            'audio(band: osc(), min: "not-a-number", channel: 0, name: "Input")'
        )

        messages = "\n".join(item["message"] for item in result["diagnostics"])
        self.assertIn("audio() band", messages)
        self.assertIn("String literal not allowed for audio() min", messages)
        self.assertIn("audio() channel must be a positive integer", messages)
        self.assertTrue(descriptor["_invalid"])
        self.assertNotIn("band", descriptor)


class NestedAutomationCompilerTests(unittest.TestCase):
    def test_nested_oscillator_descriptor_and_variable_reference_survive(self):
        source = """search synth
let rate = audio(band: audioBand.raw, min: 0.25, max: 0.75)
let carrier = osc(type: oscKind.saw, speed: rate)
noise(scaleX: carrier).write(o0)
render(o0)"""

        result = compile(source)
        descriptor = result["plans"][0]["chain"][0]["args"]["scaleX"]

        self.assertEqual([], result["diagnostics"])
        self.assertEqual("Oscillator", descriptor["type"])
        self.assertEqual("carrier", descriptor["_varRef"])
        self.assertEqual("Audio", descriptor["speed"]["type"])
        self.assertEqual("rate", descriptor["speed"]["_varRef"])
        self.assertEqual(4, descriptor["speed"]["band"])

    def test_automation_cycle_is_reported(self):
        source = """search synth
let first = osc(type: oscKind.sine, speed: second)
let second = osc(type: oscKind.tri, speed: first)
noise(scaleX: first).write(o0)
render(o0)"""

        result = compile(source)
        messages = "\n".join(item["message"] for item in result["diagnostics"])

        self.assertRegex(messages, r"(?i)automation cycle")

    def test_automation_nesting_beyond_eight_levels_is_rejected(self):
        lets = ["let rate9 = osc(type: oscKind.sine)"]
        for level in range(8, 0, -1):
            lets.append(
                "let rate%d = osc(type: oscKind.sine, speed: rate%d)"
                % (level, level + 1)
            )
        lets.append("let carrier = osc(type: oscKind.saw, speed: rate1)")
        source = "search synth\n%s\nnoise(scaleX: carrier).write(o0)\nrender(o0)" % "\n".join(lets)

        result = compile(source)
        messages = "\n".join(item["message"] for item in result["diagnostics"])

        self.assertIn("maximum depth of 8", messages)

    def test_eight_level_automation_chain_is_accepted_and_preserved(self):
        lets = ["let rate1 = osc(type: oscKind.sine)"]
        for level in range(2, 9):
            lets.append(
                "let rate%d = osc(type: oscKind.sine, speed: rate%d)"
                % (level, level - 1)
            )
        lets.append("let carrier = osc(type: oscKind.saw, speed: rate8)")
        source = "search synth\n%s\nnoise(scaleX: carrier).write(o0)\nrender(o0)" % "\n".join(lets)

        result = compile(source)
        descriptor = result["plans"][0]["chain"][0]["args"]["scaleX"]
        depth, node = 0, descriptor
        while isinstance(node.get("speed"), dict):
            node = node["speed"]
            depth += 1

        self.assertEqual([], result["diagnostics"])
        self.assertEqual(8, depth)
        self.assertEqual("rate1", node["_varRef"])

    def test_audio_channel_bounds_are_inclusive_and_reject_the_edges_beyond(self):
        for channel in (1, 32):
            _, descriptor = compile_scale_x(
                'audio(band: audioBand.low, channel: %d, name: "Input")' % channel
            )
            self.assertEqual(channel, descriptor["channel"])
            self.assertFalse(descriptor["_invalid"])

        # An integral float is a channel number; a fractional one is not.
        _, descriptor = compile_scale_x(
            'audio(band: audioBand.low, channel: 3.0, name: "Input")'
        )
        self.assertEqual(3, descriptor["channel"])
        self.assertFalse(descriptor["_invalid"])

        for expression in (
            'audio(band: audioBand.low, channel: 0, name: "Input")',
            'audio(band: audioBand.low, channel: 33, name: "Input")',
            'audio(band: audioBand.low, channel: 1.5, name: "Input")',
        ):
            with self.subTest(expression=expression):
                result, descriptor = compile_scale_x(expression)
                messages = "\n".join(
                    item["message"] for item in result["diagnostics"]
                )
                self.assertIn("channel must be a positive integer from 1 to 32",
                              messages)
                self.assertTrue(descriptor["_invalid"])
                self.assertNotIn("channel", descriptor)

    def test_out_of_range_audio_band_is_dropped_not_defaulted_to_low(self):
        result, descriptor = compile_scale_x(
            'audio(band: 5, channel: 1, name: "Input")'
        )
        messages = "\n".join(item["message"] for item in result["diagnostics"])
        self.assertIn("band must resolve to an integer from 0 to 4", messages)
        self.assertTrue(descriptor["_invalid"])
        # Falling back to band 0 would silently select the low band instead of
        # failing closed, so the field must stay absent.
        self.assertNotIn("band", descriptor)

    def test_audio_range_endpoints_clamp_without_diagnostics(self):
        _, descriptor = compile_scale_x(
            'audio(band: audioBand.low, min: -3, max: 4)'
        )
        self.assertEqual(0, descriptor["min"])
        self.assertEqual(1, descriptor["max"])

        result, descriptor = compile_scale_x(
            'audio(band: audioBand.low, min: 2.5)'
        )
        self.assertEqual([], result["diagnostics"])
        self.assertEqual(1, descriptor["min"])
        self.assertEqual(1, descriptor["max"])

    def test_cycle_through_an_audio_range_endpoint_is_reported(self):
        source = """search synth
let rate = audio(band: audioBand.low, min: rate, channel: 1, name: "In")
noise(scaleX: rate).write(o0)
render(o0)"""

        result = compile(source)
        messages = "\n".join(item["message"] for item in result["diagnostics"])

        self.assertRegex(messages, r"(?i)automation cycle")
        self.assertIn("rate -> rate", messages)

    def test_nested_audio_rate_field_falls_back_to_unit_range(self):
        source = "search synth\nlet rate = audio(band: audioBand.low, min: 0, max: 1)\nnoise(scaleX: osc(type: oscKind.saw, speed: rate)).write(o0)\nrender(o0)"

        result = compile(source)
        speed = result["plans"][0]["chain"][0]["args"]["scaleX"]["speed"]

        self.assertEqual([], result["diagnostics"])
        self.assertEqual("Audio", speed["type"])
        self.assertEqual(0, speed["min"])
        self.assertEqual(1, speed["max"])
        self.assertEqual(0, speed["band"])

    def test_nesting_limit_reached_through_an_audio_range_endpoint_reports_cleanly(self):
        # audio() participates in automation nesting through its min/max
        # endpoints, so the depth guard must fire there too -- as a diagnostic,
        # not as an exception, and the descriptor must still be produced.
        lets = ['let rate1 = audio(band: audioBand.low, channel: 1, name: "In")']
        for level in range(2, 11):
            lets.append(
                'let rate%d = audio(band: audioBand.low, min: rate%d, '
                'channel: 1, name: "In")' % (level, level - 1)
            )
        lets.append("let carrier = osc(type: oscKind.saw, speed: rate10)")
        source = "search synth\n%s\nnoise(scaleX: carrier).write(o0)\nrender(o0)" % "\n".join(lets)

        result = compile(source)
        messages = "\n".join(item["message"] for item in result["diagnostics"])
        descriptor = result["plans"][0]["chain"][0]["args"]["scaleX"]

        self.assertIn("maximum depth of 8", messages)
        self.assertEqual(["S001"], sorted({item["code"] for item in result["diagnostics"]}))
        self.assertEqual("Oscillator", descriptor["type"])
        self.assertEqual("carrier", descriptor["_varRef"])

    def test_nested_selected_audio_keeps_both_identity_fields(self):
        source = """search synth
let rate = audio(band: audioBand.mid, channel: 7, name: "Studio")
noise(scaleX: osc(type: oscKind.saw, speed: rate)).write(o0)
render(o0)"""

        result = compile(source)
        speed = result["plans"][0]["chain"][0]["args"]["scaleX"]["speed"]

        self.assertEqual([], result["diagnostics"])
        self.assertEqual(1, speed["band"])
        self.assertEqual(7, speed["channel"])
        self.assertEqual("Studio", speed["name"])
        self.assertEqual("rate", speed["_varRef"])


if __name__ == "__main__":
    unittest.main()
