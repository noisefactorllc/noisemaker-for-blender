#!/usr/bin/env python3
"""W26 W13/W14: ``hsl()`` / ``colorMix()`` color expressions inside ``scene(...)``.

Scope of this file is the *front end* (lexer + parser) of the ported DSM in
Blender 2.x, per ``reference/01-dsl-frontend.md`` sec. 4.2/4.5: a color
expression is an ordinary ``Call`` node, ``hsl(h: ...)`` is keyword mode, and
``colorMix([...], [...], 0.5, "hsl")`` is positional mode whose 4th slot is a
plain ``String`` (the space name is data, not an enum member).

The canonical spellings under test are exactly the W26 forms:

    hsl(h: 0.5, s: 0.8, l: 0.55)
    colorMix([1, 0, 0], [0, 0, 1], 0.5, "hsl")     # spaces linear/srgb/hsl

Both are parsed while nested inside ``scene(<chain>)``, whose single argument
is a subchain (``Chain``/``Call``) rather than a keyword list.

Stdlib only; no pytest and no Blender imports.
"""

import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile as compile_dsl  # noqa: E402
from noisemaker_blender.compiler.lexer import lex  # noqa: E402
from noisemaker_blender.compiler.parser import parse_source  # noqa: E402

PRELUDE = "search synth\n"
HSL = 'hsl(h: 0.5, s: 0.8, l: 0.55)'
MIX = 'colorMix([1, 0, 0], [0, 0, 1], 0.5, "hsl")'
SPACES = ("linear", "srgb", "hsl")


def program(body):
    return PRELUDE + body + "\nrender(o0)\n"


def scene_color(expr, template='scene(solid(color: %s)).write(o0)'):
    """Parse ``template % expr`` and return the color node inside ``scene``."""
    ast = parse_source(program(template % expr))
    scene_call = ast["plans"][0]["chain"][0]
    subchain = scene_call["args"][0]
    return subchain["kwargs"]["color"]


def token_types(src):
    return [(t["type"], t["lexeme"]) for t in lex(src)]


class HslLexingTests(unittest.TestCase):
    """``hsl(h: 0.5, s: 0.8, l: 0.55)`` tokenizes cleanly (no L00x)."""

    def test_canonical_form_token_stream(self):
        self.assertEqual(
            token_types(HSL),
            [
                ("IDENT", "hsl"), ("LPAREN", "("),
                ("IDENT", "h"), ("COLON", ":"), ("NUMBER", "0.5"), ("COMMA", ","),
                ("IDENT", "s"), ("COLON", ":"), ("NUMBER", "0.8"), ("COMMA", ","),
                ("IDENT", "l"), ("COLON", ":"), ("NUMBER", "0.55"),
                ("RPAREN", ")"), ("EOF", ""),
            ],
        )

    def test_whitespace_variants_tokenize_identically(self):
        canonical = token_types(HSL)
        for variant in (
            "hsl(h:0.5,s:0.8,l:0.55)",
            "hsl( h : 0.5 , s : 0.8 , l : 0.55 )",
            "hsl(h:\t0.5,\ts:\t0.8,\tl:\t0.55)",
            "hsl(\n  h: 0.5,\n  s: 0.8,\n  l: 0.55\n)",
        ):
            with self.subTest(variant=variant):
                self.assertEqual(token_types(variant), canonical)

    def test_trailing_comma_adds_exactly_one_comma_token(self):
        canonical = token_types(HSL)
        with_comma = token_types("hsl(\n  h: 0.5,\n  s: 0.8,\n  l: 0.55,\n)")
        self.assertEqual(with_comma[:13], canonical[:13])
        self.assertEqual(with_comma[13:], [("COMMA", ","), ("RPAREN", ")"), ("EOF", "")])

    def test_keyword_names_are_plain_idents_not_reserved(self):
        # h/s/l must not be lexed as keywords; only let/render/... are reserved.
        idents = [lexeme for kind, lexeme in token_types(HSL) if kind == "IDENT"]
        self.assertEqual(idents, ["hsl", "h", "s", "l"])


