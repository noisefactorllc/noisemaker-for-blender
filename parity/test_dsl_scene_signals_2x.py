#!/usr/bin/env python3
"""W26 P1-8 signal expressions ``map(...)`` / ``snoise(...)`` in the 2.x DSL.

Scope is lexing and parsing only, against this checkout's own compiler
(``blender/noisemaker_blender/compiler``) -- no ``NM_REFERENCE_ROOT``, no
submodule, no Blender, no GL, no reference harness, stdlib ``unittest`` only.

Canonical spellings under test::

    scene(map(0.5, [0, 1], [0, 10], clamp: true)).write(o0)
    scene(snoise(1.0, 2.0, 3.0, seed: 7)).write(o0)

Contract, per ``reference/01-dsl-frontend.md``:

  * §1.4``LBRACKET``/``RBRACKET``/``COLON`` are single-character punctuators and
    ``clamp``/``seed`` are ordinary identifiers -- neither appears in
    ``RESERVED_KEYWORDS`` (§1.3), so both lex as ``IDENT`` and are recognised as
    keyword keys only by the ``IDENT`` + ``COLON`` shape in ``parseCall`` (§4.2).
  * §4.2 a kwargs value is an AST node (``clamp`` stays ``Boolean``), and a call
    carrying both positional and keyword arguments is marked ``_mixedArgs``.
  * §4.5 ``LBRACKET`` builds ``{type:'ArrayLiteral', elements, loc}``; numbers
    arrive as ``Number`` with the ``parseFloat`` of the lexeme (§4.5), signs are
    parser unary, and literal arithmetic folds at parse time (§4.4).
  * §1.4 numbers have no exponent form, so ``1e0`` is not one NUMBER token.

``scene``/``map``/``snoise`` are unregistered effects in this tree, so the
validator reports ``S001``; that is a semantic report, never a parse failure and
never a crash.  Broken signal syntax must raise ``SyntaxError_`` carrying a
``P001``/``P002`` diagnostic instead of leaking ``IndexError``/``KeyError``.
"""

import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "blender"))

from noisemaker_blender.compiler import compile as dsl_compile            # noqa: E402
from noisemaker_blender.compiler.lexer import (                          # noqa: E402
    RESERVED_KEYWORDS,
    SyntaxError_ as lexer_SyntaxError_,
    lex,
)
from noisemaker_blender.compiler.parser import SyntaxError_, parse_source  # noqa: E402

PRELUDE = "search synth\n"

MAP_CALL = "map(0.5, [0, 1], [0, 10], clamp: true)"
SNOISE_CALL = "snoise(1.0, 2.0, 3.0, seed: 7)"
MAP_SRC = "scene(%s).write(o0)\n" % MAP_CALL
SNOISE_SRC = "scene(%s).write(o0)\n" % SNOISE_CALL


def parse_body(body):
    return parse_source(PRELUDE + body)


def first_call(body):
    """The outermost chain element (the ``scene(...)`` call) of ``body``."""
    return parse_body(body)["plans"][0]["chain"][0]


def signal_of(body):
    """The nested signal call: first argument of the ``scene(...)`` call."""
    return first_call(body)["args"][0]


def shape(node):
    """Position-free structural projection of a node, for exact compares.

    Deliberately not a raw dict compare: it ignores ``loc`` and any future
    bookkeeping key while still pinning type, name, argument order, and the
    kind of every keyword value.
    """
    if isinstance(node, list):
        return [shape(item) for item in node]
    if not isinstance(node, dict):
        return node
    kind = node.get("type")
    if kind == "Call":
        return (
            "Call",
            node.get("name"),
            shape(node.get("args", [])),
            tuple(sorted((k, shape(v)) for k, v in node.get("kwargs", {}).items())),
            bool(node.get("_mixedArgs")),
        )
    if kind == "ArrayLiteral":
        return ("ArrayLiteral", shape(node.get("elements", [])))
    if kind == "Number":
        return ("Number", node.get("value"))
    if kind == "Boolean":
        return ("Boolean", node.get("value"))
    if kind == "Ident":
        return ("Ident", node.get("name"))
    return (kind,)


