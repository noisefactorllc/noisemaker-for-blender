#!/usr/bin/env python3
"""Runtime parity for recursive Noisemaker automation descriptors."""

import math
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.runtime.pipeline import render, resolve_uniform_value  # noqa: E402


def oscillator(osc_type=0, **overrides):
    value = {
        "type": "Oscillator",
        "oscType": osc_type,
        "min": 0,
        "max": 1,
        "speed": 1,
        "offset": 0,
        "seed": 1,
    }
    value.update(overrides)
    return value


class SelectedAudioState:
    def __init__(self, raw):
        self.raw = raw

    def get_device_channel_state(self, config):
        if config.get("id") != "device" or config.get("channel") != 2:
            return None
        return {
            "low": 0.1,
            "mid": 0.2,
            "high": 0.3,
            "vol": 0.4,
            "raw": self.raw,
            "rawReady": True,
        }


class MultiChannelAudioState:
    def __init__(self, device_id):
        self.device_id = device_id
        self.channels = {}

    def set_channel_values(self, channel, values):
        val = dict(values)
        if "raw" in val:
            val["rawReady"] = True
        self.channels[channel] = val

    def get_device_channel_state(self, config):
        if config.get("id") != self.device_id:
            return None
        return self.channels.get(config.get("channel"))


class CaptureBackend:
    size = 64

    def __init__(self):
        self.uniforms = []
        self.frame_read = {"o0": "surface"}

    def setup(self, graph, defaults):
        self.defaults = defaults

    def frame_begin(self):
        pass

    def execute(self, render_pass, graph, engine):
        self.uniforms.append(dict(render_pass["uniforms"]))

    def swap_after_write(self, texture_id):
        pass

    def frame_persist(self):
        pass

    def read_surface(self, name):
        return self.frame_read[name]


