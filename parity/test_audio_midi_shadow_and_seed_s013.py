"""Let names shadow audio() band / midi() mode keywords, and _seed: randomness is S013.

Verified contracts on 2.x (matching noisemaker 2.x 6d20b6cc / 63305665):

* A bare identifier in an ``audio()`` band or a ``midi()`` mode position is
  substituted from ``symbols`` before the enum is consulted, so a ``let`` of
  that name wins -- reference H3, "symbols > enums > stdEnums; a later let can
  shadow enums".  With no such ``let`` the same identifier is the enum member.
* A random call in ``_seed:`` (``use(p, _seed: randInt(1, 5))``) is S013: a
  ``_seed:`` value must be a literal.
"""

import os
import sys
import unittest

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if os.path.join(_REPO, "blender") not in sys.path:
    sys.path.insert(0, os.path.join(_REPO, "blender"))

from noisemaker_blender.compiler.compile import compile as compile_dsl  # noqa: E402


def descriptor(declarations, expression):
    """The resolved ``scaleX`` descriptor and diagnostics of one chain."""
    source = "search synth\n%s\nnoise(scaleX: %s).write(o0)\nrender(o0)\n" % (
        declarations, expression)
    result = compile_dsl(source)
    return result, result["plans"][0]["chain"][0]["args"]["scaleX"]


def codes(result):
    return [d.get("code") for d in result.get("diagnostics") or []]


class AudioBandShadowTests(unittest.TestCase):
    def test_band_keyword_binds_when_no_let_claims_the_name(self):
        result, value = descriptor("", "audio(low)")
        self.assertEqual(codes(result), [])
        self.assertEqual((value["type"], value["band"]), ("Audio", 0))
        result, value = descriptor("", "audio(high)")
        self.assertEqual(codes(result), [])
        self.assertEqual(value["band"], 2)

    def test_let_named_low_shadows_the_band_keyword(self):
        # ``let low = 0.25`` reaches audio()'s band slot as 0.25, not band 0.
        result, value = descriptor("let low = 0.25", "audio(low)")
        self.assertEqual(codes(result), ["S002"])
        self.assertEqual(
            result["diagnostics"][0]["message"],
            "audio() band must resolve to an integer from 0 to 4 (got 0.25)")
        self.assertTrue(value.get("_invalid"))
        self.assertNotIn("band", value)
        self.assertEqual(value["_ast"]["band"]["_varRef"], "low")

    def test_let_named_high_and_mid_shadow_their_bands(self):
        result, value = descriptor(
            "let high = 0.75\nlet mid = 0.5",
            "audio(high, min: 0, max: 1)")
        self.assertEqual(codes(result), ["S002"])
        self.assertTrue(value.get("_invalid"))
        self.assertEqual(value["_ast"]["band"]["_varRef"], "high")

    def test_qualified_band_still_resolves_under_the_same_let(self):
        # A Member path is never substituted, so an explicit audioBand lookup
        # keeps the keyword meaning while the bare name is shadowed.
        result, value = descriptor("let low = 0.25", "audio(audioBand.low)")
        self.assertEqual(codes(result), [])
        self.assertEqual(value["band"], 0)

    def test_unrelated_let_leaves_the_band_alone(self):
        result, value = descriptor("let other = 3", "audio(mid)")
        self.assertEqual(codes(result), [])
        self.assertEqual(value["band"], 1)


class MidiModeShadowTests(unittest.TestCase):
    def test_mode_keyword_binds_when_no_let_claims_the_name(self):
        result, value = descriptor("", "midi(1, velocity)")
        self.assertEqual(codes(result), [])
        self.assertEqual((value["type"], value["mode"]), ("Midi", 4))
        result, value = descriptor("", "midi(1, triggerNote)")
        self.assertEqual(codes(result), [])
        self.assertEqual(value["mode"], 3)

    def test_let_named_note_is_an_ordinary_mode_number(self):
        # ``note`` is not a midiMode member, so the let supplies mode 3.
        result, value = descriptor("let note = 3", "midi(1, note)")
        self.assertEqual(codes(result), [])
        self.assertEqual(value["mode"], 3)
        self.assertEqual(value["_ast"]["mode"]["_varRef"], "note")

    def test_let_named_velocity_shadows_the_mode_keyword(self):
        # The let's 2 reaches the mode slot, so the mode is gateVelocity (2),
        # not the keyword's velocity (4).
        result, value = descriptor("let velocity = 2", "midi(1, velocity)")
        self.assertEqual(codes(result), [])
        self.assertEqual(value["mode"], 2)
        self.assertEqual(value["_ast"]["mode"]["_varRef"], "velocity")

    def test_unusable_let_value_in_the_mode_slot_is_s002(self):
        result, value = descriptor("let velocity = 0.25", "midi(1, velocity)")
        self.assertEqual(codes(result), ["S002"])
        self.assertEqual(
            result["diagnostics"][0]["message"],
            "midi() mode must resolve to a supported enum value: '0.25'")
        self.assertEqual(value["mode"], 4)

    def test_qualified_mode_still_resolves_under_the_same_let(self):
        result, value = descriptor("let velocity = 0.25",
                                   "midi(1, midiMode.velocity)")
        self.assertEqual(codes(result), [])
        self.assertEqual(value["mode"], 4)

    def test_let_named_min_and_max_bind_the_bounds(self):
        result, value = descriptor(
            "let min = 0.1\nlet max = 0.9", "midi(1, triggerNote, min, max)")
        self.assertEqual(codes(result), [])
        self.assertEqual((value["mode"], value["min"], value["max"]),
                         (3, 0.1, 0.9))


class SeedRandomS013Tests(unittest.TestCase):
    PART = "part p {\n  noise().write(o0)\n}\n"

    def test_random_call_seed_reports_s013(self):
        result = compile_dsl(
            "search synth\n" + self.PART +
            "use(p, _seed: randInt(1, 5))\nrender(o0)\n")
        self.assertEqual(codes(result), ["S013"])
        self.assertEqual(
            result["diagnostics"][0]["message"],
            "A random call cannot set _seed: it must be a literal: '[Use]'")

    def test_float_random_call_seed_reports_s013(self):
        result = compile_dsl(
            "search synth\n" + self.PART +
            "use(p, _seed: rand(1, 5))\nrender(o0)\n")
        self.assertEqual(codes(result), ["S013"])

    def test_literal_seed_is_accepted(self):
        result = compile_dsl(
            "search synth\n" + self.PART +
            "use(p, _seed: 3)\nrender(o0)\n")
        self.assertEqual(codes(result), [])
        self.assertTrue(result["plans"])


if __name__ == "__main__":
    unittest.main()
