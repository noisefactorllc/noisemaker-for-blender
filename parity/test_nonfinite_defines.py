import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import CompilationError, compile as compile_dsl, compile_graph


class NonfiniteDefineTests(unittest.TestCase):
    huge = "1" + "0" * 400
    nonfinite = (
        (huge, "Infinity"),
        ("-" + huge, "-Infinity"),
        (huge + " - " + huge, "NaN"),
    )
    parameters = (("loopOffset", "LOOP_OFFSET"), ("type", "NOISE_TYPE"))

    @staticmethod
    def source(parameter, expression):
        return f"search synth\nnoise({parameter}: {expression}).write(o0)\nrender(o0)\n"

    def test_nonfinite_int_defines_emit_s016(self):
        for parameter, _define in self.parameters:
            for expression, token in self.nonfinite:
                with self.subTest(parameter=parameter, token=token):
                    compiled = compile_dsl(self.source(parameter, expression))
                    self.assertTrue(
                        any(d.get("code") == "S016" for d in compiled["diagnostics"]),
                        compiled["diagnostics"],
                    )
                    with self.assertRaises(CompilationError) as ctx:
                        compile_graph(self.source(parameter, expression))
                    self.assertTrue(
                        any(d.get("code") == "S016" for d in ctx.exception.diagnostics),
                        ctx.exception.diagnostics,
                    )

    def test_finite_defines_round_with_math_round_and_update_suffixes(self):
        for parameter, define in self.parameters:
            for expression, expected in (("0", 0), ("42", 42), ("1.5", 2), ("-1.5", -1)):
                with self.subTest(parameter=parameter, expression=expression):
                    graph = compile_graph(self.source(parameter, expression))
                    render_pass = graph["passes"][0]
                    self.assertIn(f"__{define}_{expected}", render_pass["program"])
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