def pairs(src):
    """``(type, lexeme)`` for every non-EOF token of ``src``."""
    return [(t["type"], t["lexeme"]) for t in lex(src) if t["type"] != "EOF"]


MAP_TOKENS = [
    ("IDENT", "scene"), ("LPAREN", "("), ("IDENT", "map"), ("LPAREN", "("),
    ("NUMBER", "0.5"), ("COMMA", ","),
    ("LBRACKET", "["), ("NUMBER", "0"), ("COMMA", ","), ("NUMBER", "1"),
    ("RBRACKET", "]"), ("COMMA", ","),
    ("LBRACKET", "["), ("NUMBER", "0"), ("COMMA", ","), ("NUMBER", "10"),
    ("RBRACKET", "]"), ("COMMA", ","),
    ("IDENT", "clamp"), ("COLON", ":"), ("TRUE", "true"),
    ("RPAREN", ")"), ("RPAREN", ")"),
    ("DOT", "."), ("WRITE", "write"), ("LPAREN", "("), ("OUTPUT_REF", "o0"),
    ("RPAREN", ")"),
]

SNOISE_TOKENS = [
    ("IDENT", "scene"), ("LPAREN", "("), ("IDENT", "snoise"), ("LPAREN", "("),
    ("NUMBER", "1.0"), ("COMMA", ","), ("NUMBER", "2.0"), ("COMMA", ","),
    ("NUMBER", "3.0"), ("COMMA", ","),
    ("IDENT", "seed"), ("COLON", ":"), ("NUMBER", "7"),
    ("RPAREN", ")"), ("RPAREN", ")"),
    ("DOT", "."), ("WRITE", "write"), ("LPAREN", "("), ("OUTPUT_REF", "o0"),
    ("RPAREN", ")"),
]

MAP_SHAPE = (
    "Call", "scene",
    [(
        "Call", "map",
        [("Number", 0.5),
         ("ArrayLiteral", [("Number", 0), ("Number", 1)]),
         ("ArrayLiteral", [("Number", 0), ("Number", 10)])],
        (("clamp", ("Boolean", True)),),
        True,
    )],
    (),
    False,
)

SNOISE_SHAPE = (
    "Call", "scene",
    [(
        "Call", "snoise",
        [("Number", 1.0), ("Number", 2.0), ("Number", 3.0)],
        (("seed", ("Number", 7)),),
        True,
    )],
    (),
    False,
)


class LexerFidelityTests(unittest.TestCase):
    """Token positions must index back to the source text (editor-facing)."""

    def assert_positions_round_trip(self, src):
        lines = src.split("\n")
        for tok in lex(src):
            if tok["type"] in ("EOF", "COMMENT"):
                continue
            line, col = tok["line"], tok["col"]
            text = lines[line - 1][col - 1:col - 1 + len(tok["lexeme"])]
            self.assertEqual(
                tok["lexeme"], text,
                "%s %r mislocated at %d:%d (found %r)"
                % (tok["type"], tok["lexeme"], line, col, text),
            )

    def test_canonical_map_positions_round_trip(self):
        self.assert_positions_round_trip(MAP_SRC)

    def test_canonical_snoise_positions_round_trip(self):
        self.assert_positions_round_trip(SNOISE_SRC)

    def test_multiline_map_positions_round_trip(self):
        self.assert_positions_round_trip(
            "scene(\n\tmap(0.5,\n\t\t[0, 1], [0, 10], clamp: true)).write(o0)\n"
        )


