#!/usr/bin/env python3
"""W26 Phase 2 ``scene()`` transparency & non-solid primitives in the 2.x DSL.

Scope: the canonical W26 Phase 2 block

    scene(
      mesh("sphere").material(solid(color: [1, 0.5, 0.2]).blend(mode: "alpha", opacity: 0.5)),
      billboard(width: 0.5, height: 0.5),
      sprite(size: 0.3),
      line(points: [[0, 0, 0], [1, 1, 0]], width: 2),
      ribbon(points: [[0, 0, 0], [1, 0, 0], [2, 1, 0]], width: 0.2),
      mesh("box").wireframe(width: 1.5)).write(o0)

must lex and parse as ``scene(...)`` positional arguments carrying nested ``Call``
nodes, chains, keyword arguments and nested array literals, in this checkout's own
compiler (``blender/noisemaker_blender/compiler``); no ``NM_REFERENCE_ROOT``, no
submodule, no effect-registry lookup.

Every name in the block (``scene``, ``blend``, ``billboard``, ``sprite``, ``line``,
``ribbon``, ``wireframe``, ``solid``, ``material``, ``mesh``) is a plain ``IDENT``
here: no Phase 2 name coins a keyword token, and the parse is driven purely by
position (ident, optional ``(args)``, repeated ``.call``). Semantics stay out of
the parser: under ``search render`` this checkout reports exactly two diagnostics,
``S001 "Unknown effect: 'scene'"`` for the chain head and ``S005`` ("write()
requires an input - cannot be first in chain") because the unresolved head leaves
an empty plan chain -- both semantic, neither a parse raise.

Two facts pinned below are load-bearing and easy to get wrong. First, ``solid``
*does* have an effect definition (``blender/noisemaker_blender/effects/synth/
solid.json``, namespace ``synth``): under ``search synth`` it compiles with zero
diagnostics, so its ``S001`` absence under ``search render`` is a namespace
accident, not a missing definition. Second, nested argument ``Call`` nodes are
never registry-resolved at all, so a bogus nested name yields the same two
diagnostics as the oracle -- the negative "not reported unknown" assertions below
are therefore *not* evidence of anything and are replaced with a test that pins
the non-resolution itself plus an exact diagnostics pin. Nothing in ``blender/``
needed a change: the parse of the whole block, each primitive alone, the one-line
form, multiline point arrays and every malformed variant already behaves as
pinned below.

Stdlib ``unittest`` only; no Blender, no GL, no pytest.
"""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "blender"))

from noisemaker_blender.compiler.compile import compile as dsl_compile  # noqa: E402
from noisemaker_blender.compiler.lexer import lex                       # noqa: E402
from noisemaker_blender.compiler.parser import parse                   # noqa: E402

# The oracle block, verbatim in shape (one argument per line for readability).
ORACLE = (
    "search render\n"
    "scene(\n"
    '  mesh("sphere").material(solid(color: [1, 0.5, 0.2]).blend(mode: "alpha", opacity: 0.5)),\n'
    "  billboard(width: 0.5, height: 0.5),\n"
    "  sprite(size: 0.3),\n"
    "  line(points: [[0, 0, 0], [1, 1, 0]], width: 2),\n"
    "  ribbon(points: [[0, 0, 0], [1, 0, 0], [2, 1, 0]], width: 0.2),\n"
    '  mesh("box").wireframe(width: 1.5)\n'
    ").write(o0)\n"
    "render(o0)\n"
)

NAMES = ["billboard", "blend", "line", "material", "mesh", "ribbon", "scene",
         "solid", "sprite", "wireframe"]

# Token kinds the whole block may use; no keyword is coined for a Phase 2 name.
ALLOWED_TOKENS = {"IDENT", "COLON", "COMMA", "DOT", "LPAREN", "RPAREN",
                  "LBRACKET", "RBRACKET", "NUMBER", "STRING", "SEARCH",
                  "RENDER", "WRITE", "OUTPUT_REF"}


def first_scene(ast):
    """The ``scene`` Call of the single plan in ``ast``."""
    return ast["plans"][0]["chain"][0]


def kwarg_names(node):
    """Sorted keyword names of a ``Call`` (empty when it has none)."""
    return sorted(node.get("kwargs") or {})


