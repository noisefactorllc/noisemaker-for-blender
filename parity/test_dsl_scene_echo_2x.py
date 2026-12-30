#!/usr/bin/env python3
"""``echo(...)`` / ``iterate(echo: n, ...)`` lexing & parsing in the 2.x DSL (W26).

Scope: the canonical 2.x W26 oracle programs (``bcc623f2588b echo.js``)

    echo(copies: 6, step: 0.05, boundary: "wrap", order: "oldestFirst",
         curve: "easeOut", opacity: [1, 0.1], scale: [1, 0.5], mesh("sphere"))
    echo(copies: 4, span: 0.2, boundary: "clamp", mesh("box"))
    iterate(echo: 3, echo(copies: 2, step: 0.1, mesh("sphere")))

must lex and parse in this checkout's own compiler
(``blender/noisemaker_blender/compiler``) - no ``NM_REFERENCE_ROOT``, no
submodule, no effect-registry lookup. ``echo``/``iterate``/``mesh`` are plain
identifiers here (absent from ``RESERVED_KEYWORDS`` and from ``effects/*/``), so
the grammar treats them as ordinary calls. That is what makes the mix work:

  * ``echo(...)`` as a statement starter, as a dot-chained filter element
    (``noise().echo(...)``) and as a nested call argument;
  * ``iterate(echo: 3, ...)`` where ``echo`` is a *keyword key* (IDENT + COLON
    lookahead) - the binder must survive next to a positional ``echo(...)``
    argument and next to a trailing ``.echo(...)`` chain element.

Enum strings keep their spelling verbatim (``"oldestFirst"``, ``"easeOut"``),
numbers stay binary64 (``0.05``, ``0.1``), and array-valued kwargs keep element
order. ``echo``/``iterate`` are undefined effects in this tree, so the validator
reports ``S001`` for them; a semantic report, never a parse failure or a crash.

Stdlib ``unittest`` only; no Blender, no GL, no pytest.
"""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "blender"))

from noisemaker_blender.compiler.compile import compile as dsl_compile  # noqa: E402
from noisemaker_blender.compiler.lexer import RESERVED_KEYWORDS, lex      # noqa: E402
from noisemaker_blender.compiler.parser import parse                      # noqa: E402

ECHO_FULL = (
    'echo(copies: 6, step: 0.05, boundary: "wrap", order: "oldestFirst", '
    'curve: "easeOut", opacity: [1, 0.1], scale: [1, 0.5], mesh("sphere")).write(o0)\n'
)
ECHO_SPAN = 'echo(copies: 4, span: 0.2, boundary: "clamp", mesh("box")).write(o1)\n'
ITERATE = 'iterate(echo: 3, echo(copies: 2, step: 0.1, mesh("sphere"))).write(o2)\n'

ORACLE = "search synth, render\n" + ECHO_FULL + ECHO_SPAN + ITERATE + "render(o0)\n"

FULL_KEYS = ["copies", "step", "boundary", "order", "curve", "opacity", "scale"]


def names(plan):
    """Chain element names in source order (``Write`` for the ``write()``)."""
    out = []
    for node in plan["chain"]:
        out.append(node["name"] if node.get("type") == "Call" else node.get("type"))
    return out


def call_names(node):
    """All ``Call`` names in an AST subtree, depth first."""
    found = []
    if isinstance(node, dict):
        if node.get("type") == "Call":
            found.append(node["name"])
        for key in sorted(node):
            found.extend(call_names(node[key]))
    elif isinstance(node, list):
        for item in node:
            found.extend(call_names(item))
    return found


def kwarg_keys(node):
    keys = set()
    if isinstance(node, dict):
        keys.update(node.get("kwargs") or {})
        for key in sorted(node):
            keys.update(kwarg_keys(node[key]))
    elif isinstance(node, list):
        for item in node:
            keys.update(kwarg_keys(item))
    return keys


def parse_ok(source):
    return parse(lex(source))  # raises on any located parser error