class MapLexingTests(unittest.TestCase):
    def test_canonical_token_stream(self):
        self.assertEqual(MAP_TOKENS, pairs(MAP_SRC))

    def test_snoise_token_stream(self):
        self.assertEqual(SNOISE_TOKENS, pairs(SNOISE_SRC))

    def test_brackets_are_never_broken_into_two_tokens(self):
        kinds = [kind for kind, _ in pairs(MAP_CALL)]
        self.assertEqual(2, kinds.count("LBRACKET"))
        self.assertEqual(2, kinds.count("RBRACKET"))
        # A bracket must never be glued onto a neighbouring lexeme: every token
        # whose text contains "[" is exactly a LBRACKET (same for "]").
        for kind, lexeme in pairs(MAP_CALL):
            if "[" in lexeme:
                self.assertEqual(("LBRACKET", "["), (kind, lexeme))
            if "]" in lexeme:
                self.assertEqual(("RBRACKET", "]"), (kind, lexeme))

    def test_clamp_and_seed_are_not_reserved(self):
        for word in ("clamp", "seed", "map", "snoise", "scene"):
            self.assertNotIn(word, RESERVED_KEYWORDS)
            self.assertEqual([("IDENT", word)], pairs(word))

    def test_clamp_key_lexes_ident_colon(self):
        kinds = [kind for kind, lexeme in pairs(MAP_SRC)
                 if lexeme in ("clamp", ":")]
        self.assertEqual(["IDENT", "COLON"], kinds)

    def test_compact_spelling_yields_the_same_token_stream(self):
        packed = [(k, x) for k, x in pairs(
            "scene(map(0.5,[0,1],[0,10],clamp:true)).write(o0)\n")]
        self.assertEqual([(k, x) for k, x in MAP_TOKENS], packed)


class MapParsingTests(unittest.TestCase):
    def test_canonical_ast_shape(self):
        self.assertEqual(MAP_SHAPE, shape(first_call(MAP_SRC)))

    def test_kwarg_value_is_a_boolean_node(self):
        clamp = signal_of(MAP_SRC)["kwargs"]["clamp"]
        self.assertEqual("Boolean", clamp["type"])
        self.assertIs(True, clamp["value"])

    def test_mixed_args_flag_set_only_when_both_kinds_present(self):
        self.assertTrue(signal_of(MAP_SRC).get("_mixedArgs"))
        # All-keyword and all-positional calls are not marked.
        self.assertNotIn("_mixedArgs", signal_of("scene(snoise(seed: 7)).write(o0)\n"))
        self.assertNotIn("_mixedArgs", signal_of("scene(snoise(1, 2, 3)).write(o0)\n"))

    def test_keyword_then_positional_stays_a_positional_arg(self):
        # Grammar decision in this port: positional args keep source order and
        # the keyword binds to its own slot, so args stay at three entries.
        call = signal_of(
            "scene(map(0.5, [0, 1], clamp: true, [0, 10])).write(o0)\n")
        self.assertEqual(["Number", "ArrayLiteral", "ArrayLiteral"],
                         [a["type"] for a in call["args"]])
        self.assertEqual(10, call["args"][2]["elements"][1]["value"])
        self.assertIs(True, call["kwargs"]["clamp"]["value"])

    def test_duplicate_keyword_keeps_the_last_value(self):
        # parseKwarg assigns obj[key], so a repeat overwrites (reference §4.2).
        call = signal_of(
            "scene(map(0.5, [0, 1], [0, 10], clamp: true, clamp: false)).write(o0)\n")
        self.assertEqual(["clamp"], list(call["kwargs"]))
        self.assertIs(False, call["kwargs"]["clamp"]["value"])

    def test_array_elements_fold_literal_arithmetic(self):
        call = signal_of(
            "scene(map(0.5*2, [0+0, 1], [0, 5*2], clamp: true)).write(o0)\n")
        self.assertEqual(1, call["args"][0]["value"])
        self.assertEqual([0, 1], [e["value"] for e in call["args"][1]["elements"]])
        self.assertEqual([0, 10], [e["value"] for e in call["args"][2]["elements"]])

    def test_fractional_result_stays_float_while_whole_numbers_are_ints(self):
        # ``_make_number`` stores integral doubles as ``int`` so JSON matches the
        # golden (``30.0`` -> ``30``); only fractional values stay ``float``.
        call = signal_of("scene(map(0.5, [0, 1], [0, 1/4])).write(o0)\n")
        quarter = call["args"][2]["elements"][1]["value"]
        self.assertEqual(0.25, quarter)
        self.assertIs(float, type(quarter))

    def test_negative_operands_arrive_via_unary_folding(self):
        call = signal_of(
            "scene(map(-0.5, [-1, 1], [-0, 10], clamp: false)).write(o0)\n")
        self.assertEqual(-0.5, call["args"][0]["value"])
        self.assertEqual([-1, 1], [e["value"] for e in call["args"][1]["elements"]])
        self.assertIs(False, call["kwargs"]["clamp"]["value"])

    def test_empty_arrays_parse(self):
        call = signal_of("scene(map(0.5, [], [])).write(o0)\n")
        self.assertEqual([[], []], [e["elements"] for e in call["args"][1:]])

    def test_nested_array_literal_becomes_nested_elements(self):
        call = signal_of("scene(map(0.5, [[0, 1], [2, 3]], [0, 10])).write(o0)\n")
        self.assertEqual(
            [("ArrayLiteral", [("Number", 0), ("Number", 1)]),
             ("ArrayLiteral", [("Number", 2), ("Number", 3)])],
            shape(call["args"][1]["elements"]),
        )

    def test_comments_between_arguments_and_inside_arrays_are_skipped(self):
        call = signal_of(
            "scene(map(0.5, /*a*/ [0, /*b*/ 1], [0, // c\n 10], clamp: true))"
            ".write(o0)\n")
        self.assertEqual([0, 1], [e["value"] for e in call["args"][1]["elements"]])
        self.assertEqual([0, 10], [e["value"] for e in call["args"][2]["elements"]])

    def test_trailing_commas_are_equivalent(self):
        variants = (
            "scene(map(0.5, [0, 1,], [0, 10,], clamp: true)).write(o0)\n",
            "scene(map(0.5, [0, 1], [0, 10], clamp: true,)).write(o0)\n",
        )
        for src in variants:
            self.assertEqual(MAP_SHAPE, shape(first_call(src)), src)

    def test_layout_variants_are_equivalent(self):
        variants = (
            "scene(map(0.5,[0,1],[0,10],clamp:true)).write(o0)\n",
            "scene(map(0.5, [0, 1], [0, 10], clamp : true)).write(o0)\n",
            "scene(\n\tmap(\n\t\t0.5,\n\t\t[0, 1],\n\t\t[0, 10],\n\t\tclamp: true\n\t)\n"
            ").write(o0)\n",
        )
        for src in variants:
            self.assertEqual(MAP_SHAPE, shape(first_call(src)), src)

    def test_crlf_and_lone_cr_line_endings_parse_identically(self):
        for ending in ("\r\n", "\r"):
            src = MAP_SRC.replace("\n", ending)
            self.assertEqual(MAP_SHAPE, shape(first_call(src)), repr(ending))