def sub_calls(node):
    """All ``Call`` nodes in a subtree, depth first."""
    found = []
    if isinstance(node, dict):
        if node.get("type") == "Call":
            found.append(node)
        for key in sorted(node):
            found.extend(sub_calls(node[key]))
    elif isinstance(node, list):
        for item in node:
            found.extend(sub_calls(item))
    return found


def kind(value):
    """``("Call", name)`` for a Call, ``(type, "-")`` otherwise."""
    if value.get("type") == "Call":
        return ("Call", value["name"])
    return (value.get("type"), "-")


def numbers(node):
    return [element["value"] for element in node["elements"]]


def unlocated(node):
    """The AST subtree with every ``loc`` removed (for shape comparison)."""
    if isinstance(node, dict):
        return {key: unlocated(value) for key, value in node.items() if key != "loc"}
    if isinstance(node, list):
        return [unlocated(item) for item in node]
    return node


class LexTests(unittest.TestCase):
    def setUp(self):
        self.tokens = [(t["type"], t["lexeme"]) for t in lex(ORACLE) if t["type"] != "EOF"]

    def test_every_phase2_name_is_a_plain_ident(self):
        for name in NAMES:
            kinds = {types for types, text in self.tokens if text == name}
            self.assertEqual({"IDENT"}, kinds, name)

    def test_no_phase2_name_coins_a_keyword_token(self):
        self.assertEqual(set(), {types for types, _ in self.tokens} - ALLOWED_TOKENS)

    def test_argument_keywords_are_ident_colon_pairs(self):
        for key in ("mode", "opacity", "width", "height", "size", "points", "color"):
            index = next(i for i, (_, text) in enumerate(self.tokens) if text == key)
            self.assertEqual("IDENT", self.tokens[index][0], key)
            self.assertEqual(("COLON", ":"), self.tokens[index + 1], key)

    def test_brackets_are_balanced_and_strings_are_unquoted(self):
        opens = sum(1 for types, _ in self.tokens if types == "LBRACKET")
        closes = sum(1 for types, _ in self.tokens if types == "RBRACKET")
        # color + outer line + 2 line points + outer ribbon + 3 ribbon points
        self.assertEqual(8, opens)
        self.assertEqual(opens, closes)
        self.assertEqual(["sphere", "alpha", "box"],
                         [text for types, text in self.tokens if types == "STRING"])


