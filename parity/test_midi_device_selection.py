#!/usr/bin/env python3
"""Compiler parity for device-qualified MIDI automation descriptors."""

import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile  # noqa: E402


def compile_scale_x(expression):
    source = "search synth\nnoise(scaleX: %s).write(o0)\nrender(o0)" % expression
    result = compile(source)
    return result["plans"][0]["chain"][0]["args"]["scaleX"]


class MidiDeviceSelectionTests(unittest.TestCase):
    def test_identity_first_mixed_form_preserves_dense_positionals(self):
        descriptor = compile_scale_x(
            'midi(name: "Launch Control XL", id: "port-2", 2, 0, 0.25, 0.75, 3)'
        )

        self.assertEqual(2, descriptor["channel"])
        self.assertEqual(0, descriptor["mode"])
        self.assertEqual(0.25, descriptor["min"])
        self.assertEqual(0.75, descriptor["max"])
        self.assertEqual(3, descriptor["sensitivity"])
        self.assertEqual("Launch Control XL", descriptor["name"])
        self.assertEqual("port-2", descriptor["id"])

    def test_identity_strings_decode_escapes(self):
        descriptor = compile_scale_x(
            r'midi(channel: 1, name: "Launch \"Control\"", id: "port\\2")'
        )

        self.assertEqual('Launch "Control"', descriptor["name"])
        self.assertEqual(r"port\2", descriptor["id"])

    def test_single_quoted_identity_uses_legacy_escape_fallback(self):
        descriptor = compile_scale_x(
            r'''midi(channel: 1, name: 'Launch "Control"\'s \\ A', id: 'port\\2')'''
        )

        self.assertEqual('Launch "Control"\'s \\ A', descriptor["name"])
        self.assertEqual(r"port\2", descriptor["id"])

    def test_integral_decimal_mode_is_preserved(self):
        descriptor = compile_scale_x("midi(channel: 1, mode: 2.0)")

        self.assertEqual(2, descriptor["mode"])

    def test_numeric_mode_uses_javascript_binary64_arithmetic(self):
        descriptor = compile_scale_x(
            "midi(channel: 1, mode: 9007199254740992 + 1 - 9007199254740992)"
        )

        self.assertEqual(0, descriptor["mode"])

    def test_non_finite_numeric_mode_defaults_without_crashing(self):
        huge = "9" * 200
        expressions = ["%s * %s" % (huge, huge), "1 / 0", "0 / 0"]

        for expression in expressions:
            with self.subTest(expression=expression):
                descriptor = compile_scale_x(
                    "midi(channel: 1, mode: %s)" % expression
                )
                self.assertEqual(4, descriptor["mode"])

    def test_numeric_ranges_preserve_signed_zero_and_reject_nan(self):
        negative_zero = compile_scale_x("midi(channel: 1, min: 1 / -0)")
        not_a_number = compile_scale_x("midi(channel: 1, min: 0 / 0)")

        self.assertEqual(0, negative_zero["min"])
        self.assertEqual(0, not_a_number["min"])

    def test_invalid_identity_forms_are_rejected(self):
        cases = {
            'midi(channel: 1, id: "port-2")': "requires readable 'name'",
            'midi(channel: 1, name: "")': "must not be empty",
            'midi(channel: 1, name: "Controller", id: "")': "must not be empty",
            "midi(channel: 1, name: portName)": "requires a quoted string",
            'midi(1, 0, 0, 1, 1, "Controller")': "keyword-only",
            'midi(channel: 1, vendor: "Noise Factor")': "unknown parameter 'vendor'",
        }

        for expression, message in cases.items():
            with self.subTest(expression=expression):
                with self.assertRaisesRegex(SyntaxError, message):
                    compile_scale_x(expression)

    def test_channel_bounds_and_integrality_are_flagged(self):
        for expression, fragment in (
            ("midi(channel: 1)", None),
            ("midi(channel: 16)", None),
            ("midi(channel: 17)", "at most 16"),
            ("midi(channel: 1.5)", "must be an integer"),
        ):
            with self.subTest(expression=expression):
                source = (
                    "search synth\nnoise(scaleX: %s).write(o0)\nrender(o0)" % expression
                )
                result = compile(source)
                descriptor = result["plans"][0]["chain"][0]["args"]["scaleX"]
                messages = [d["message"] for d in result.get("diagnostics") or []]
                if fragment is None:
                    self.assertNotIn("_invalid", descriptor)
                    self.assertEqual([], messages)
                else:
                    self.assertTrue(descriptor.get("_invalid"))
                    self.assertTrue(any(fragment in m for m in messages), messages)

    def test_controller_number_ceiling_tracks_mode(self):
        coarse = compile_scale_x("midi(channel: 1, mode: 5, cc: 127)")
        fine = compile_scale_x("midi(channel: 1, mode: 6, cc: 31)")
        defaulted = compile_scale_x("midi(channel: 1, mode: 6)")

        self.assertEqual(127, coarse["cc"])
        self.assertNotIn("_invalid", coarse)
        self.assertEqual(31, fine["cc"])
        self.assertNotIn("_invalid", fine)
        self.assertEqual(1, defaulted["cc"])

        over_fine = compile_scale_x("midi(channel: 1, mode: 6, cc: 32)")
        self.assertTrue(over_fine.get("_invalid"))
        self.assertNotEqual(32, over_fine["cc"])

    def test_nrpn_and_zone_member_ceiling_are_flagged(self):
        saturated = compile_scale_x("midi(channel: 1, mode: 7, nrpn: 16382)")
        self.assertEqual(16382, saturated["nrpn"])
        self.assertNotIn("_invalid", saturated)
        self.assertTrue(
            compile_scale_x("midi(channel: 1, mode: 7, nrpn: 16383)").get("_invalid")
        )

        members = compile_scale_x("midi(zone: 0, members: 15)")
        self.assertEqual(0, members["zone"])
        self.assertEqual(15, members["members"])
        self.assertNotIn("channel", members)
        self.assertNotIn("_invalid", members)
        self.assertTrue(compile_scale_x("midi(zone: 0, members: 16)").get("_invalid"))

    def test_channel_floor_and_signed_zero_mode_select_canonically(self):
        # A zero sample number is the boundary the upper-bound checks never
        # reach; it must be flagged and fall back to the default channel.
        below = compile_scale_x("midi(channel: 0)")
        self.assertTrue(below.get("_invalid"))
        self.assertEqual(1, below["channel"])

        # channel: 16.0 and mode: -0 are integral floats; -0 selects band 0 in
        # JS but JSON.stringify(-0) is "0", so the plan must carry int 0.
        self.assertEqual(16, compile_scale_x("midi(channel: 16.0)")["channel"])
        signed_zero = compile_scale_x("midi(channel: 1, mode: -0)")
        self.assertEqual(0, signed_zero["mode"])
        self.assertIs(int, type(signed_zero["mode"]))
        self.assertNotIn("_invalid", signed_zero)

    def test_zone_selection_is_exclusive_and_defaults_without_channel(self):
        zone_only = compile_scale_x("midi(zone: 1)")
        self.assertEqual(1, zone_only["zone"])
        self.assertNotIn("channel", zone_only)
        self.assertNotIn("_invalid", zone_only)

        # mode 7 without a parameter number is invalid and omits 'nrpn'
        # rather than emitting a defaulted 0 that would target a real CC.
        missing = compile_scale_x("midi(channel: 1, mode: 7)")
        self.assertTrue(missing.get("_invalid"))
        self.assertNotIn("nrpn", missing)

    def test_out_of_range_mode_falls_back_to_velocity_and_warns(self):
        result = compile(
            "search synth\nnoise(scaleX: midi(channel: 1, mode: 11)).write(o0)\nrender(o0)"
        )
        descriptor = result["plans"][0]["chain"][0]["args"]["scaleX"]

        self.assertEqual(4, descriptor["mode"])
        self.assertTrue(
            any(
                "supported enum value" in d["message"]
                for d in result.get("diagnostics") or []
            )
        )

    def test_non_midi_calls_accept_mixed_arguments(self):
        # Mixed positional + keyword arguments now bind for every call: the
        # keyword fills scaleX and the positional fills the next free slot.
        source = "search synth\nnoise(scaleX: 1, 2).write(o0)\nrender(o0)"
        result = compile(source)

        self.assertEqual(result.get("diagnostics"), [])
        args = result["plans"][0]["chain"][0]["args"]
        # scaleX is taken by keyword, so the positional fills the first free
        # slot (type) instead of overwriting scaleX.
        self.assertEqual(1, args["scaleX"])
        self.assertEqual(2, args["type"])


if __name__ == "__main__":
    unittest.main()
