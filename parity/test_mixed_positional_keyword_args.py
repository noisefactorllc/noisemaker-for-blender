#!/usr/bin/env python3
"""Mixed positional + keyword effect arguments bind sequentially (Blender 2.x).

Contract under test: in ``noise(simplex, octaves: 3, 45)`` the keyword claims
its own parameter, and each positional fills the next *still-unbound* parameter
in spec order, skipping slots a keyword already took.  A keyword value is never
overwritten by a positional, and a positional with no free slot left is
rejected (S009) instead of silently displacing the keyword.  Unknown keywords
report S001 and bind nothing.

Every assertion runs through the real ``compile`` entry point against the real
effect catalog.  No bpy, no pytest, no synthetic fixtures.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile  # noqa: E402
from noisemaker_blender.compiler import ops as ops_catalog  # noqa: E402


def compile_chain(body, search="synth"):
    """Compile ``body`` (a chain expression) written to o0, then render."""
    return compile("search %s\n%s.write(o0)\nrender(o0)" % (search, body))


def steps_of(result):
    return [step for plan in result["plans"] for step in plan["chain"]]


def diag_codes(result):
    return [d["code"] for d in result.get("diagnostics", [])]


def first_step(body, search="synth"):
    result = compile_chain(body, search)
    steps = steps_of(result)
    return steps[0], diag_codes(result)


def spec_default(op, name):
    return next(a["default"] for a in ops_catalog.get_op(op)["args"] if a["name"] == name)


class SequentialBindingTests(unittest.TestCase):
    def test_keyword_in_the_middle_skips_its_own_slot(self):
        # octaves is keyword-bound, so 45/7 fill scaleX/scaleY, not octaves.
        step, diags = first_step("noise(simplex, octaves: 3, 45, 7)")
        self.assertEqual([], diags)
        self.assertEqual("synth.noise", step["op"])
        self.assertEqual(10, step["args"]["type"])
        self.assertEqual(3, step["args"]["octaves"])
        self.assertEqual(45, step["args"]["scaleX"])
        self.assertEqual(7, step["args"]["scaleY"])

    def test_keyword_written_first_binds_identically(self):
        # Source order of the keyword must not change sequential binding.
        early, early_diags = first_step("noise(octaves: 3, simplex, 45, 7)")
        middle, middle_diags = first_step("noise(simplex, octaves: 3, 45, 7)")
        self.assertEqual([], early_diags)
        self.assertEqual([], middle_diags)
        self.assertEqual(middle["args"], early["args"])

    def test_keyword_value_is_not_overwritten_by_a_positional(self):
        step, diags = first_step("noise(simplex, octaves: 3, 45)")
        self.assertEqual([], diags)
        # 45 must land on scaleX (first free slot), leaving octaves at 3.
        self.assertEqual(3, step["args"]["octaves"])
        self.assertEqual(45, step["args"]["scaleX"])
        self.assertEqual(spec_default("synth.noise", "scaleY"), step["args"]["scaleY"])

    def test_named_only_and_mixed_forms_agree(self):
        named, named_diags = first_step("noise(type: simplex, octaves: 3, scaleX: 45)")
        mixed, mixed_diags = first_step("noise(simplex, octaves: 3, 45)")
        self.assertEqual([], named_diags)
        self.assertEqual([], mixed_diags)
        self.assertEqual(named["args"], mixed["args"])

    def test_duplicate_keyword_last_binding_wins(self):
        step, diags = first_step("solid(color: #ff0000, color: #00ff00, alpha: 0.5)")
        self.assertEqual([], diags)
        self.assertEqual([0, 1, 0, 1], step["args"]["color"])
        self.assertEqual(0.5, step["args"]["alpha"])


class ChainPositionTests(unittest.TestCase):
    def test_mixed_args_at_chain_head(self):
        step, diags = first_step("solid(#ff0000, alpha: 0.5)")
        self.assertEqual([], diags)
        self.assertEqual("synth.solid", step["op"])
        self.assertEqual([1, 0, 0, 1], step["args"]["color"])
        self.assertEqual(0.5, step["args"]["alpha"])

    def test_mixed_args_after_a_dot(self):
        result = compile_chain("solid(#000000).solid(#ff0000, alpha: 0.5)")
        self.assertEqual([], diag_codes(result))
        steps = steps_of(result)
        self.assertEqual("synth.solid", steps[0]["op"])
        self.assertEqual([0, 0, 0, 1], steps[0]["args"]["color"])
        self.assertEqual(1, steps[0]["args"]["alpha"])
        self.assertEqual("synth.solid", steps[1]["op"])
        self.assertEqual([1, 0, 0, 1], steps[1]["args"]["color"])
        self.assertEqual(0.5, steps[1]["args"]["alpha"])

    def test_mixed_surface_args_after_a_dot(self):
        # blendTex is the keyword; the free positional slot is baseTex, which
        # must be temp 2, not the keyword's temp 1.
        body = "solid(#000000).alphaMask(blendTex: solid(), solid())"
        result = compile_chain(body, "synth, mixer")
        self.assertEqual([], diag_codes(result))
        blend = [s for s in steps_of(result) if s["op"] == "mixer.alphaMask"]
        self.assertEqual(1, len(blend))
        self.assertEqual({"index": 1, "kind": "temp"}, blend[0]["args"]["blendTex"])
        self.assertEqual({"index": 2, "kind": "temp"}, blend[0]["args"]["baseTex"])

    def test_mixed_args_on_a_let_bound_call(self):
        result = compile_chain("let s = solid\ns(#ff0000, alpha: 0.25)")
        self.assertEqual([], diag_codes(result))
        step = steps_of(result)[0]
        self.assertEqual("synth.solid", step["op"])
        self.assertEqual([1, 0, 0, 1], step["args"]["color"])
        self.assertEqual(0.25, step["args"]["alpha"])


class RejectedBindingTests(unittest.TestCase):
    def test_unknown_keyword_is_reported_and_binds_nothing(self):
        step, diags = first_step("solid(#ff0000, vendor: 3)")
        self.assertEqual(["S001"], diags)
        # The positional still binds; the stray keyword contributes no key.
        self.assertEqual([1, 0, 0, 1], step["args"]["color"])
        self.assertEqual(1, step["args"]["alpha"])
        self.assertNotIn("vendor", step["args"])

    def test_positional_that_would_double_bind_a_keyword_slot_is_rejected(self):
        # solid has color+alpha; alpha is keyword-bound, so the second
        # positional has no free slot and must not displace alpha.
        step, diags = first_step("solid(#ff0000, #00ff00, alpha: 0.5)")
        self.assertEqual(["S009"], diags)
        self.assertEqual([1, 0, 0, 1], step["args"]["color"])
        self.assertEqual(0.5, step["args"]["alpha"])

    def test_overflow_positionals_beyond_free_slots_are_rejected(self):
        step, diags = first_step("solid(#ff0000, 0.25, alpha: 0.5)")
        self.assertEqual(["S009"], diags)
        self.assertEqual(0.5, step["args"]["alpha"])


class NonVacuityTests(unittest.TestCase):
    def test_bound_values_differ_from_catalog_defaults(self):
        # Guards against equality tests passing on default-only output.
        default, default_diags = first_step("solid()")
        bound, bound_diags = first_step("solid(#ff0000, alpha: 0.5)")
        self.assertEqual([], default_diags)
        self.assertEqual([], bound_diags)
        self.assertEqual(spec_default("synth.solid", "color"), default["args"]["color"])
        self.assertEqual(spec_default("synth.solid", "alpha"), default["args"]["alpha"])
        self.assertNotEqual(default["args"]["color"], bound["args"]["color"])
        self.assertNotEqual(default["args"]["alpha"], bound["args"]["alpha"])

    def test_noise_defaults_are_not_the_bound_values(self):
        default, default_diags = first_step("noise()")
        bound, bound_diags = first_step("noise(simplex, octaves: 3, 45, 7)")
        self.assertEqual([], default_diags)
        self.assertEqual([], bound_diags)
        # `type` already defaults to simplex (10), so it cannot witness a
        # difference; it is asserted as a value instead.
        self.assertEqual(10, spec_default("synth.noise", "type"))
        self.assertEqual(spec_default("synth.noise", "type"), bound["args"]["type"])
        for name in ("octaves", "scaleX", "scaleY"):
            self.assertNotEqual(spec_default("synth.noise", name), bound["args"][name])
            self.assertEqual(spec_default("synth.noise", name), default["args"][name])

    def test_compiled_chain_actually_contains_steps(self):
        result = compile_chain("solid(#000000).solid(#ff0000, alpha: 0.5)")
        steps = steps_of(result)
        self.assertEqual(3, len(steps))  # two solids plus the explicit write()
        self.assertEqual(["synth.solid", "synth.solid", "_write"],
                         [s["op"] for s in steps])
        self.assertEqual({"kind": "output", "name": "o0"}, steps[-1]["args"]["tex"])


if __name__ == "__main__":
    unittest.main()