class HslParseTests(unittest.TestCase):
    def test_canonical_hsl_is_a_keyword_call(self):
        node = scene_color(HSL)
        self.assertEqual(node["type"], "Call")
        self.assertEqual(node["name"], "hsl")
        self.assertEqual(node["args"], [])
        self.assertNotIn("_mixedArgs", node)
        self.assertEqual(sorted(node["kwargs"]), ["h", "l", "s"])
        self.assertEqual(
            [node["kwargs"][k]["value"] for k in ("h", "s", "l")],
            [0.5, 0.8, 0.55],
        )

    def test_hsl_inside_scene_keeps_its_line_and_column(self):
        node = scene_color(HSL)
        # "scene(solid(color: " is 19 characters, so hsl starts at column 20.
        self.assertEqual(node["loc"], {"line": 2, "col": 20})
        # 0.5 sits right after "hsl(h: " on the same line.
        self.assertEqual(node["kwargs"]["h"]["loc"], {"line": 2, "col": 27})

    def test_hsl_nested_in_a_color_mix_position(self):
        node = scene_color(
            'colorMix([1, 0, 0], %s, 0.5, "srgb")' % HSL
        )
        inner = node["args"][1]
        self.assertEqual((inner["type"], inner["name"]), ("Call", "hsl"))
        self.assertEqual(sorted(inner["kwargs"]), ["h", "l", "s"])

    def test_hsl_accepts_hex_neighbourhood_and_trailing_comma(self):
        node = scene_color("hsl(h: 0.5, s: 0.8, l: 0.55,)")
        self.assertEqual(sorted(node["kwargs"]), ["h", "l", "s"])


    def test_mixed_positional_and_keyword_args_are_flagged_not_rejected(self):
        # reference sec. 4.2 step 4 throws here; the 2.x port binds instead and
        # records the relaxation on the node (see tests/test_dsl_kwarg_diagnostics_2x.py).
        node = scene_color("hsl(h: 0.5, 0.8, l: 0.55)")
        self.assertTrue(node["_mixedArgs"])
        self.assertEqual(len(node["args"]), 1)
        self.assertEqual(sorted(node["kwargs"]), ["h", "l"])


class ColorMixParseTests(unittest.TestCase):
    def test_canonical_mix_is_a_positional_call(self):
        node = scene_color(MIX)
        self.assertEqual(node["type"], "Call")
        self.assertEqual(node["name"], "colorMix")
        self.assertNotIn("kwargs", node)
        self.assertEqual(len(node["args"]), 4)

    def test_channel_arrays_are_three_numbers_each(self):
        node = scene_color(MIX)
        for index, expected in ((0, [1.0, 0.0, 0.0]), (1, [0.0, 0.0, 1.0])):
            with self.subTest(index=index):
                array = node["args"][index]
                self.assertEqual(array["type"], "ArrayLiteral")
                self.assertEqual(
                    [e["value"] for e in array["elements"]], expected
                )

    def test_mix_amount_is_the_third_number(self):
        node = scene_color(MIX)
        self.assertEqual((node["args"][2]["type"], node["args"][2]["value"]),
                         ("Number", 0.5))

    def test_space_mode_is_a_raw_string_for_every_space(self):
        for space in SPACES:
            with self.subTest(space=space):
                node = scene_color(
                    'colorMix([1, 0, 0], [0, 0, 1], 0.5, "%s")' % space
                )
                mode = node["args"][3]
                self.assertEqual(mode["type"], "String")
                self.assertEqual(mode["value"], space)

    def test_mix_whitespace_variants_match_the_spaced_form(self):
        spaced = scene_color(MIX)
        for variant in (
            'colorMix([1,0,0],[0,0,1],0.5,"hsl")',
            'colorMix( [1, 0, 0] , [0, 0, 1] , 0.5 , "hsl" )',
            'colorMix(\n  [1, 0, 0],\n  [0, 0, 1],\n  0.5,\n  "hsl",\n)',
        ):
            with self.subTest(variant=variant):
                node = scene_color(variant)
                self.assertEqual(
                    [(a["type"], a.get("value")) for a in node["args"]],
                    [(a["type"], a.get("value")) for a in spaced["args"]],
                )

    def test_mode_string_is_not_read_as_a_space_enum_member(self):
        # A bare identifier in the 4th slot stays an Ident, never a String.
        node = scene_color('colorMix([1, 0, 0], [0, 0, 1], 0.5, hsl)')
        self.assertEqual(node["args"][3]["type"], "Ident")