class SnoiseParsingTests(unittest.TestCase):
    def test_canonical_ast_shape(self):
        self.assertEqual(SNOISE_SHAPE, shape(first_call(SNOISE_SRC)))

    def test_seed_is_numeric_not_a_string(self):
        seed = signal_of(SNOISE_SRC)["kwargs"]["seed"]
        self.assertEqual("Number", seed["type"])
        self.assertEqual(7, seed["value"])
        self.assertNotIsInstance(seed["value"], str)

    def test_integer_and_decimal_spellings_agree(self):
        self.assertEqual(SNOISE_SHAPE, shape(first_call(SNOISE_SRC)))
        self.assertEqual(SNOISE_SHAPE, shape(first_call(
            "scene(snoise(1, 2, 3, seed: 7)).write(o0)\n")))

    def test_coordinates_are_not_truncated_by_a_buggy_parse(self):
        # ``1.0`` lexes as one NUMBER and parseFloat's to exactly 1; integral
        # doubles are stored as ``int`` (see test above), so pin the value, not
        # the Python type, and prove the lexeme round-trips first.
        self.assertEqual(["1.0", "2.0", "3.0"],
                         [t for k, t in pairs(SNOISE_CALL) if k == "NUMBER"][:3])
        values = [a["value"] for a in signal_of(SNOISE_SRC)["args"]]
        self.assertEqual([1, 2, 3], values)
        self.assertTrue(all(isinstance(v, int) for v in values))

    def test_exponent_notation_is_rejected_as_p002(self):
        # §1.4: NUMBER has no exponent form, so `1e0` is NUMBER then IDENT.
        with self.assertRaises(SyntaxError_) as ctx:
            parse_body("scene(snoise(1e0, 2.0, 3.0, seed: 7)).write(o0)\n")
        self.assertEqual("P002", ctx.exception.diagnostic["code"])

    def test_all_keyword_call_binds_seed_without_args(self):
        call = signal_of("scene(snoise(seed: 7)).write(o0)\n")
        self.assertEqual([], call["args"])
        self.assertEqual(7, call["kwargs"]["seed"]["value"])


