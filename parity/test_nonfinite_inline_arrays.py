#!/usr/bin/env python3
"""Nonfinite inline array literals on mat3/color arguments.

The pinned reference validates array-literal elements one by one. A nonfinite
element (``0 / 0``, ``1 / 0``, ``-1 / 0``) reports S002 naming that value and
invalidates the whole inline array, so the argument falls back to its schema
default: identity for ``renderCubemap3d.cubeBasis`` (mat3) and neutral grey for
``solid.color``. Every nonfinite element is reported, and columns point at the
offending number. Valid finite inline arrays keep the supplied components
through both compile() chain args and compile_graph() pass uniforms.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile, compile_graph  # noqa: E402

IDENTITY = [1, 0, 0, 0, 1, 0, 0, 0, 1]
NEUTRAL = [0.5, 0.5, 0.5]

# Expression text -> (reported identifier, substring the message must name).
NONFINITE = (
    ("0 / 0", "[Number]", "got NaN,"),
    ("1 / 0", "Infinity", "got Infinity,"),
    ("-1 / 0", "-Infinity", "got -Infinity,"),
)


def cubemap(expression):
    """Compile renderCubemap3d with a single inline mat3 literal."""
    line = (
        "noise3d(seed: 1).renderCubemap3d(cubeBasis: "
        "[%s, 0, 0, 0, 1, 0, 0, 0, 1]).write(o0)" % expression
    )
    source = "search render, synth3d\n" + line + "\nrender(o0)"
    result = compile(source)
    node = next(
        step
        for plan in result["plans"]
        for step in plan["chain"]
        if step["op"] == "render.renderCubemap3d"
    )
    return result, node, source, line


def solid(expression):
    line = "solid(color: [%s, 0.25, 0.75]).write(o0)" % expression
    source = "search synth\n" + line + "\nrender(o0)"
    result = compile(source)
    node = next(
        step
        for plan in result["plans"]
        for step in plan["chain"]
        if step["op"] == "synth.solid"
    )
    return result, node, source, line


class NonfiniteMat3InlineArrayTests(unittest.TestCase):
    def test_nonfinite_cube_basis_reports_s002_and_falls_back_to_identity(self):
        for expression, identifier, named in NONFINITE:
            with self.subTest(expression=expression):
                result, node, source, line = cubemap(expression)
                self.assertEqual(node["args"]["cubeBasis"], IDENTITY)
                self.assertEqual(
                    [d["code"] for d in result["diagnostics"]], ["S002"]
                )
                diagnostic = result["diagnostics"][0]
                self.assertEqual(diagnostic["severity"], "warning")
                self.assertEqual(
                    diagnostic["message"],
                    "Argument out of range for 'cubeBasis' in renderCubemap3d() "
                    "(%s requires a finite number)" % named,
                )
                self.assertIn(named, diagnostic["message"])
                self.assertEqual(diagnostic["identifier"], identifier)
                # The column points at the offending number, not the literal.
                column = source.split("\n")[1].index(expression.lstrip("-")) + 1
                self.assertEqual(
                    diagnostic["location"], {"line": 2, "column": column}
                )

    def test_each_nonfinite_element_is_reported_with_its_own_column(self):
        expression = "0 / 0, 0, 0, 0, -1 / 0, 0, 0, 0, 1 / 0"
        line = "noise3d(seed: 1).renderCubemap3d(cubeBasis: [%s]).write(o0)" % expression
        result = compile("search render, synth3d\n" + line + "\nrender(o0)")
        node = next(
            step
            for plan in result["plans"]
            for step in plan["chain"]
            if step["op"] == "render.renderCubemap3d"
        )
        self.assertEqual(node["args"]["cubeBasis"], IDENTITY)
        diagnostics = result["diagnostics"]
        self.assertEqual([d["code"] for d in diagnostics], ["S002"] * 3)
        self.assertEqual(
            [d["identifier"] for d in diagnostics],
            ["[Number]", "-Infinity", "Infinity"],
        )
        # Successive columns land on each offending number in source order;
        # "-1 / 0" is reported at its "1", matching the reference offset.
        cursor = line.index("[")
        columns = []
        for token in ("0 / 0", "1 / 0", "1 / 0"):
            start = line.index(token, cursor)
            columns.append(start + 1)
            cursor = start + len(token)
        self.assertEqual([d["location"]["column"] for d in diagnostics], columns)

    def test_valid_finite_cube_basis_is_preserved(self):
        basis = [0.2, 0, 0, 0, 2, 0, 0, 0, 0.5]
        source = (
            "search render, synth3d\n"
            "noise3d(seed: 1).renderCubemap3d("
            "cubeBasis: [0.2, 0, 0, 0, 2, 0, 0, 0, 0.5]).write(o0)\nrender(o0)"
        )
        result = compile(source)
        self.assertEqual(result["diagnostics"], [])
        node = next(
            step
            for plan in result["plans"]
            for step in plan["chain"]
            if step["op"] == "render.renderCubemap3d"
        )
        self.assertEqual(node["args"]["cubeBasis"], basis)
        graph = compile_graph(source)
        pass_ = next(
            p for p in graph["passes"]
            if p.get("effectKey") == "render.renderCubemap3d"
        )
        self.assertEqual(pass_["uniforms"]["cubeBasis"], basis)

    def test_omitted_cube_basis_keeps_identity_default(self):
        result = compile(
            "search render, synth3d\n"
            "noise3d(seed: 1).renderCubemap3d().write(o0)\nrender(o0)"
        )
        self.assertEqual(result["diagnostics"], [])
        node = next(
            step
            for plan in result["plans"]
            for step in plan["chain"]
            if step["op"] == "render.renderCubemap3d"
        )
        self.assertEqual(node["args"]["cubeBasis"], IDENTITY)


class NonfiniteColorInlineArrayTests(unittest.TestCase):
    def test_nonfinite_color_reports_s002_and_falls_back_to_neutral(self):
        for expression, identifier, named in NONFINITE:
            with self.subTest(expression=expression):
                result, node, source, line = solid(expression)
                self.assertEqual(node["args"]["color"], NEUTRAL)
                self.assertEqual(
                    [d["code"] for d in result["diagnostics"]], ["S002"]
                )
                diagnostic = result["diagnostics"][0]
                self.assertEqual(diagnostic["severity"], "warning")
                self.assertEqual(
                    diagnostic["message"],
                    "Argument out of range for 'color' in solid() "
                    "(%s requires a finite number)" % named,
                )
                self.assertIn(named, diagnostic["message"])
                self.assertEqual(diagnostic["identifier"], identifier)
                column = source.split("\n")[1].index(expression.lstrip("-")) + 1
                self.assertEqual(
                    diagnostic["location"], {"line": 2, "column": column}
                )

    def test_valid_finite_color_is_preserved(self):
        result, node, _, _ = solid("0.1")
        self.assertEqual(result["diagnostics"], [])
        self.assertEqual(node["args"]["color"], [0.1, 0.25, 0.75])
        self.assertEqual(node["args"]["alpha"], 1)
        graph = compile_graph(
            "search synth\nsolid(color: [0.1, 0.25, 0.75]).write(o0)\nrender(o0)"
        )
        pass_ = next(p for p in graph["passes"] if p.get("effectKey") == "synth.solid")
        self.assertEqual(pass_["uniforms"]["color"], [0.1, 0.25, 0.75])

    def test_nonfinite_color_does_not_touch_other_arguments(self):
        result, node, _, _ = solid("1 / 0")
        self.assertEqual(node["args"]["alpha"], 1)
        self.assertEqual(result["diagnostics"][0]["code"], "S002")


if __name__ == "__main__":
    unittest.main()