class SceneWrapperTests(unittest.TestCase):
    def test_scene_takes_a_subchain_argument(self):
        expr = 'scene(solid(color: %s)).write(o0)' % HSL
        ast = parse_source(program(expr))
        node = ast["plans"][0]["chain"][0]
        self.assertEqual(node["name"], "scene")
        self.assertEqual(node["args"][0]["name"], "solid")
        self.assertEqual(ast["plans"][0]["chain"][1]["type"], "Write")

    def test_both_canonical_forms_parse_inside_scene(self):
        for expr in (HSL, MIX):
            with self.subTest(expr=expr):
                node = scene_color(expr)
                self.assertEqual(node["type"], "Call")
                self.assertIn(node["name"], ("hsl", "colorMix"))

    def test_mix_with_local_comment_inside_scene(self):
        node = scene_color(
            'colorMix(\n  [1, 0, 0], /* red */\n  [0, 0, 1],\n  0.5,\n  "hsl",\n)'
        )
        self.assertEqual(len(node["args"]), 4)


class NumericOperandTests(unittest.TestCase):
    """Lexer rule 13/17 and parser sec. 4.4 folding inside the color calls."""

    def test_negative_and_leading_dot_operands(self):
        node = scene_color("hsl(h: -0.5, s: .8, l: 0.5 + 0.05)")
        values = [node["kwargs"][k]["value"] for k in ("h", "s", "l")]
        self.assertEqual(values, [-0.5, 0.8, 0.55])

    def test_mix_amount_folds_arithmetic(self):
        node = scene_color('colorMix([1, 0, 0], [0, 0, 1], 0.25 * 2, "hsl")')
        self.assertEqual(node["args"][2]["value"], 0.5)

    def test_mix_mode_accepts_every_space_and_quote_style(self):
        for space, quoted in (
            ("linear", '"linear"'),
            ("srgb", '"srgb"'),
            ("hsl", '"hsl"'),
            ("hsl", "'hsl'"),
        ):
            with self.subTest(mode=quoted):
                node = scene_color(
                    "colorMix([1, 0, 0], [0, 0, 1], 0.5, %s)" % quoted
                )
                self.assertEqual(node["args"][3]["value"], space)


class LiteralFidelityTests(unittest.TestCase):
    """Lexer rules 1/16 and the §4.2 kwarg-object overwrite, inside ``scene``."""

    def test_space_string_escape_is_not_decoded(self):
        # Rule 16: backslash escapes consume two chars but are never decoded,
        # so the DSL text "hs\\u006c" keeps both backslashes in the lexeme.
        node = scene_color('colorMix([1, 0, 0], [0, 0, 1], 0.5, "hs\\\\u006c")')
        self.assertEqual(node["args"][3]["value"], "hs" + "\\" * 2 + "u006c")
        self.assertNotEqual(node["args"][3]["value"], "hsl")

    def test_crlf_and_bom_do_not_shift_both_color_forms(self):
        for expr in (HSL, MIX):
            with self.subTest(expr=expr):
                src = ("\ufeffsearch synth\nscene(solid(color: %s)).write(o0)\r\n"
                       "render(o0)\r\n" % expr)
                ast = parse_source(src)
                node = ast["plans"][0]["chain"][0]["args"][0]["kwargs"]["color"]
                self.assertEqual(node["loc"]["line"], 2)
                self.assertEqual(node["name"], "hsl" if expr is HSL else "colorMix")

    def test_duplicate_keyword_keeps_the_last_value_without_diagnostics(self):
        # §4.2: kwargs is a plain object, so a repeated key is last-wins.
        node = scene_color("hsl(h: 0.1, h: 0.2, s: 0.8, l: 0.55)")
        self.assertEqual(sorted(node["kwargs"]), ["h", "l", "s"])
        self.assertEqual(node["kwargs"]["h"]["value"], 0.2)
        self.assertEqual(len(node["args"]), 0)