class OracleParseTests(unittest.TestCase):
    def setUp(self):
        self.ast = parse(lex(ORACLE))
        self.scene = first_scene(self.ast)

    def test_single_plan_starting_with_scene(self):
        self.assertEqual(1, len(self.ast["plans"]))
        self.assertEqual([("Call", "scene"), ("Write", "-")],
                         [kind(node) for node in self.ast["plans"][0]["chain"]])
        self.assertEqual("o0", self.ast["plans"][0]["write"]["name"])
        self.assertEqual("o0", self.ast["render"]["name"])

    def test_scene_takes_six_positional_arguments_and_no_kwargs(self):
        self.assertEqual(6, len(self.scene["args"]))
        self.assertEqual([], kwarg_names(self.scene))

    def test_argument_shapes_in_source_order(self):
        self.assertEqual(
            [("Chain", "-"), ("Call", "billboard"), ("Call", "sprite"),
             ("Call", "line"), ("Call", "ribbon"), ("Chain", "-")],
            [kind(arg) for arg in self.scene["args"]])

    def test_material_chain_carries_solid_then_blend(self):
        chain = self.scene["args"][0]["chain"]
        self.assertEqual([("Call", "mesh"), ("Call", "material")], [kind(n) for n in chain])
        self.assertEqual("sphere", chain[0]["args"][0]["value"])
        inner = chain[1]["args"][0]
        self.assertEqual("Chain", inner["type"])
        self.assertEqual([("Call", "solid"), ("Call", "blend")], [kind(n) for n in inner["chain"]])
        self.assertEqual([], inner["chain"][0]["args"])
        self.assertEqual([], inner["chain"][1]["args"])

    def test_blend_mode_and_opacity_keep_their_types(self):
        blend = self.scene["args"][0]["chain"][1]["args"][0]["chain"][1]
        self.assertEqual(["mode", "opacity"], kwarg_names(blend))
        self.assertEqual(("String", "alpha"),
                         (blend["kwargs"]["mode"]["type"], blend["kwargs"]["mode"]["value"]))
        self.assertEqual(("Number", 0.5),
                         (blend["kwargs"]["opacity"]["type"], blend["kwargs"]["opacity"]["value"]))

    def test_solid_color_is_a_three_element_array_literal(self):
        color = self.scene["args"][0]["chain"][1]["args"][0]["chain"][0]["kwargs"]["color"]
        self.assertEqual("ArrayLiteral", color["type"])
        self.assertEqual([1, 0.5, 0.2], numbers(color))
        self.assertEqual(["Number"] * 3, [e["type"] for e in color["elements"]])

    def test_billboard_and_sprite_keywords(self):
        billboard, sprite = self.scene["args"][1], self.scene["args"][2]
        self.assertEqual(["height", "width"], kwarg_names(billboard))
        self.assertEqual(0.5, billboard["kwargs"]["width"]["value"])
        self.assertEqual(0.5, billboard["kwargs"]["height"]["value"])
        self.assertEqual([], billboard["args"])
        self.assertEqual(["size"], kwarg_names(sprite))
        self.assertEqual(0.3, sprite["kwargs"]["size"]["value"])

    def test_line_points_are_nested_array_literals(self):
        line = self.scene["args"][3]
        self.assertEqual([], line["args"])
        self.assertEqual(["points", "width"], kwarg_names(line))
        points = line["kwargs"]["points"]
        self.assertEqual("ArrayLiteral", points["type"])
        self.assertEqual(2, len(points["elements"]))
        self.assertEqual([[0, 0, 0], [1, 1, 0]],
                         [numbers(point) for point in points["elements"]])
        self.assertEqual("ArrayLiteral", points["elements"][0]["type"])
        self.assertEqual(3, len(points["elements"][0]["elements"]))
        self.assertEqual(("Number", 2),
                         (line["kwargs"]["width"]["type"], line["kwargs"]["width"]["value"]))

    def test_ribbon_points_are_three_nested_array_literals(self):
        ribbon = self.scene["args"][4]
        self.assertEqual([], ribbon["args"])
        self.assertEqual(["points", "width"], kwarg_names(ribbon))
        self.assertEqual([[0, 0, 0], [1, 0, 0], [2, 1, 0]],
                         [numbers(point) for point in ribbon["kwargs"]["points"]["elements"]])
        self.assertEqual(0.2, ribbon["kwargs"]["width"]["value"])

    def test_wireframe_is_a_chain_element_after_mesh(self):
        chain = self.scene["args"][5]["chain"]
        self.assertEqual([("Call", "mesh"), ("Call", "wireframe")], [kind(n) for n in chain])
        self.assertEqual("box", chain[0]["args"][0]["value"])
        self.assertEqual(["width"], kwarg_names(chain[1]))
        self.assertEqual(1.5, chain[1]["kwargs"]["width"]["value"])

    def test_all_ten_call_names_are_reachable_in_one_tree(self):
        found = sorted({call["name"] for call in sub_calls(self.ast["plans"])})
        self.assertEqual(NAMES, found)

    def test_nested_kwargs_never_hoist_onto_scene(self):
        # A regression that flattens the arguments would show up as extra keys.
        self.assertEqual([], list(self.scene.get("kwargs") or {}))
        # the wireframe argument is a Chain, not a Call, so it is not listed
        self.assertEqual([["height", "width"], ["size"], ["points", "width"],
                          ["points", "width"]],
                         [kwarg_names(arg) for arg in self.scene["args"] if arg["type"] == "Call"])

    def test_parse_is_deterministic(self):
        self.assertEqual(self.ast, parse(lex(ORACLE)))