class AutomationRuntimeTests(unittest.TestCase):
    def test_vector_bindings_resolve_in_their_own_range_without_mutation(self):
        from noisemaker_blender.compiler import compile_graph
        graph = compile_graph('search render\nmeshLoader().meshRender(rotation: vec3(4, osc(), 7)).write(o0)')
        target = next(p for p in graph["passes"] if p["func"] == "meshRender")
        spec = target["uniformSpecs"]["rotation"]
        self.assertEqual(spec, {"type": "vec3", "min": [-180] * 3, "max": [180] * 3})
        value = target["uniforms"]["rotation"]
        self.assertEqual(value[1]["type"], "Oscillator")
        ranges = {"min": [-1, 10, 0], "max": [1, 20, 1]}
        self.assertEqual(resolve_uniform_value([4, oscillator(), 7], 0.25, ranges), [4, 15, 7])
        self.assertEqual(resolve_uniform_value(value, 0.25, spec)[::2], [4, 7])
        self.assertEqual(value[1]["type"], "Oscillator")

    def test_integer_bindings_respect_edition_and_conditional_selectors(self):
        spec = {"type": "int", "min": 0, "max": 5}
        half = oscillator(min=0.5, max=0.5)
        self.assertEqual(resolve_uniform_value(half, 0.25, spec), 3)
        self.assertEqual(resolve_uniform_value(half, 0.25, spec, legacy=True), 2.5)
        spec["legacyRound"] = True
        self.assertEqual(resolve_uniform_value(half, 0.25, spec, legacy=True), 3)

    def test_simple_oscillator_scales_to_the_consumer_range(self):
        value = resolve_uniform_value(
            oscillator(), 0.25, {"min": 10, "max": 20}
        )

        self.assertAlmostEqual(15, value)

    def test_nested_oscillator_rate_is_seekable_and_deterministic(self):
        carrier = oscillator(2, speed=oscillator(0))
        first = resolve_uniform_value(carrier, 0.25)
        repeated = resolve_uniform_value(carrier, 0.25)
        expected = (-20 / (math.pi * 2)) % 1

        self.assertAlmostEqual(expected, first, places=9)
        self.assertEqual(first, repeated)

    def test_selected_raw_audio_uses_the_requested_device_channel(self):
        value = {
            "type": "Audio",
            "band": 4,
            "min": 0.25,
            "max": 0.75,
            "channel": 2,
            "name": "Interface",
            "id": "device",
            "_invalid": False,
        }

        low = resolve_uniform_value(
            value, 0.5, external_state={"audio": SelectedAudioState(-1)}
        )
        high = resolve_uniform_value(
            value, 0.5, external_state={"audio": SelectedAudioState(1)}
        )

        self.assertEqual(0.25, low)
        self.assertEqual(0.75, high)

    def test_missing_or_invalid_audio_fails_closed_to_minimum(self):
        missing = {"type": "Audio", "band": 0, "min": 0.2, "max": 0.8}
        invalid = {
            "type": "Audio", "band": None, "min": 0.3, "max": 0.9,
            "_invalid": True,
        }

        self.assertEqual(0.2, resolve_uniform_value(missing, 0.5))
        self.assertEqual(0.3, resolve_uniform_value(invalid, 0.5))

    def test_runtime_cycle_guard_fails_closed(self):
        cyclic = oscillator(2)
        cyclic["speed"] = cyclic

        self.assertEqual(0, resolve_uniform_value(cyclic, 0.5))

    def test_boolean_osc_type_is_rejected_for_carriers_and_rate_modulators(self):
        # ``True == 1`` and ``range(5)`` contains ``True``, so a boolean
        # oscType must never select linear (1) — at the carrier position or as
        # an integrated rate modulator, which would otherwise build a linear
        # ramp from a flag.
        unknown_rate = resolve_uniform_value(oscillator(2, speed=oscillator(9)), 0.3)
        self.assertEqual(0, unknown_rate)
        for flag in (True, False):
            with self.subTest(oscType=flag):
                self.assertEqual(0, resolve_uniform_value(oscillator(flag), 0.3))
                self.assertEqual(
                    unknown_rate,
                    resolve_uniform_value(oscillator(2, speed=oscillator(flag)), 0.3),
                )

    def test_eight_nested_rate_modulators_stay_bounded_and_deterministic(self):
        rate = oscillator(0)
        for _ in range(7):
            rate = oscillator(0, speed=rate)
        carrier = oscillator(2, speed=rate)

        first = resolve_uniform_value(carrier, 0.61)
        repeated = resolve_uniform_value(carrier, 0.61)

        self.assertTrue(math.isfinite(first))
        self.assertGreaterEqual(first, 0)
        self.assertLessEqual(first, 1)
        self.assertEqual(first, repeated)

    def test_nested_audio_speed_matches_the_equivalent_numeric_speed(self):
        # The audio descriptor's own 0..1 range maps its sample onto the
        # oscillatorSpeed field range (-20..20), so a 0.75 sample is speed 10.
        audio_state = {"low": 0.75, "mid": 0.0, "high": 0.0, "vol": 0.0,
                       "raw": 0.0, "rawReady": True}
        nested = {
            "type": "Oscillator", "oscType": 2, "min": 0, "max": 1,
            "offset": 0, "seed": 1,
            "speed": {"type": "Audio", "band": 0, "min": 0, "max": 1},
        }
        for time in (0.05, 0.25, 0.4):
            with self.subTest(time=time):
                self.assertAlmostEqual(
                    resolve_uniform_value(oscillator(2, speed=10.0), time),
                    resolve_uniform_value(nested, time, external_state={"audio": audio_state}),
                    places=9,
                )

    def test_audio_fields_that_are_not_finite_fail_closed_to_minimum(self):
        for band in range(4):
            with self.subTest(band=band):
                degraded = {"low": None, "mid": None, "high": None,
                            "vol": None, "raw": None, "rawReady": True}
                descriptor = {"type": "Audio", "band": band, "min": 0.25, "max": 0.75}
                self.assertEqual(
                    0.25, resolve_uniform_value(descriptor, 0.5, external_state={"audio": degraded})
                )

    def test_selected_raw_band_rejects_samples_that_are_not_finite_numbers(self):
        # A NaN sample slips past min()/max() clamping, so the band-4 path must
        # fail closed on its own rather than pinning the result to the maximum.
        for bad in (float("nan"), float("inf"), float("-inf"), None, "0.5"):
            with self.subTest(raw=bad):
                state = {"low": 0.0, "mid": 0.0, "high": 0.0, "vol": 0.0,
                         "raw": bad, "rawReady": True}
                descriptor = {"type": "Audio", "band": 4, "min": 0.25, "max": 0.75}
                value = resolve_uniform_value(descriptor, 0.5, external_state={"audio": state})
                self.assertEqual(0.25, value)
                self.assertEqual(
                    value,
                    resolve_uniform_value(descriptor, 0.5, external_state={"audio": state}),
                )

    def test_selected_raw_band_still_scales_finite_samples(self):
        descriptor = {"type": "Audio", "band": 4, "min": 0, "max": 1}
        for sample, expected in ((-1.0, 0.0), (0.0, 0.5), (1.0, 1.0), (4.0, 1.0)):
            with self.subTest(raw=sample):
                state = {"raw": sample, "rawReady": True}
                self.assertAlmostEqual(
                    expected,
                    resolve_uniform_value(descriptor, 0.5, external_state={"audio": state}),
                    places=9,
                )

    def test_nested_audio_with_non_finite_sample_fails_closed_and_stays_deterministic(self):
        degraded = {"low": None, "mid": None, "high": None,
                    "vol": None, "raw": None, "rawReady": True}
        carrier = oscillator(2, speed={"type": "Audio", "band": 1, "min": -20, "max": 20})

        first = resolve_uniform_value(carrier, 0.3, external_state={"audio": degraded})
        repeated = resolve_uniform_value(carrier, 0.3, external_state={"audio": degraded})

        self.assertTrue(math.isfinite(first))
        self.assertEqual(0, first)
        self.assertEqual(first, repeated)

    def test_midi_falloff_is_pinned_by_an_explicit_wall_clock(self):
        from noisemaker_blender.runtime.pipeline import _evaluate_automation

        class Note:
            key = 64
            velocity = 127
            gate = 1
            time = 0.0

        class Port:
            def get_port_state(self, config):
                return self

            def get_channel(self, channel):
                return Note()

        descriptor = {"type": "Midi", "mode": 4, "min": 0, "max": 1,
                      "sensitivity": 1, "channel": 1}
        state = {"midi": Port()}

        # Falloff uses wall-clock ms; pinning it keeps repeated frames identical.
        self.assertEqual(1.0, _evaluate_automation(descriptor, 0.5, None, state, wall_time_ms=0.0))
        self.assertEqual(0.0, _evaluate_automation(descriptor, 0.5, None, state, wall_time_ms=1000.0))
        self.assertEqual(
            _evaluate_automation(descriptor, 0.5, None, state, wall_time_ms=250.0),
            _evaluate_automation(descriptor, 0.5, None, state, wall_time_ms=250.0),
        )

    def test_render_resolves_descriptors_before_backend_execution(self):
        backend = CaptureBackend()
        graph = SimpleNamespace(
            passes=[{
                "passType": "effect",
                "uniforms": {"amount": oscillator()},
                "uniformSpecs": {"amount": {"min": 10, "max": 20}},
                "outputs": {},
            }],
            render_surface="o0",
        )

        result = render(backend, graph, time=0.25)

        self.assertEqual("surface", result)
        self.assertAlmostEqual(15, backend.uniforms[0]["amount"])

    def test_32_discrete_channels_simultaneously_modulate_with_zero_crosstalk_and_zero_inversion(self):
        device_id = "audio-fuse-32"
        device_name = "Arturia AudioFuse 32"
        audio_state = MultiChannelAudioState(device_id)

        uniforms = {}
        for c in range(1, 33):
            uniforms["mod_%d" % c] = {
                "type": "Audio",
                "band": 4,
                "min": 0,
                "max": 1,
                "channel": c,
                "id": device_id,
                "name": device_name,
            }

        # Linear ramp: raw sample on channel c = (c / 16) - 1, mapping to (raw + 1) * 0.5 = c / 32
        for c in range(1, 33):
            raw = (c / 16.0) - 1.0
            audio_state.set_channel_values(c, {"raw": raw})

        ext_state = {"audio": audio_state}

        # Verify each uniform resolves to exactly c / 32
        for c in range(1, 33):
            expected = c / 32.0
            actual = resolve_uniform_value(uniforms["mod_%d" % c], 0, external_state=ext_state)
            self.assertAlmostEqual(
                actual, expected, places=6,
                msg="channel %d must resolve to %s, got %s" % (c, expected, actual),
            )

        # Zero crosstalk perturbation test: alter channel 17
        original17 = resolve_uniform_value(uniforms["mod_17"], 0, external_state=ext_state)
        audio_state.set_channel_values(17, {"raw": 1.0})
        new17 = resolve_uniform_value(uniforms["mod_17"], 0, external_state=ext_state)
        self.assertAlmostEqual(new17, 1.0, places=6)
        self.assertNotEqual(new17, original17)

        # Verify all other 31 channels have strictly 0.0 delta (zero crosstalk)
        for c in range(1, 33):
            if c == 17:
                continue
            expected = c / 32.0
            actual = resolve_uniform_value(uniforms["mod_%d" % c], 0, external_state=ext_state)
            self.assertEqual(
                actual, expected,
                "crosstalk detected on channel %d when channel 17 perturbed: expected %s, got %s"
                % (c, expected, actual),
            )

        # Channel inversion check: verify monotonicity
        previous = -1.0
        for c in range(1, 33):
            val = original17 if c == 17 else resolve_uniform_value(uniforms["mod_%d" % c], 0, external_state=ext_state)
            self.assertGreater(
                val, previous,
                "channel %d (%s) must be strictly greater than channel %d (%s)"
                % (c, val, c - 1, previous),
            )
            previous = val

    def test_32_discrete_channels_evaluate_fft_frequency_bands_independently(self):
        device_id = "audio-fft-32"
        device_name = "Multichannel Interface"
        audio_state = MultiChannelAudioState(device_id)

        for c in range(1, 33):
            audio_state.set_channel_values(c, {
                "low": c / 32.0,
                "mid": (33 - c) / 32.0,
                "high": 0.8 if c % 2 == 0 else 0.2,
                "vol": 0.5,
            })

        ext_state = {"audio": audio_state}

        for c in range(1, 33):
            low_config = {"type": "Audio", "band": 0, "min": 0, "max": 1, "channel": c, "id": device_id, "name": device_name}
            mid_config = {"type": "Audio", "band": 1, "min": 0, "max": 1, "channel": c, "id": device_id, "name": device_name}
            high_config = {"type": "Audio", "band": 2, "min": 0, "max": 1, "channel": c, "id": device_id, "name": device_name}
            vol_config = {"type": "Audio", "band": 3, "min": 0, "max": 1, "channel": c, "id": device_id, "name": device_name}

            self.assertAlmostEqual(resolve_uniform_value(low_config, 0, external_state=ext_state), c / 32.0, places=6)
            self.assertAlmostEqual(resolve_uniform_value(mid_config, 0, external_state=ext_state), (33 - c) / 32.0, places=6)
            self.assertAlmostEqual(resolve_uniform_value(high_config, 0, external_state=ext_state), 0.8 if c % 2 == 0 else 0.2, places=6)
            self.assertAlmostEqual(resolve_uniform_value(vol_config, 0, external_state=ext_state), 0.5, places=6)


if __name__ == "__main__":
    unittest.main()
