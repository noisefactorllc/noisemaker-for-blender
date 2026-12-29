"""``subchain(...)`` arguments, body dot-prefix and P006/P008/P009/P010 diagnostics (2.x).

Canonical contract (``reference/01-dsl-frontend.md`` §7.4, grammar §3 ``SubchainCall``):

  * ``subchain("name") { .effect() }`` is the positional spelling; the positional
    argument is a bare STRING with NO trailing comma (``subchain("n",)`` is a
    ``P002`` "Expect ')' after subchain arguments" at the ``)`` position);
  * ``subchain(name: "n", id: "i") { .a() .b() }`` is the keyword spelling and
    DOES accept a trailing comma before ``)``;
  * comments are trivia, so they may sit around ``:``, ``,``, ``)`` and between
    body elements without changing the AST or the lowered plan;
  * ``.subchain(...) { ... }`` is an ordinary chain element, so it can be
    followed by more chain elements;
  * ``P006`` is the hard error for a non-string argument value, an empty body
    (comments only count as empty), a body element without its leading ``.``,
    and an unclosed ``{`` at EOF;
  * ``P001`` is the missing OPENING ``{``; ``P002`` is the unclosed ``(``;
  * ``P008`` (unknown key, discarded), ``P009`` (duplicate key, last value wins)
    and ``P010`` (missing comma between keyword arguments) are recoverable
    warnings carrying a located diagnostic.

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

PRELUDE = "search synth, filter\n"


def program(call):
    return PRELUDE + "read(o0)." + call + ".write(o1)\nrender(o1)\n"


def subchain_of(call):
    ast = parse(lex(program(call)))
    return [node for node in ast["plans"][0]["chain"] if node.get("type") == "Subchain"][0]


def parse_error(source):
    try:
        parse(lex(source))
    except SyntaxError as exc:
        return exc
    raise AssertionError("expected a SyntaxError for %r" % (source,))


def diagnostic_codes(source):
    return [d["code"] for d in dsl_compile(source).get("diagnostics", [])]


class ArgumentSpellingTests(unittest.TestCase):
    """Positional, keyword, empty and comment-trivia spellings."""

    def test_positional_name_only(self):
        node = subchain_of('subchain("pos") { .invert() }')
        self.assertEqual(node["name"], "pos")
        self.assertIsNone(node["id"])
        self.assertEqual([c["name"] for c in node["body"]], ["invert"])
        self.assertEqual(node["loc"], {"line": 2, "col": 10})

    def test_keyword_name_and_id(self):
        node = subchain_of('subchain(name: "n", id: "i") { .invert() .blur() }')
        self.assertEqual((node["name"], node["id"]), ("n", "i"))
        self.assertEqual([c["name"] for c in node["body"]], ["invert", "blur"])

    def test_no_arguments(self):
        node = subchain_of("subchain() { .invert() }")
        self.assertIsNone(node["name"])
        self.assertIsNone(node["id"])

    def test_keyword_trailing_comma_is_accepted(self):
        for text in ('subchain(name: "n",) { .invert() }',
                     'subchain(name: "n", id: "i",) { .invert() }',
                     'subchain(name: "n", /* gap */) { .invert() }'):
            with self.subTest(text=text):
                self.assertEqual(subchain_of(text)["name"], "n")
        self.assertEqual(subchain_of('subchain(name: "n", id: "i",) { .invert() }')["id"], "i")

    def test_multiline_keyword_arguments(self):
        node = subchain_of('subchain(\n  name: "a",\n  /* gap */\n  id: "b",\n) { .invert() }')
        self.assertEqual((node["name"], node["id"]), ("a", "b"))

    def test_comments_around_colon_comma_and_body(self):
        node = subchain_of('subchain(name /*a*/ : /*b*/ "n", /*c*/ id /*d*/ : /*e*/ "i")'
                           " { /*f*/ .invert() /*g*/ .blur() /*h*/ }")
        self.assertEqual((node["name"], node["id"]), ("n", "i"))
        self.assertEqual([c["name"] for c in node["body"]], ["invert", "blur"])
        self.assertEqual(node["body"][0]["leadingComments"], ["/*f*/"])
        self.assertEqual(node["body"][1]["leadingComments"], ["/*g*/"])

    def test_comment_before_the_first_argument(self):
        # A comment right after '(' is trivia, so the argument list may open
        # with one; the positional STRING form must see the string, not a COMMENT.
        for text in ('subchain(/*c*/ "n") { .invert() }',
                     'subchain( /*c*/ "n" /*d*/) { .invert() }',
                     'subchain(\n  /*c*/\n  "n") { .invert() }'):
            with self.subTest(text=text):
                node = subchain_of(text)
                self.assertEqual((node["name"], node["id"]), ("n", None))
                self.assertEqual([c["name"] for c in node["body"]], ["invert"])
        for text in ('subchain(/*c*/ name: "n") { .invert() }',
                     'subchain(\n/*c*/\nname: "n", id: "i",) { .invert() }',
                     'subchain(/*a*/name/*b*/:/*c*/"n"/*d*/,/*e*/id:"i") { .invert() }'):
            with self.subTest(text=text):
                node = subchain_of(text)
                self.assertEqual(node["name"], "n")
                self.assertIn(node["id"], (None, "i"))
        self.assertEqual(subchain_of('subchain(/*a*/name/*b*/:/*c*/"n"/*d*/,/*e*/id:"i")'
                                     " { .invert() }")["id"], "i")

    def test_comment_only_argument_list_is_empty_arguments(self):
        node = subchain_of("subchain(/*c*/) { .invert() }")
        self.assertEqual((node["name"], node["id"]), (None, None))

    def test_leading_comment_keeps_argument_diagnostics(self):
        node = subchain_of('subchain(/*c*/ name: "a", name: "b") { .invert() }')
        self.assertEqual(node["name"], "b")
        diagnostics = node.subchainArgumentDiagnostics
        self.assertEqual([d["code"] for d in diagnostics], ["P009"])
        self.assertEqual(diagnostics[0]["location"], {"line": 2, "column": 36})

        node = subchain_of('subchain(/*c*/ nme: "typo") { .invert() }')
        self.assertEqual((node["name"], node["id"]), (None, None))
        self.assertEqual([d["code"] for d in node.subchainArgumentDiagnostics], ["P008"])

    def test_comment_spelling_lowers_to_the_same_plan(self):
        def steps(source):
            # ``leadingComments`` is the only comment-derived metadata; project it
            # out so the comparison isolates op/args lowering.
            return [(s.get("op"), s.get("args"))
                    for s in dsl_compile(source)["plans"][0]["chain"]]

        plain = 'subchain(name: "a", id: "b") { .invert() .blur() }'
        noisy = 'subchain(name/*x*/:/*y*/"a"/*z*/,/*w*/id:"b") { /*p*/ .invert() /*q*/ .blur() /*r*/ }'
        self.assertEqual(steps(program(plain)), steps(program(noisy)))
        self.assertEqual(dsl_compile(program(plain)).get("diagnostics", []),
                         dsl_compile(program(noisy)).get("diagnostics", []))

    def test_chaining_after_a_subchain_block(self):
        ast = parse(lex(PRELUDE + 'read(o0).subchain("p") { .invert() } /*c*/'
                              '.subchain("q") { .blur() }.write(o1)\nrender(o1)\n'))
        chain = ast["plans"][0]["chain"]
        self.assertEqual([n["type"] for n in chain], ["Read", "Subchain", "Subchain", "Write"])
        self.assertEqual([n["name"] for n in chain[1:3]], ["p", "q"])


class PositionalTrailingCommaTests(unittest.TestCase):
    """The positional string form has no trailing comma, unlike keyword args."""

    def test_positional_trailing_comma_is_p002(self):
        for text in ('subchain("n",) { .invert() }', 'subchain("n", ) { .invert() }'):
            with self.subTest(text=text):
                exc = parse_error(program(text))
                self.assertEqual(exc.diagnostic["code"], "P002")
                self.assertEqual(exc.diagnostic["stage"], "parser")
                self.assertEqual(exc.diagnostic["location"], {"line": 2, "column": 22})
                self.assertEqual(str(exc),
                                 "Expect ')' after subchain arguments at line 2 col 22")

    def test_unclosed_paren_is_p002(self):
        exc = parse_error(PRELUDE + 'read(o0).subchain("n"')
        self.assertEqual(exc.diagnostic["code"], "P002")
        self.assertEqual(exc.diagnostic["location"], {"line": 2, "column": 22})


class TrailingCommentEndsArgumentTests(unittest.TestCase):
    """A trailing comment is trivia only when a real token still follows it.

    The last keyword value without a trailing comma may be followed by comment
    trivia and then ``)``; at EOF those comments are what ``)`` was expected at,
    so the diagnostic names the first one rather than the end of input.
    """

    UNTERMINATED = 'read(o0).subchain(name: "a", id: "b"'
    CLOSED = 'read(o0).subchain(name: "a", id: "b" /*x*/) { .blur() }.write(o1)'

    def test_trailing_comment_at_eof_points_at_the_first_comment(self):
        for suffix, column in ((" // tail", 38), (" /*x*/ // tail", 38), (" /*x*/", 38)):
            source = PRELUDE + self.UNTERMINATED + suffix
            with self.subTest(suffix=suffix):
                exc = parse_error(source)
                self.assertEqual(exc.diagnostic["code"], "P002")
                self.assertEqual(exc.diagnostic["stage"], "parser")
                self.assertEqual(exc.diagnostic["location"], {"line": 2, "column": column})
                self.assertEqual(str(exc), "Expect ')' after subchain arguments at line 2 col %d" % column)

    def test_bare_eof_still_points_at_end_of_input(self):
        exc = parse_error(PRELUDE + self.UNTERMINATED)
        self.assertEqual(exc.diagnostic["code"], "P002")
        self.assertEqual(exc.diagnostic["location"], {"line": 2, "column": 37})

    def test_comment_before_a_real_token_keeps_that_token_as_the_location(self):
        # A line comment ends the line, so the real next token is '{' on line 3.
        exc = parse_error(PRELUDE + self.UNTERMINATED + " // tail\n{ .blur() }")
        self.assertEqual(exc.diagnostic["code"], "P002")
        self.assertEqual(exc.diagnostic["location"], {"line": 3, "column": 1})
        # AST node name: the block comment is followed by a real token on line 2.
        exc = parse_error(PRELUDE + self.UNTERMINATED + " /*x*/ { .blur() }")
        self.assertEqual(exc.diagnostic["code"], "P002")
        self.assertEqual(exc.diagnostic["location"], {"line": 2, "column": 44})

    def test_real_close_paren_keeps_the_arguments_and_body(self):
        ast = parse(lex(PRELUDE + self.CLOSED))
        node = [n for n in ast["plans"][0]["chain"] if n.get("type") == "Subchain"][0]
        self.assertEqual((node["name"], node["id"]), ("a", "b"))
        self.assertEqual([c["name"] for c in node["body"]], ["blur"])


class P006HardErrorTests(unittest.TestCase):
    """Argument/body hard errors, with the token each diagnostic points at."""

    CASES = (
        ("non-string keyword value",
         'read(o0).subchain(name: 123) { .invert() }',
         "Expected string value for subchain name at line 2 col 25",
         {"line": 2, "column": 25}),
        ("non-string id value",
         'read(o0).subchain(name: "n", id: 7) { .invert() }',
         "Expected string value for subchain id at line 2 col 34",
         {"line": 2, "column": 34}),
        ("non-string value before trailing comma",
         'read(o0).subchain(name: 123,) { .invert() }',
         "Expected string value for subchain name at line 2 col 25",
         {"line": 2, "column": 25}),
        ("empty body",
         'read(o0).subchain("n") {}',
         "Subchain body cannot be empty at line 2 col 10",
         {"line": 2, "column": 10}),
        ("comment-only body",
         'read(o0).subchain("n") { /* empty */ }',
         "Subchain body cannot be empty at line 2 col 10",
         {"line": 2, "column": 10}),
        ("missing leading dot",
         'read(o0).subchain("n") { bloom() }',
         "Expected '.' before chain element in subchain body at line 2 col 26",
         {"line": 2, "column": 26}),
        ("missing leading dot after comment",
         'read(o0).subchain("n") { /* c */ bloom() }',
         "Expected '.' before chain element in subchain body at line 2 col 34",
         {"line": 2, "column": 34}),
        ("unclosed brace after a body element",
         'read(o0).subchain("n") { .invert()',
         "Expected '.' before chain element in subchain body at line 2 col 35",
         {"line": 2, "column": 35}),
        ("bare unclosed brace",
         'read(o0).subchain("n") {',
         "Expected '.' before chain element in subchain body at line 2 col 25",
         {"line": 2, "column": 25}),
        ("trailing comment then EOF",
         'read(o0).subchain("n") { .invert() /* c */',
         "Expected '.' before chain element in subchain body at line 2 col 43",
         {"line": 2, "column": 43}),
    )

    def test_p006_cases(self):
        for label, call, message, location in self.CASES:
            with self.subTest(label):
                exc = parse_error(PRELUDE + call)
                diagnostic = exc.diagnostic
                self.assertEqual(str(exc), message)
                self.assertEqual(diagnostic["code"], "P006")
                self.assertEqual(diagnostic["stage"], "parser")
                self.assertEqual(diagnostic["severity"], "error")
                self.assertEqual(diagnostic["message"], message)
                self.assertEqual(diagnostic["location"], location)

    def test_missing_opening_brace_is_p001(self):
        exc = parse_error(PRELUDE + 'read(o0).subchain("n") .write(o1)')
        self.assertEqual(exc.diagnostic["code"], "P001")
        self.assertEqual(exc.diagnostic["location"], {"line": 2, "column": 24})
        self.assertEqual(str(exc), "Expect '{' to start subchain body at line 2 col 24")


class RecoverableArgumentDiagnosticTests(unittest.TestCase):
    """P008/P009/P010 are warnings with a located token and a kept parse."""

    def test_unknown_key_is_p008_and_discarded(self):
        node = subchain_of('subchain(nme: "typo") { .invert() }')
        self.assertIsNone(node["name"])
        self.assertIsNone(node["id"])
        diagnostics = node.subchainArgumentDiagnostics
        self.assertEqual([d["code"] for d in diagnostics], ["P008"])
        self.assertEqual(diagnostics[0]["severity"], "warning")
        self.assertEqual(diagnostics[0]["location"], {"line": 2, "column": 19})
        self.assertIn("Unknown subchain argument 'nme'", diagnostics[0]["message"])
        self.assertIn("The value is discarded", diagnostics[0]["message"])

    def test_duplicate_key_is_p009_with_last_value_wins(self):
        node = subchain_of('subchain(name: "a", name: "b") { .invert() }')
        self.assertEqual(node["name"], "b")
        diagnostics = node.subchainArgumentDiagnostics
        self.assertEqual([d["code"] for d in diagnostics], ["P009"])
        self.assertEqual(diagnostics[0]["severity"], "warning")
        self.assertEqual(diagnostics[0]["location"], {"line": 2, "column": 30})
        self.assertIn("Duplicate subchain argument 'name'", diagnostics[0]["message"])
        self.assertIn("The last value wins", diagnostics[0]["message"])

    def test_missing_comma_is_p010_and_both_keys_survive(self):
        node = subchain_of('subchain(name: "a" id: "b") { .invert() }')
        self.assertEqual((node["name"], node["id"]), ("a", "b"))
        diagnostics = node.subchainArgumentDiagnostics
        self.assertEqual([d["code"] for d in diagnostics], ["P010"])
        self.assertEqual(diagnostics[0]["location"], {"line": 2, "column": 29})
        self.assertIn("Missing ',' between subchain arguments", diagnostics[0]["message"])

    def test_missing_comma_after_a_comment_is_p010(self):
        node = subchain_of('subchain(name: "a" /*c*/ id: "b") { .invert() }')
        self.assertEqual([d["code"] for d in node.subchainArgumentDiagnostics], ["P010"])

    def test_diagnostics_reach_the_compile_entry_point(self):
        self.assertEqual(diagnostic_codes(program('subchain(nme: "x", name: "ok") { .invert() }')),
                         ["P008"])
        self.assertEqual(diagnostic_codes(program('subchain(name: "a", name: "b") { .invert() }')),
                         ["P009"])
        self.assertEqual(diagnostic_codes(program('subchain(name: "a" id: "b") { .invert() }')),
                         ["P010"])

    def test_clean_forms_produce_no_diagnostics(self):
        for call in ('subchain("p") { .invert() }',
                     'subchain(name: "n", id: "i",) { .invert() }'):
            with self.subTest(call=call):
                self.assertEqual(diagnostic_codes(program(call)), [])


if __name__ == "__main__":
    unittest.main()
