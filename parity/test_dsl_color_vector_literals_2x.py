"""Hex color and ``vec2``/``vec3``/``vec4`` literal parity in the 2.x DSL.

Pinned reference: ``reference/01-dsl-frontend.md`` (lexer rule 11, §4.5, §5) and
``reference/02-validator.md`` §6.2-§6.4.

  * Rule 11 lexes ``#`` followed by ``[0-9a-fA-F]`` and emits ``HEX`` **only**
    when the whole lexeme is 4, 7 or 9 characters (3/6/8 hex digits). Any other
    length -- and any non-hex character -- fails to match, falls through to the
    catch-all and raises a located error. There is no partial ``HEX`` token and
    no path that hangs.
  * §5 expands ``#RGB`` by character duplication (``#abc`` -> ``aa bb cc``, not
    ``* 17``) and builds ``[r/255, g/255, b/255, a]`` with ``a`` defaulting to
    ``1.0`` for the 3/6 digit forms and ``A/255`` for the 8 digit form. Channel
    math is integer ``parseInt`` then a binary64 division, so components are
    *not* quantised to 8 bits on the way out.
  * Rule 17 gives numbers no exponent form: ``1e-3`` is NUMBER/IDENT/MINUS/
    NUMBER, so an exponent component is a parse error, not a silently folded
    value. Precision is asserted through plain decimals, where the parser keeps
    the full binary64 value.
  * §6.2-§6.4 accept ``Color`` and the matching ``vecN`` call per parameter type;
    a wrong-arity or malformed vector call yields a located ``S002`` warning and
    the parameter default -- never an exception.

Stdlib ``unittest`` only; no Blender, no GL, no reference harness.
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "blender"))

from noisemaker_blender.compiler.compile import compile as dsl_compile  # noqa: E402
from noisemaker_blender.compiler.lexer import lex                       # noqa: E402
from noisemaker_blender.compiler.parser import parse                   # noqa: E402

SyntaxError_ = SyntaxError

# A one-chain program whose colour argument is the literal under test.
COLOR_PROGRAM = (
    "search synth\n"
    "solid(color: %s).write(o0)\n"
    "render(o0)\n"
)


def tokens(src):
    return lex(src)


def hex_token(src):
    return [t for t in lex(src) if t["type"] == "HEX"]


def color_node(literal):
    """Parsed ``Color``/``Call`` node for ``literal`` used as solid()'s colour."""
    program = parse(lex(COLOR_PROGRAM % literal))
    return program["plans"][0]["chain"][0]["kwargs"]["color"]


def compile_literal(literal):
    return dsl_compile(COLOR_PROGRAM % literal)


def step_args(result, op):
    return next(
        step["args"]
        for plan in result["plans"]
        for step in plan["chain"]
        if step["op"] == op
    )


def diagnostic_of(fn, *args):
    """Run ``fn`` expecting a located compiler/parser error; return its dict."""
    try:
        fn(*args)
    except SyntaxError_ as exc:
        diag = getattr(exc, "diagnostic", None)
        if diag is None:  # pragma: no cover - the port always attaches one
            raise AssertionError("error carried no diagnostic: %r" % (exc,))
        return diag
    raise AssertionError("expected a located error, none was raised")