class SeparateFormTests(unittest.TestCase):
    """Each primitive parses alone, plus the one-line and multiline forms."""

    def parse_ok(self, body):
        return parse(lex("search render\n" + body + "\nrender(o0)\n"))

    def test_each_primitive_alone(self):
        cases = {
            "billboard": ("billboard(width: 0.5, height: 0.5)",
                          [("Call", "billboard")], ["height", "width"]),
            "sprite": ("sprite(size: 0.3)", [("Call", "sprite")], ["size"]),
            "line": ("line(points: [[0, 0, 0], [1, 1, 0]], width: 2)",
                     [("Call", "line")], ["points", "width"]),
            "ribbon": ("ribbon(points: [[0, 0, 0], [1, 0, 0], [2, 1, 0]], width: 0.2)",
                       [("Call", "ribbon")], ["points", "width"]),
            "wireframe": ('mesh("box").wireframe(width: 1.5)',
                          [("Call", "mesh"), ("Call", "wireframe")], ["width"]),
            "blend": ('mesh("sphere").material(solid(color: [1, 0.5, 0.2])'
                      '.blend(mode: "add", opacity: 0.5))',
                      [("Call", "mesh"), ("Call", "material")], []),
        }
        for name, (body, chain, last_kwargs) in sorted(cases.items()):
            with self.subTest(primitive=name):
                ast = self.parse_ok("scene(%s).write(o0)" % body)
                argument = first_scene(ast)["args"][0]
                element = argument["chain"] if argument["type"] == "Chain" else [argument]
                self.assertEqual(chain, [kind(node) for node in element])
                self.assertEqual(last_kwargs, kwarg_names(element[-1]))

    def test_blend_add_mode_reaches_the_deepest_call(self):
        ast = self.parse_ok('scene(mesh("s").material(solid(color: [0, 0, 0])'
                            '.blend(mode: "add", opacity: 0.5))).write(o0)')
        blend = sub_calls(ast["plans"])[-1]
        self.assertEqual("blend", blend["name"])
        self.assertEqual("add", blend["kwargs"]["mode"]["value"])
        self.assertEqual(["mode", "opacity"], kwarg_names(blend))

    def test_single_line_oracle_matches_multiline_parse(self):
        inline = " ".join(ORACLE.replace("scene(\n", "scene( ").split("\n"))
        self.assertEqual(unlocated(parse(lex(ORACLE))), unlocated(parse(lex(inline))))

    def test_multiline_points_and_chain_split_across_lines(self):
        ast = self.parse_ok('scene(line(\n  points: [\n    [0, 0, 0],\n    [1, 1, 0]\n'
                            '  ],\n  width: 2\n), mesh("b")\n  .wireframe(width: 1.5)\n'
                            ").write(o0)")
        line, chain = first_scene(ast)["args"]
        self.assertEqual([[0, 0, 0], [1, 1, 0]],
                         [numbers(p) for p in line["kwargs"]["points"]["elements"]])
        self.assertEqual([("Call", "mesh"), ("Call", "wireframe")],
                         [kind(n) for n in chain["chain"]])

    def test_trailing_comma_and_semicolon(self):
        ast = self.parse_ok("scene(billboard(width: 0.5, height: 0.5,), sprite(size: 0.3),);")
        self.assertEqual(2, len(first_scene(ast)["args"]))

    def test_keyword_named_like_a_primitive_is_not_a_call(self):
        ast = self.parse_ok("scene(line: 2, ribbon: 3).write(o0)")
        scene = first_scene(ast)
        self.assertEqual([], scene["args"])
        self.assertEqual(["line", "ribbon"], kwarg_names(scene))
        self.assertEqual([("Call", "scene")], [kind(n) for n in sub_calls(ast["plans"])])

    def test_primitive_as_a_statement_starter(self):
        ast = self.parse_ok('billboard(width: 0.5, height: 0.5).write(o0)')
        self.assertEqual([("Call", "billboard"), ("Write", "-")],
                         [kind(n) for n in ast["plans"][0]["chain"]])

    def test_positional_and_keyword_mix_parses(self):
        ast = self.parse_ok("scene(billboard(0.5, height: 0.5)).write(o0)")
        billboard = first_scene(ast)["args"][0]
        self.assertEqual(1, len(billboard["args"]))
        self.assertEqual(0.5, billboard["args"][0]["value"])
        self.assertEqual(["height"], kwarg_names(billboard))


class LocatedErrorTests(unittest.TestCase):
    """Malformed Phase 2 blocks raise located ``SyntaxError``, never crash."""

    def assert_located(self, body):
        with self.assertRaises(SyntaxError) as caught:
            parse(lex("search render\n" + body + "\n"))
        self.assertIn("line", str(caught.exception))

    def test_missing_comma_between_kwargs(self):
        self.assert_located("scene(line(points: [[0, 0, 0], [1, 1, 0]] width: 2))")

    def test_unclosed_points_array(self):
        self.assert_located("scene(line(points: [[0, 0, 0], [1, 1, 0], width: 2))")

    def test_unclosed_scene_argument_list(self):
        self.assert_located("scene(sprite(size: 0.3)")

    def test_write_inside_an_argument_is_rejected(self):
        self.assert_located("scene(sprite(size: 0.3).write(o1))")

    def test_write_inside_a_primitive_chain_is_rejected(self):
        self.assert_located('scene(mesh("box").wireframe(width: 1.5).write(o1))')

    def test_unterminated_string_in_blend_mode(self):
        self.assert_located('scene(mesh("s").material(solid().blend(mode: "alpha)))')


