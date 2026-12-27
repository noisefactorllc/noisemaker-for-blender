#!/usr/bin/env python3
"""pre.27 regression: nonfinite vec3 components on filter.celShading.
lightDirection.

The pinned reference reports S002 "requires a finite number" and falls back
to the parameter default [0.5, 0.5, 1] for a nonfinite component, whether the
component is written first, later, inside an array literal, or reached
through a let holding that array. Valid components, automation descriptors,
and choice handling are untouched. Unlike a stop-on-first-error port, every
nonfinite component in the call is reported.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile, compile_graph  # noqa: E402

DEFAULT = [0.5, 0.5, 1]


def cel_shading(body):
    result = compile("search synth, filter\n" + body)
    node = next(
        step
        for plan in result["plans"]
        for step in plan["chain"]
        if step["op"] == "filter.celShading"
    )
    return result, node


class NonfiniteLightDirectionTests(unittest.TestCase):
    def test_nonfinite_first_component_reports_s002_and_defaults(self):
        result, node = cel_shading(
            "noise().celShading(lightDirection: vec3(1 / 0, 0, 0)).write(o0)\nrender(o0)"
        )
        self.assertEqual(node["args"]["lightDirection"], DEFAULT)
        self.assertEqual(len(result["diagnostics"]), 1)
        diagnostic = result["diagnostics"][0]
        self.assertEqual(diagnostic["code"], "S002")
        self.assertEqual(diagnostic["severity"], "warning")
        self.assertEqual(
            diagnostic["message"],
            "Argument out of range for 'lightDirection' in celShading() "
            "(got Infinity, requires a finite number)",
        )
        self.assertEqual(diagnostic["identifier"], "Infinity")
        self.assertEqual(diagnostic["location"], {"line": 2, "column": 41})
        self.assertEqual(node["op"], "filter.celShading")

    def test_nonfinite_component_after_the_first_position(self):
        cases = (
            ("vec3(0, 1 / 0, 0)", "Infinity", 44),
            ("vec3(0, 0 / 0, 0)", "NaN", 44),
            ("vec3(0.2, 0.3, 1 / 0)", "Infinity", 51),
            ("[0, 0, -1 / 0]", "-Infinity", 44),
        )
        for expression, identifier, column in cases:
            with self.subTest(expression=expression):
                result, node = cel_shading(
                    "noise().celShading(lightDirection: %s).write(o0)\nrender(o0)" % expression
                )
                self.assertEqual(node["args"]["lightDirection"], DEFAULT)
                self.assertEqual([d["code"] for d in result["diagnostics"]], ["S002"])
                diagnostic = result["diagnostics"][0]
                self.assertIn("requires a finite number", diagnostic["message"])
                self.assertIn("got %s," % identifier, diagnostic["message"])
                self.assertEqual(diagnostic["location"], {"line": 2, "column": column})

    def test_array_literal_and_let_holding_the_array_report_nonfinite(self):
        result, node = cel_shading(
            "noise().celShading(lightDirection: [1 / 0, 0, 0]).write(o0)\nrender(o0)"
        )
        self.assertEqual(node["args"]["lightDirection"], DEFAULT)
        self.assertEqual(
            result["diagnostics"][0]["message"],
            "Argument out of range for 'lightDirection' in celShading() "
            "(got Infinity, requires a finite number)",
        )

        result, node = cel_shading(
            "let d = [1 / 0, 0, 0]\n"
            "noise().celShading(lightDirection: d).write(o0)\nrender(o0)"
        )
        self.assertEqual(node["args"]["lightDirection"], DEFAULT)
        self.assertEqual([d["code"] for d in result["diagnostics"]], ["S002"])
        held = result["diagnostics"][0]
        self.assertEqual(
            held["message"],
            "Argument out of range for 'lightDirection' in celShading() "
            "(got null, requires a finite number)",
        )
        self.assertEqual(held["identifier"], "[Number]")
        self.assertEqual(held["location"], {"line": 2, "column": 10})

    def test_valid_vec3_preserves_supplied_values(self):
        body = "noise().celShading(lightDirection: vec3(0.1, 0.2, 0.3)).write(o0)\nrender(o0)"
        result, node = cel_shading(body)
        self.assertEqual(result["diagnostics"], [])
        self.assertEqual(node["args"]["lightDirection"], [0.1, 0.2, 0.3])
        graph = compile_graph("search synth, filter\n" + body)
        pass_ = next(p for p in graph["passes"] if p.get("effectKey") == "filter.celShading")
        self.assertEqual(pass_["uniforms"]["lightDirection"], [0.1, 0.2, 0.3])

    def test_automation_component_survives_and_choice_still_binds(self):
        result, node = cel_shading(
            "noise().celShading(lightDirection: vec3(osc(), 0, 1)).write(o0)\nrender(o0)"
        )
        self.assertEqual(result["diagnostics"], [])
        values = node["args"]["lightDirection"]
        self.assertEqual(values[0].get("type"), "Oscillator")
        self.assertEqual(values[1:], [0, 1])

        result, node = cel_shading(
            "noise(colorMode: pick(choices(noise, colorMode)))"
            ".celShading(lightDirection: vec3(0.1, 0.2, 0.3)).write(o0)\nrender(o0)"
        )
        self.assertEqual(result["diagnostics"], [])
        self.assertEqual(node["args"]["lightDirection"], [0.1, 0.2, 0.3])
        self.assertEqual(result["plans"][0]["chain"][0]["args"]["colorMode"], 4)

    def test_each_nonfinite_component_is_reported(self):
        result, node = cel_shading(
            "noise().celShading(lightDirection: vec3(1 / 0, 0 / 0, 0)).write(o0)\nrender(o0)"
        )
        self.assertEqual(node["args"]["lightDirection"], DEFAULT)
        self.assertEqual([d["code"] for d in result["diagnostics"]], ["S002", "S002"])
        self.assertEqual(
            [d["identifier"] for d in result["diagnostics"]], ["Infinity", "[Number]"]
        )
        self.assertEqual(
            [d["location"]["column"] for d in result["diagnostics"]], [41, 48]
        )


if __name__ == "__main__":
    unittest.main()