class HexTokenTests(unittest.TestCase):
    """Rule 11: ``HEX`` only for 3/6/8 digits, with a start line/column."""

    def test_short_form_token_type_lexeme_and_column(self):
        [token] = hex_token("solid(color: #abc)")
        self.assertEqual(token["type"], "HEX")
        self.assertEqual(token["lexeme"], "#abc")
        self.assertEqual((token["line"], token["col"]), (1, 14))
        self.assertEqual(token.position["column"], 14)

    def test_six_digit_form(self):
        [token] = hex_token("#a1B2c3")
        self.assertEqual((token["type"], token["lexeme"]), ("HEX", "#a1B2c3"))
        self.assertEqual((token["line"], token["col"]), (1, 1))

    def test_eight_digit_form(self):
        [token] = hex_token("#1a2b3c4d")
        self.assertEqual((token["type"], token["lexeme"]), ("HEX", "#1a2b3c4d"))
        # 9-character lexeme starting at offset 0: end offset is exclusive.
        self.assertEqual((token.position["start"], token.position["end"]), (0, 9))

    def test_uppercase_digits_are_accepted_and_kept_verbatim(self):
        [token] = hex_token("#A1B2C3D4")
        self.assertEqual(token["lexeme"], "#A1B2C3D4")

    def test_uppercase_forms_carry_a_start_line_and_column(self):
        # Rule 11 is case-blind, so location must not depend on digit case.
        for literal, end in (("#ABC", 4), ("#ABCDEF", 7), ("#AABBCC80", 9)):
            with self.subTest(literal=literal):
                [token] = hex_token(literal)
                self.assertEqual((token["line"], token["col"]), (1, 1))
                self.assertEqual(token["lexeme"], literal)
                self.assertEqual(
                    (token.position["start"], token.position["end"]), (0, end)
                )

    def test_uppercase_hex_parses_to_the_same_value_as_lowercase(self):
        for upper, lower in (("#ABC", "#abc"), ("#ABCDEF", "#abcdef"),
                             ("#AABBCC80", "#aabbcc80")):
            with self.subTest(literal=upper):
                self.assertEqual(
                    color_node(upper)["value"], color_node(lower)["value"]
                )
                self.assertEqual(color_node(upper)["loc"], {"line": 2, "col": 14})

    def test_rule_11_rejects_a_hex_run_followed_by_an_identifier_char(self):
        # Rule 11 also requires a non-identifier boundary after the greedy hex
        # run, so a trailing letter/underscore does not leave a shorter valid
        # HEX lexeme plus an IDENT -- '#' falls through and raises L001.
        for literal in ("#123g", "#123456z", "#123_", "#fff_"):
            with self.subTest(literal=literal):
                diag = diagnostic_of(lex, literal)
                self.assertEqual(diag["code"], "L001")
                self.assertEqual(diag["location"], {"line": 1, "column": 1})

    def test_hex_token_is_followed_by_no_stray_token(self):
        self.assertEqual(
            [(t["type"], t["lexeme"]) for t in tokens("#ff8040")],
            [("HEX", "#ff8040"), ("EOF", "")],
        )

    def test_location_counts_blank_lines_and_comments(self):
        src = "search synth\n/* a\n b */\nsolid(color: #aBc).write(o0)\nrender(o0)\n"
        [token] = hex_token(src)
        self.assertEqual((token["line"], token["col"]), (4, 14))