def echo_call(src=ECHO_FULL, prefix="search synth\n"):
    return parse_ok(prefix + src)["plans"][0]["chain"][0]


class EchoLexTests(unittest.TestCase):
    def test_echo_iterate_mesh_lex_as_plain_idents(self):
        toks = [(t["type"], t["lexeme"]) for t in lex(ORACLE) if t["type"] != "EOF"]
        for text in ("echo", "iterate", "mesh", "copies", "boundary", "curve"):
            with self.subTest(text=text):
                self.assertEqual(["IDENT"], sorted({k for k, v in toks if v == text}))

    def test_none_is_a_reserved_keyword(self):
        for word in ("echo", "iterate", "mesh", "copies", "span", "opacity"):
            with self.subTest(word=word):
                self.assertNotIn(word, RESERVED_KEYWORDS)

    def test_kwarg_keys_lex_as_ident_then_colon(self):
        toks = [(t["type"], t["lexeme"]) for t in lex('echo(copies: 6, mesh("sphere"))')
                if t["type"] != "EOF"]
        self.assertEqual(
            [("IDENT", "echo"), ("LPAREN", "("), ("IDENT", "copies"), ("COLON", ":"),
             ("NUMBER", "6"), ("COMMA", ","), ("IDENT", "mesh"), ("LPAREN", "(")],
            toks[:8],
        )

    def test_enum_strings_keep_their_spelling(self):
        values = [t["lexeme"] for t in lex(ORACLE) if t["type"] == "STRING"]
        self.assertEqual(["wrap", "oldestFirst", "easeOut", "sphere", "clamp",
                          "box", "sphere"], values)


class EchoParseTests(unittest.TestCase):
    def setUp(self):
        self.ast = parse(lex(ORACLE))
        self.full = self.ast["plans"][0]["chain"][0]

    def test_program_parses_into_three_plans_and_a_render(self):
        self.assertEqual(3, len(self.ast["plans"]))
        self.assertEqual([["echo", "Write"], ["echo", "Write"], ["iterate", "Write"]],
                         [names(plan) for plan in self.ast["plans"]])
        self.assertEqual(("OutputRef", "o0"),
                         (self.ast["render"]["type"], self.ast["render"]["name"]))

    def test_write_targets_are_kept_apart(self):
        self.assertEqual(["o0", "o1", "o2"],
                         [plan["write"]["name"] for plan in self.ast["plans"]])

    def test_full_echo_keeps_every_keyword_in_source_order(self):
        self.assertEqual(FULL_KEYS, list(self.full["kwargs"]))
        self.assertEqual(["mesh"], [arg["name"] for arg in self.full["args"]])

    def test_scalar_kwargs_keep_type_and_value(self):
        kw = self.full["kwargs"]
        self.assertEqual(("Number", 6), (kw["copies"]["type"], kw["copies"]["value"]))
        self.assertEqual(("Number", 0.05), (kw["step"]["type"], kw["step"]["value"]))
        self.assertEqual(0.05, kw["step"]["value"])  # binary64, not a string
        for key, value in (("boundary", "wrap"), ("order", "oldestFirst"),
                           ("curve", "easeOut")):
            with self.subTest(key=key):
                self.assertEqual(("String", value),
                                 (kw[key]["type"], kw[key]["value"]))

    def test_array_kwargs_keep_element_order(self):
        for key, expected in (("opacity", [1, 0.1]), ("scale", [1, 0.5])):
            with self.subTest(key=key):
                node = self.full["kwargs"][key]
                self.assertEqual("ArrayLiteral", node["type"])
                self.assertEqual(expected, [e["value"] for e in node["elements"]])
                self.assertEqual(["Number", "Number"],
                                 [e["type"] for e in node["elements"]])
        self.assertEqual(0.1, self.full["kwargs"]["opacity"]["elements"][1]["value"])
        self.assertNotIsInstance(self.full["kwargs"]["opacity"]["elements"][0]["value"], str)

    def test_mesh_is_a_nested_call_with_a_string_argument(self):
        mesh = self.full["args"][0]
        self.assertEqual(("Call", "mesh"), (mesh["type"], mesh["name"]))
        # a call with only positional arguments carries no ``kwargs`` key at all
        self.assertNotIn("kwargs", mesh)
        self.assertEqual(("String", "sphere"), (mesh["args"][0]["type"], mesh["args"][0]["value"]))

    def test_span_form_has_no_step_key(self):
        span = self.ast["plans"][1]["chain"][0]
        self.assertEqual(["copies", "span", "boundary"], list(span["kwargs"]))
        self.assertEqual(0.2, span["kwargs"]["span"]["value"])
        self.assertEqual("box", span["args"][0]["args"][0]["value"])

    def test_kwarg_locations_point_at_the_value_token(self):
        # the kwarg node's ``loc`` is the value token's position; the key text
        # ("copies") sits 6 columns to its left, both on line 2.
        row = ECHO_FULL.splitlines()[0]
        copies = self.full["kwargs"]["copies"]
        self.assertEqual({"line": 2, "col": 14}, copies["loc"])
        column = copies["loc"]["col"]
        self.assertEqual("6", row[column - 1])
        self.assertEqual("copies", row[column - 9:column - 3])
        boundary = self.full["kwargs"]["boundary"]
        # a string value's loc is the opening quote
        self.assertEqual('"', row[boundary["loc"]["col"] - 1])
        self.assertEqual("wrap", row[boundary["loc"]["col"]:][:4])

    def test_parse_is_deterministic(self):
        self.assertEqual(self.ast, parse(lex(ORACLE)))

    def test_all_echo_roles_survive_in_one_tree(self):
        found = call_names(self.ast["plans"])
        self.assertEqual(3, found.count("echo"))  # two top-level + one nested in iterate
        self.assertEqual(1, found.count("iterate"))
        self.assertIn("mesh", found)
        self.assertIn("echo", kwarg_keys(self.ast["plans"]))


