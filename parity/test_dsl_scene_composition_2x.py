#!/usr/bin/env python3
"""W26 Phase 1 scene-composition grammar in the 2.x DSL (lex + parse only).

Scope: the canonical W26 Phase 1 program

    scene(camera(projection: "orthographic", height: 4),
          fog(mode: "linear", near: 2, far: 12, color: hsl(h: 0.5, s: 0.8, l: 0.55)),
          replicate(copies: 4, translation: [1, 0, 0], mesh("box")),
          iterate(i: 4, mesh("sphere", pos: [1.7 * cos(i.index / i.count), 0, 0])
                  .material(solid(color: colorMix([1, 0, 0], [0, 0, 1], 0.5, "hsl")))),
          mesh("grid", width: 2, height: 2, segX: 4, segY: 4)).write(o0)

plus the scalar-expression forms ``map(0.5, [0, 1], [0, 10])``,
``snoise(1, 2, 3, seed: 7)`` and real (float) division ``1 / 4 == 0.25``.

Everything runs against this checkout's own compiler
(``blender/noisemaker_blender/compiler``): no ``NM_REFERENCE_ROOT``, no
submodule, no effect-registry entry, no reference harness. ``scene``,
``camera``, ``fog``, ``replicate``, ``iterate``, ``cos``, ``colorMix`` and
``snoise`` are ordinary identifiers (absent from ``RESERVED_KEYWORDS``), so the
grammar resolves every one of them by position:

  * a bare ident followed by ``(`` is a call, wherever it appears - top level,
    nested argument, or a chain element inside an argument
    (``mesh("sphere", ...).material(...)``);
  * ``IDENT`` + ``COLON`` is a kwarg key, so ``iterate(i: 4, ...)`` binds ``i``
    as a keyword while the trailing ``mesh(...)`` stays positional;
  * ``i.index`` / ``i.count`` / ``i.pos`` are dotted ``Member`` nodes, and a
    runtime ``Member`` operand keeps ``*`` and ``/`` as a deferred ``Binary``
    node - the reference only folds literal operands at parse time, so
    ``1.7 * cos(i.index / i.count)`` has to survive as a tree rather than being
    rejected with "Expected number".  This is a deliberate, narrow divergence
    from reference §4.4: only members whose head is not ``Math`` or a standard
    enum (``palette``, ``oscKind``, ...) defer, plus calls whose operands reach
    one.  Everything statically known keeps the hard ``P001 Expected number``
    (``Math.E + 1``, ``palette.x * 2``, ``cos(1) * 2``, ``let`` ident
    arithmetic).  Literal arithmetic still folds (``1 / 4`` -> ``0.25``, float
    division, never integer) and a literal zero divisor stays a ``Binary`` so
    inf/NaN come from the evaluator.

``scene``/``map``/``snoise`` are undefined effects in this tree, so the
validator reports ``S001`` for them; that is a semantic report, never a parse
failure or a crash.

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

PREAMBLE = "search synth\n"

SCENE = (
    'scene(camera(projection: "orthographic", height: 4), '
    'fog(mode: "linear", near: 2, far: 12, color: hsl(h: 0.5, s: 0.8, l: 0.55)), '
    'replicate(copies: 4, translation: [1, 0, 0], mesh("box")), '
    'iterate(i: 4, mesh("sphere", pos: [1.7 * cos(i.index / i.count), 0, 0])'
    '.material(solid(color: colorMix([1, 0, 0], [0, 0, 1], 0.5, "hsl")))), '
    'mesh("grid", width: 2, height: 2, segX: 4, segY: 4)).write(o0)\n'
)

PROGRAM = PREAMBLE + SCENE
MAP = "map(0.5, [0, 1], [0, 10])\n"
SNOISE = "snoise(1, 2, 3, seed: 7)\n"

# The iterate() counter member paths used by the Phase 1 form.
COUNTER_PATHS = [["i", "index"], ["i", "count"]]


def names(plan):
    """Chain element names in source order (``Write`` for the ``write()``)."""
    out = []
    for node in plan["chain"]:
        out.append(node["name"] if node.get("type") == "Call" else node.get("type"))
    return out


def walk(node):
    """Every node dict in an AST subtree, depth first."""
    if isinstance(node, dict):
        yield node
        for key in sorted(node):
            yield from walk(node[key])
    elif isinstance(node, list):
        for item in node:
            yield from walk(item)


def call_names(node):
    return [n["name"] for n in walk(node) if n.get("type") == "Call"]


def kwarg_keys(node):
    keys = set()
    for n in walk(node):
        keys.update(n.get("kwargs") or {})
    return keys


def members(node):
    return [n["path"] for n in walk(node) if n.get("type") == "Member"]


def parse_ok(source):
    return parse(lex(source))  # raises on any located parser error


def scene_call(src=SCENE):
    return parse_ok(PREAMBLE + src)["plans"][0]["chain"][0]


def by_name(call, name):
    for arg in call["args"]:
        if arg.get("type") == "Call" and arg.get("name") == name:
            return arg
    raise AssertionError("no nested call named %r in %r" % (name, call.get("name")))


class CompositionLexTests(unittest.TestCase):
    def test_phase1_names_lex_as_plain_idents(self):
        toks = [(t["type"], t["lexeme"]) for t in lex(PROGRAM) if t["type"] != "EOF"]
        for text in ("scene", "camera", "fog", "replicate", "iterate", "cos",
                     "colorMix", "material", "solid", "hsl"):
            with self.subTest(text=text):
                kinds = {k for k, v in toks if v == text}
                self.assertIn("IDENT", kinds)
                # hsl also appears as the enum string "hsl"; nothing here may
                # lex to a dedicated keyword token.
                self.assertTrue(kinds <= {"IDENT", "STRING"}, kinds)
        for word in ("scene", "camera", "fog", "replicate", "iterate", "near",
                     "far", "map", "snoise", "i"):
            with self.subTest(word=word):
                self.assertNotIn(word, RESERVED_KEYWORDS)

    def test_member_dots_lex_as_dot_separated_idents(self):
        toks = [(t["type"], t["lexeme"]) for t in lex(PROGRAM) if t["type"] != "EOF"]
        at = next(i for i in range(len(toks) - 1)
                  if toks[i] == ("IDENT", "i") and toks[i + 1][0] == "DOT")
        self.assertEqual([("IDENT", "i"), ("DOT", "."), ("IDENT", "index"),
                          ("SLASH", "/"), ("IDENT", "i"), ("DOT", "."),
                          ("IDENT", "count")],
                         toks[at:at + 7])

    def test_scalar_forms_keep_string_and_number_spelling(self):
        values = [t["lexeme"] for t in lex(PROGRAM) if t["type"] == "STRING"]
        # the enum spellings are carried verbatim, never lowercased or mapped
        self.assertEqual(["orthographic", "linear", "box", "sphere", "hsl",
                          "grid"], values)
        numbers = [t["lexeme"] for t in lex(PROGRAM) if t["type"] == "NUMBER"]
        for text in ("1.7", "0.5", "0.8", "0.55", "0.5"):
            with self.subTest(text=text):
                self.assertIn(text, numbers)


class CompositionParseTests(unittest.TestCase):
    def setUp(self):
        self.ast = parse(lex(PROGRAM))
        self.scene = self.ast["plans"][0]["chain"][0]

    def test_program_parses_to_one_plan_and_write(self):
        self.assertEqual(1, len(self.ast["plans"]))
        self.assertEqual(["scene", "Write"], names(self.ast["plans"][0]))
        self.assertEqual("o0", self.ast["plans"][0]["write"]["name"])

    def test_scene_keeps_its_five_nested_calls_in_source_order(self):
        self.assertEqual(("Call", "scene"), (self.scene["type"], self.scene["name"]))
        self.assertEqual(["camera", "fog", "replicate", "iterate", "mesh"],
                         [arg["name"] for arg in self.scene["args"]])
        self.assertNotIn("kwargs", self.scene)

    def test_camera_and_fog_kwargs_keep_type_and_order(self):
        camera = by_name(self.scene, "camera")
        self.assertEqual(["projection", "height"], list(camera["kwargs"]))
        self.assertEqual(("String", "orthographic"),
                         (camera["kwargs"]["projection"]["type"],
                          camera["kwargs"]["projection"]["value"]))
        self.assertEqual(4, camera["kwargs"]["height"]["value"])
        fog = by_name(self.scene, "fog")
        self.assertEqual(["mode", "near", "far", "color"], list(fog["kwargs"]))
        self.assertEqual(2, fog["kwargs"]["near"]["value"])
        self.assertEqual(12, fog["kwargs"]["far"]["value"])
        self.assertEqual((("Call", "hsl"), ["h", "s", "l"]),
                         ((fog["kwargs"]["color"]["type"],
                           fog["kwargs"]["color"]["name"]),
                          list(fog["kwargs"]["color"]["kwargs"])))
        self.assertEqual([0.5, 0.8, 0.55],
                         [fog["kwargs"]["color"]["kwargs"][k]["value"]
                          for k in ("h", "s", "l")])

    def test_replicate_mixes_kwargs_and_a_nested_mesh_call(self):
        replicate = by_name(self.scene, "replicate")
        self.assertEqual(["copies", "translation"], list(replicate["kwargs"]))
        self.assertEqual(4, replicate["kwargs"]["copies"]["value"])
        translation = replicate["kwargs"]["translation"]
        self.assertEqual(("ArrayLiteral", [1, 0, 0]),
                         (translation["type"],
                          [e["value"] for e in translation["elements"]]))
        self.assertEqual(["mesh"], [arg["name"] for arg in replicate["args"]])
        self.assertEqual("box", replicate["args"][0]["args"][0]["value"])

    def test_iterate_binds_i_and_keeps_mesh_positional(self):
        iterate = by_name(self.scene, "iterate")
        self.assertEqual(["i"], list(iterate["kwargs"]))
        self.assertEqual(4, iterate["kwargs"]["i"]["value"])
        self.assertEqual(1, len(iterate["args"]))
        self.assertEqual(("Chain", ["mesh", "material"]),
                         (iterate["args"][0]["type"], names(iterate["args"][0])))

    def test_mesh_chain_survives_inside_iterate(self):
        # mesh("sphere", pos: ...).material(solid(color: colorMix(...)))
        chain_mesh = by_name(self.scene, "iterate")["args"][0]
        self.assertEqual("Chain", chain_mesh["type"])
        self.assertEqual(["mesh", "material"], names(chain_mesh))
        material = chain_mesh["chain"][1]
        solid = material["args"][0]
        self.assertEqual(("Call", "solid"), (solid["type"], solid["name"]))
        color_mix = solid["kwargs"]["color"]
        self.assertEqual(("Call", "colorMix"), (color_mix["type"], color_mix["name"]))
        self.assertEqual([1, 0, 0],
                         [e["value"] for e in color_mix["args"][0]["elements"]])
        self.assertEqual([0, 0, 1],
                         [e["value"] for e in color_mix["args"][1]["elements"]])
        self.assertEqual(0.5, color_mix["args"][2]["value"])
        self.assertEqual("hsl", color_mix["args"][3]["value"])

    def test_grid_mesh_keeps_four_kwargs(self):
        grid = self.scene["args"][4]
        self.assertEqual(["width", "height", "segX", "segY"], list(grid["kwargs"]))
        self.assertEqual([2, 2, 4, 4],
                         [grid["kwargs"][k]["value"]
                          for k in ("width", "height", "segX", "segY")])

    def test_every_nested_call_name_is_present(self):
        found = call_names(self.scene)
        for name in ("camera", "fog", "hsl", "replicate", "mesh", "iterate",
                     "material", "solid", "colorMix"):
            with self.subTest(name=name):
                self.assertIn(name, found)

    def test_parse_is_deterministic(self):
        self.assertEqual(self.ast, parse(lex(PROGRAM)))


class CounterExpressionTests(unittest.TestCase):
    """``i.index`` / ``i.count`` / ``i.pos`` and arithmetic on them."""

    def setUp(self):
        self.pos = by_name(scene_call(), "iterate")["args"][0]["chain"][0][
            "kwargs"]["pos"]

    def test_pos_is_an_array_of_three_elements(self):
        self.assertEqual("ArrayLiteral", self.pos["type"])
        self.assertEqual(3, len(self.pos["elements"]))
        self.assertEqual([0, 0], [self.pos["elements"][1]["value"],
                                  self.pos["elements"][2]["value"]])

    def test_counter_members_are_dotted_member_nodes(self):
        self.assertEqual([["i", "index"], ["i", "count"]], members(self.pos["elements"][0]))

    def test_scale_times_cos_stays_a_deferred_binary(self):
        outer = self.pos["elements"][0]
        self.assertEqual(("Binary", "*"), (outer["type"], outer["op"]))
        self.assertEqual(1.7, outer["left"]["value"])
        # the right operand is the cos() call, itself carrying a Binary arg
        call = outer["right"]
        self.assertEqual(("Call", "cos"), (call["type"], call["name"]))
        self.assertEqual(1, len(call["args"]))
        inner = call["args"][0]
        self.assertEqual(("Binary", "/"), (inner["type"], inner["op"]))
        self.assertEqual(["i", "index"], inner["left"]["path"])
        self.assertEqual(["i", "count"], inner["right"]["path"])

    def test_member_operands_are_never_folded_to_a_number(self):
        node = parse_ok(PREAMBLE + 'mesh("box", pos: [i.pos])\n')[
            "plans"][0]["chain"][0]["kwargs"]["pos"]["elements"][0]
        self.assertEqual(("Member", ["i", "pos"]), (node["type"], node["path"]))

    def test_member_arithmetic_parses_in_every_position(self):
        for expr, op in (("i.index", None), ("i.index / i.count", "/"),
                         ("1.7 * i.index", "*"), ("i.count - 1", "-"),
                         ("i.pos + 1", "+")):
            with self.subTest(expr=expr):
                node = parse_ok(PREAMBLE + 'mesh("box", pos: [%s])\n' % expr)[
                    "plans"][0]["chain"][0]["kwargs"]["pos"]["elements"][0]
                if op is None:
                    self.assertEqual("Member", node["type"])
                else:
                    self.assertEqual(("Binary", op), (node["type"], node["op"]))

    def test_let_bound_member_stays_an_ident(self):
        ast = parse_ok(PREAMBLE + "let q = 1 / 4\nmesh(pos: [q]).write(o0)\n")
        self.assertEqual(1, len(ast["vars"]))
        self.assertEqual({"type": "Ident", "name": "q"},
                         ast["plans"][0]["chain"][0]["kwargs"]["pos"]["elements"][0])


class DivisionTests(unittest.TestCase):
    """Real division: literal folding is binary64 and never integer division."""

    def value(self, expr):
        node = parse_ok(PREAMBLE + 'mesh("box", pos: [%s])\n' % expr)[
            "plans"][0]["chain"][0]["kwargs"]["pos"]["elements"][0]
        return node

    def test_one_over_four_folds_to_a_quarter(self):
        node = self.value("1 / 4")
        self.assertEqual(("Number", 0.25), (node["type"], node["value"]))
        self.assertIsInstance(node["value"], float)

    def test_division_chain_folds_left_to_right(self):
        self.assertEqual(0.5, self.value("1 / 4 * 2")["value"])
        self.assertEqual(1.0, self.value("2 / 4 * 2")["value"])

    def test_additive_binds_looser_than_division(self):
        self.assertEqual(1.25, self.value("1 + 1 / 4")["value"])
        self.assertEqual(0.5, self.value("(1 + 1) / 4")["value"])

    def test_let_with_real_division_keeps_the_double(self):
        ast = parse_ok(PREAMBLE + "let q = 1 / 4\n")
        self.assertEqual(0.25, ast["vars"][0]["expr"]["value"])

    def test_literal_zero_divisor_is_not_folded(self):
        node = self.value("1 / 0")
        self.assertEqual(("Binary", "/"), (node["type"], node["op"]))

    def test_arithmetic_on_idents_is_still_rejected(self):
        # reference/01-dsl-frontend.md 4.4: only literal operands fold; an
        # Ident operand has no parse-time value, so this stays a P001.
        with self.assertRaises(SyntaxError) as ctx:
            parse_ok(PREAMBLE + "let x = 2\nlet y = x + 1\n")
        self.assertEqual(("P001", "Expected number"),
                         (ctx.exception.diagnostic["code"],
                          ctx.exception.diagnostic["message"]))


class DeferralBoundaryTests(unittest.TestCase):
    """Where Member/Call deferral stops (deliberate, narrow §4.4 divergence).

    reference/01-dsl-frontend.md 4.4 folds only literal operands, so any
    non-number operand is a hard ``P001 Expected number``. W26 Phase 1 needs
    the runtime ``iterate()`` counter (``i.index``/``i.pos``/``i.count``) to
    survive arithmetic, so this port defers exactly those members (and calls
    whose operands reach one). Everything statically known keeps the reference
    hard error: ``Math.E``, standard-enum leaves such as ``palette.x``, and
    calls over constants only.
    """

    def assert_rejected(self, src):
        with self.assertRaises(SyntaxError) as ctx:
            parse_ok(PREAMBLE + src)
        diag = ctx.exception.diagnostic
        self.assertEqual(("P001", "Expected number"), (diag["code"], diag["message"]))

    def assert_deferred(self, src):
        node = parse_ok(PREAMBLE + 'noise(scaleX: %s).write(o0)\n' % src)[
            "plans"][0]["chain"][0]["kwargs"]["scaleX"]
        self.assertEqual("Binary", node["type"])
        return node

    def test_resolved_math_member_arithmetic_stays_a_hard_error(self):
        # ``Math.PI`` folds to a Number; ``Math.E`` has no parse-time value and
        # is not the iterate() counter, so it must not be deferred.
        self.assert_rejected("noise(scaleX: Math.E + 1).write(o0)\n")
        self.assert_rejected("let y = Math.E + 1\nrender(o0)\n")

    def test_standard_enum_member_arithmetic_stays_a_hard_error(self):
        # palette/oscKind/... are statically resolvable per §8.1.
        self.assert_rejected("noise(scaleX: palette.x * 2).write(o0)\n")
        self.assert_rejected("noise(scaleX: oscKind.sine - 1).write(o0)\n")

    def test_constant_only_call_arithmetic_stays_a_hard_error(self):
        self.assert_rejected("noise(scaleX: cos(1) * 2).write(o0)\n")

    def test_call_over_a_draw_stays_deferred(self):
        node = self.assert_deferred("cos(rand(0, 1)) * 2")
        self.assertEqual(("Call", "cos"), (node["left"]["type"], node["left"]["name"]))

    def test_call_over_a_counter_member_stays_deferred(self):
        node = self.assert_deferred("cos(i.index / i.count) * 2")
        self.assertEqual(("Call", "cos"), (node["left"]["type"], node["left"]["name"]))

    def test_unary_counter_arithmetic_is_deferred(self):
        node = self.assert_deferred("-i.index * 2")
        self.assertEqual("Unary", node["left"]["type"])


class ScalarExpressionTests(unittest.TestCase):
    def test_map_call_keeps_three_positional_args(self):
        call = parse_ok(PREAMBLE + MAP)["plans"][0]["chain"][0]
        self.assertEqual(("Call", "map"), (call["type"], call["name"]))
        self.assertEqual(0.5, call["args"][0]["value"])
        self.assertEqual([0, 1], [e["value"] for e in call["args"][1]["elements"]])
        self.assertEqual([0, 10], [e["value"] for e in call["args"][2]["elements"]])
        self.assertNotIn("kwargs", call)

    def test_snoise_call_mixes_positional_args_and_seed_kwarg(self):
        call = parse_ok(PREAMBLE + SNOISE)["plans"][0]["chain"][0]
        self.assertEqual(("Call", "snoise"), (call["type"], call["name"]))
        self.assertEqual([1, 2, 3], [arg["value"] for arg in call["args"]])
        self.assertEqual(["seed"], list(call["kwargs"]))
        self.assertEqual(7, call["kwargs"]["seed"]["value"])

    def test_scalar_calls_parse_as_chain_elements_and_arguments(self):
        plan = parse_ok(PREAMBLE + 'noise().blur(radius: map(0.5, [0, 1], '
                        '[0, 10])).write(o0)\n')["plans"][0]
        self.assertEqual(["noise", "blur", "Write"], names(plan))
        inner = plan["chain"][1]["kwargs"]["radius"]
        self.assertEqual(("Call", "map"), (inner["type"], inner["name"]))
        self.assertEqual(3, len(inner["args"]))

    def test_scene_composition_compiles_with_s001_only(self):
        program = dsl_compile(PROGRAM)
        self.assertEqual(["o0"], [plan["write"]["name"] for plan in program["plans"]])
        # ``scene`` is not a registered effect here: S001 (unknown effect) is
        # the semantic answer. No lexer/parser diagnostic (L*/P*) may appear.
        codes = {d["code"] for d in program["diagnostics"]}
        self.assertTrue(codes <= {"S001", "S005"}, codes)
        self.assertEqual([], sorted(c for c in codes if c[0] in "LP"))
        self.assertEqual(["Unknown effect: 'scene'"],
                         [d["message"] for d in program["diagnostics"]
                          if d["code"] == "S001" and d["message"].startswith("Unknown")])

    def test_map_and_snoise_report_s001_not_a_parse_error(self):
        # write() is needed so the chain reaches the effect lookup; without a
        # target the validator stops at "Chain must have explicit write()".
        for name, src in (("map", MAP), ("snoise", SNOISE)):
            with self.subTest(name=name):
                program = dsl_compile(PREAMBLE + src.strip() + ".write(o0)\n")
                codes = {d["code"] for d in program["diagnostics"]}
                self.assertIn("S001", codes)
                self.assertEqual([], sorted(c for c in codes if c[0] in "LP"))
                self.assertIn("Unknown effect: '%s'" % name,
                              [d["message"] for d in program["diagnostics"]])

    def test_composition_kwarg_keys_are_all_discovered(self):
        keys = kwarg_keys(parse_ok(PROGRAM)["plans"])
        for key in ("projection", "height", "mode", "near", "far", "color",
                    "copies", "translation", "i", "pos", "width", "segX", "segY"):
            with self.subTest(key=key):
                self.assertIn(key, keys)


if __name__ == "__main__":
    unittest.main()