class HexValueTests(unittest.TestCase):
    """§5: ``[r/255, g/255, b/255, a]`` with character-doubled short form."""

    def test_short_form_doubles_characters_not_multiplies(self):
        node = color_node("#abc")
        self.assertEqual(node["type"], "Color")
        self.assertEqual(
            node["value"],
            [0xAA / 255, 0xBB / 255, 0xCC / 255, 1.0],
        )
        # Duplication and ``* 17`` agree for these digits; #8, #1 discriminate.
        self.assertEqual(color_node("#812")["value"], [0x88 / 255, 0x11 / 255, 0x22 / 255, 1.0])

    def test_six_digit_form_channels(self):
        self.assertEqual(
            color_node("#0f8040")["value"],
            [0x0F / 255, 0x80 / 255, 0x40 / 255, 1.0],
        )

    def test_eight_digit_form_alpha_is_byte_over_255(self):
        self.assertEqual(
            color_node("#0f804080")["value"],
            [0x0F / 255, 0x80 / 255, 0x40 / 255, 0x80 / 255],
        )

    def test_opaque_alpha_defaults_for_three_and_six_digits(self):
        for literal in ("#abc", "#aabbcc", "#ffffff", "#000"):
            with self.subTest(literal=literal):
                self.assertEqual(color_node(literal)["value"][3], 1.0)

    def test_zero_alpha_is_preserved(self):
        self.assertEqual(color_node("#12345600")["value"][3], 0.0)

    def test_mixed_case_matches_lowercase_bytes(self):
        for lower, mixed in (("#a1b2c3", "#A1b2C3"), ("#abcdef12", "#AbCdEf12")):
            with self.subTest(literal=mixed):
                self.assertEqual(color_node(mixed)["value"], color_node(lower)["value"])

    def test_channels_are_not_truncated_to_eight_bits(self):
        # 1/255, 2/255, 3/255 would round to zero if a byte store crept in.
        value = color_node("#010203")["value"]
        self.assertEqual(value, [1 / 255, 2 / 255, 3 / 255, 1.0])
        self.assertNotEqual(value[0], 0.0)

    def test_color_reaches_the_plan_as_four_doubles(self):
        args = step_args(dsl_compile(COLOR_PROGRAM % "#ff804080"), "synth.solid")
        self.assertEqual(
            args["color"],
            [1.0, 0x80 / 255, 0x40 / 255, 0x80 / 255],
        )

    def test_hex_feeds_a_vec4_parameter_unchanged(self):
        result = dsl_compile(
            "search synth\n"
            "noise().remap(zone0_bounds: #102030).write(o0)\nrender(o0)\n"
        )
        self.assertEqual(result["diagnostics"], [])
        self.assertEqual(
            step_args(result, "synth.remap")["zone0_bounds"],
            [0x10 / 255, 0x20 / 255, 0x30 / 255, 1.0],
        )

    def test_hex_feeds_a_vec3_parameter_as_three_components(self):
        result = dsl_compile(
            "search synth, filter\n"
            "noise().celShading(lightDirection: #ff8040).write(o0)\nrender(o0)\n"
        )
        self.assertEqual(result["diagnostics"], [])
        self.assertEqual(
            step_args(result, "filter.celShading")["lightDirection"],
            [1.0, 0x80 / 255, 0x40 / 255],
        )


class MalformedHexTests(unittest.TestCase):
    """Rule 11 fall-through: a located error, deterministically, never a hang."""

    BAD_LENGTHS = ("#", "#1", "#12", "#1234", "#12345", "#1234567", "#123456789")
    BAD_DIGITS = ("#ggg", "#g1", "#12345g", "#zzzzzz")

    def test_bad_lengths_fail_with_located_lexer_error(self):
        for literal in self.BAD_LENGTHS:
            with self.subTest(literal=literal):
                diag = diagnostic_of(lex, literal)
                self.assertEqual(diag["code"], "L001")
                self.assertEqual(diag["severity"], "error")
                self.assertEqual(diag["stage"], "lexer")
                self.assertEqual(diag["location"], {"line": 1, "column": 1})
                self.assertEqual(diag["span"], {"start": 0, "end": 1})
                self.assertIn("Unexpected character '#'", diag["message"])

    def test_non_hex_characters_fail_the_same_way(self):
        for literal in self.BAD_DIGITS:
            with self.subTest(literal=literal):
                diag = diagnostic_of(lex, literal)
                self.assertEqual(diag["code"], "L001")
                self.assertEqual(diag["location"], {"line": 1, "column": 1})

    def test_no_hex_token_is_emitted_for_malformed_input(self):
        for literal in self.BAD_LENGTHS + self.BAD_DIGITS:
            with self.subTest(literal=literal):
                with self.assertRaises(SyntaxError_):
                    lex(literal)

    def test_failure_is_located_inside_a_program(self):
        diag = diagnostic_of(dsl_compile, COLOR_PROGRAM % "#12345")
        self.assertEqual(diag["code"], "L001")
        self.assertEqual(diag["location"], {"line": 2, "column": 14})

    def test_failure_is_deterministic(self):
        first = diagnostic_of(lex, "#1234")
        for _ in range(3):
            self.assertEqual(diagnostic_of(lex, "#1234"), first)

    def test_pathological_input_terminates_with_a_located_error(self):
        # Long all-hex and long trailing-junk runs must fail fast, not spin.
        for src in ("#" + "f" * 4000, "#" + "1" * 13, "#" * 2000):
            with self.subTest(length=len(src)):
                diag = diagnostic_of(lex, src)
                self.assertEqual(diag["code"], "L001")
                self.assertEqual(diag["location"], {"line": 1, "column": 1})

    def test_compile_never_raises_anything_but_a_located_error(self):
        for literal in self.BAD_LENGTHS + self.BAD_DIGITS:
            with self.subTest(literal=literal):
                # assertRaises would accept AssertionError; check the type itself.
                try:
                    dsl_compile(COLOR_PROGRAM % literal)
                except SyntaxError_ as exc:
                    self.assertIsNotNone(getattr(exc, "diagnostic", None))
                else:
                    self.fail("%s compiled instead of failing" % literal)


