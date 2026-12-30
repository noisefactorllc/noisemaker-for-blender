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

    def test_nonfinite_let_reaching_draw_int_arg_emits_s016_not_typeerror(self):
        # A non-finite value captured by let arrives at draws._number as a Number
        # whose value is None (H4 JSON clone / f32 guard). Inside rand() that must
        # be a diagnostic, never a TypeError escaping the compiler.
        for parameter, _define in self.parameters:
            with self.subTest(parameter=parameter):
                source = (
                    "search synth\nseed 5\n"
                    f"let v = 1 / 0\nnoise({parameter}: rand(v, 5)).write(o0)\nrender(o0)\n"
                )
                compiled = compile_dsl(source)
                self.assertEqual([d.get("code") for d in compiled["diagnostics"]], ["S016"])
                self.assertTrue(compiled["plans"])
                with self.assertRaises(CompilationError) as ctx:
                    compile_graph(source)
                self.assertEqual([d.get("code") for d in ctx.exception.diagnostics], ["S016"])
                self.assertIn("finite number", ctx.exception.diagnostics[0].get("message", ""))

    def test_nonfinite_let_reaching_sibling_draw_fns_never_raises(self):
        # Same None-valued Number reaches rand() at either position, randInt()
        # and chance(). Each must report, never escape as TypeError.
        cases = (
            ("noise(loopOffset: rand(5, v))", "S016"),
            ("noise(loopOffset: rand(v, v))", "S016"),
            ("noise(loopOffset: randInt(v, 5))", "S016"),
            ("noise(scaleX: chance(v))", "S012"),
        )
        for expression, code in cases:
            with self.subTest(expression=expression):
                source = f"search synth\nseed 5\nlet v = 1 / 0\n{expression}.write(o0)\nrender(o0)\n"
                compiled = compile_dsl(source)
                self.assertEqual([d.get("code") for d in compiled["diagnostics"]], [code])
                with self.assertRaises(CompilationError) as ctx:
                    compile_graph(source)
                self.assertEqual([d.get("code") for d in ctx.exception.diagnostics], [code])

    def test_nonfinite_let_reaching_float_parameter_draw_fns_never_raises(self):
        # The same None-valued Number reaching a float parameter (no int coercion,
        # so no S016) must be an S012 draw error, never a TypeError. rand() at
        # either position, randInt() and randColor() all hit draws._number before
        # the int/float split, so each must report.
        cases = (
            "noise(scaleX: rand(v, 5))",
            "noise(scaleX: rand(5, v))",
            "noise(scaleX: randInt(v, 5))",
            "noise(scaleX: randColor(v))",
            "noise(scaleX: randColor(0.5, v, 0.5))",
        )
        for expression in cases:
            with self.subTest(expression=expression):
                source = f"search synth\nseed 5\nlet v = 1 / 0\n{expression}.write(o0)\nrender(o0)\n"
                compiled = compile_dsl(source)
                self.assertEqual([d.get("code") for d in compiled["diagnostics"]], ["S012"])
                with self.assertRaises(CompilationError) as ctx:
                    compile_graph(source)
                self.assertEqual([d.get("code") for d in ctx.exception.diagnostics], ["S012"])

    def test_nonfinite_let_reaching_maybe_probability_emits_s012_not_typeerror(self):
        # maybe_scope reads Number["value"] directly. A non-finite let arrives
        # there as a Number whose value is None, so both the statement and the
        # chain-tail spelling must report S012 instead of raising TypeError.
        for expression in ("maybe(v) { noise().write(o0) }",
                           "noise().maybe(v) { .blur() }.write(o0)"):
            with self.subTest(expression=expression):
                source = (
                    "search synth, filter\nseed 5\nlet v = 1 / 0\n"
                    f"{expression}\nrender(o0)\n"
                )
                compiled = compile_dsl(source)
                self.assertEqual([d.get("code") for d in compiled["diagnostics"]], ["S012"])
                with self.assertRaises(CompilationError) as ctx:
                    compile_graph(source)
                self.assertEqual([d.get("code") for d in ctx.exception.diagnostics], ["S012"])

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
