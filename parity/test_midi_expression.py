#!/usr/bin/env python3
"""MIDI expression and default audio channel contracts from upstream 246ff57."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))
from noisemaker_blender.compiler import compile
from noisemaker_blender.runtime.pipeline import _evaluate_midi, resolve_uniform_value


def descriptor(expression, declarations=""):
    result = compile("search synth\n%s\nnoise(scaleX: %s).write(o0)\nrender(o0)" % (declarations, expression))
    return result, result["plans"][0]["chain"][0]["args"]["scaleX"]


class MidiExpressionTests(unittest.TestCase):
    def test_modes_and_static_selector_variables(self):
        for mode, number in (("cc", 5), ("cc14", 6), ("nrpn", 7), ("pitchBend", 8), ("pressure", 9), ("polyPressure", 10)):
            with self.subTest(mode=mode):
                extra = ", nrpn: parameter" if mode == "nrpn" else ""
                result, value = descriptor(
                    "midi(zone: selected, members: count, mode: midiMode.%s%s)" % (mode, extra),
                    "let selected = midiZone.upper\nlet count = 7\nlet parameter = 1234")
                self.assertEqual([], result["diagnostics"])
                self.assertEqual(number, value["mode"])
                self.assertEqual(1, value["zone"])
                self.assertEqual(7, value["members"])
                self.assertNotIn("channel", value)
                if mode == "nrpn": self.assertEqual(1234, value["nrpn"])
                if mode in ("cc", "cc14"): self.assertEqual(1, value["cc"])

    def test_selector_bounds_are_inclusive_at_the_limits(self):
        for args, expected in (
            ("channel: 1, mode: 5, cc: 0", {"channel": 1, "cc": 0}),
            ("channel: 1, mode: 5, cc: 127", {"channel": 1, "cc": 127}),
            ("channel: 1, mode: 6, cc: 31", {"channel": 1, "cc": 31}),
            ("channel: 1, mode: 7, nrpn: 0", {"channel": 1, "nrpn": 0}),
            ("channel: 1, mode: 7, nrpn: 16382", {"channel": 1, "nrpn": 16382}),
        ):
            with self.subTest(args=args):
                result, value = descriptor("midi(%s)" % args)
                self.assertEqual([], result["diagnostics"])
                self.assertNotIn("_invalid", value)
                for key, number in expected.items():
                    self.assertEqual(number, value[key])

    def test_invalid_selectors_fail_closed(self):
        for args in ("channel: 0, mode: 5", "channel: true, mode: 8", "channel: 2, mode: 6, cc: 32", "channel: 2, mode: 5, cc: osc()", "channel: 2, mode: 7", "channel: 2, mode: 7, nrpn: 16383", "zone: 2", "zone: 0, members: 16", "zone: 0, members: 0", "channel: 1, mode: 5, cc: -1", "channel: 1, mode: 6, cc: -1", "channel: 1, mode: 7, nrpn: -1"):
            with self.subTest(args=args):
                result, value = descriptor("midi(%s)" % args)
                self.assertTrue(result["diagnostics"])
                self.assertTrue(value["_invalid"])
                self.assertEqual(0, resolve_uniform_value(value, 0, external_state={"midi": self}))

    def test_evaluate_midi_rejects_out_of_range_selectors(self):
        # validator.py bounds these at compile time, but a stale or hand-built
        # plan reaches the evaluator unchecked, so runtime must fail closed to
        # `minimum` rather than read a neighbouring control.
        def voice(channel): return {"channel": channel, "key": 60, "velocity": 0, "time": 0}
        class State:
            def __init__(self, channel): self.channel = channel
            def get_channel(self, number): return self.channel
            def get_zone_voice(self, config): return voice(self.channel)
        def state_for(channel): return {"midi": State(channel)}
        loud = {"cc": {0: 127}, "key": 60, "gate": 0}
        for args, channel, config in (
            ("channel: 0", loud, {"mode": 5, "channel": 0, "cc": 0}),
            ("channel: 17", loud, {"mode": 5, "channel": 17, "cc": 0}),
            ("channel missing", loud, {"mode": 5, "cc": 0}),
            ("channel: 1.5", loud, {"mode": 5, "channel": 1.5, "cc": 0}),
            ("cc: -1", {"key": 60, "gate": 0, "cc": {-1: 127}}, {"mode": 5, "channel": 1, "cc": -1}),
            ("cc: 128", {"key": 60, "gate": 0, "cc": {128: 127}}, {"mode": 5, "channel": 1, "cc": 128}),
            ("cc14: -1", {"key": 60, "gate": 0, "cc14": {-1: 16383}}, {"mode": 6, "channel": 1, "cc": -1}),
            ("cc14: 32", {"key": 60, "gate": 0, "cc14": {32: 16383}}, {"mode": 6, "channel": 1, "cc": 32}),
            ("nrpn: -1", {"key": 60, "gate": 0, "nrpn": {-1: 16383}}, {"mode": 7, "channel": 1, "nrpn": -1}),
            ("nrpn: 16383", {"key": 60, "gate": 0, "nrpn": {16383: 16383}}, {"mode": 7, "channel": 1, "nrpn": 16383}),
            ("zone: 2", loud, {"mode": 5, "zone": 2, "cc": 0}),
            ("members: 0", loud, {"mode": 5, "zone": 0, "members": 0, "cc": 0}),
            ("members: 16", loud, {"mode": 5, "zone": 0, "members": 16, "cc": 0}),
            ("zone with channel", loud, {"mode": 5, "zone": 0, "channel": 1, "cc": 0}),
        ):
            with self.subTest(args=args):
                value = {"type": "Midi", "min": .25, "max": .75, **config}
                self.assertEqual(.25, resolve_uniform_value(value, 0, external_state=state_for(channel)))
        # An optional port reading can arrive missing, null or non-numeric; it
        # must read as the neutral value instead of raising mid-frame.
        for config, fields, expected in (
            ({"mode": 5, "channel": 1, "cc": 0}, {"cc": {0: None}}, 0.25),
            ({"mode": 8, "channel": 1}, {"pitchBend": None}, .25 + (8192 / 16383) * .5),
            ({"mode": 8, "channel": 1}, {"pitchBend": "unknown"}, .25 + (8192 / 16383) * .5),
            ({"mode": 9, "channel": 1}, {"pressure": None}, 0.25),
            ({"mode": 10, "channel": 1}, {"polyPressure": {60: None}}, 0.25),
            ({"mode": 7, "channel": 1, "nrpn": 0}, {"nrpn": {0: None}}, 0.25),
        ):
            with self.subTest(mode=config["mode"], fields=fields):
                value = {"type": "Midi", "min": .25, "max": .75, **config}
                note = {"key": 60, "gate": 0, **fields}
                self.assertEqual(expected, _evaluate_midi(
                    value, State(note), 0, .25, .75, 1.0))
        # The note modes read no cc/nrpn, so an unvalidated channel number is the
        # only selector between them and a neighbouring channel's note. A live
        # channel with no note yet answers with a null key/velocity, which the
        # note modes divide and scale: read it as the neutral value instead of
        # raising mid-frame.
        for field, modes in (("key", (0, 1, 3)), ("velocity", (2, 4))):
            for mode in modes:
                with self.subTest(field=field, mode=mode):
                    value = {"mode": mode, "channel": 1, "min": .25, "max": .75}
                    note = {"key": 60, "gate": 1, "velocity": 64, "time": 0, field: None}
                    self.assertEqual(.25, _evaluate_midi(
                        value, State(note), 0, .25, .75, 1.0))
        # The wall clock is pinned because modes 3 and 4 decay the note over time.
        sounding = {"key": 127, "gate": 1, "velocity": 127, "time": 0}
        for mode in (0, 1, 2, 3, 4):
            for channel in (0, 17, None):
                with self.subTest(mode=mode, channel=channel):
                    value = {"mode": mode, "min": .25, "max": .75}
                    if channel is not None:
                        value["channel"] = channel
                    self.assertEqual(.25, _evaluate_midi(
                        value, state_for(sounding)["midi"], 0, .25, .75, 1.0))
            with self.subTest(mode=mode, channel=16):
                value = {"mode": mode, "channel": 16, "min": .25, "max": .75}
                self.assertEqual(.75, _evaluate_midi(
                    value, state_for(sounding)["midi"], 0, .25, .75, 1.0))
        plain = {"key": 60, "gate": 0, "cc": {0: 0, 127: 127}, "cc14": {0: 0, 31: 16383},
                 "nrpn": {0: 0, 16382: 16383}, "pitchBend": 0, "pressure": 0, "polyPressure": {60: 0}}
        for args, channel, config, expected in (
            ("channel: 16, cc: 127", plain, {"mode": 5, "channel": 16, "cc": 127}, .75),
            ("channel: 1, nrpn: 16382", plain, {"mode": 7, "channel": 1, "nrpn": 16382}, .75),
            ("channel: 1, cc14: 31", plain, {"mode": 6, "channel": 1, "cc": 31}, .75),
            ("zone: 0, members: 15", loud, {"mode": 5, "zone": 0, "members": 15, "cc": 0}, .75),
            ("zone: 1, members: 1", loud, {"mode": 5, "zone": 1, "members": 1, "cc": 0}, .75),
        ):
            with self.subTest(args=args):
                value = {"type": "Midi", "min": .25, "max": .75, **config}
                self.assertEqual(expected, resolve_uniform_value(value, 0, external_state=state_for(channel)))

    def test_legacy_midi_note_mode_channels_must_be_static_integers(self):
        modes = ("noteChange", "gateNote", "gateVelocity", "triggerNote", "velocity")
        for mode in modes:
            for channel in ("0", "17", "1.5", "true", '"1"', "osc()"):
                with self.subTest(mode=mode, channel=channel):
                    result, value = descriptor("midi(channel: %s, mode: midiMode.%s)" % (channel, mode))
                    self.assertTrue(any(d["code"] in ("S001", "S002") for d in result["diagnostics"]))
                    self.assertTrue(value.get("_invalid"))
            for channel in (1, 16):
                with self.subTest(mode=mode, channel=channel):
                    result, value = descriptor("midi(channel: %s, mode: midiMode.%s)" % (channel, mode))
                    self.assertEqual([], result["diagnostics"])
                    self.assertEqual(channel, value.get("channel"))

    def test_mutually_exclusive_channel_and_zone(self):
        for args in ("channel: 2, zone: 0", "channel: 2, members: 3", "mode: 5"):
            with self.subTest(args=args), self.assertRaises(SyntaxError):
                descriptor("midi(%s)" % args)

    def test_controller_and_expression_values(self):
        channel = {"key": 60, "gate": 0, "cc": {74: 127}, "cc14": {31: 16383}, "nrpn": {1234: 8192}, "pitchBend": 0, "pressure": 127, "polyPressure": {60: 64}}
        class State:
            def get_channel(self, number): return channel
            def get_zone_voice(self, config): return {"channel": channel, "key": 60, "velocity": 100, "time": 0}
        state = {"midi": State()}
        for mode, extra, raw in ((5, {"cc": 74}, 1), (6, {"cc": 31}, 1), (7, {"nrpn": 1234}, 8192 / 16383), (8, {}, 0), (9, {}, 1), (10, {}, 64 / 127)):
            for selector in ({"channel": 2}, {"zone": 0, "members": 5}):
                with self.subTest(mode=mode, selector=selector):
                    value = {"type": "Midi", "mode": mode, "min": .25, "max": .75, **extra, **selector}
                    self.assertAlmostEqual(.25 + raw * .5, resolve_uniform_value(value, 0, external_state=state))

    def test_default_audio_channel_and_bounds(self):
        for channel in (1, 32):
            result, value = descriptor("audio(band: audioBand.raw, channel: %s)" % channel)
            self.assertEqual([], result["diagnostics"])
            self.assertEqual(channel, value["channel"])
            self.assertNotIn("name", value)
        for channel in (0, 33, 1.5):
            result, value = descriptor("audio(band: audioBand.raw, channel: %s)" % channel)
            self.assertTrue(result["diagnostics"])
            self.assertTrue(value["_invalid"])

    def test_selector_diagnostics_match_reference_scalar_spelling(self):
        result, _ = descriptor("midi(channel: 0, mode: 5)")
        self.assertEqual("[Number]", result["diagnostics"][0]["identifier"])
        result, _ = descriptor("audio(band: audioBand.raw, channel: true)")
        self.assertEqual(
            "audio() channel must be a positive integer from 1 to 32 (got true)",
            result["diagnostics"][0]["message"],
        )

    def test_malformed_audio_selector_does_not_fall_back(self):
        class State:
            def get_device_channel_state(self, config): return {"raw": 1, "rawReady": True}
        for fields in ({"channel": 33}, {"name": "Input"}, {"channel": 1, "id": "device"}, {"_ast": {"type": "Audio", "channel": {"type": "Number", "value": 1}}}):
            value = {"type": "Audio", "band": 4, "min": .25, "max": .75, **fields}
            self.assertEqual(.25, resolve_uniform_value(value, 0, external_state={"audio": State()}))


class MidiTriggerDecayTests(unittest.TestCase):
    """triggerDecay guards the reference applies before it decays the note value."""

    class Channel:
        def __init__(self, note):
            self.note = note

        def get_channel(self, number):
            return self.note

    def evaluate(self, note, wall_time_ms, sensitivity=1.0, mode=4):
        config = {"mode": mode, "channel": 1}
        return _evaluate_midi(config, self.Channel(note), wall_time_ms, 0.0, 1.0, sensitivity)

    def test_non_finite_or_regressing_inputs_leave_the_raw_value_undecayed(self):
        cases = {
            "future note time": ({"gate": 1, "key": 127, "velocity": 127, "time": 2000}, 1000, 1.0),
            "negative sensitivity": ({"gate": 1, "key": 127, "velocity": 127, "time": 1000}, 2000, -2.0),
            "nan note time": ({"gate": 1, "key": 127, "velocity": 127, "time": float("nan")}, 1000, 1.0),
            "negative infinite note time": ({"gate": 1, "key": 127, "velocity": 127, "time": float("-inf")}, 1000, 1.0),
            "infinite note time": ({"gate": 1, "key": 127, "velocity": 127, "time": float("inf")}, 1000, 1.0),
        }
        for name, (note, wall_time_ms, sensitivity) in cases.items():
            for mode in (3, 4):
                with self.subTest(case=name, mode=mode):
                    self.assertEqual(1.0, self.evaluate(note, wall_time_ms, sensitivity, mode))

    def test_positive_finite_elapsed_and_sensitivity_keep_the_decay(self):
        note = {"gate": 1, "key": 127, "velocity": 127, "time": 0}
        self.assertEqual(1.0, self.evaluate(note, 0, 1.0))
        self.assertEqual(0.5, self.evaluate(note, 500, 1.0))
        self.assertEqual(0.0, self.evaluate(note, 5000, 1.0))
        self.assertEqual(1.0, self.evaluate(note, -100, 1.0))

    def test_zero_sensitivity_and_missing_time_match_the_reference(self):
        self.assertEqual(1.0, self.evaluate({"gate": 1, "key": 127, "velocity": 127, "time": 0}, 500, 0.0))
        self.assertEqual(1.0, self.evaluate({"gate": 1, "key": 127, "velocity": 127}, 500, 1.0))


if __name__ == "__main__":
    unittest.main()
