"""Braces as dict/object literals, and duplicate-key handling, in the 2.x DSL parser.

The reference front end (``reference/01-dsl-frontend.md``) pins the shape:

  * grammar §3 has no brace alternative in ``Primary`` / ``Additive`` /
    ``ArrayLiteral``; ``LBRACE`` only appears in ``Block``, ``SubchainCall`` and
    the ``part`` body. There is therefore no object/dict literal in the DSL:
    ``{}`` is never an expression, in any nesting depth;
  * lexer rule 14 emits bare ``{`` / ``}`` as ``LBRACE`` / ``RBRACE`` and never
    pairs them, so balance is the parser's job, and an unmatched brace must
    surface as a located ``P001``/``P002`` diagnostic rather than a crash;
  * §4.3 ``ArgList``/``KwargList`` accept a trailing comma before ``)``
    (rule 13), and reject a doubled comma on the offending comma;
  * the keyword map is a plain object in the reference
    (``obj[key] = parseArg()``), so a repeated keyword key is *not* a
    diagnostic: the last value wins and the key keeps its first position;
  * the one place the port does diagnose duplicates is the ``subchain``
    argument list (``P009``): a warning with the last value kept by default,
    and an error under ``subchainArguments='strict'``.

So the guarantees pinned here are:

  * empty brace pairs are rejected as expressions -- ``{}`` as an argument,
    after ``=``, inside an array, inside a call, doubled, and as a stray ``}``
    -- each with a deterministic ``P001`` diagnostic at the brace;
  * empty *blocks* (``part p {}``, ``if (1) {}``) are legal, while a bare brace
    block nested directly in a block is not, and a subchain body must be a
    non-empty ``.``-chain;
  * keyword trailing commas are accepted and lossless, including before a
    comment and across newlines, and a doubled comma fails on that comma;
  * a repeated keyword key silently keeps the last value in first-insertion
    position, with no ``diagnostic`` attached anywhere;
  * a repeated ``subchain`` key keeps the last value, records a located
    ``P009`` warning by default, and raises a located ``P009`` error when
    ``subchainArguments`` is ``strict``.

Stdlib ``unittest`` only; no Blender, no GL, no reference harness.
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "blender"))

from noisemaker_blender.compiler.lexer import lex              # noqa: E402
from noisemaker_blender.compiler.parser import parse          # noqa: E402
from noisemaker_blender.compiler.parser import parse_source   # noqa: E402

SyntaxError_ = SyntaxError


def prog(call):
    """A minimal well-formed program whose first chain element is ``call``."""
    return "search synth\n%s.write(o0)\nrender(o0)\n" % call


def parse_call(call):
    ast = parse(lex(prog(call)))
    return ast["plans"][0]["chain"][0]


def assert_located(test, call, code, line, column):
    """Parse ``prog(call)`` twice; both runs must raise the same diagnostic."""
    seen = []
    for _ in range(2):
        with test.assertRaises(SyntaxError_) as ctx:
            parse(lex(prog(call)))
        diagnostic = ctx.exception.diagnostic
        test.assertEqual(diagnostic["code"], code, call)
        test.assertEqual(
            {"line": diagnostic["location"]["line"], "column": diagnostic["location"]["column"]},
            {"line": line, "column": column},
            call,
        )
        seen.append((diagnostic["message"], diagnostic["location"]))
    test.assertEqual(seen[0], seen[1], "%s must fail the same way twice" % call)
    return seen[0][0]


class EmptyBraceIsNotAnObjectLiteralTests(unittest.TestCase):
    """``{}`` has no expression form, so it fails where a primary is expected."""

    def test_empty_braces_as_a_call_argument(self):
        message = assert_located(self, "vec3({})", "P001", 2, 6)
        self.assertIn("LBRACE", message)

    def test_empty_braces_inside_a_nested_call(self):
        assert_located(self, "vec3(perlin({}))", "P001", 2, 13)

    def test_bare_empty_braces_as_a_statement(self):
        with self.assertRaises(SyntaxError_) as ctx:
            parse(lex("search synth\n{}\n"))
        diagnostic = ctx.exception.diagnostic
        self.assertEqual(diagnostic["code"], "P001")
        self.assertEqual(diagnostic["location"], {"line": 2, "column": 1})

    def test_empty_braces_after_let_equals(self):
        with self.assertRaises(SyntaxError_) as ctx:
            parse(lex("search synth\nlet v = {}\n"))
        diagnostic = ctx.exception.diagnostic
        self.assertEqual(diagnostic["code"], "P001")
        self.assertEqual(diagnostic["location"], {"line": 2, "column": 9})
        self.assertIn("Expected expression", diagnostic["message"])

    def test_empty_braces_inside_an_array_literal(self):
        assert_located(self, "vec3([{}, {}])", "P001", 2, 7)

    def test_doubled_opening_brace(self):
        assert_located(self, "vec3({{}})", "P001", 2, 6)

    def test_stray_closing_brace(self):
        message = assert_located(self, "vec3(})", "P001", 2, 6)
        self.assertIn("RBRACE", message)

    def test_keyword_value_may_not_be_a_brace_pair(self):
        message = assert_located(self, "vec3(scale: {})", "P001", 2, 13)
        self.assertIn("Expected expression", message)

    def test_no_brace_literal_shape_ever_appears_in_the_ast(self):
        ast = parse(lex(prog("vec3([1, [2, 3]])")))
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
        self.assertTrue(seen, "AST walk found nothing")
        for unwanted in ("ObjectLiteral", "DictLiteral", "Object", "Dict"):
            self.assertNotIn(unwanted, seen)
        self.assertIn("ArrayLiteral", seen)


class BraceBlockTests(unittest.TestCase):
    """Braces that *are* legal: block bodies, and their nesting limits."""

    def test_empty_part_body(self):
        ast = parse(lex("search synth\npart p {}\nperlin().write(o0)\n"))
        self.assertEqual(ast["plans"][0]["chain"][0]["name"], "perlin")

    def test_empty_if_body(self):
        ast = parse(lex("search synth\nif (1) {}\nperlin().write(o0)\n"))
        self.assertEqual(len(ast["plans"]), 2)

    def test_brace_block_nested_directly_in_a_block_is_rejected(self):
        with self.assertRaises(SyntaxError_) as ctx:
            parse(lex("search synth\nif (1) { {} }\nperlin().write(o0)\n"))
        diagnostic = ctx.exception.diagnostic
        self.assertEqual(diagnostic["code"], "P001")
        self.assertEqual(diagnostic["location"], {"line": 2, "column": 10})

    def test_unclosed_block_body_consumes_to_end_of_input(self):
        # The block loop reads statements until RBRACE, so a missing closer
        # surfaces as an EOF-time "Expected identifier" at the line past the
        # last token -- located, deterministic, and never an IndexError.
        with self.assertRaises(SyntaxError_) as ctx:
            parse(lex("search synth\npart p {\nperlin().write(o0)\n"))
        diagnostic = ctx.exception.diagnostic
        self.assertEqual(diagnostic["code"], "P001")
        self.assertEqual(diagnostic["location"], {"line": 4, "column": 1})
        self.assertIn("Expected identifier", diagnostic["message"])

    def test_nested_block_statement_is_accepted(self):
        ast = parse(lex("search synth\nif (1) { if (1) {} }\nperlin().write(o0)\n"))
        self.assertEqual(len(ast["plans"]), 2)

    def test_subchain_body_must_be_a_dot_chain(self):
        with self.assertRaises(SyntaxError_) as ctx:
            parse(lex("search synth\nperlin().subchain() {}\n"))
        self.assertEqual(ctx.exception.diagnostic["code"], "P006")

    def test_chained_subchain_bodies_are_accepted(self):
        # A subchain body is a chain of calls, so nesting is expressed by
        # chaining another subchain after it, not by a brace inside the body.
        ast = parse(lex("search synth\n"
                        "perlin().subchain(name: 'a'){ .contrast() }"
                        ".subchain(name: 'b'){ .brightness(2) }\n"))
        chain = ast["plans"][0]["chain"]
        self.assertEqual([node["type"] for node in chain], ["Call", "Subchain", "Subchain"])
        self.assertEqual([node["name"] for node in chain[1:]], ["a", "b"])
        self.assertEqual(chain[2]["body"][0]["name"], "brightness")

    def test_brace_inside_a_subchain_body_is_rejected(self):
        with self.assertRaises(SyntaxError_) as ctx:
            parse(lex("search synth\nperlin().subchain(name: 'a') "
                      "{ .subchain(name: 'b') { .contrast() } }\n"))
        diagnostic = ctx.exception.diagnostic
        self.assertEqual(diagnostic["code"], "P001")
        self.assertEqual(diagnostic["location"], {"line": 2, "column": 33})


class KeywordTrailingCommaTests(unittest.TestCase):
    """Rule 13 applies inside parentheses, keyword list included."""

    def test_trailing_comma_keeps_every_key(self):
        self.assertEqual(sorted(parse_call("vec3(a: 1, b: 2,)")["kwargs"]), ["a", "b"])

    def test_trailing_comma_drops_nothing(self):
        plain = parse_call("vec3(a: 1, b: 2)")["kwargs"]
        trailing = parse_call("vec3(a: 1, b: 2,)")["kwargs"]
        self.assertEqual(sorted(plain), sorted(trailing))
        self.assertEqual(plain["a"], trailing["a"])

    def test_trailing_comma_after_space(self):
        self.assertEqual(sorted(parse_call("vec3(a: 1, )")["kwargs"]), ["a"])

    def test_trailing_comma_after_comment_and_newline(self):
        node = parse_call("vec3(a: 1, // note\n)")
        self.assertEqual(sorted(node["kwargs"]), ["a"])

    def test_trailing_comma_with_empty_array_value(self):
        node = parse_call("vec3(a: [],)")
        self.assertEqual(node["kwargs"]["a"]["elements"], [])

    def test_doubled_comma_is_rejected_on_the_comma(self):
        assert_located(self, "vec3(a: 1,,)", "P001", 2, 11)

    def test_missing_comma_between_keywords_is_rejected(self):
        assert_located(self, "vec3(a: 1 b: 2)", "P002", 2, 11)

    def test_empty_keyword_list_has_no_kwargs_key(self):
        # Only a call that actually saw a keyword gets a ``kwargs`` map.
        node = parse_call("vec3()")
        self.assertEqual(node["args"], [])
        self.assertNotIn("kwargs", node)


class DuplicateKeywordKeyTests(unittest.TestCase):
    """A repeated key is last-wins and silent -- plain object assignment."""

    def test_last_value_wins(self):
        node = parse_call("vec3(a: 1, a: 2)")
        self.assertEqual(node["kwargs"]["a"]["value"], 2)

    def test_duplicate_key_does_not_grow_the_map(self):
        node = parse_call("vec3(a: 1, a: 2, a: 3)")
        self.assertEqual(list(node["kwargs"]), ["a"])

    def test_key_keeps_its_first_position(self):
        node = parse_call("vec3(b: 1, a: 2, b: 3)")
        self.assertEqual(list(node["kwargs"]), ["b", "a"])
        self.assertEqual(node["kwargs"]["b"]["value"], 3)
        self.assertEqual(node["kwargs"]["a"]["value"], 2)

    def test_duplicate_key_is_not_a_syntax_error(self):
        node = parse_call("vec3(a: 1, a: 2)")
        self.assertEqual(node["type"], "Call")
        self.assertNotIn("diagnostic", node)
        self.assertFalse(getattr(node, "subchainArgumentDiagnostics", None))

    def test_duplicate_key_across_a_comment_and_newline(self):
        node = parse_call("vec3(a: 1, // note\na: 2)")
        self.assertEqual(node["kwargs"]["a"]["value"], 2)

    def test_duplicate_key_with_mixed_value_types(self):
        self.assertEqual(parse_call("vec3(a: [], a: 2)")["kwargs"]["a"]["value"], 2)
        self.assertEqual(
            parse_call("vec3(a: 2, a: [])")["kwargs"]["a"]["elements"], []
        )

    def test_duplicate_key_with_trailing_comma_still_last_wins(self):
        self.assertEqual(parse_call("vec3(a: 1, a: 2,)")["kwargs"]["a"]["value"], 2)

    def test_duplicate_key_value_loc_is_the_surviving_value(self):
        node = parse_call("vec3(a: 1, a: 22)")
        self.assertEqual(node["kwargs"]["a"]["loc"], {"line": 2, "col": 15})


class DuplicateSubchainKeyTests(unittest.TestCase):
    """The subchain argument list is the one place duplicates are diagnosed."""

    SOURCE = ("search synth\nperlin().subchain(name: 'a', name: 'b') "
              "{ .contrast() }\n")

    def test_default_is_a_warning_and_last_value_wins(self):
        ast = parse_source(self.SOURCE)
        subchain = ast["plans"][0]["chain"][1]
        self.assertEqual(subchain["name"], "b")
        self.assertEqual(type(subchain).__name__, "AstNode")
        diagnostics = getattr(subchain, "subchainArgumentDiagnostics")
        self.assertEqual(len(diagnostics), 1)
        diagnostic = diagnostics[0]
        self.assertEqual(diagnostic["code"], "P009")
        self.assertEqual(diagnostic["severity"], "warning")
        self.assertEqual(diagnostic["location"], {"line": 2, "column": 30})
        self.assertIn("Duplicate subchain argument 'name'", diagnostic["message"])
        self.assertIn("The last value wins", diagnostic["message"])

    def test_strict_mode_raises_the_same_diagnostic_as_an_error(self):
        with self.assertRaises(SyntaxError_) as ctx:
            parse_source(self.SOURCE, options={"subchainArguments": "strict"})
        diagnostic = ctx.exception.diagnostic
        self.assertEqual(diagnostic["code"], "P009")
        self.assertEqual(diagnostic["severity"], "error")
        self.assertEqual(diagnostic["location"], {"line": 2, "column": 30})

    def test_strict_repeat_is_deterministic(self):
        seen = []
        for _ in range(2):
            with self.assertRaises(SyntaxError_) as ctx:
                parse_source(self.SOURCE, options={"subchainArguments": "strict"})
            seen.append((ctx.exception.diagnostic["message"],
                         ctx.exception.diagnostic["location"]))
        self.assertEqual(seen[0], seen[1])

    def test_distinct_keys_raise_nothing(self):
        ast = parse_source("search synth\nperlin().subchain(name: 'a', id: 'x') "
                           "{ .contrast() }\n")
        subchain = ast["plans"][0]["chain"][1]
        self.assertEqual(subchain["name"], "a")
        self.assertEqual(subchain["id"], "x")
        self.assertIsNone(getattr(subchain, "subchainArgumentDiagnostics", None))


if __name__ == "__main__":
    unittest.main()