class IterateBinderTests(unittest.TestCase):
    def setUp(self):
        self.ast = parse(lex(ORACLE))
        self.iterate = self.ast["plans"][2]["chain"][0]

    def test_iterate_is_a_call_named_iterate(self):
        self.assertEqual(("Call", "iterate"),
                         (self.iterate["type"], self.iterate["name"]))

    def test_binder_is_a_number_kwarg_named_echo(self):
        kw = self.iterate["kwargs"]
        self.assertEqual({"echo"}, set(kw))
        self.assertEqual(("Number", 3), (kw["echo"]["type"], kw["echo"]["value"]))
        self.assertEqual({"line": 4, "col": 15}, kw["echo"]["loc"])

    def test_binder_does_not_swallow_the_positional_echo_call(self):
        self.assertEqual(1, len(self.iterate["args"]))
        arg = self.iterate["args"][0]
        self.assertEqual(("Call", "echo"), (arg["type"], arg["name"]))
        self.assertEqual(["copies", "step"], list(arg["kwargs"]))
        self.assertEqual("sphere", arg["args"][0]["args"][0]["value"])

    def test_iterate_write_target_is_preserved(self):
        self.assertEqual("o2", self.ast["plans"][2]["write"]["name"])
        self.assertEqual(["iterate", "Write"], names(self.ast["plans"][2]))

    def test_binder_only_iterate_has_no_positional_arguments(self):
        plan = parse_ok("search synth\niterate(echo: 3).write(o0)\n")["plans"][0]
        call = plan["chain"][0]
        self.assertEqual([], call["args"])
        self.assertEqual({"echo"}, set(call["kwargs"]))
        self.assertEqual(3, call["kwargs"]["echo"]["value"])
        self.assertEqual(["iterate", "Write"], names(plan))

    def test_binder_survives_a_trailing_echo_chain_element(self):
        plan = parse_ok("search synth\niterate(echo: 3, echo(copies: 2))"
                        ".echo(copies: 1).write(o0)\n")["plans"][0]
        self.assertEqual(["iterate", "echo", "Write"], names(plan))
        self.assertEqual(3, plan["chain"][0]["kwargs"]["echo"]["value"])
        self.assertEqual(2, plan["chain"][0]["args"][0]["kwargs"]["copies"]["value"])
        self.assertEqual(1, plan["chain"][1]["kwargs"]["copies"]["value"])

    def test_nested_iterate_binders_stay_separate(self):
        plan = parse_ok("search synth\niterate(echo: 2, iterate(echo: 3, "
                        "echo(copies: 2))).write(o0)\n")["plans"][0]
        outer = plan["chain"][0]
        inner = outer["args"][0]
        self.assertEqual(2, outer["kwargs"]["echo"]["value"])
        self.assertEqual("iterate", inner["name"])
        self.assertEqual(3, inner["kwargs"]["echo"]["value"])
        self.assertEqual("echo", inner["args"][0]["name"])