class SceneCompositionTests(unittest.TestCase):
    def test_both_signals_sharing_one_scene_call(self):
        call = first_call(
            "scene(%s, %s).write(o0)\n" % (MAP_CALL, SNOISE_CALL))
        self.assertEqual("scene", call["name"])
        self.assertEqual(["map", "snoise"], [a["name"] for a in call["args"]])
        self.assertTrue(all(a.get("_mixedArgs") for a in call["args"]))
        self.assertEqual(("clamp",), tuple(call["args"][0]["kwargs"]))
        self.assertEqual(("seed",), tuple(call["args"][1]["kwargs"]))

    def test_snoise_nested_as_map_input(self):
        call = signal_of("scene(map(%s, [0, 1], [0, 10], clamp: true)).write(o0)\n"
                         % SNOISE_CALL.replace("1.0", "1.0"))
        self.assertEqual("map", call["name"])
        self.assertEqual("snoise", call["args"][0]["name"])
        self.assertEqual(3, len(call["args"][0]["args"]))
        self.assertIs(True, call["kwargs"]["clamp"]["value"])

    def test_let_bound_signal_then_referenced(self):
        program = parse_body(
            "let s = %s\nscene(s).write(o0)\n" % SNOISE_CALL)
        var = program["vars"][0]
        self.assertEqual("VarAssign", var["type"])
        self.assertEqual("snoise", var["expr"]["name"])
        self.assertEqual((("seed", ("Number", 7)),),
                         tuple((k, shape(v)) for k, v in var["expr"]["kwargs"].items()))
        scene = program["plans"][0]["chain"][0]
        self.assertEqual(("Ident", "s"), shape(scene["args"][0]))

    def test_chain_is_the_scene_call_then_the_write(self):
        # ``first_call`` reads chain[0], so the chain must be exactly the two
        # elements: the ``scene(...)`` call and the trailing ``.write(o0)``.
        plan = parse_body(MAP_SRC)["plans"][0]
        self.assertEqual(["Call", "Write"],
                         [step["type"] for step in plan["chain"]])
        self.assertEqual({"type": "OutputRef", "name": "o0"},
                         plan["chain"][1]["surface"])
        self.assertEqual({"type": "OutputRef", "name": "o0"}, plan["write"])