class CompileTests(unittest.TestCase):
    """Registry lookup stays semantic, and it is pinned, not assumed.

    The oracle's own diagnostics are pinned exactly: ``S001`` for ``scene`` plus
    ``S005`` for the write that lost its input. The remaining tests pin the two
    behaviours that make the Phase 2 names' *absence* from the diagnostics
    uninformative, so no test below claims "primitive X is known".
    """

    def oracle_diagnostics(self):
        return [(d["code"], d["message"]) for d in dsl_compile(ORACLE)["diagnostics"]]

    def test_oracle_compiles_into_one_plan_with_its_write(self):
        program = dsl_compile(ORACLE)
        self.assertEqual(1, len(program["plans"]))
        self.assertEqual({"kind": "output", "name": "o0"}, program["plans"][0]["write"])
        self.assertEqual("o0", program["render"])

    def test_oracle_diagnostics_are_exactly_s001_scene_plus_s005(self):
        self.assertEqual(
            [("S001", "Unknown effect: 'scene'"),
             ("S005", "write() requires an input - cannot be first in chain: '[Write]'")],
            self.oracle_diagnostics())

    def test_unresolved_head_leaves_the_plan_chain_empty(self):
        # The S005 above is a consequence of this, not of any Phase 2 nesting.
        self.assertEqual([], dsl_compile(ORACLE)["plans"][0]["chain"])

    def test_nested_argument_calls_are_never_registry_resolved(self):
        # Swap in a name that cannot exist at every nested position: the
        # diagnostics are unchanged, so nested names contribute none.
        garbage = dsl_compile("search render\nscene(zzznest(width: 0.5)).write(o0)\n")
        self.assertEqual([code for code, _ in self.oracle_diagnostics()],
                         [d["code"] for d in garbage["diagnostics"]])
        self.assertEqual("Unknown effect: 'scene'",
                         garbage["diagnostics"][0]["message"])
        # Same for a keyword argument that happens to be named like a primitive.
        head, tail = dsl_compile("search render\nscene(alpha: 1).write(o0)\n")["diagnostics"]
        self.assertEqual([("S001", "Unknown effect: 'scene'"),
                          ("S005", "write() requires an input - cannot be first in chain: '[Write]'")],
                         [(head["code"], head["message"]), (tail["code"], tail["message"])])

    def test_no_diagnostic_is_about_syntax(self):
        diagnostics = dsl_compile(ORACLE)["diagnostics"]
        self.assertEqual({"S001", "S005"}, {d["code"] for d in diagnostics})
        self.assertFalse([d for d in diagnostics
                          if "Expect" in d.get("message", "")
                          or "Expected" in d.get("message", "")])

    def test_solid_is_a_real_synth_effect_not_a_missing_definition(self):
        # effects/synth/solid.json exists, so under its own namespace the same
        # call resolves: no diagnostic and a two-long chain (solid + _write).
        program = dsl_compile("search synth\nsolid(color: [1, 0.5, 0.2]).write(o0)\n")
        self.assertEqual([], program["diagnostics"])
        self.assertEqual(2, len(program["plans"][0]["chain"]))
        self.assertEqual("synth.solid", program["plans"][0]["chain"][0]["op"])
        # ...while under `search render` it is only absent by namespace accident.
        render = dsl_compile("search render\nsolid(color: [1, 0.5, 0.2]).write(o0)\n")
        self.assertEqual("Unknown effect: 'solid'", render["diagnostics"][0]["message"])

    def test_top_level_primitives_are_unknown_under_search_render(self):
        # Chain heads *are* resolved, unlike nested argument calls.
        for body, name in (('mesh("box").wireframe(width: 1.5)', "mesh"),
                           ("billboard(width: 0.5, height: 0.5)", "billboard")):
            with self.subTest(primitive=name):
                program = dsl_compile("search render\n" + body + ".write(o0)\n")
                messages = [d.get("message") for d in program["diagnostics"]]
                self.assertIn("Unknown effect: '%s'" % name, messages)


if __name__ == "__main__":
    unittest.main()