class VectorLiteralTests(unittest.TestCase):
    """§4.5/§6.3/§6.4: float, negative and high-precision components."""

    def test_vec2_components_parse_with_full_precision(self):
        node = color_node("vec2(0.1, -2.5)")
        self.assertEqual((node["type"], node["name"]), ("Call", "vec2"))
        self.assertEqual(node["loc"], {"line": 2, "col": 14})
        self.assertEqual([a["value"] for a in node["args"]], [0.1, -2.5])

    def test_vec3_components_parse(self):
        node = color_node("vec3(0.1, 0.25, 0.75)")
        self.assertEqual([a["value"] for a in node["args"]], [0.1, 0.25, 0.75])

    def test_vec4_components_parse_and_keep_component_locations(self):
        node = color_node("vec4(.5, -0.25, 2.5, 1)")
        self.assertEqual([a["value"] for a in node["args"]], [0.5, -0.25, 2.5, 1])
        self.assertEqual([a["loc"]["col"] for a in node["args"]], [19, 24, 30, 35])

    def test_long_decimals_survive_unchanged(self):
        node = color_node("vec3(0.123456789012345, -0.987654321098765, 0.3)")
        self.assertEqual(
            [a["value"] for a in node["args"]],
            [0.123456789012345, -0.987654321098765, 0.3],
        )

    def test_negative_zero_is_preserved(self):
        value = color_node("vec3(-0.0, -2.5, 0.5)")["args"][0]["value"]
        self.assertEqual(value, 0.0)
        self.assertEqual(str(value), "-0.0")

    def test_vec3_parameter_keeps_double_components_in_the_plan(self):
        result = dsl_compile(
            "search synth, filter\n"
            "noise().celShading(lightDirection: vec3(0.1, -0.25, 3)).write(o0)\n"
            "render(o0)\n"
        )
        self.assertEqual(result["diagnostics"], [])
        self.assertEqual(
            step_args(result, "filter.celShading")["lightDirection"],
            [0.1, -0.25, 3],
        )

    def test_vec4_parameter_keeps_double_components_in_the_plan(self):
        result = dsl_compile(
            "search synth\n"
            "noise().remap(zone0_bounds: vec4(0.1, -0.25, 3, 0.5)).write(o0)\n"
            "render(o0)\n"
        )
        self.assertEqual(result["diagnostics"], [])
        self.assertEqual(
            step_args(result, "synth.remap")["zone0_bounds"],
            [0.1, -0.25, 3, 0.5],
        )

    def test_components_are_not_quantised_to_bytes(self):
        values = step_args(
            dsl_compile(COLOR_PROGRAM % "vec4(0.1, 0.25, 0.75, 0.4)"), "synth.solid"
        )["color"]
        self.assertEqual(values, [0.1, 0.25, 0.75, 0.4])

    def test_exponent_components_are_rejected_not_folded(self):
        # Rule 17 has no exponent lexeme; parity requires a located parse error.
        for literal in ("1e-3", "1.5e-3", "1E3"):
            with self.subTest(literal=literal):
                diag = diagnostic_of(
                    dsl_compile, "search synth\nnoise(scaleX: %s).write(o0)\nrender(o0)\n" % literal
                )
                self.assertEqual(diag["code"], "P002")
                self.assertEqual(diag["location"]["line"], 2)

    def test_exponent_style_value_expressed_as_decimal_is_exact(self):
        node = color_node("vec3(0.001, -0.0025, 1)")
        self.assertEqual([a["value"] for a in node["args"]], [0.001, -0.0025, 1])