class LocatedErrorTests(unittest.TestCase):
    """Malformed color arguments raise the reference located SyntaxError."""

    def test_missing_keyword_value_is_located(self):
        with self.assertRaises(SyntaxError) as ctx:
            scene_color("hsl(h: , s: 0.8, l: 0.55)")
        self.assertIn("Expected expression after '='", str(ctx.exception))
        self.assertIn("line 2", str(ctx.exception))

    def test_unterminated_space_string_is_located(self):
        with self.assertRaises(SyntaxError) as ctx:
            scene_color('colorMix([1, 0, 0], [0, 0, 1], 0.5, "hsl)')
        self.assertIn("Unterminated string literal", str(ctx.exception))


class NestingAndBoundaryTests(unittest.TestCase):
    """Extra front-end boundaries observed while verifying the W26 forms."""

    def test_space_string_swallows_delimiters_verbatim(self):
        # The STRING lexeme is the raw content, so ')' and ',' inside it do not
        # close the call or open a new argument.
        for text in ("h)sl", "h,sl"):
            with self.subTest(text=text):
                node = scene_color(
                    'colorMix([1, 0, 0], [0, 0, 1], 0.5, "%s")' % text
                )
                self.assertEqual(len(node["args"]), 4)
                self.assertEqual(node["args"][3]["value"], text)

    def test_triple_quoted_space_string_is_single_token(self):
        node = scene_color('colorMix([1, 0, 0], [0, 0, 1], 0.5, """hsl""")')
        self.assertEqual((node["args"][3]["type"], node["args"][3]["value"]),
                         ("String", "hsl"))

    def test_line_comment_between_hsl_keywords_is_skipped(self):
        node = scene_color("hsl(// hue\n  h: 0.5, // sat\n  s: 0.8, l: 0.55)")
        self.assertEqual(node["loc"], {"line": 2, "col": 20})
        self.assertEqual([node["kwargs"][k]["value"] for k in ("h", "s", "l")],
                         [0.5, 0.8, 0.55])

    def test_scene_accepts_two_subchains_where_second_is_the_mix(self):
        expr = ("scene(solid(color: %s), solid(color: %s)).write(o0)"
                % (HSL, MIX))
        chain = parse_source(program(expr))["plans"][0]["chain"]
        self.assertEqual(chain[0]["name"], "scene")
        self.assertEqual([a["name"] for a in chain[0]["args"]], ["solid", "solid"])
        self.assertEqual(chain[0]["args"][1]["kwargs"]["color"]["name"], "colorMix")

    def test_empty_scene_call_parses(self):
        chain = parse_source(program("scene().write(o0)"))["plans"][0]["chain"]
        self.assertEqual((chain[0]["name"], chain[0]["args"]), ("scene", []))

    def test_exponent_operand_is_a_parse_error_not_a_number(self):
        # Lexer rule 17 gives numbers no exponent form.
        with self.assertRaises(SyntaxError) as ctx:
            scene_color("hsl(h: 1e-3, s: 0.8, l: 0.55)")
        self.assertIn("Expect ')'", str(ctx.exception))
        self.assertIn("line 2", str(ctx.exception))

    def test_missing_comma_between_hsl_keywords_is_located(self):
        with self.assertRaises(SyntaxError) as ctx:
            scene_color("hsl(h: 0.5 s: 0.8, l: 0.55)")
        self.assertIn("Expect ')'", str(ctx.exception))
        self.assertIn("line 2", str(ctx.exception))

    def test_column_counts_utf16_units_after_astral_comment(self):
        # Columns are UTF-16 units: "/* 🎨 */ " occupies three characters but
        # four units, so it lands on the same column as the four-char "/* ab */ ".
        emoji = scene_color(
            HSL, template="scene(/* \U0001F3A8 */ solid(color: %s)).write(o0)"
        )
        ascii_node = scene_color(
            HSL, template="scene(/* ab */ solid(color: %s)).write(o0)"
        )
        self.assertEqual(emoji["loc"]["col"], ascii_node["loc"]["col"])

    def test_hex_color_sibling_argument_still_parses(self):
        expr = "scene(solid(color: %s), solid(color: #0f0)).write(o0)" % HSL
        chain = parse_source(program(expr))["plans"][0]["chain"]
        first = chain[0]["args"][0]["kwargs"]["color"]
        second = chain[0]["args"][1]["kwargs"]["color"]
        self.assertEqual(first["name"], "hsl")
        self.assertEqual(second["type"], "Color")