class EchoFormsParseCleanlyTests(unittest.TestCase):
    """Each spelling parses alone and in combination, with no located error."""

    def test_echo_as_statement_starter(self):
        self.assertEqual(["echo", "Write"], names(parse_ok(
            "search synth\n" + ECHO_FULL)["plans"][0]))

    def test_echo_as_dot_chained_filter_element(self):
        plan = parse_ok("search synth\nnoise().echo(copies: 3, step: 0.05)"
                        ".write(o0)\n")["plans"][0]
        self.assertEqual(["noise", "echo", "Write"], names(plan))
        self.assertEqual(3, plan["chain"][1]["kwargs"]["copies"]["value"])

    def test_two_echo_forms_in_one_program(self):
        plans = parse_ok("search synth\n" + ECHO_FULL + ECHO_SPAN)["plans"]
        self.assertEqual([["echo", "Write"], ["echo", "Write"]],
                         [names(plan) for plan in plans])
        first, second = [plan["chain"][0] for plan in plans]
        self.assertEqual(0.05, first["kwargs"]["step"]["value"])
        self.assertEqual(0.2, second["kwargs"]["span"]["value"])
        self.assertNotIn("step", second["kwargs"])
        self.assertNotIn("span", first["kwargs"])

    def test_empty_and_negative_arguments(self):
        empty = echo_call("echo().write(o0)\n")
        self.assertEqual([], empty["args"])
        # no keyword arguments means the key is absent, not an empty dict
        self.assertNotIn("kwargs", empty)
        neg = echo_call("echo(copies: 4, step: -0.05).write(o0)\n")
        self.assertEqual(-0.05, neg["kwargs"]["step"]["value"])

    def test_multiline_comments_and_trailing_comma(self):
        src = (
            "search synth\n"
            "echo(\n"
            "  copies: 6, // count\n"
            '  /* block */ boundary: "wrap",\n'
            "  opacity: [1, // first\n"
            "    0.1],\n"
            "  mesh(\"sphere\"),\n"
            ").write(o0)\n"
        )
        call = parse_ok(src)["plans"][0]["chain"][0]
        self.assertEqual(["copies", "boundary", "opacity"], list(call["kwargs"]))
        self.assertEqual([1, 0.1],
                         [e["value"] for e in call["kwargs"]["opacity"]["elements"]])
        self.assertEqual("sphere", call["args"][0]["args"][0]["value"])

    def test_crlf_and_compact_spellings(self):
        crlf = parse_ok("search synth\r\n"
                        'echo(copies: 4, span: 0.2, boundary: "clamp").write(o1)\r\n')
        self.assertEqual(0.2, crlf["plans"][0]["chain"][0]["kwargs"]["span"]["value"])
        compact = parse_ok('search synth\necho(copies:6,step:0.05,mesh("sphere")).write(o0)\n')
        self.assertEqual(6, compact["plans"][0]["chain"][0]["kwargs"]["copies"]["value"])

    def test_leading_dot_number_is_accepted(self):
        call = echo_call("echo(step: .05).write(o0)\n")
        self.assertEqual(0.05, call["kwargs"]["step"]["value"])

    def test_let_bound_echo_name_shadows_nothing_in_the_grammar(self):
        ast = parse_ok("search synth\nlet echo = 3\nnoise().blur(radius: echo).write(o0)\n")
        self.assertEqual(["echo"], [v["name"] for v in ast["vars"]])
        self.assertEqual({"type": "Ident", "name": "echo"},
                         ast["plans"][0]["chain"][1]["kwargs"]["radius"])
        bound = parse_ok("search synth\nlet echo = 3\nnoise().blend(echo()).write(o0)\n")
        self.assertEqual("Call", bound["plans"][0]["chain"][1]["args"][0]["type"])

    def test_missing_comma_between_echo_kwargs_is_a_located_error(self):
        with self.assertRaises(SyntaxError) as ctx:
            parse_ok("search synth\necho(copies: 6 step: 0.05).write(o0)\n")
        diag = ctx.exception.diagnostic
        self.assertEqual("P002", diag["code"])
        self.assertEqual({"line": 2, "column": 16}, diag["location"])

    def test_write_inside_an_echo_argument_stays_an_expression_error(self):
        with self.assertRaises(SyntaxError) as ctx:
            parse_ok('search synth\necho(copies: 6, mesh("sphere").write(o0))\n')
        self.assertEqual("P005", ctx.exception.diagnostic["code"])

    def test_comment_between_callee_and_paren_is_rejected(self):
        # reference/01-dsl-frontend.md 4.2 step 3 expects LPAREN directly after
        # the callee IDENT, so this is oracle behaviour for every call.
        with self.assertRaises(SyntaxError) as ctx:
            parse_ok("search synth\necho /*c*/ (copies: 6).write(o0)\n")
        self.assertEqual(("P001", {"line": 2, "column": 6}),
                         (ctx.exception.diagnostic["code"],
                          ctx.exception.diagnostic["location"]))

    def test_exponent_notation_is_still_not_a_number(self):
        with self.assertRaises(SyntaxError) as ctx:
            parse_ok("search synth\necho(span: 2e-1).write(o0)\n")
        self.assertEqual("P002", ctx.exception.diagnostic["code"])