class DiagnosticsTests(unittest.TestCase):
    """Malformed signal syntax reports P001/P002 and never leaks a raw error.

    The parser's ``SyntaxError_`` and the lexer's are *distinct* classes
    (``lexer.SyntaxError_ is parser.SyntaxError_`` is False), so each layer is
    asserted with its own type and its own code family.
    """

    def diagnostic(self, body, exc_type):
        with self.assertRaises(exc_type) as ctx:
            parse_body(body)
        diag = ctx.exception.diagnostic
        self.assertIsInstance(diag, dict)
        self.assertTrue(diag.get("code"))
        self.assertTrue(diag.get("message"))
        # Location is nested; the diagnostic itself carries no "line" key.
        self.assertGreaterEqual(diag["location"]["line"], 1)
        self.assertGreaterEqual(diag["location"]["column"], 1)
        return diag

    def parse_diag(self, body):
        return self.diagnostic(body, SyntaxError_)

    def test_unterminated_array_reports_p001(self):
        diag = self.parse_diag(
            "scene(map(0.5, [0, 1, [0, 10], clamp: true)).write(o0)\n")
        self.assertEqual("P001", diag["code"])
        self.assertIn("Expected ']'", diag["message"])

    def test_missing_comma_between_array_elements_reports_p001(self):
        diag = self.parse_diag("scene(map(0.5, [0 1], [0, 10])).write(o0)\n")
        self.assertEqual("P001", diag["code"])
        self.assertIn("Expected ']'", diag["message"])

    def test_semicolon_inside_array_reports_p001(self):
        self.assertEqual(
            "P001",
            self.parse_diag("scene(map(0.5, [0; 1], [0, 10])).write(o0)\n")["code"],
        )

    def test_leading_comma_in_array_reports_p001(self):
        diag = self.parse_diag("scene(map(0.5, [, 0, 1], [0, 10])).write(o0)\n")
        self.assertEqual("P001", diag["code"])
        self.assertIn("Unexpected token COMMA", diag["message"])

    def test_keyword_without_value_reports_p001(self):
        diag = self.parse_diag("scene(map(0.5, [0, 1], [0, 10], clamp:))\n")
        self.assertEqual("P001", diag["code"])
        self.assertIn("Expected expression after", diag["message"])

    def test_unclosed_signal_call_reports_p002(self):
        diag = self.parse_diag("scene(snoise(1.0, 2.0, 3.0, seed: 7\n")
        self.assertEqual("P002", diag["code"])
        self.assertIn("Expect ')'", diag["message"])

    def test_unclosed_array_runs_to_eof_as_p001_not_indexerror(self):
        diag = self.parse_diag("scene(map(0.5, [0, 1\n")
        self.assertEqual("P001", diag["code"])

    def test_exponent_notation_never_reaches_the_parser_as_one_number(self):
        diag = self.parse_diag("scene(snoise(1e0, 2.0, 3.0, seed: 7)).write(o0)\n")
        self.assertEqual("P002", diag["code"])

    def test_unterminated_block_comment_is_l003(self):
        diag = self.diagnostic(
            "scene(map(0.5, [0, 1], [0, 10] /* x)).write(o0)\n", lexer_SyntaxError_)
        self.assertEqual("L003", diag["code"])
        self.assertIn("Unterminated comment", diag["message"])

    def test_form_feed_is_not_whitespace_l001(self):
        diag = self.diagnostic(
            "scene(map(0.5,\x0c[0, 1], [0, 10])).write(o0)\n", lexer_SyntaxError_)
        self.assertEqual("L001", diag["code"])
        self.assertIn("Unexpected character", diag["message"])


class ValidatorTests(unittest.TestCase):
    """Unregistered ``scene``/``map``/``snoise`` are S001, never a crash."""

    def compile(self, body):
        return dsl_compile(PRELUDE + body)

    def codes(self, result):
        return [d["code"] for d in result.get("diagnostics", [])]

    def test_unknown_scene_is_s001_and_leaves_an_empty_chain(self):
        result = self.compile(MAP_SRC + "render(o0)\n")
        self.assertIn("S001", self.codes(result))
        self.assertEqual(1, len(result["plans"]))
        plan = result["plans"][0]
        # The whole statement is rejected, so nothing survives into the chain.
        self.assertEqual([], plan["chain"])
        self.assertEqual("o0", result["render"])
        self.assertIn("scene", [d["identifier"] for d in result["diagnostics"]])
        self.assertIn("Unknown effect: 'scene'",
                      [d["message"] for d in result["diagnostics"]])

    def test_both_signals_compile_to_two_rejected_plans_without_internal_errors(self):
        result = self.compile(MAP_SRC + SNOISE_SRC + "render(o0)\n")
        self.assertEqual(2, len(result["plans"]))
        self.assertEqual(["S001", "S005", "S001", "S005"], self.codes(result))
        self.assertNotIn("S002", self.codes(result))
        json.dumps(result)

    def test_canonical_program_round_trips_through_json(self):
        result = self.compile(MAP_SRC + "render(o0)\n")
        self.assertEqual(result, json.loads(json.dumps(result)))


if __name__ == "__main__":
    unittest.main()