class SceneCompositionTests(unittest.TestCase):
    """The W26 forms also reach the other ``scene`` slots verified in W13/W14."""

    def test_hsl_is_accepted_in_the_fog_color_kwarg(self):
        src = program("scene(fog(mode: \"exp\", color: %s)).write(o0)" % HSL)
        fog = parse_source(src)["plans"][0]["chain"][0]["args"][0]
        node = fog["kwargs"]["color"]
        self.assertEqual((node["type"], node["name"]), ("Call", "hsl"))
        self.assertEqual([node["kwargs"][k]["value"] for k in ("h", "s", "l")],
                         [0.5, 0.8, 0.55])

    def test_color_mix_is_accepted_as_a_postfix_chain_element(self):
        chain = parse_source(
            program('noise().colorMix([1, 0, 0], [0, 0, 1], 0.5, "hsl").write(o0)')
        )["plans"][0]["chain"]
        self.assertEqual([c.get("name") or c["type"] for c in chain],
                         ["noise", "colorMix", "Write"])
        self.assertEqual(chain[1]["args"][3]["value"], "hsl")


class ValidationGapTests(unittest.TestCase):
    """Current back-end boundary (asserted, not aspirational).

    The front end accepts both W26 forms (see the classes above), but
    ``_resolve_color`` only understands ``Color`` nodes and ``vec3``/``vec4``
    calls, so ``hsl(...)``/``colorMix(...)`` in a color parameter reports
    S002 and falls back to the parameter default. Likewise ``scene`` is not a
    registered effect yet, so it reports S001 (plus S005 for the following
    ``write``, which is then left without an input). These assertions pin the
    observed behaviour so the suite stays green; when the validator learns
    these forms this class is what has to change.
    """

    def test_hsl_color_argument_reports_s002_and_takes_the_default(self):
        result = compile_dsl(program('solid(color: %s).write(o0)' % HSL))
        self.assertEqual([d["code"] for d in result["diagnostics"]], ["S002"])
        args = result["plans"][0]["chain"][0]["args"]
        self.assertEqual(args["color"], [0.5, 0.5, 0.5])

    def test_color_mix_argument_reports_s002_and_takes_the_default(self):
        result = compile_dsl(program('solid(color: %s).write(o0)' % MIX))
        self.assertEqual([d["code"] for d in result["diagnostics"]], ["S002"])
        args = result["plans"][0]["chain"][0]["args"]
        self.assertEqual(args["color"], [0.5, 0.5, 0.5])

    def test_scene_is_not_yet_a_registered_effect(self):
        result = compile_dsl(program("scene(solid(color: %s)).write(o0)" % HSL))
        self.assertEqual([d["code"] for d in result["diagnostics"]], ["S001", "S005"])


if __name__ == "__main__":
    unittest.main()