class MalformedVectorTests(unittest.TestCase):
    """Malformed or wrong-arity vector calls fail cleanly and are located."""

    def test_double_comma_is_a_located_parse_error(self):
        diag = diagnostic_of(dsl_compile, COLOR_PROGRAM % "vec3(1,,2)")
        self.assertEqual(diag["code"], "P001")
        self.assertEqual(diag["location"], {"line": 2, "column": 21})
        self.assertIn("Unexpected token COMMA", diag["message"])

    def test_missing_comma_is_a_located_parse_error(self):
        diag = diagnostic_of(dsl_compile, COLOR_PROGRAM % "vec3(1 2 3)")
        self.assertEqual(diag["code"], "P002")
        self.assertEqual(diag["location"], {"line": 2, "column": 21})

    def test_unclosed_call_is_a_located_parse_error(self):
        diag = diagnostic_of(
            dsl_compile, "search synth\nnoise().solid(color: vec3(1, 2\nrender(o0)\n"
        )
        self.assertEqual(diag["code"], "P002")
        self.assertIsNotNone(diag["location"])

    def test_only_located_errors_escape(self):
        for literal in ("vec3(1,,2)", "vec3(1 2 3)", "vec3(1:2)", "vec2(,1)"):
            with self.subTest(literal=literal):
                try:
                    dsl_compile(COLOR_PROGRAM % literal)
                except SyntaxError_ as exc:
                    self.assertIsNotNone(getattr(exc, "diagnostic", None))
                else:
                    self.fail("%s compiled instead of failing" % literal)

    def test_wrong_arity_vec3_warns_and_falls_back_to_the_default(self):
        for literal in ("vec3(1,2)", "vec3(1,2,3,4)", "vec3()"):
            with self.subTest(literal=literal):
                result = dsl_compile(
                    "search synth, filter\n"
                    "noise().celShading(lightDirection: %s).write(o0)\nrender(o0)\n" % literal
                )
                [diag] = result["diagnostics"]
                self.assertEqual((diag["code"], diag["severity"]), ("S002", "warning"))
                self.assertEqual(diag["location"], {"line": 2, "column": 36})
                self.assertEqual(
                    step_args(result, "filter.celShading")["lightDirection"],
                    [0.5, 0.5, 1],
                )

    def test_wrong_arity_vec4_warns_and_falls_back_to_the_default(self):
        result = dsl_compile(
            "search synth\n"
            "noise().remap(zone0_bounds: vec4(1,2,3)).write(o0)\nrender(o0)\n"
        )
        [diag] = result["diagnostics"]
        self.assertEqual((diag["code"], diag["severity"]), ("S002", "warning"))
        self.assertEqual(diag["location"], {"line": 2, "column": 29})
        self.assertEqual(step_args(result, "synth.remap")["zone0_bounds"], [0, 0, 1, 1])

    def test_wrong_arity_vec2_warns_and_falls_back_to_the_default(self):
        for literal in ("vec2(1)", "vec2(1,2,3)", "vec2()"):
            with self.subTest(literal=literal):
                result = dsl_compile(
                    "search synth\nmedia(imageSize: %s).write(o0)\nrender(o0)\n" % literal
                )
                [diag] = result["diagnostics"]
                self.assertEqual((diag["code"], diag["severity"]), ("S002", "warning"))
                self.assertEqual(diag["location"], {"line": 2, "column": 18})
                self.assertEqual(
                    step_args(result, "synth.media")["imageSize"], [1024, 1024]
                )

    def test_vec2_is_not_accepted_for_a_vec3_parameter(self):
        result = dsl_compile(
            "search synth, filter\n"
            "noise().celShading(lightDirection: vec2(1,2)).write(o0)\nrender(o0)\n"
        )
        [diag] = result["diagnostics"]
        self.assertEqual(diag["code"], "S002")
        self.assertEqual(
            step_args(result, "filter.celShading")["lightDirection"], [0.5, 0.5, 1]
        )


if __name__ == "__main__":
    unittest.main()
