#!/usr/bin/env python3
"""W26 Phase 2 ``scene()`` ``.deform()`` meshes in the 2.x DSL (``noisemaker-for-blender``).

Scope: the canonical W26 Phase 2 block

    scene(
      mesh("box").deform(mode: "twist", strength: 0.5),
      mesh("box").deform(mode: "bend", strength: 0.5),
      mesh("box").deform(mode: "taper", strength: 0.5),
      mesh("plane").deform(mode: "wave", strength: 0.2, frequency: 3, phase: 1.5),
      mesh("sphere").deform(mode: "noise", strength: 0.15, frequency: 2, seed: 42),
      mesh("plane").deform(mode: "heightMap", strength: 0.5, frequency: 1, heightMap: o1),
      mesh("box").deform(mode: "twist", strength: 0.5)
        .iterate(deform: 3, mode: "twist", strength: 0.5)).write(o0)

must lex and parse in this checkout's own compiler
(``blender/noisemaker_blender/compiler``); no ``NM_REFERENCE_ROOT``, no submodule,
no effect-registry lookup, no Blender, no GL, no pytest.

What the parser actually does with this block, and what is pinned below:

  * ``deform`` is a plain ``IDENT``; nothing coins a keyword for it or for any of
    the six mode strings. ``mode:`` values are ordinary ``String`` nodes, so a
    ``heightMap`` mode is *not* reinterpreted and the six modes differ only in
    which keyword names follow.
  * ``heightMap: o1`` is *not* a ``String``: the lexer matches surface references
    before identifiers, so the value is ``{type:'OutputRef', name:'o1'}`` -- an
    asymmetry with the ``mode`` keyword that is easy to get wrong. ``.write(o1)``
    likewise produces an ``OutputRef`` surface, never a plain name string.
  * ``iterate(deform: 3, ...)`` keeps its ``deform`` binder as a ``Number`` kwarg
    named ``deform``. Nothing in the parser distinguishes a binder from a
    positional call argument by name, so ``deform(...)`` may also appear as the
    positional argument next to that binder, and the two stay separate nodes.
  * Semantics stay out of the parser: under ``search render`` the block reports
    exactly ``S001`` for ``scene`` plus ``S005`` for the write that lost its
    input, and the plan chain is empty. No ``S00x``/``P00x`` syntax diagnostic
    appears anywhere.

No file under ``blender/`` needed a change: every mode, the ``OutputRef`` value,
the binder form, each primitive alone, the one-line and multiline spellings and
every malformed variant already behave as pinned here.

Stdlib ``unittest`` only. Run with:

    PYTHONPATH=blender python3 -m unittest discover -s parity \\
        -p test_dsl_scene_deform_2x.py -v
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
    '  mesh("box").deform(mode: "twist", strength: 0.5),\n'
    '  mesh("box").deform(mode: "bend", strength: 0.5),\n'
    '  mesh("box").deform(mode: "taper", strength: 0.5),\n'
    '  mesh("plane").deform(mode: "wave", strength: 0.2, frequency: 3, phase: 1.5),\n'
    '  mesh("sphere").deform(mode: "noise", strength: 0.15, frequency: 2, seed: 42),\n'
    '  mesh("plane").deform(mode: "heightMap", strength: 0.5, frequency: 1,'
    " heightMap: o1),\n"
    '  mesh("box").deform(mode: "twist", strength: 0.5)'
    ".iterate(deform: 3, mode: \"twist\", strength: 0.5)\n"
    ").write(o0)\n"
    "render(o0)\n"
)

MODES = ["twist", "bend", "taper", "wave", "noise", "heightMap"]

# Token kinds the whole block may use; ``deform`` and every mode are IDENT/STRING.
ALLOWED_TOKENS = {"IDENT", "COLON", "COMMA", "DOT", "LPAREN", "RPAREN",
                  "NUMBER", "STRING", "SEARCH", "RENDER", "WRITE", "OUTPUT_REF"}


def parse_ok(body, namespace="render"):
    """Parse a one-plan program whose body is ``body`` and whose tail is render(o0)."""
    return parse(lex("search %s\n%s\nrender(o0)\n" % (namespace, body)))


def chain_of(body, namespace="render"):
    return parse_ok(body, namespace)["plans"][0]["chain"]


def deform_of(body):
    """The ``deform`` Call of ``mesh(...).deform(...).write(...)``."""
    return chain_of(body)[1]


def kind(node):
    if not isinstance(node, dict):
        return node
    if node.get("type") == "Call":
        return ("Call", node["name"])
    return (node.get("type"), "-")


def kinds(nodes):
    return [kind(node) for node in nodes]


def kwarg_names(node):
    return sorted(node.get("kwargs") or {})


def kwarg(node, key):
    return (node["kwargs"][key]["type"], node["kwargs"][key]["value"])


def first_scene(ast):
    return ast["plans"][0]["chain"][0]


def sub_calls(node, found=None):
    found = [] if found is None else found
    if isinstance(node, dict):
        if node.get("type") == "Call":
            found.append(node)
        for key in sorted(node):
            sub_calls(node[key], found)
    elif isinstance(node, list):
        for item in node:
            sub_calls(item, found)
    return found


def unlocated(node):
    if isinstance(node, dict):
        return {key: unlocated(value) for key, value in node.items() if key != "loc"}
    if isinstance(node, list):
        return [unlocated(item) for item in node]
    return node


class LexTests(unittest.TestCase):
    def setUp(self):
        self.tokens = [(t["type"], t["lexeme"]) for t in lex(ORACLE) if t["type"] != "EOF"]

    def test_deform_is_a_plain_ident_and_modes_are_string_values(self):
        self.assertEqual({"IDENT"},
                         {types for types, lexeme in self.tokens if lexeme == "deform"})
        for mode in MODES[:5]:
            kinds_seen = {types for types, lexeme in self.tokens if lexeme == mode}
            self.assertEqual({"STRING"}, kinds_seen, mode)
        # ``heightMap`` is the only spelling that is both a key and a value: IDENT
        # as the kwarg name, STRING as the mode. Neither is a keyword token.
        self.assertEqual(["STRING", "IDENT"],
                         [types for types, lexeme in self.tokens
                          if lexeme == "heightMap"])

    def test_mode_strings_keep_their_spelling(self):
        strings = [lexeme for types, lexeme in self.tokens if types == "STRING"]
        self.assertEqual(["box", "twist", "box", "bend", "box", "taper", "plane",
                          "wave", "sphere", "noise", "plane", "heightMap", "box",
                          "twist", "twist"], strings)

    def test_height_map_value_lexes_as_output_ref_not_a_string(self):
        refs = [lexeme for types, lexeme in self.tokens if types == "OUTPUT_REF"]
        # heightMap: o1, the .write(o0) target and render(o0)
        self.assertEqual(["o1", "o0", "o0"], refs)
        # The reference never also appears as a bare IDENT or a quoted STRING.
        self.assertNotIn("o1", [lexeme for types, lexeme in self.tokens
                                if types in ("IDENT", "STRING")])

    def test_no_deform_name_coins_a_keyword_token(self):
        self.assertEqual(set(), {types for types, _ in self.tokens} - ALLOWED_TOKENS)

    def test_keyword_keys_are_ident_colon_pairs(self):
        # Self-check: every token that precedes a COLON outside the string is an
        # IDENT, so a kwarg key can never be a keyword token or a string.
        for index, (types, text) in enumerate(self.tokens[:-1]):
            if self.tokens[index + 1][0] == "COLON":
                self.assertEqual("IDENT", types, text)
        keys = {text for (types, text), (nxt, _) in
                zip(self.tokens, self.tokens[1:]) if nxt == "COLON"}
        self.assertEqual({"mode", "strength", "frequency", "phase", "seed",
                          "heightMap", "deform"}, keys)


class OracleParseTests(unittest.TestCase):
    def setUp(self):
        self.ast = parse(lex(ORACLE))
        self.scene = first_scene(self.ast)

    def test_single_plan_scene_then_write(self):
        self.assertEqual(1, len(self.ast["plans"]))
        self.assertEqual([("Call", "scene"), ("Write", "-")],
                         kinds(self.ast["plans"][0]["chain"]))
        self.assertEqual("o0", self.ast["plans"][0]["write"]["name"])

    def test_scene_takes_seven_positional_chains_and_no_kwargs(self):
        self.assertEqual(7, len(self.scene["args"]))
        self.assertEqual([], list(self.scene.get("kwargs") or {}))
        self.assertEqual(["Chain"] * 7, [arg["type"] for arg in self.scene["args"]])

    def test_each_argument_is_mesh_then_deform(self):
        for index, argument in enumerate(self.scene["args"][:6]):
            with self.subTest(index=index):
                self.assertEqual([("Call", "mesh"), ("Call", "deform")],
                                 kinds(argument["chain"]))
                self.assertEqual(["box", "box", "box", "plane", "sphere", "plane"][index],
                                 argument["chain"][0]["args"][0]["value"])

    def test_six_modes_reach_their_own_deform_in_source_order(self):
        self.assertEqual(MODES,
                         [arg["chain"][1]["kwargs"]["mode"]["value"]
                          for arg in self.scene["args"][:6]])

    def test_mode_and_strength_keep_their_node_types(self):
        for argument in self.scene["args"][:6]:
            deform = argument["chain"][1]
            self.assertEqual("String", deform["kwargs"]["mode"]["type"])
            self.assertEqual("Number", deform["kwargs"]["strength"]["type"])
            self.assertEqual([], deform["args"])

    def test_wave_keywords(self):
        wave = self.scene["args"][3]["chain"][1]
        self.assertEqual(["frequency", "mode", "phase", "strength"], kwarg_names(wave))
        self.assertEqual(("Number", 0.2), kwarg(wave, "strength"))
        self.assertEqual(("Number", 3), kwarg(wave, "frequency"))
        self.assertEqual(("Number", 1.5), kwarg(wave, "phase"))

    def test_noise_keywords(self):
        noise = self.scene["args"][4]["chain"][1]
        self.assertEqual(["frequency", "mode", "seed", "strength"], kwarg_names(noise))
        self.assertEqual(("Number", 0.15), kwarg(noise, "strength"))
        self.assertEqual(("Number", 2), kwarg(noise, "frequency"))
        self.assertEqual(("Number", 42), kwarg(noise, "seed"))

    def test_height_map_keywords_and_the_output_ref_value(self):
        height = self.scene["args"][5]["chain"][1]
        self.assertEqual(["frequency", "heightMap", "mode", "strength"],
                         kwarg_names(height))
        self.assertEqual("String", height["kwargs"]["mode"]["type"])
        self.assertEqual("heightMap", height["kwargs"]["mode"]["value"])
        self.assertEqual({"type": "OutputRef", "name": "o1"},
                         height["kwargs"]["heightMap"])

    def test_height_map_value_is_not_a_number_and_not_a_string(self):
        height = self.scene["args"][5]["chain"][1]["kwargs"]["heightMap"]
        self.assertEqual("OutputRef", height["type"])
        self.assertNotIn("value", height)
        self.assertNotIn("loc", height)

    def test_iterate_chain_keeps_its_deform_binder(self):
        last = self.scene["args"][6]["chain"]
        self.assertEqual([("Call", "mesh"), ("Call", "deform"), ("Call", "iterate")],
                         kinds(last))
        iterate = last[2]
        self.assertEqual([], iterate["args"])
        self.assertEqual(["deform", "mode", "strength"], kwarg_names(iterate))
        self.assertEqual(("Number", 3), kwarg(iterate, "deform"))
        self.assertEqual(("String", "twist"), kwarg(iterate, "mode"))
        self.assertEqual(("Number", 0.5), kwarg(iterate, "strength"))

    def test_the_binder_and_the_deform_call_are_separate_nodes(self):
        chain = self.scene["args"][6]["chain"]
        self.assertEqual(["mesh", "deform", "iterate"],
                         [node["name"] for node in chain])
        self.assertIsNot(chain[1], chain[2])
        self.assertEqual(1, sum(1 for call in sub_calls(chain)
                                if call["name"] == "deform"))
        self.assertNotIn("deform", chain[1].get("kwargs") or {})

    def test_only_the_binder_is_a_number_named_deform(self):
        numbers = [node for node in sub_calls(self.ast["plans"])
                   if "deform" in (node.get("kwargs") or {})
                   and node["kwargs"]["deform"]["type"] == "Number"]
        self.assertEqual(1, len(numbers))
        self.assertEqual("iterate", numbers[0]["name"])

    def test_seven_deform_calls_sit_beside_scene_mesh_and_iterate(self):
        found = sorted({call["name"] for call in sub_calls(self.ast["plans"])})
        self.assertEqual(["deform", "iterate", "mesh", "scene"], found)
        # Six standalone .deform() args plus the chained one on the iterate arg.
        self.assertEqual(7, sum(1 for call in sub_calls(self.ast["plans"])
                                if call["name"] == "deform"))

    def test_parse_is_deterministic(self):
        self.assertEqual(self.ast, parse(lex(ORACLE)))


class EachModeAloneTests(unittest.TestCase):
    """Each of the six modes parses alone and keeps the keyword list the oracle uses."""

    CASES = {
        "twist": ('mesh("box").deform(mode: "twist", strength: 0.5)',
                  ["mode", "strength"]),
        "bend": ('mesh("box").deform(mode: "bend", strength: 0.5)',
                 ["mode", "strength"]),
        "taper": ('mesh("box").deform(mode: "taper", strength: 0.5)',
                  ["mode", "strength"]),
        "wave": ('mesh("plane").deform(mode: "wave", strength: 0.2, frequency: 3, '
                 'phase: 1.5)', ["frequency", "mode", "phase", "strength"]),
        "noise": ('mesh("sphere").deform(mode: "noise", strength: 0.15, '
                  'frequency: 2, seed: 42)', ["frequency", "mode", "seed", "strength"]),
        "heightMap": ('mesh("plane").deform(mode: "heightMap", strength: 0.5, '
                      'frequency: 1, heightMap: o1)',
                      ["frequency", "heightMap", "mode", "strength"]),
    }

    def test_each_mode_alone(self):
        for mode, (body, expected) in sorted(self.CASES.items()):
            with self.subTest(mode=mode):
                chain = chain_of(body + ".write(o0)")
                self.assertEqual([("Call", "mesh"), ("Call", "deform"),
                                  ("Write", "-")], kinds(chain))
                self.assertEqual(mode, chain[1]["kwargs"]["mode"]["value"])
                self.assertEqual(expected, kwarg_names(chain[1]))

    def test_each_mode_is_accepted_as_a_written_plan_head(self):
        for mode, (body, _) in sorted(self.CASES.items()):
            with self.subTest(mode=mode):
                plan = parse_ok(body + ".write(o1)")["plans"][0]
                self.assertEqual("o1", plan["write"]["name"])
                self.assertEqual("OutputRef", plan["write"]["type"])


class KeywordSpellingTests(unittest.TestCase):
    """Values keep their node type, and the parser never validates a mode name."""

    def test_unquoted_mode_is_an_ident_and_still_parses(self):
        node = deform_of('mesh("box").deform(mode: twist).write(o0)')["kwargs"]["mode"]
        self.assertEqual({"type": "Ident", "name": "twist"}, node)

    def test_mode_string_is_never_whitelisted(self):
        for mode in ("twist", "BRICK", "heightmap", ""):
            with self.subTest(mode=mode):
                deform = deform_of('mesh("box").deform(mode: "%s").write(o0)' % mode)
                self.assertEqual(mode, deform["kwargs"]["mode"]["value"])

    def test_negative_and_computed_strength_fold(self):
        self.assertEqual(("Number", -0.5),
                         kwarg(deform_of('mesh("p").deform(strength: -0.5).write(o0)'),
                               "strength"))
        self.assertEqual(("Number", 7),
                         kwarg(deform_of('mesh("p").deform(strength: 2 * 3 + 1)'
                                         ".write(o0)"), "strength"))

    def test_unknown_deform_keyword_is_kept_verbatim(self):
        self.assertEqual(["zzz"], kwarg_names(deform_of('mesh("p").deform(zzz: 1)'
                                                       ".write(o0)")))

    def test_duplicate_keyword_last_wins(self):
        deform = deform_of('mesh("p").deform(mode: "wave", mode: "twist").write(o0)')
        self.assertEqual(("String", "twist"), kwarg(deform, "mode"))

    def test_kwarg_source_order_is_preserved(self):
        deform = deform_of('mesh("p").deform(strength: 0.5, mode: "twist", '
                           "frequency: 2).write(o0)")
        self.assertEqual(["strength", "mode", "frequency"], list(deform["kwargs"]))

    def test_positional_mode_keeps_the_mixed_flag(self):
        deform = deform_of('mesh("p").deform("twist", strength: 0.5).write(o0)')
        self.assertEqual(["twist"], [arg["value"] for arg in deform["args"]])
        self.assertTrue(deform.get("_mixedArgs"))
        self.assertEqual(("Number", 0.5), kwarg(deform, "strength"))

    def test_height_map_accepts_a_source_ref(self):
        deform = deform_of('mesh("p").deform(mode: "heightMap", heightMap: s1)'
                           ".write(o0)")
        self.assertEqual({"type": "SourceRef", "name": "s1"},
                         deform["kwargs"]["heightMap"])

    def test_height_map_without_the_reference_still_parses(self):
        deform = deform_of('mesh("p").deform(mode: "heightMap").write(o0)')
        self.assertEqual(["mode"], kwarg_names(deform))

    def test_nested_call_and_comment_forms(self):
        deform = deform_of('mesh("p").deform(/* c */ mode /* c */ : "wave")'
                           ".write(o0)")
        self.assertEqual(("String", "wave"), kwarg(deform, "mode"))
        empty = deform_of('mesh("p").deform(/* only a comment */).write(o0)')
        self.assertEqual([], empty["args"])
        self.assertFalse(empty.get("kwargs"))

    def test_nested_call_value_is_transformed(self):
        value = deform_of('mesh("p").deform(strength: osc(speed: 2)).write(o0)')
        self.assertEqual("Oscillator", value["kwargs"]["strength"]["type"])


class ChainShapeTests(unittest.TestCase):
    def test_two_deforms_on_one_mesh_stay_in_order(self):
        chain = chain_of('mesh("box").deform(mode: "bend", strength: 0.5)'
                         '.deform(mode: "taper", strength: 1).write(o0)')
        self.assertEqual([("Call", "mesh"), ("Call", "deform"), ("Call", "deform"),
                          ("Write", "-")], kinds(chain))
        self.assertEqual(["bend", "taper"],
                         [node["kwargs"]["mode"]["value"] for node in chain[1:3]])

    def test_deform_as_a_statement_starter(self):
        self.assertEqual([("Call", "deform"), ("Write", "-")],
                         kinds(chain_of('deform(mode: "bend").write(o0)')))

    def test_whitespace_and_line_breaks_around_dots(self):
        self.assertEqual([("Call", "mesh"), ("Call", "deform"), ("Write", "-")],
                         kinds(chain_of('mesh("p") .deform (mode: "bend") '
                                        ".write(o0)")))
        self.assertEqual(
            [("Call", "mesh"), ("Call", "deform"), ("Call", "iterate"), ("Write", "-")],
            kinds(chain_of('mesh("b")\n  .deform(mode: "twist", strength: 0.5)\n'
                           "  .iterate(deform: 3)\n  .write(o0)")))

    def test_multiline_deform_call_matches_one_line(self):
        inline = 'mesh("plane").deform(mode: "wave", strength: 0.2, frequency: 3, ' \
                 "phase: 1.5).write(o0)"
        spread = ('mesh("plane").deform(\n  mode: "wave",\n  strength: 0.2,\n'
                  "  frequency: 3,\n  phase: 1.5\n).write(o0)")
        self.assertEqual(unlocated(parse_ok(inline)), unlocated(parse_ok(spread)))

    def test_trailing_comma_before_rparen(self):
        deform = deform_of('mesh("box").deform(mode: "twist",).write(o0)')
        self.assertEqual(["mode"], kwarg_names(deform))


class IterateBinderTests(unittest.TestCase):
    def test_binder_only_iterate_has_no_positional_arguments(self):
        call = chain_of("iterate(deform: 3).write(o0)")[0]
        self.assertEqual([], call["args"])
        self.assertEqual(["deform"], kwarg_names(call))
        self.assertEqual(("Number", 3), kwarg(call, "deform"))

    def test_binder_survives_a_positional_deform_argument(self):
        chain = chain_of('iterate(deform: 3, deform(mode: "wave", strength: 0.2))'
                         ".write(o0)")
        self.assertEqual([("Call", "iterate"), ("Write", "-")], kinds(chain))
        self.assertEqual(("Number", 3), kwarg(chain[0], "deform"))
        self.assertEqual(1, len(chain[0]["args"]))
        argument = chain[0]["args"][0]
        self.assertEqual(("Call", "deform"), kind(argument))
        self.assertEqual(["mode", "strength"], kwarg_names(argument))

    def test_nested_iterate_same_name_binders_stay_separate(self):
        outer = chain_of("iterate(deform: 2, iterate(deform: 3, "
                         'deform(mode: "noise"))).write(o0)')[0]
        inner = outer["args"][0]
        self.assertEqual(("Number", 2), kwarg(outer, "deform"))
        self.assertEqual("iterate", inner["name"])
        self.assertEqual(("Number", 3), kwarg(inner, "deform"))
        self.assertEqual(("Call", "deform"), kind(inner["args"][0]))

    def test_binder_is_not_a_keyword_token_either(self):
        types_seen = {t["type"] for t in lex("search render\niterate(deform: 3)"
                                            ".write(o0)\n") if t["type"] != "EOF"}
        self.assertEqual(set(), types_seen - ALLOWED_TOKENS)


class LocatedErrorTests(unittest.TestCase):
    """Malformed ``.deform()`` calls raise located ``SyntaxError``, never crash."""

    def assert_located(self, body, code="P002"):
        with self.assertRaises(SyntaxError) as caught:
            parse(lex("search render\n" + body + "\n"))
        message = str(caught.exception)
        self.assertIn("line", message)
        diagnostic = getattr(caught.exception, "diagnostic", None) or {}
        self.assertEqual(code, diagnostic.get("code"))
        self.assertEqual("lexer" if code.startswith("L") else "parser",
                         diagnostic.get("stage"))

    def test_missing_comma_between_kwargs(self):
        self.assert_located('mesh("b").deform(mode: "wave" strength: 0.2).write(o0)')

    def test_missing_colon(self):
        self.assert_located('mesh("b").deform(mode "twist").write(o0)')

    def test_missing_value(self):
        self.assert_located('mesh("b").deform(mode:).write(o0)', code="P001")

    def test_unclosed_deform_argument_list(self):
        self.assert_located('mesh("b").deform(mode: "twist".write(o0)')

    def test_unterminated_mode_string(self):
        self.assert_located('mesh("b").deform(mode: "twist).write(o0)', code="L002")

    def test_write_inside_a_deform_argument_is_rejected(self):
        self.assert_located('scene(mesh("b").deform(mode: "twist").write(o1))',
                            code="P005")


class CompileTests(unittest.TestCase):
    """Registry lookup stays semantic: the deform block yields no syntax diagnostic.

    The exact diagnostics are pinned so no test can drift into claiming that
    ``mesh`` or ``deform`` is a known effect: neither name has a definition
    (``effects/*/`` ships ``meshLoader``/``meshRender``, no ``mesh``/``deform``),
    and the nested arguments are never registry-resolved at all.
    """

    def diagnostics(self):
        return [(d["code"], d["message"]) for d in dsl_compile(ORACLE)["diagnostics"]]

    def test_oracle_compiles_into_one_plan(self):
        program = dsl_compile(ORACLE)
        self.assertEqual(1, len(program["plans"]))
        self.assertEqual({"kind": "output", "name": "o0"}, program["plans"][0]["write"])
        self.assertEqual("o0", program["render"])

    def test_diagnostics_are_exactly_s001_scene_plus_s005(self):
        self.assertEqual(
            [("S001", "Unknown effect: 'scene'"),
             ("S005", "write() requires an input - cannot be first in chain: "
                      "'[Write]'")],
            self.diagnostics())

    def test_plan_chain_is_empty_and_no_syntax_diagnostic_appears(self):
        self.assertEqual([], dsl_compile(ORACLE)["plans"][0]["chain"])
        self.assertEqual({"S001", "S005"}, {d["code"] for d in
                                           dsl_compile(ORACLE)["diagnostics"]})

    def test_each_mode_diagnoses_only_the_unresolved_chain_head(self):
        for mode in MODES:
            with self.subTest(mode=mode):
                messages = [d["message"] for d in dsl_compile(
                    'search render\nmesh("box").deform(mode: "%s", strength: 0.5)'
                    ".write(o0)\n" % mode)["diagnostics"]]
                self.assertEqual(["Unknown effect: 'mesh'",
                                  "Unknown effect: 'deform'",
                                  "write() requires an input - cannot be first in "
                                  "chain: '[Write]'"], messages)

    def test_nested_deform_arguments_are_never_registry_resolved(self):
        # ``heightMap: o1`` and the binder ``deform: 3`` add no diagnostic at all.
        bare = dsl_compile('search render\nscene(mesh("box").deform(strength: 0.5))'
                           ".write(o0)\n")["diagnostics"]
        full = dsl_compile('search render\nscene(mesh("box").deform(mode: "heightMap",'
                           " heightMap: o1).iterate(deform: 3)).write(o0)\n")["diagnostics"]
        self.assertEqual([d["code"] for d in bare], [d["code"] for d in full])


if __name__ == "__main__":
    unittest.main()
