#!/usr/bin/env python3
"""Control-flow parity for the ported 2.x DSL parser.

Canonical contract (noisemaker 2.x ``shaders/src/lang/parser.js``
``parseStatement`` / ``parseBlock``, mirrored by ``reference/01-dsl-frontend.md``
sec. 3.3 and ``blender/noisemaker_blender/compiler/parser.py``):

* ``if``/``elif``/``else`` is ``'if' '(' Additive ')' Block``, then zero or more
  ``'elif' ...`` blocks, then an optional ``else`` block.  Comments are trivia
  before ``(``, around the condition, before ``)``, between ``)`` and the ``{``
  that opens a branch, and between a closing ``}`` and a following
  ``elif``/``else``.  A comment before the opening ``{`` attaches to the
  branch's first statement, like a comment just inside the brace.
* Inside a block ``break``, ``continue``, bare ``return`` and ``return <expr>``
  all parse; ``return`` takes its value only when the next token starts an
  expression.
* Diagnostics: ``if`` without ``(``, a standalone ``elif``, and an unclosed
  ``{`` are P001.
* ``let`` requires IDENT, ``=`` and a value that starts an expression.  Unlike
  the ``if`` sites, a comment is *not* skipped after ``let`` or before ``=``.
* A ``search`` after any statement is P004 at that ``search`` token.

Stdlib ``unittest`` only -- no Blender, no pytest, no reference checkout.
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "blender"))

from noisemaker_blender.compiler.parser import SyntaxError_ as ParseError  # noqa: E402
from noisemaker_blender.compiler.parser import parse_source               # noqa: E402

PREAMBLE = "search synth\n"


def diagnostic_for(source):
    """Return the parser diagnostic raised for ``source``; a crash propagates."""
    with unittest.TestCase().assertRaises(ParseError) as ctx:
        parse_source(source)
    diag = ctx.exception.diagnostic
    assert diag is not None, "diagnostic must be populated"
    return diag


def plans(source):
    return parse_source(PREAMBLE + source + "\n")["plans"]


def first_if(source):
    program = plans(source)
    assert len(program) == 1, program
    assert program[0]["type"] == "IfStmt", program[0]
    return program[0]


def writes(statements):
    """Output surfaces written by each statement in a block, in order."""
    return [stmt["write"]["name"] for stmt in statements if stmt.get("write")]


class IfElifElseTests(unittest.TestCase):
    def test_if_elif_else_parses_with_comments_between_branches(self):
        node = first_if(
            "if (1) { noise().write(o0) } /*c1*/ elif (0) "
            "{ solid().write(o0) } /*c2*/ else { noise().write(o0) }")
        self.assertEqual(["o0"], writes(node["then"]))
        self.assertEqual(1, len(node["elif"]))
        self.assertEqual(0, node["elif"][0]["condition"]["value"])
        self.assertEqual(["o0"], writes(node["elif"][0]["then"]))
        self.assertEqual(["o0"], writes(node["else"]))

    def test_comments_around_parens_and_condition(self):
        node = first_if("if /*a*/ ( /*b*/ 1 /*c*/ ) { noise().write(o0) }")
        self.assertEqual(1, node["condition"]["value"])
        self.assertEqual([], node["elif"])
        self.assertIsNone(node["else"])

    def test_comments_inside_elif_and_else_clauses(self):
        node = first_if(
            "if (0) { noise().write(o0) } elif /*a*/ ( /*b*/ 1 /*c*/ ) "
            "{ noise().write(o1) } /*d*/ else { noise().write(o2) }")
        self.assertEqual(1, len(node["elif"]))
        self.assertEqual(1, node["elif"][0]["condition"]["value"])
        self.assertEqual(["o1"], writes(node["elif"][0]["then"]))
        self.assertEqual(["o2"], writes(node["else"]))

    def test_else_without_elif_after_comment(self):
        node = first_if("if (0) { noise().write(o0) } /*c*/ else { noise().write(o1) }")
        self.assertEqual([], node["elif"])
        self.assertEqual(["o1"], writes(node["else"]))

    def test_comment_after_last_branch_still_leads_the_next_statement(self):
        program = plans(
            "if (1) { noise().write(o0) } /*c*/\nnoise().write(o1)")
        self.assertEqual(2, len(program))
        self.assertIsNone(program[0].get("leadingComments"))
        self.assertEqual(["/*c*/"], program[1]["leadingComments"])
        self.assertEqual(["o1"], writes(program[1:]))

    def test_comment_before_block_brace_attaches_to_first_statement(self):
        # A comment between ')' and the branch '{' is trivia, not a token the
        # brace is required at: the block opens and the comment joins the
        # branch's first statement, the same as a comment just inside '{'.
        node = first_if("if (1) /*c*/ { noise().write(o0) }")
        self.assertEqual(["/*c*/"], node["then"][0]["leadingComments"])
        self.assertEqual(["o0"], writes(node["then"]))
        self.assertEqual([], node["elif"])
        self.assertIsNone(node["else"])

    def test_comments_before_each_branch_brace_lead_their_first_statement(self):
        node = first_if(
            "if (1) /*a*/ { break } elif (0) /*b*/ { continue } "
            "else /*c*/ { return }")
        self.assertEqual(["Break"], [stmt["type"] for stmt in node["then"]])
        self.assertEqual(["/*a*/"], node["then"][0]["leadingComments"])
        self.assertEqual(1, len(node["elif"]))
        self.assertEqual(["Continue"], [stmt["type"] for stmt in node["elif"][0]["then"]])
        self.assertEqual(["/*b*/"], node["elif"][0]["then"][0]["leadingComments"])
        self.assertEqual(["Return"], [stmt["type"] for stmt in node["else"]])
        self.assertEqual(["/*c*/"], node["else"][0]["leadingComments"])

    def test_line_comments_before_branch_braces_lead_their_first_statement(self):
        node = first_if(
            "if (1) //a\n{ break } elif (0) //b\n{ continue } else //c\n{ return }")
        self.assertEqual(["//a"], node["then"][0]["leadingComments"])
        self.assertEqual(["//b"], node["elif"][0]["then"][0]["leadingComments"])
        self.assertEqual(["//c"], node["else"][0]["leadingComments"])

    def test_comment_before_brace_still_fails_when_brace_is_missing(self):
        # The true missing-brace case is unaffected: with a comment the brace is
        # expected after it, so the diagnostic lands on the statement that
        # follows (2:14); without a comment it lands on that statement too (2:8).
        for source, column in (("if (1) break\n", 8), ("if (1) /*a*/ break\n", 14)):
            with self.subTest(source=source):
                diag = diagnostic_for(PREAMBLE + source)
                self.assertEqual("P001", diag["code"])
                self.assertIn("Expect '{'", diag["message"])
                self.assertEqual(
                    (2, column),
                    (diag["location"]["line"], diag["location"]["column"]))


class BlockControlTests(unittest.TestCase):
    def test_break_continue_bare_and_valued_return(self):
        body = first_if(
            "if (1) { break; continue; return; return 42 }")["then"]
        self.assertEqual(
            ["Break", "Continue", "Return", "Return"],
            [stmt["type"] for stmt in body])
        self.assertNotIn("value", body[2])
        self.assertEqual(42, body[3]["value"]["value"])

    def test_return_value_requires_an_expression_start(self):
        # A following statement keyword ends the bare return instead of
        # becoming its value.
        body = first_if("if (1) { return; noise().write(o0) }")["then"]
        self.assertEqual(["Return", None], [stmt.get("type") for stmt in body])
        self.assertEqual(["o0"], writes(body[1:]))
        self.assertNotIn("value", body[0])

    def test_nested_if_keeps_its_own_branches(self):
        node = first_if("if (1) { if (0) { break } }")
        inner = node["then"][0]
        self.assertEqual("IfStmt", inner["type"])
        self.assertEqual(["Break"], [stmt["type"] for stmt in inner["then"]])


class ControlFlowDiagnosticTests(unittest.TestCase):
    def test_missing_open_paren_points_at_the_condition(self):
        diag = diagnostic_for(PREAMBLE + "if 1 { noise().write(o0) }\n")
        self.assertEqual("P001", diag["code"])
        self.assertEqual((2, 4), (diag["location"]["line"], diag["location"]["column"]))
        self.assertIn("Expect '('", diag["message"])

    def test_standalone_elif_points_at_the_keyword(self):
        diag = diagnostic_for(PREAMBLE + "elif (1) { noise().write(o0) }\n")
        self.assertEqual("P001", diag["code"])
        self.assertEqual((2, 1), (diag["location"]["line"], diag["location"]["column"]))

    def test_standalone_elif_after_a_statement_is_still_p001(self):
        diag = diagnostic_for(
            PREAMBLE + "noise().write(o0)\nelif (1) { noise().write(o1) }\n")
        self.assertEqual("P001", diag["code"])
        self.assertEqual((3, 1), (diag["location"]["line"], diag["location"]["column"]))

    def test_unclosed_block_fails_at_eof(self):
        diag = diagnostic_for(PREAMBLE + "if (1) { noise().write(o0)\n")
        self.assertEqual("P001", diag["code"])
        self.assertEqual(3, diag["location"]["line"])


class LetBindingTests(unittest.TestCase):
    def _vars(self, source):
        return parse_source(PREAMBLE + source + "\n").get("vars", [])

    def test_let_with_expression_binds_a_name(self):
        variables = self._vars("let x = 1 + 2\nrender(o0)\n")
        self.assertEqual(1, len(variables))
        self.assertEqual("x", variables[0]["name"])
        # Numeric literals fold at parse time (reference sec. 4.4).
        self.assertEqual(3, variables[0]["expr"]["value"])

    def test_let_with_missing_rhs_fails_on_the_next_line(self):
        diag = diagnostic_for(PREAMBLE + "let x = \nrender(o0)\n")
        self.assertEqual("P001", diag["code"])
        self.assertIn("Expected expression after '='", diag["message"])
        self.assertEqual(3, diag["location"]["line"])

    def test_comments_inside_let_are_not_skipped(self):
        self.assertEqual(1, len(self._vars("let x = 1\n")))
        for source in ("let /*c*/ x = 1\n", "let x /*c*/ = 1\n"):
            with self.subTest(source=source):
                diag = diagnostic_for(PREAMBLE + source)
                self.assertEqual("P001", diag["code"])
                self.assertEqual(2, diag["location"]["line"])


class MidProgramSearchTests(unittest.TestCase):
    def test_search_after_a_statement_is_p004_at_that_token(self):
        diag = diagnostic_for(
            PREAMBLE + "noise().write(o0)\nsearch filter\nrender(o0)\n")
        self.assertEqual("P004", diag["code"])
        self.assertEqual((3, 1), (diag["location"]["line"], diag["location"]["column"]))
        self.assertIn("must appear before other statements", diag["message"])

    def test_search_only_at_the_start_parses(self):
        program = parse_source(
            "search synth\nnoise().write(o0)\nrender(o0)\n")
        self.assertEqual(["synth"], program["namespace"]["searchOrder"])
        self.assertEqual(1, len(program["plans"]))


if __name__ == "__main__":
    unittest.main()
