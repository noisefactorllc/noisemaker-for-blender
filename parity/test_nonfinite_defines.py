import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile as compile_dsl, compile_graph, expand


class NonfiniteDefineTests(unittest.TestCase):
    huge = "1" + "0" * 400
    nonfinite = (
        (huge, "Infinity"),
        ("-" + huge, "-Infinity"),
        (huge + " - " + huge, "NaN"),
    )
    parameters = (("loopOffset", "LOOP_OFFSET", 300), ("type", "NOISE_TYPE", 10))

    @staticmethod
    def source(parameter, expression):
        return f"search synth\nnoise({parameter}: {expression}).write(o0)\nrender(o0)\n"

    def test_expansion_uses_the_default_for_nonfinite_values(self):
        for parameter, define, default in self.parameters:
            for expression, token in self.nonfinite:
                with self.subTest(parameter=parameter, token=token):
                    expanded = expand(compile_dsl(self.source(parameter, expression)))
                    self.assertEqual(expanded["errors"], [])
                    render_pass = expanded["passes"][0]
                    self.assertIn(f"__{define}_{default}", render_pass["program"])
                    self.assertEqual(render_pass["uniforms"][parameter], default)

    def test_graph_uses_the_default_for_nonfinite_values(self):
        for parameter, define, default in self.parameters:
            for expression, token in self.nonfinite:
                with self.subTest(parameter=parameter, token=token):
                    graph = compile_graph(self.source(parameter, expression))
                    render_pass = graph["passes"][0]
                    self.assertIn(f"__{define}_{default}", render_pass["program"])
                    self.assertEqual(render_pass["defines"][define], default)
                    self.assertNotIn(parameter, render_pass["uniforms"])
                    self.assertEqual(json.loads(json.dumps(graph, allow_nan=False)), graph)

    def test_finite_defines_keep_truncation_and_suffixes(self):
        for parameter, define, _default in self.parameters:
            for expression, expected in (("0", 0), ("42", 42), ("1.5", 1), ("-1.5", -1)):
                with self.subTest(parameter=parameter, expression=expression):
                    graph = compile_graph(self.source(parameter, expression))
                    render_pass = graph["passes"][0]
                    self.assertIn(f"__{define}_{expression}", render_pass["program"])
                    self.assertEqual(render_pass["defines"][define], expected)

    def test_boolean_defines_keep_numeric_graph_values(self):
        for expression, expected in (("true", 1), ("false", 0)):
            with self.subTest(expression=expression):
                graph = compile_graph(
                    f"search synth\ncurl(ridges: {expression}).write(o0)\nrender(o0)\n"
                )
                render_pass = graph["passes"][0]
                self.assertIn(f"__RIDGES_{expression}", render_pass["program"])
                self.assertEqual(render_pass["defines"]["RIDGES"], expected)


if __name__ == "__main__":
    unittest.main()
