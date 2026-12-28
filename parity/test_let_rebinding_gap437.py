#!/usr/bin/env python3
"""GAP-437: repeated let rebinding reads the prior binding, only genuine
first-declaration self/mutual cycles are S001 automation cycles."""

import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile  # noqa: E402


HEADER = "search synth, filter, mixer\nseed 5\n"
TAIL = "render(o0)\n"


def compile_source(body):
    return compile(HEADER + body + TAIL)


def scale_x(result):
    return result["plans"][0]["chain"][0]["args"]["scaleX"]


def codes(result):
    return [item["code"] for item in result["diagnostics"]]


class RepeatedLetRebindingTests(unittest.TestCase):
    def test_rebinding_effect_reads_prior_value_binding(self):
        result = compile_source(
            "let x = 5\n"
            "let x = osc(type: oscKind.sine, speed: x)\n"
            "noise(scaleX: x).write(o0)\n"
        )

        self.assertEqual([], result["diagnostics"])
        descriptor = scale_x(result)
        self.assertEqual("Oscillator", descriptor["type"])
        self.assertEqual(5, descriptor["speed"])

    def test_rebinding_value_binding_replaces_it(self):
        result = compile_source(
            "let x = 5\n"
            "let x = 7\n"
            "noise(scaleX: x).write(o0)\n"
        )

        self.assertEqual([], result["diagnostics"])
        # A value let keeps the `_varRef` marker its substitution carries.
        self.assertEqual(7, scale_x(result)["value"])

    def test_if_block_shadow_reads_outer_binding(self):
        result = compile_source(
            "let x = 5\n"
            "if (1) {\n"
            "  let x = osc(type: oscKind.sine, speed: x)\n"
            "  noise(scaleX: x).write(o0)\n"
            "}\n"
        )

        self.assertEqual([], result["diagnostics"])

    def test_part_shadow_reads_outer_binding(self):
        result = compile_source(
            "let x = 5\n"
            "part p {\n"
            "  let x = osc(type: oscKind.sine, speed: x)\n"
            "  noise(scaleX: x).write(o0)\n"
            "}\n"
            "use(p)\n"
        )

        self.assertEqual([], result["diagnostics"])


class FirstDeclarationCycleTests(unittest.TestCase):
    def test_self_reference_cycle_is_s001(self):
        result = compile_source(
            "let x = osc(type: oscKind.sine, speed: x)\n"
            "noise(scaleX: x).write(o0)\n"
        )

        self.assertEqual(["S001"], codes(result))
        self.assertEqual(
            "Automation cycle detected: x -> x", result["diagnostics"][0]["message"]
        )

    def test_mutual_reference_cycle_is_s001(self):
        result = compile_source(
            "let a = osc(type: oscKind.sine, speed: b)\n"
            "let b = osc(type: oscKind.tri, speed: a)\n"
            "noise(scaleX: a).write(o0)\n"
        )

        self.assertEqual(["S001"], codes(result))
        self.assertEqual(
            "Automation cycle detected: b -> a -> b",
            result["diagnostics"][0]["message"],
        )


if __name__ == "__main__":
    unittest.main()
