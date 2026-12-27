"""A non-finite color component captured through a Blender ``let``.

Pinned to the reference engine 0bd35aa1: for
``search synth`` / ``let k = 1 / 0`` / ``solid(color: vec3(k, 0, 0)).write(o0)``
/ ``render(o0)`` the graph carries the default color [0.5, 0.5, 0.5], the
compiler reports S002 for the invalid numeric component, and no Python
exception escapes.

Stage 1 diagnostics come from ``compile`` (``compile_graph`` drops them from its
returned graph), stage 2 uniforms from ``compile_graph``. Both are the real
engine: no synthetic fixtures, no mocked passes.
"""

import math
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "blender"))

from noisemaker_blender.compiler import compile, compile_graph  # noqa: E402

DEFAULT_COLOR = [0.5, 0.5, 0.5]
SEARCH = "search synth\n"


def program(body, color="vec3(0.25, 0.5, 0.75)"):
    return "%s%s\nsolid(color: %s).write(o0)\nrender(o0)\n" % (SEARCH, body, color)


def compile_ok(case, source):
    """Compile, failing the test rather than raising on a rejected program."""
    try:
        return compile_graph(source)
    except Exception as error:  # noqa: BLE001 - report the failure as a test failure
        case.fail("compile_graph raised %s: %s" % (type(error).__name__, error))


def stage1_ok(case, source):
    try:
        return compile(source)
    except Exception as error:  # noqa: BLE001
        case.fail("compile raised %s: %s" % (type(error).__name__, error))


def color_of(graph):
    for entry in graph.get("passes") or []:
        uniforms = entry.get("uniforms") or {}
        if "color" in uniforms:
            return uniforms["color"]
    return None


def codes(result):
    return [d.get("code") for d in (result.get("diagnostics") or [])]


class NonfiniteLetColorTest(unittest.TestCase):
    def test_let_infinity_component_uses_default_color(self):
        graph = compile_ok(self, program("let k = 1 / 0", "vec3(k, 0, 0)"))
        self.assertEqual(color_of(graph), DEFAULT_COLOR)

    def test_let_infinity_component_reports_s002(self):
        result = stage1_ok(self, program("let k = 1 / 0", "vec3(k, 0, 0)"))
        self.assertIn("S002", codes(result))

    def test_let_negative_infinity_component_uses_default_color(self):
        graph = compile_ok(self, program("let k = -1 / 0", "vec3(k, 0, 0)"))
        self.assertEqual(color_of(graph), DEFAULT_COLOR)
        self.assertIn("S002", codes(stage1_ok(self, program("let k = -1 / 0", "vec3(k, 0, 0)"))))

    def test_let_nan_component_uses_default_color(self):
        graph = compile_ok(self, program("let k = 0 / 0", "vec3(k, 0, 0)"))
        self.assertEqual(color_of(graph), DEFAULT_COLOR)
        self.assertIn("S002", codes(stage1_ok(self, program("let k = 0 / 0", "vec3(k, 0, 0)"))))

    def test_let_component_in_second_slot_uses_default_color(self):
        graph = compile_ok(self, program("let k = 1 / 0", "vec3(0.25, k, 0.75)"))
        self.assertEqual(color_of(graph), DEFAULT_COLOR)

    def test_let_component_in_vec4_uses_default_color(self):
        graph = compile_ok(self, program("let k = 1 / 0", "vec4(k, 0, 0, 1)"))
        self.assertEqual(color_of(graph), DEFAULT_COLOR)
        self.assertIn("S002", codes(stage1_ok(self, program("let k = 1 / 0", "vec4(k, 0, 0, 1)"))))

    def test_direct_infinity_component_uses_default_color(self):
        source = program("", "vec3(1 / 0, 0, 0)")
        graph = compile_ok(self, source)
        self.assertEqual(color_of(graph), DEFAULT_COLOR)
        self.assertIn("S002", codes(stage1_ok(self, source)))

    def test_direct_infinity_component_matches_let_form(self):
        direct = compile_ok(self, program("", "vec3(1 / 0, 0, 0)"))
        via_let = compile_ok(self, program("let k = 1 / 0", "vec3(k, 0, 0)"))
        self.assertEqual(color_of(direct), color_of(via_let))

    def test_let_captured_vec3_param_does_not_raise(self):
        # The regression: a vec3-typed parameter (not the color resolver) whose
        # component came from a let holding a nonfinite number.
        source = (
            "search synth, classicNoisedeck\n"
            "let k = 1 / 0\n"
            "solid(color: vec3(0.5, 0.5, 0.5)).colorLab("
            "paletteOffset: vec3(k, 0.5, 0.5)).write(o0)\n"
            "render(o0)\n"
        )
        compile_ok(self, source)
        self.assertIn("S002", codes(stage1_ok(self, source)))

    def test_valid_color_via_let_is_preserved(self):
        source = program("let k = 0.25", "vec3(k, 0.5, 0.75)")
        graph = compile_ok(self, source)
        self.assertEqual(color_of(graph), [0.25, 0.5, 0.75])
        self.assertNotIn("S002", codes(stage1_ok(self, source)))

    def test_literal_valid_color_is_preserved(self):
        source = program("", "vec3(0.25, 0.5, 0.75)")
        graph = compile_ok(self, source)
        self.assertEqual(color_of(graph), [0.25, 0.5, 0.75])
        self.assertNotIn("S002", codes(stage1_ok(self, source)))

    def test_unknown_name_component_is_not_a_nonfinite_case(self):
        # Control: an unresolved name is out of range, not a nonfinite number.
        source = program("", "vec3(nosuchname, 0, 0)")
        color = color_of(compile_ok(self, source))
        self.assertEqual(len(color), 3)
        self.assertEqual(color, [0, 0, 0])
        for component in color:
            self.assertTrue(math.isfinite(component))
        diagnostics = stage1_ok(self, source)["diagnostics"]
        self.assertEqual([d["code"] for d in diagnostics], ["S002"])
        for message in (d["message"] for d in diagnostics):
            self.assertNotIn("requires a finite number", message)

    def test_unknown_name_let_is_rejected_with_s003(self):
        # A distinct control: a let of an unresolved name is an error (S003),
        # and it is rejected rather than silently treated as nonfinite.
        source = program("let m = nosuchname", "vec3(m, 0, 0)")
        with self.assertRaises(Exception) as caught:
            compile_graph(source)
        self.assertIn("nosuchname", str(caught.exception))
        self.assertIn("S003", codes(stage1_ok(self, source)))


if __name__ == "__main__":
    unittest.main()
