"""Object literals in the 2.x DSL parser: property maps, trailing commas,
duplicate keys, prototype-safe key names and P001/P002 property diagnostics.

Upstream noisemaker 2.x (``shaders/src/lang/parser.js``, ``parsePrimary``) has an
``LBRACE`` alternative building object literals: ``{}``, ``IDENT : <expr>``
properties, nested objects, an optional trailing comma, and duplicate keys as
plain ``obj[key] = value`` so the last value wins without a diagnostic.

This branch does not accept a brace in primary position. ``reference/01-dsl-frontend.md``
§4.5 lists ``parsePrimary``'s alternatives as NUMBER | STRING | HEX | LBRACKET |
FUNC | TRUE/FALSE | IDENT | refs | LPAREN, with ``LBRACE`` only in
``parseBlock``/``subchain``; ``default`` throws ``Unexpected token T``.
``tools/stable-reference.mjs`` deletes the ``case 'LBRACE':`` block and drops
``'LBRACE'`` from the primary token set before parity data is generated. So the
object-literal *shape* available here is the call keyword map
``f(IDENT : <expr>, ...)``, produced upstream by the same ``obj[key] = value``.

Pinned with stdlib ``unittest`` only (no Blender, no pytest, no reference
checkout):

1. brace literals are rejected at every primary position and nesting depth with
   a located ``P001`` -- never ``IndexError``/``KeyError``;
2. the keyword map behaves like the upstream object literal: single/multi
   properties, nested objects, arithmetic/array/string values, an optional
   trailing comma, last-value-wins duplicates, and safe dunder keys;
3. property-name and property-value syntax errors surface as located
   ``P001``/``P002`` diagnostics.

Every asserted code/line/column was transcribed from live parser output.
``tests/test_dsl_nested_dicts_2x.py`` covers brace *blocks*, empty-brace
rejection sites and the ``P009`` subchain duplicate rule; this module covers the
object-literal surface and the full property-name diagnostic matrix.
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "blender"))

from noisemaker_blender.compiler.compile import compile as dsl_compile  # noqa: E402
from noisemaker_blender.compiler.lexer import lex                       # noqa: E402
from noisemaker_blender.compiler.parser import parse                    # noqa: E402
from noisemaker_blender.compiler.parser import parse_source             # noqa: E402

SyntaxError_ = SyntaxError


def prog(call):
    """A minimal well-formed program whose first chain element is ``call``."""
    return "search synth\n%s.write(o0)\nrender(o0)\n" % call


def call_node(call):
    return parse(lex(prog(call)))["plans"][0]["chain"][0]


def kwargs_of(call):
    return call_node(call)["kwargs"]


ENTRY_POINTS = (
    ("parse", lambda src: parse(lex(src))),
    ("parse_source", parse_source),
    ("compile", dsl_compile),
)


class DiagnosticMixin(object):
    def assert_located(self, call, code, line, column, contains):
        """All three entry points fail the same way on ``prog(call)``."""
        for name, entry_point in ENTRY_POINTS:
            with self.subTest(entry_point=name):
                with self.assertRaises(SyntaxError_) as ctx:
                    entry_point(prog(call))
                diagnostic = ctx.exception.diagnostic
                self.assertEqual(diagnostic["code"], code, "%s: %s" % (name, call))
                self.assertEqual(diagnostic["stage"], "parser")
                self.assertEqual(diagnostic["severity"], "error")
                self.assertEqual(
                    (diagnostic["location"]["line"],
                     diagnostic["location"]["column"]),
                    (line, column),
                    "%s: %s" % (name, call),
                )
                self.assertIn(contains, diagnostic["message"])
                self.assertEqual(diagnostic["message"], str(ctx.exception))


class BraceLiteralIsNotAnExpressionTests(DiagnosticMixin, unittest.TestCase):
    """``{`` has no primary form on this front end (module docstring)."""

    def test_empty_brace_argument(self):
        self.assert_located("vec3({})", "P001", 2, 6, "LBRACE")

    def test_single_property_brace_argument(self):
        self.assert_located("vec3({a: 1})", "P001", 2, 6, "LBRACE")

    def test_brace_argument_with_arithmetic_value(self):
        self.assert_located("vec3({a: 1+2})", "P001", 2, 6, "LBRACE")

    def test_brace_argument_with_array_value(self):
        self.assert_located("vec3({a: [1, 2]})", "P001", 2, 6, "LBRACE")

    def test_brace_argument_with_string_value(self):
        self.assert_located('vec3({a: "s"})', "P001", 2, 6, "LBRACE")

    def test_nested_brace_argument_reports_the_outer_brace(self):
        self.assert_located("vec3({a: {b: {c: 1}}})", "P001", 2, 6, "LBRACE")

    def test_brace_holding_an_array_of_braces(self):
        self.assert_located("vec3({a: [1, {b: 2}]})", "P001", 2, 6, "LBRACE")

    def test_brace_inside_an_array_literal(self):
        self.assert_located("vec3([{a: 1}])", "P001", 2, 7, "LBRACE")

    def test_brace_inside_a_doubly_nested_array(self):
        self.assert_located("vec3([[{a: 1}]])", "P001", 2, 8, "LBRACE")

    def test_brace_inside_a_nested_call(self):
        self.assert_located("vec3(perlin({a: 1}))", "P001", 2, 13, "LBRACE")

    def test_unclosed_brace_argument_is_not_an_index_error(self):
        for call in ("vec3({a", "vec3({a: 1", "vec3({a: 1,"):
            with self.subTest(call=call):
                self.assert_located(call, "P001", 2, 6, "LBRACE")

    def test_unbalanced_brace_run_reports_the_first_brace(self):
        for call in ("vec3({{)", "vec3({}})", "vec3({)"):
            with self.subTest(call=call):
                self.assert_located(call, "P001", 2, 6, "LBRACE")

    def test_brace_as_a_keyword_value(self):
        self.assert_located("vec3(a: {})", "P001", 2, 9, "Expected expression")

    def test_brace_as_a_later_keyword_value(self):
        self.assert_located("vec3(a: 1, b: {c: 2})", "P001", 2, 15, "Expected expression")

    def test_brace_value_wins_over_the_duplicate_key(self):
        # The bad value is diagnosed, not silently overwritten by a later key.
        self.assert_located("vec3(a: {}, a: 1)", "P001", 2, 9, "Expected expression")

    def test_brace_after_let_equals(self):
        with self.assertRaises(SyntaxError_) as ctx:
            parse(lex("search synth\nlet v = {a: {b: 1}}\nvec3(v).write(o0)\n"))
        diagnostic = ctx.exception.diagnostic
        self.assertEqual(diagnostic["code"], "P001")
        self.assertEqual(diagnostic["location"], {"line": 2, "column": 9})
        self.assertIn("Expected expression", diagnostic["message"])

    def test_brace_in_an_if_condition(self):
        with self.assertRaises(SyntaxError_) as ctx:
            parse(lex("search synth\nif ({a: 1}) { vec3(1).write(o0) }\n"))
        diagnostic = ctx.exception.diagnostic
        self.assertEqual(diagnostic["code"], "P001")
        self.assertEqual(diagnostic["location"], {"line": 2, "column": 5})

    def test_no_object_literal_node_reaches_the_ast(self):
        ast = parse(lex(prog("vec3(a: [1, [2, 3]], b: 4)")))
        seen = []

        def walk(node):
            if isinstance(node, dict):
                seen.append(node.get("type"))
                for value in node.values():
                    walk(value)
            elif isinstance(node, list):
                for value in node:
                    walk(value)

        walk(ast)
        self.assertIn("ArrayLiteral", seen)
        for unwanted in ("ObjectLiteral", "DictLiteral", "Object", "Dict"):
            self.assertNotIn(unwanted, seen)


class KeywordMapObjectLiteralTests(unittest.TestCase):
    """The ``IDENT : <expr>`` keyword map is the object-literal container."""

    def test_empty_object_has_no_properties(self):
        node = call_node("vec3()")
        self.assertEqual(node["args"], [])
        self.assertNotIn("kwargs", node)

    def test_single_property(self):
        self.assertEqual(list(kwargs_of("vec3(a: 1)")), ["a"])

    def test_properties_keep_source_order(self):
        kwargs = kwargs_of("vec3(a: 1, b: 2, c: 3)")
        self.assertEqual(list(kwargs), ["a", "b", "c"])
        self.assertEqual([kwargs[k]["value"] for k in kwargs], [1, 2, 3])

    def test_nested_object_is_a_nested_call_map(self):
        inner = kwargs_of("vec3(a: perlin(b: 1, c: 2))")["a"]
        self.assertEqual(inner["type"], "Call")
        self.assertEqual(list(inner["kwargs"]), ["b", "c"])
        self.assertEqual(inner["kwargs"]["c"]["value"], 2)

    def test_nested_object_three_levels_deep(self):
        outer = kwargs_of("vec3(a: perlin(b: vec3(c: 3)))")
        middle = outer["a"]["kwargs"]["b"]
        self.assertEqual(middle["kwargs"]["c"]["value"], 3)

    def test_arithmetic_value_folds_left_to_right(self):
        self.assertEqual(kwargs_of("vec3(a: 1+2*3-4/2)")["a"]["value"], 5)

    def test_grouped_arithmetic_value_folds(self):
        self.assertEqual(kwargs_of("vec3(a: (1+2)*3)")["a"]["value"], 9)

    def test_negative_value(self):
        self.assertEqual(kwargs_of("vec3(a: -1)")["a"]["value"], -1)

    def test_string_value_keeps_the_raw_lexeme(self):
        self.assertEqual(kwargs_of('vec3(a: "s\\n")')["a"]["value"], "s\\n")

    def test_array_value_keeps_nesting(self):
        elements = kwargs_of("vec3(a: [1, [2, 3]])")["a"]["elements"]
        self.assertEqual(elements[0]["value"], 1)
        self.assertEqual([n["value"] for n in elements[1]["elements"]], [2, 3])

    def test_empty_array_value(self):
        self.assertEqual(kwargs_of("vec3(a: [])")["a"]["elements"], [])

    def test_math_pi_value(self):
        self.assertAlmostEqual(kwargs_of("vec3(a: Math.PI)")["a"]["value"],
                               3.141592653589793, places=12)

    def test_dotted_member_value(self):
        node = kwargs_of("vec3(a: oscKind.sine)")["a"]
        self.assertEqual(node["type"], "Member")
        self.assertEqual(node["path"], ["oscKind", "sine"])

    def test_identifier_value_stays_a_reference(self):
        node = kwargs_of("vec3(a: seed)")["a"]
        self.assertEqual((node["type"], node["name"]), ("Ident", "seed"))

    def test_property_values_carry_their_own_locations(self):
        kwargs = kwargs_of("vec3(a: 1, b: 22)")
        self.assertEqual(kwargs["a"]["loc"], {"line": 2, "col": 9})
        self.assertEqual(kwargs["b"]["loc"], {"line": 2, "col": 15})

    def test_map_survives_parse_source(self):
        node = parse_source(prog("vec3(a: 1, b: [2])"))["plans"][0]["chain"][0]
        self.assertEqual(sorted(node["kwargs"]), ["a", "b"])


class TrailingCommaTests(unittest.TestCase):
    """One optional comma before ``)`` is accepted and drops nothing."""

    def test_trailing_comma_keeps_every_key(self):
        self.assertEqual(list(kwargs_of("vec3(a: 1, b: 2,)")), ["a", "b"])

    def test_trailing_comma_matches_the_comma_free_map(self):
        plain = kwargs_of("vec3(a: 1, b: 2)")
        trailing = kwargs_of("vec3(a: 1, b: 2,)")
        self.assertEqual(sorted(plain), sorted(trailing))
        for key in plain:
            self.assertEqual(plain[key], trailing[key])

    def test_trailing_comma_after_space(self):
        self.assertEqual(list(kwargs_of("vec3(a: 1, )")), ["a"])

    def test_trailing_comma_after_line_comment(self):
        self.assertEqual(list(kwargs_of("vec3(a: 1, // note\n)")), ["a"])

    def test_trailing_comma_after_nested_object_value(self):
        self.assertEqual(list(kwargs_of("vec3(a: perlin(b: 1),)")), ["a"])

    def test_trailing_comma_after_array_value(self):
        elements = kwargs_of("vec3(a: [1, 2, ],)")["a"]["elements"]
        self.assertEqual([n["value"] for n in elements], [1, 2])

    def test_doubled_comma_is_a_located_p001(self):
        for name, entry_point in ENTRY_POINTS:
            with self.subTest(entry_point=name):
                with self.assertRaises(SyntaxError_) as ctx:
                    entry_point(prog("vec3(a: 1,,)"))
                diagnostic = ctx.exception.diagnostic
                self.assertEqual(diagnostic["code"], "P001")
                self.assertEqual(diagnostic["location"], {"line": 2, "column": 11})
                self.assertIn("COMMA", diagnostic["message"])


class DuplicateKeyTests(unittest.TestCase):
    """``obj[key] = value``: last value wins silently, key keeps first slot."""

    def test_last_value_wins(self):
        self.assertEqual(kwargs_of("vec3(a: 1, a: 2)")["a"]["value"], 2)

    def test_map_does_not_grow(self):
        self.assertEqual(list(kwargs_of("vec3(a: 1, a: 2, a: 3)")), ["a"])

    def test_key_keeps_first_position(self):
        kwargs = kwargs_of("vec3(b: 1, a: 2, b: 3)")
        self.assertEqual(list(kwargs), ["b", "a"])
        self.assertEqual((kwargs["b"]["value"], kwargs["a"]["value"]), (3, 2))

    def test_survivor_carries_the_last_location(self):
        self.assertEqual(kwargs_of("vec3(a: 1, a: 22)")["a"]["loc"],
                         {"line": 2, "col": 15})

    def test_duplicate_across_newline(self):
        self.assertEqual(kwargs_of("vec3(a: 1,\n a: 2)")["a"]["value"], 2)

    def test_duplicate_with_trailing_comma(self):
        self.assertEqual(kwargs_of("vec3(a: 1, a: 2,)")["a"]["value"], 2)

    def test_duplicate_value_type_may_change(self):
        self.assertEqual(kwargs_of("vec3(a: [], a: 2)")["a"]["value"], 2)
        self.assertEqual(kwargs_of("vec3(a: 2, a: [])")["a"]["elements"], [])

    def test_duplicate_of_a_private_key_is_also_last_wins(self):
        self.assertEqual(kwargs_of("vec3(_id: 1, _id: 2)")["_id"]["value"], 2)

    def test_duplicate_is_not_a_diagnostic(self):
        node = call_node("vec3(a: 1, a: 2)")
        self.assertEqual(node["type"], "Call")
        self.assertNotIn("diagnostic", node)

    def test_compile_resolves_a_duplicate_key_to_its_last_value(self):
        result = dsl_compile(prog("perlin(seed: 1, seed: 2)"))
        self.assertEqual(result.get("diagnostics"), [])
        self.assertEqual(result["plans"][0]["chain"][0]["args"]["seed"], 2)

    def test_compile_resolves_a_duplicate_key_with_trailing_comma(self):
        result = dsl_compile(prog("perlin(seed: 1, seed: 9,)"))
        self.assertEqual(result.get("diagnostics"), [])
        self.assertEqual(result["plans"][0]["chain"][0]["args"]["seed"], 9)


class PrototypeKeySafetyTests(unittest.TestCase):
    """``__proto__`` and friends stay ordinary own keys of the map."""

    SAFE_KEYS = ("__proto__", "constructor", "toString", "valueOf", "hasOwnProperty")

    def test_dunder_keys_are_plain_own_properties(self):
        source = "vec3(%s)" % ", ".join("%s: %d" % (k, i)
                                        for i, k in enumerate(self.SAFE_KEYS))
        kwargs = kwargs_of(source)
        self.assertIs(type(kwargs), dict)
        self.assertEqual(sorted(kwargs), sorted(self.SAFE_KEYS))
        for i, key in enumerate(self.SAFE_KEYS):
            with self.subTest(key=key):
                self.assertEqual(kwargs[key]["type"], "Number")
                self.assertEqual(kwargs[key]["value"], i)

    def test_proto_key_holds_its_value_not_the_prototype(self):
        self.assertEqual(kwargs_of("vec3(__proto__: 7)")["__proto__"]["value"], 7)

    def test_proto_key_with_array_value(self):
        elements = kwargs_of("vec3(__proto__: [1])")["__proto__"]["elements"]
        self.assertEqual([n["value"] for n in elements], [1])

    def test_duplicate_proto_key_is_last_value_wins(self):
        kwargs = kwargs_of("vec3(__proto__: 1, __proto__: 3)")
        self.assertEqual(list(kwargs), ["__proto__"])
        self.assertEqual(kwargs["__proto__"]["value"], 3)

    def test_proto_key_does_not_shadow_a_sibling(self):
        kwargs = kwargs_of("vec3(__proto__: 1, constructor: 2)")
        self.assertEqual(kwargs["__proto__"]["value"], 1)
        self.assertEqual(kwargs["constructor"]["value"], 2)


class PropertyNameDiagnosticTests(DiagnosticMixin, unittest.TestCase):
    """A non-``IDENT`` name or a missing ``:`` is located, never a crash."""

    def test_number_name_reports_p002_on_the_leftover_colon(self):
        # Positional mode is entered first, so ':' fails the closing ')'.
        self.assert_located("vec3(1: 2)", "P002", 2, 7, "Expect ')'")

    def test_string_name_reports_p002(self):
        self.assert_located('vec3("k": 1)', "P002", 2, 9, "Expect ')'")

    def test_array_name_reports_p002(self):
        self.assert_located("vec3([1]: 2)", "P002", 2, 9, "Expect ')'")

    def test_boolean_name_reports_p002(self):
        self.assert_located("vec3(true: 1)", "P002", 2, 10, "Expect ')'")

    def test_numeric_name_after_a_keyword_reports_p002(self):
        self.assert_located("vec3(a: 1, 2: 3)", "P002", 2, 13, "Expect ')'")

    def test_reserved_word_name_reports_p001(self):
        self.assert_located("vec3(if: 1)", "P001", 2, 6, "IF")

    def test_missing_colon_reports_on_the_following_token(self):
        self.assert_located("vec3(a 1)", "P002", 2, 8, "Expect ')'")

    def test_missing_colon_before_a_string_reports_p002(self):
        self.assert_located('vec3(a "x")', "P002", 2, 8, "Expect ')'")

    def test_missing_comma_between_properties_reports_p002(self):
        self.assert_located("vec3(a: 1 b: 2)", "P002", 2, 11, "Expect ')'")

    def test_missing_value_reports_p001_expected_expression(self):
        self.assert_located("vec3(a: )", "P001", 2, 9, "Expected expression")

    def test_missing_value_at_end_of_input_reports_p002(self):
        self.assert_located("vec3(a: 1", "P002", 2, 10, "Expect ')'")


class NoCrashLeakTests(unittest.TestCase):
    REJECTED = (
        "vec3({})", "vec3({a: 1})", "vec3({a: {b: 1}})", "vec3({a: 1",
        "vec3(a: {})", "vec3(a: {b: 1})", "vec3([{a: 1}])", "vec3({{)",
        "vec3(a: 1,,)", "vec3(1: 2)", "vec3(a 1)", "vec3(a: )",
        "vec3(if: 1)", 'vec3("k": 1)', "vec3(a: 1 b: 2)",
    )

    def test_only_located_parser_diagnostics_escape(self):
        for call in self.REJECTED:
            with self.subTest(call=call):
                with self.assertRaises(SyntaxError_) as ctx:
                    parse(lex(prog(call)))
                diagnostic = ctx.exception.diagnostic
                self.assertIn(diagnostic["code"], ("P001", "P002"))
                self.assertEqual(diagnostic["stage"], "parser")
                self.assertIsNotNone(diagnostic["location"])
                self.assertTrue(diagnostic["message"])

    def test_repeated_parses_fail_identically(self):
        for call in self.REJECTED:
            with self.subTest(call=call):
                seen = []
                for _ in range(2):
                    with self.assertRaises(SyntaxError_) as ctx:
                        parse(lex(prog(call)))
                    diagnostic = ctx.exception.diagnostic
                    seen.append((diagnostic["code"], diagnostic["location"],
                                 str(ctx.exception)))
                self.assertEqual(seen[0], seen[1])


if __name__ == "__main__":
    unittest.main()