class EchoCompileTests(unittest.TestCase):
    def setUp(self):
        self.program = dsl_compile(ORACLE)

    def test_oracle_compiles_with_echo_and_iterate_reported_not_raised(self):
        messages = [d.get("message") for d in self.program["diagnostics"]]
        self.assertIn("Unknown effect: 'echo'", messages)
        self.assertIn("Unknown effect: 'iterate'", messages)
        self.assertEqual({"S001"},
                         {d["code"] for d in self.program["diagnostics"]
                          if "Unknown effect" in d.get("message", "")})

    def test_write_targets_survive_validation(self):
        self.assertEqual(["o0", "o1", "o2"],
                         [plan["write"]["name"] for plan in self.program["plans"]])

    def test_diagnostics_carry_locations_not_tracebacks(self):
        for diag in self.program["diagnostics"]:
            with self.subTest(diag=diag.get("code")):
                self.assertIn("code", diag)
                self.assertIn("location", diag)
                self.assertNotIn("Traceback", str(diag.get("message")))

    def test_echo_forms_add_no_extra_s001_beyond_one_per_effect(self):
        # one S001 per undefined effect name, not one per call site
        s001 = [d for d in self.program["diagnostics"] if d.get("code") == "S001"]
        self.assertEqual(["Unknown effect: 'echo'", "Unknown effect: 'echo'",
                          "Unknown effect: 'iterate'"],
                         [d["message"] for d in s001])


if __name__ == "__main__":
    unittest.main()
