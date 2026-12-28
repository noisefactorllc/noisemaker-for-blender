"""Boolean, ``none`` and keyword-identifier boundary parity in the 2.x DSL.

The reference front end (``reference/01-dsl-frontend.md`` §1.3/§1.4) pins:

  * rule 18 lexes ``[A-Za-z_][A-Za-z0-9_]*`` and emits the mapped keyword token
    only for an *exact* match against ``RESERVED_KEYWORDS``; every other
    identifier-shaped lexeme is one ``IDENT`` and is never split into
    keyword + suffix.  ``true``/``false`` map to ``TRUE``/``FALSE``; ``none`` is
    not a reserved word and stays ``IDENT`` (it is a *surface* literal, handled
    by the parser/validator);
  * §4.6 ``TRUE``/``FALSE`` build ``{type:'Boolean', value:true|false}``, and
    §4.2 keeps kwargs as AST value nodes, so a boolean keyword argument must
    survive compilation as a real boolean, never a string;
  * §5/§9 reject misplaced reserved words with a located diagnostic -- a throw
    or ``S001``-style error, never a crash.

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

# Identifiers that merely *start* with a reserved word plus ``[A-Za-z0-9_]``.
PREFIXED = (
    "trueVal", "false_flag", "none2",
    "searchPath", "renderMode", "letValue", "seedOffset",
)
KEYWORDS = (
    "let", "render", "write", "write3d", "true", "false", "if", "elif",
    "else", "break", "continue", "return", "search", "subchain",
)


def lexemes(src):
    """Token ``(type, lexeme)`` pairs without the trailing EOF."""
    return [(t["type"], t["lexeme"]) for t in lex(src) if t["type"] != "EOF"]


def prog(call):
    """A minimal well-formed program whose first chain element is ``call``."""
    return "search synth\n%s.write(o0)\nrender(o0)\n" % call


def compiled_call(call):
    program = dsl_compile(prog(call))
    errors = [d for d in program["diagnostics"] if d.get("severity") == "error"]
    return program["plans"][0]["chain"][0], errors


class LiteralTokenTests(unittest.TestCase):
    """``true``/``false`` are keyword tokens; ``none`` is a bare identifier."""

    def test_true_and_false_lex_as_keyword_tokens(self):
        self.assertEqual(lexemes("true"), [("TRUE", "true")])
        self.assertEqual(lexemes("false"), [("FALSE", "false")])

    def test_none_lexes_as_an_identifier(self):
        # ``none`` is not in RESERVED_KEYWORDS; it is a surface literal.
        self.assertEqual(lexemes("none"), [("IDENT", "none")])

    def test_keyword_lexemes_are_preserved_verbatim(self):
        for word in ("true", "false", "none"):
            self.assertEqual(lexemes(word), [(word.upper() if word != "none" else "IDENT", word)])

    def test_every_reserved_word_maps_to_its_uppercase_token(self):
        for word in KEYWORDS:
            self.assertEqual(lexemes(word), [(word.upper(), word)], word)

    def test_booleans_inside_an_argument_list(self):
        self.assertEqual(
            lexemes("vec3(true, false, none)"),
            [
                ("IDENT", "vec3"), ("LPAREN", "("),
                ("TRUE", "true"), ("COMMA", ","),
                ("FALSE", "false"), ("COMMA", ","),
                ("IDENT", "none"), ("RPAREN", ")"),
            ],
        )

    def test_booleans_in_let_and_condition_positions(self):
        self.assertEqual(lexemes("let a = true")[2:], [("EQUAL", "="), ("TRUE", "true")])
        self.assertEqual(lexemes("if false")[0], ("IF", "if"))
        self.assertEqual(lexemes("if false")[1], ("FALSE", "false"))

    def test_boolean_tokens_survive_a_full_program_lex(self):
        toks = lex(prog("noise(wrap: true, ridges: false)"))
        self.assertIn(("TRUE", "true"), [(t["type"], t["lexeme"]) for t in toks])
        self.assertIn(("FALSE", "false"), [(t["type"], t["lexeme"]) for t in toks])


class PrefixedIdentifierBoundaryTests(unittest.TestCase):
    """Keyword prefixes/suffixes never split: one ``IDENT``, exact lexeme."""

    def test_prefixed_identifiers_are_single_idents(self):
        for name in PREFIXED:
            self.assertEqual(lexemes(name), [("IDENT", name)], name)

    def test_suffixed_and_case_variants_are_idents(self):
        for name in ("true_", "false0", "none_", "TRUE", "True", "False",
                     "truefalse", "searchpath", "rendermode"):
            self.assertEqual(lexemes(name), [("IDENT", name)], name)

    def test_prefixed_identifiers_in_argument_and_kwarg_positions(self):
        self.assertEqual(
            lexemes("noise(trueVal, seed: seedOffset)"),
            [("IDENT", "noise"), ("LPAREN", "("),
             ("IDENT", "trueVal"), ("COMMA", ","),
             ("IDENT", "seed"), ("COLON", ":"),
             ("IDENT", "seedOffset"), ("RPAREN", ")")],
        )

    def test_prefixed_identifiers_keep_their_offsets(self):
        for name in PREFIXED:
            token = [t for t in lex(name) if t["type"] != "EOF"][0]
            self.assertEqual(token["lexeme"], name)
            self.assertEqual(token["col"], 1, name)

    def test_prefixed_identifier_is_a_usable_variable_name(self):
        program = dsl_compile(
            "search synth\nlet trueVal = 2\nnoise(seed: trueVal).write(o0)\nrender(o0)\n"
        )
        self.assertEqual(program["diagnostics"], [])
        seed = program["plans"][0]["chain"][0]["args"]["seed"]
        self.assertEqual(seed["_varRef"], "trueVal")
        self.assertEqual(seed["value"], 2)

    def test_prefixed_identifier_is_not_resolved_as_a_literal(self):
        # It reaches the symbol table as a plain name, so an undefined one is
        # an S003 "used before assignment" naming the *whole* identifier.
        _, errors = compiled_call("noise(seed: seedOffset)")
        self.assertEqual([d["code"] for d in errors], ["S003"])
        self.assertIn("seedOffset", errors[0]["message"])


class BooleanKwargTypeTests(unittest.TestCase):
    """``wrap: true`` / ``wrap: false`` stay booleans through compilation."""

    def test_parser_builds_boolean_ast_nodes(self):
        call = parse(lex(prog("noise(wrap: true, ridges: false)")))["plans"][0]["chain"][0]
        self.assertEqual(call["kwargs"]["wrap"]["type"], "Boolean")
        self.assertIs(call["kwargs"]["wrap"]["value"], True)
        self.assertEqual(call["kwargs"]["ridges"]["type"], "Boolean")
        self.assertIs(call["kwargs"]["ridges"]["value"], False)

    def test_boolean_kwarg_locations_point_at_the_literal(self):
        call = parse(lex(prog("noise(wrap: true)")))["plans"][0]["chain"][0]
        self.assertEqual(call["kwargs"]["wrap"]["loc"], {"line": 2, "col": 13})

    def test_true_kwarg_compiles_to_python_true(self):
        chain, errors = compiled_call("noise(wrap: true)")
        self.assertEqual(errors, [])
        self.assertIs(chain["args"]["wrap"], True)
        self.assertIsInstance(chain["args"]["wrap"], bool)

    def test_false_kwarg_compiles_to_python_false(self):
        chain, errors = compiled_call("noise(wrap: false)")
        self.assertEqual(errors, [])
        self.assertIs(chain["args"]["wrap"], False)
        self.assertIsInstance(chain["args"]["wrap"], bool)

    def test_booleans_are_not_coerced_to_strings(self):
        for literal, want in (("true", True), ("false", False)):
            chain, _ = compiled_call("noise(wrap: %s)" % literal)
            value = chain["args"]["wrap"]
            self.assertNotIsInstance(value, str, literal)
            self.assertIs(value, want, literal)

    def test_raw_kwargs_keep_the_boolean_node(self):
        chain, _ = compiled_call("noise(wrap: false)")
        node = chain["rawKwargs"]["wrap"]
        self.assertEqual(node["type"], "Boolean")
        self.assertIs(node["value"], False)

    def test_true_and_false_differ_in_compiled_parameters(self):
        yes, _ = compiled_call("noise(wrap: true)")
        no, _ = compiled_call("noise(wrap: false)")
        self.assertNotEqual(yes["args"]["wrap"], no["args"]["wrap"])

    def test_boolean_bound_through_a_let_keeps_its_type(self):
        ast = parse(lex("search synth\nlet f = false\nnoise(f).write(o0)\nrender(o0)\n"))
        expr = ast["vars"][0]["expr"]
        self.assertEqual(expr["type"], "Boolean")
        self.assertIs(expr["value"], False)


class MisplacedKeywordTests(unittest.TestCase):
    """Reserved words in value/call-name slots fail with a located diagnostic."""

    BAD_CALLS = (
        "noise(seed: let)",
        "noise(seed: render)",
        "noise(seed: write)",
        "noise(seed: if)",
        "noise(seed: else)",
        "noise(seed: return)",
        "noise(seed: search)",
        "noise(seed: subchain)",
        "noise(let: 1)",
        "noise(1, continue)",
        "noise(seed).let(1)",
        "noise(seed).true(o0)",
        "noise(seed).false(o0)",
        "noise(seed).none",
        "noise(seed).if",
        "noise(seed).write(true)",
        "render(o0).true(1)",
        "search(1)",
    )

    def collect(self, call):
        """Compile twice; return the observed outcomes for determinism checks."""
        seen = []
        for _ in range(2):
            try:
                program = dsl_compile(prog(call))
            except SyntaxError_ as exc:
                diag = exc.diagnostic
                seen.append(("raise", diag["code"], diag["location"], str(exc)))
            else:
                errors = [d for d in program["diagnostics"] if d.get("severity") == "error"]
                seen.append(("diag", tuple(d["code"] for d in errors), None, None))
        return seen

    def test_misplaced_keywords_raise_located_syntax_errors(self):
        for call in self.BAD_CALLS:
            with self.assertRaises(SyntaxError_) as ctx:
                dsl_compile(prog(call))
            diag = ctx.exception.diagnostic
            self.assertIn(diag["code"], ("P001", "P004", "P005"), call)
            location = diag["location"]
            self.assertIsInstance(location, dict, call)
            self.assertEqual(sorted(location), ["column", "line"], call)
            self.assertEqual(location["line"], 2, call)
            self.assertGreaterEqual(location["column"], 1, call)

    def test_diagnostics_point_at_the_offending_token(self):
        # Value position after ``:`` fails the expression parse at the keyword;
        # call-name position names the identifier slot. Both are located.
        cases = (("noise(seed: let)", 13),
                 ("noise(seed: else)", 13),
                 ("noise(let: 1)", 7),
                 ("noise(seed).if", 13))
        for call, column in cases:
            with self.assertRaises(SyntaxError_) as ctx:
                dsl_compile(prog(call))
            self.assertEqual(ctx.exception.diagnostic["location"]["column"], column, call)

    def test_rejections_are_deterministic(self):
        for call in self.BAD_CALLS:
            seen = self.collect(call)
            self.assertEqual(seen[0], seen[1], "%s must fail identically twice" % call)

    def test_no_unhandled_exception_escapes(self):
        for call in self.BAD_CALLS:
            try:
                dsl_compile(prog(call))
            except SyntaxError_:
                pass
            except Exception as exc:  # pragma: no cover - regression guard
                self.fail("%s raised %s, not SyntaxError" % (call, type(exc).__name__))
            else:
                self.fail("%s compiled without an error" % call)

    def test_keyword_in_call_name_position_is_located_at_the_keyword(self):
        for call, column in (("noise(seed).true(o0)", 13), ("noise(seed).if", 13)):
            with self.assertRaises(SyntaxError_) as ctx:
                dsl_compile(prog(call))
            self.assertEqual(ctx.exception.diagnostic["location"]["column"], column, call)

    def test_keyword_at_statement_start_names_the_identifier_slot(self):
        with self.assertRaises(SyntaxError_) as ctx:
            dsl_compile("search synth\ntrue(1).write(o0)\nrender(o0)\n")
        self.assertEqual(ctx.exception.diagnostic["code"], "P001")
        self.assertEqual(ctx.exception.diagnostic["location"], {"line": 2, "column": 1})

    def test_well_formed_uses_of_the_same_words_still_compile(self):
        for call in ("noise(true)", "noise(wrap: false)"):
            _, errors = compiled_call(call)
            self.assertEqual(errors, [], call)


class NoneSurfaceTests(unittest.TestCase):
    """``none`` is a valid surface literal, and a keyword-free identifier."""

    def test_none_is_a_write_target(self):
        program = dsl_compile("search synth\nnoise(seed).write(none)\nrender(o0)\n")
        self.assertEqual(program["diagnostics"], [])
        self.assertEqual(program["plans"][0]["write"], {"kind": "output", "name": "none"})

    def test_true_and_false_are_not_write_targets(self):
        with self.assertRaises(SyntaxError_) as ctx:
            dsl_compile("search synth\nnoise(seed).write(true)\nrender(o0)\n")
        self.assertEqual(ctx.exception.diagnostic["code"], "P005")

    def test_none2_is_not_a_surface_literal(self):
        _, errors = compiled_call("noise(seed: none2)")
        self.assertEqual([d["code"] for d in errors], ["S003"])


if __name__ == "__main__":
    unittest.main()
