"""2D ``.scatter()`` / ``scene()`` ``scatter(...)`` coexistence in the 2.x DSL.

The canonical 2.x oracle (``scatter-filter.dsl``) mixes three uses of the
``scatter`` lexeme in one program:

  * ``gradient().scatter(radius: 2).write(o1)`` -- the 2D ``filter.scatter``
    chain element;
  * ``scene(scatter(layout: "cloud", count: 3, mesh("box").material(surface(o1))))``
    -- ``scatter`` as a *nested call* inside ``scene(...)``'s argument, whose own
    argument is a chain (``mesh("box").material(surface(o1))``);
  * ``iterate(scatter: 3, ...)`` -- ``scatter`` as a *keyword name*.

The parser must keep these apart by position, never by name: a bare ``scatter``
after a dot is a chain element, a ``scatter`` in argument position is a nested
call, and a ``scatter`` before a ``:` ``is a kwarg key (``IDENT`` + ``COLON``
lookahead).  ``scene``/``iterate`` are not registered effect definitions, so the
validator reports ``S001`` for them; that is a semantic outcome, not a parse
failure, and it must never be a crash.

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

# The oracle program, verbatim in shape.
ORACLE = (
    "search synth, filter, render\n"
    "gradient().scatter(radius: 2).write(o1)\n"
    'scene(scatter(layout: "cloud", count: 3, mesh("box").material(surface(o1)))).write(o0)\n'
    "iterate(scatter: 3, gradient().scatter(radius: 1)).write(o2)\n"
    "render(o0)\n"
)


def names(plan):
    """Chain element names in source order (``Write`` for the ``write()``)."""
    out = []
    for node in plan["chain"]:
        if node.get("type") == "Call":
            out.append(node["name"])
        else:
            out.append(node.get("type"))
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


class OracleLexTests(unittest.TestCase):
    def test_scatter_is_a_plain_ident_in_every_position(self):
        types = [(t["type"], t["lexeme"]) for t in lex(ORACLE) if t["type"] != "EOF"]
        # filter.scatter, scene's nested scatter, iterate's kwarg key, and the
        # gradient().scatter(...) inside iterate's second argument.
        self.assertEqual(4, sum(1 for _, name in types if name == "scatter"))
        self.assertNotIn("SCATTER", [kind for kind, _ in types])
        self.assertEqual(["IDENT"],
                         sorted({kind for kind, name in types if name == "scatter"}))

    def test_scene_and_iterate_lex_as_idents(self):
        types = {(t["type"], t["lexeme"]) for t in lex(ORACLE)}
        self.assertIn(("IDENT", "scene"), types)
        self.assertIn(("IDENT", "iterate"), types)
        # ``scatter`` before a colon stays IDENT + COLON, not a keyword token.
        pairs = [(t["type"], t["lexeme"]) for t in lex(ORACLE) if t["type"] != "EOF"]
        index = next(i for i, (_, text) in enumerate(pairs) if text == "iterate")
        self.assertEqual([("IDENT", "iterate")], pairs[index:index + 1])


class OracleParseTests(unittest.TestCase):
    def setUp(self):
        self.ast = parse(lex(ORACLE))

    def test_program_parses_into_three_plans(self):
        self.assertEqual(3, len(self.ast["plans"]))
        self.assertEqual(["gradient", "scatter", "Write"], names(self.ast["plans"][0]))
        self.assertEqual(["scene", "Write"], names(self.ast["plans"][1]))
        self.assertEqual(["iterate", "Write"], names(self.ast["plans"][2]))

    def test_write_targets_are_kept_apart(self):
        targets = [plan["write"]["name"] for plan in self.ast["plans"]]
        self.assertEqual(["o1", "o0", "o2"], targets)
        self.assertEqual("o0", self.ast["render"]["name"])

    def test_scatter_call_inside_scene_is_a_nested_call(self):
        args = self.ast["plans"][1]["chain"][0]["args"]
        self.assertEqual(1, len(args))
        inner = args[0]
        self.assertEqual("Call", inner["type"])
        self.assertEqual("scatter", inner["name"])
        self.assertEqual({"layout", "count"}, set(inner["kwargs"]))
        self.assertEqual("cloud", inner["kwargs"]["layout"]["value"])
        self.assertEqual(3, inner["kwargs"]["count"]["value"])

    def test_nested_argument_is_a_chain_of_mesh_and_material(self):
        scatter_call = self.ast["plans"][1]["chain"][0]["args"][0]
        self.assertEqual(1, len(scatter_call["args"]))
        element = scatter_call["args"][0]
        self.assertEqual("Chain", element["type"])
        self.assertEqual(["mesh", "material"], [c["name"] for c in element["chain"]])
        surface = element["chain"][1]["args"][0]
        self.assertEqual("surface", surface["name"])
        self.assertEqual(("OutputRef", "o1"),
                         (surface["args"][0]["type"], surface["args"][0]["name"]))

    def test_scatter_keyword_in_iterate_is_a_kwarg_key(self):
        kwargs = self.ast["plans"][2]["chain"][0]["kwargs"]
        self.assertEqual({"scatter"}, set(kwargs))
        self.assertEqual(3, kwargs["scatter"]["value"])

    def test_all_three_scatter_roles_survive_in_one_tree(self):
        found = call_names(self.ast["plans"])
        self.assertEqual(3, found.count("scatter"))
        self.assertIn("scene", found)
        self.assertIn("iterate", found)
        self.assertIn("scatter", kwarg_keys(self.ast["plans"]))

    def test_parse_is_deterministic(self):
        self.assertEqual(self.ast, parse(lex(ORACLE)))


class ScatterFormsParseCleanlyTests(unittest.TestCase):
    """Each form parses alone and in combination, with no located error."""

    def parse_ok(self, source):
        return parse(lex(source))  # raises on any located parser error

    def test_filter_scatter_alone(self):
        ast = self.parse_ok("search synth, filter\ngradient().scatter(radius: 2).write(o1)\n"
                            "render(o1)\n")
        self.assertEqual(["gradient", "scatter", "Write"], names(ast["plans"][0]))

    def test_scene_scatter_alone(self):
        ast = self.parse_ok('search render\nscene(scatter(layout: "cloud", count: 3)).write(o0)\n'
                            "render(o0)\n")
        self.assertEqual(["scene", "Write"], names(ast["plans"][0]))

    def test_scene_chain_followed_by_filter_scatter(self):
        ast = self.parse_ok('search render\nscene(scatter(layout: "cloud")).scatter(1).write(o0)\n')
        self.assertEqual(["scene", "scatter", "Write"], names(ast["plans"][0]))

    def test_scatter_nested_in_scatter(self):
        ast = self.parse_ok('search render\nscene(scatter(scatter(layout: "cloud"))).write(o0)\n')
        self.assertEqual(2, call_names(ast["plans"]).count("scatter"))

    def test_multiline_and_commented_forms(self):
        source = (
            "search synth, filter, render\n"
            "gradient()  // base\n"
            "  .scatter(radius: 2)  /* jitter */\n"
            "  .write(o1)\n"
            "scene(\n"
            '  scatter(\n'
            '    layout: "cloud",\n'
            "    count: 3,\n"
            '    mesh("box").material(surface(o1))\n'
            "  )\n"
            ").write(o0)\n"
        )
        ast = self.parse_ok(source)
        self.assertEqual(["gradient", "scatter", "Write"], names(ast["plans"][0]))
        self.assertEqual(["scene", "Write"], names(ast["plans"][1]))

    def test_inline_namespace_scatter_is_still_rejected(self):
        with self.assertRaises(SyntaxError):
            self.parse_ok("search synth\nfilter.scatter(radius: 2).write(o1)\n")

    def test_write_inside_an_argument_stays_an_expression_error(self):
        with self.assertRaises(SyntaxError):
            self.parse_ok("search render\nscene(scatter(x: gradient().write(o1))).write(o0)\n")

    def test_kwarg_only_scatter_inside_scene_has_no_args(self):
        # ``scene(scatter: 3)`` is scene() with a kwarg *named* scatter: the
        # lexeme is a key, so no Call named scatter is created.
        ast = self.parse_ok("search render\nscene(scatter: 3, count: 2).write(o0)\n")
        call = ast["plans"][0]["chain"][0]
        self.assertEqual("scene", call["name"])
        self.assertEqual([], call["args"])
        self.assertEqual(["count", "scatter"], sorted(call["kwargs"]))
        self.assertEqual("Number", call["kwargs"]["scatter"]["type"])
        self.assertEqual(3, call["kwargs"]["scatter"]["value"])

    def test_scatter_as_a_statement_starter(self):
        # A bare ``scatter(...)`` opens a chain rather than following a dot.
        ast = self.parse_ok("search filter\nscatter(radius: 2).write(o1)\n")
        self.assertEqual(["scatter", "Write"], names(ast["plans"][0]))
        self.assertEqual(["radius"], sorted(ast["plans"][0]["chain"][0]["kwargs"]))

    def test_repeated_filter_scatter_keeps_positional_order(self):
        ast = self.parse_ok("search filter\ngradient().scatter().scatter(mode: 4).write(o1)\n")
        calls = [n for n in ast["plans"][0]["chain"] if n.get("type") == "Call"]
        self.assertEqual(["gradient", "scatter", "scatter"], [c["name"] for c in calls])
        self.assertEqual([[], [], ["mode"]], [sorted(c.get("kwargs") or {}) for c in calls])

    def test_let_bound_scatter_is_a_value_not_a_kwarg(self):
        ast = self.parse_ok("search filter\nlet pts = scatter(radius: 2)\n"
                            "gradient().blend(pts()).write(o1)\n")
        self.assertEqual(["pts"], [v["name"] for v in ast["vars"]])
        blend = ast["plans"][0]["chain"][1]
        self.assertEqual(("Call", "pts"),
                         (blend["args"][0]["type"], blend["args"][0]["name"]))

    def test_trailing_comma_and_semicolons_do_not_confuse_the_roles(self):
        ast = self.parse_ok(
            "search synth, filter, render\n"
            "gradient().scatter(radius: 2).write(o1);\n"
            'scene(scatter(layout: "cloud",)).write(o0);\n'
            "render(o0);\n")
        self.assertEqual([["gradient", "scatter", "Write"], ["scene", "Write"]],
                         [names(plan) for plan in ast["plans"]])
        inner = ast["plans"][1]["chain"][0]["args"][0]
        self.assertEqual(["layout"], sorted(inner["kwargs"]))

    def test_comment_before_the_dot_is_kept_out_of_the_chain(self):
        ast = self.parse_ok("search synth, filter\ngradient() /*c*/.scatter(radius: 2).write(o1)\n")
        self.assertEqual(["gradient", "scatter", "Write"], names(ast["plans"][0]))

    def test_comment_between_callee_and_paren_is_rejected(self):
        # reference/01-dsl-frontend.md 4.2 step 3 runs ``expect LPAREN`` directly
        # after the callee IDENT with no COMMENT skip, so this is oracle
        # behaviour for *every* call, not a scatter-specific gap.
        for source in ("search synth\nnoise /*c*/ (seed: 1).write(o0)\n",
                       "search synth, filter\ngradient().scatter /*c*/ (radius: 2).write(o1)\n"):
            with self.assertRaises(SyntaxError):
                self.parse_ok(source)


class ScatterCompileTests(unittest.TestCase):
    def test_declared_filter_namespace_resolves_scatter(self):
        program = dsl_compile(
            "search synth, filter\ngradient().scatter(radius: 2).write(o1)\nrender(o1)\n")
        ops = [step["op"] for step in program["plans"][0]["chain"]]
        self.assertEqual(["synth.gradient", "filter.scatter", "_write"], ops)
        self.assertEqual([], [d for d in program["diagnostics"] if d.get("severity") == "error"])

    def test_unsearched_scatter_reports_s001_without_crashing(self):
        program = dsl_compile("search synth\ngradient().scatter(radius: 2).write(o1)\nrender(o1)\n")
        messages = [d.get("message") for d in program["diagnostics"]]
        self.assertIn("Unknown effect: 'scatter'", messages)

    def test_oracle_compiles_with_scene_and_iterate_reported_not_raised(self):
        # scene/iterate have no effect definition in this tree; they are reported
        # as unknown effects with their write() targets preserved, not raised.
        program = dsl_compile(ORACLE)
        messages = [d.get("message") for d in program["diagnostics"]]
        self.assertIn("Unknown effect: 'scene'", messages)
        self.assertIn("Unknown effect: 'iterate'", messages)
        self.assertNotIn("Unknown effect: 'scatter'", messages)
        self.assertEqual(["o1", "o0", "o2"],
                         [plan["write"]["name"] for plan in program["plans"]])
        self.assertEqual(["synth.gradient", "filter.scatter", "_write"],
                         [step["op"] for step in program["plans"][0]["chain"]])

    def test_repeated_scatter_ops_compile_in_order(self):
        program = dsl_compile(
            "search synth, filter\ngradient().scatter().scatter(mode: 4).write(o1)\nrender(o1)\n")
        self.assertEqual(["synth.gradient", "filter.scatter", "filter.scatter", "_write"],
                         [step["op"] for step in program["plans"][0]["chain"]])
        self.assertEqual([], [d for d in program["diagnostics"] if d["severity"] == "error"])

    def test_oracle_scatter_roles_never_produce_a_scatter_diagnostic(self):
        # Whatever else the oracle reports (scene/iterate are undefined here),
        # the three scatter roles must not add a scatter-specific error.
        program = dsl_compile(ORACLE)
        scatter_diags = [d for d in program["diagnostics"] if "scatter" in d.get("message", "")]
        self.assertEqual([], scatter_diags)


if __name__ == "__main__":
    unittest.main()
