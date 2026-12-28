#!/usr/bin/env python3
"""``scene(...)`` / ``fog(...)`` / ``camera(...)`` lexing & parsing in the 2.x DSL (W26).

Scope: the canonical W26 P1-4 block

    scene(
      fog(mode: "linear"|"exp"|"exp2",
          distance: "radial"|"plane"|"planeAbs",
          near: 2, far: 12, density: 0.15, color: [0.1, 0.2, 0.3]),
      camera(projection: "orthographic", height: 4))

must lex and parse as nested ``Call`` nodes with keyword arguments, in this
checkout's own compiler (``blender/noisemaker_blender/compiler``); no
``NM_REFERENCE_ROOT``, no submodule, no effect-registry lookup. ``scene``,
``fog`` and ``camera`` are plain identifiers here (they are absent from
``RESERVED_KEYWORDS`` and from ``effects/*/``), so the grammar treats them as
ordinary calls - which is what makes the block parseable. Case is preserved
verbatim: ``"planeAbs"`` keeps its capital ``A``.

Stdlib ``unittest`` only; no Blender, no GL, no pytest.
"""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "blender"))

from noisemaker_blender.compiler.lexer import lex                      # noqa: E402
from noisemaker_blender.compiler.parser import parse                  # noqa: E402

MODES = ("linear", "exp", "exp2")
DISTANCES = ("radial", "plane", "planeAbs")

SCENE_BLOCK = (
    "search synth\n"
    "scene(\n"
    '  fog(mode: "%s", distance: "%s", near: 2, far: 12, density: 0.15,'
    " color: [0.1, 0.2, 0.3]),\n"
    '  camera(projection: "orthographic", height: 4)\n'
    ")\n"
    "noise().write(o0)\n"
    "render(o0)\n"
)


def scene_program(mode="linear", distance="radial"):
    return SCENE_BLOCK % (mode, distance)


def scene_call(src=None):
    """The parsed ``scene(...)`` Call node (first statement of the program)."""
    program = parse(lex(SCENE_BLOCK % ("linear", "radial") if src is None else src))
    return program["plans"][0]["chain"][0]


def kwargs_of(node):
    return node.get("kwargs") or {}


def line_of(src, line):
    return src.splitlines()[line - 1]


class SceneTokenTests(unittest.TestCase):
    def test_block_lexes_to_ident_colon_string_punctuation(self):
        src = SCENE_BLOCK % ("exp2", "planeAbs")
        toks = [(t["type"], t["lexeme"]) for t in lex(src) if t["type"] != "EOF"]
        start = toks.index(("IDENT", "scene"))
        self.assertEqual(
            [
                ("IDENT", "scene"), ("LPAREN", "("),
                ("IDENT", "fog"), ("LPAREN", "("),
                ("IDENT", "mode"), ("COLON", ":"), ("STRING", "exp2"), ("COMMA", ","),
                ("IDENT", "distance"), ("COLON", ":"), ("STRING", "planeAbs"), ("COMMA", ","),
                ("IDENT", "near"), ("COLON", ":"), ("NUMBER", "2"), ("COMMA", ","),
                ("IDENT", "far"), ("COLON", ":"), ("NUMBER", "12"), ("COMMA", ","),
                ("IDENT", "density"), ("COLON", ":"), ("NUMBER", "0.15"), ("COMMA", ","),
                ("IDENT", "color"), ("COLON", ":"), ("LBRACKET", "["),
                ("NUMBER", "0.1"), ("COMMA", ","),
                ("NUMBER", "0.2"), ("COMMA", ","),
                ("NUMBER", "0.3"), ("RBRACKET", "]"),
                ("RPAREN", ")"), ("COMMA", ","),
                ("IDENT", "camera"), ("LPAREN", "("),
                ("IDENT", "projection"), ("COLON", ":"), ("STRING", "orthographic"), ("COMMA", ","),
                ("IDENT", "height"), ("COLON", ":"), ("NUMBER", "4"),
                ("RPAREN", ")"), ("RPAREN", ")"),
            ],
            toks[start:start + 46],
        )

    def test_keywords_and_builtin_names_are_not_reserved(self):
        names = [t["lexeme"] for t in lex("scene(fog(camera(distance)))") if t["type"] == "IDENT"]
        self.assertEqual(["scene", "fog", "camera", "distance"], names)

    def test_string_lexemes_keep_enum_spelling(self):
        values = [t["lexeme"] for t in lex(SCENE_BLOCK % ("exp", "planeAbs")) if t["type"] == "STRING"]
        self.assertEqual(["exp", "planeAbs", "orthographic"], values)


class SceneNestingTests(unittest.TestCase):
    def test_scene_is_a_call_with_two_call_args(self):
        scene = scene_call()
        self.assertEqual("Call", scene["type"])
        self.assertEqual("scene", scene["name"])
        names = [arg["name"] for arg in scene["args"]]
        self.assertEqual(["fog", "camera"], names)

    def test_children_have_no_positional_args(self):
        for child in scene_call()["args"]:
            self.assertEqual([], child["args"], child["name"])
            self.assertTrue(child.get("kwargs"), child["name"])

    def test_locations_point_at_names(self):
        src = SCENE_BLOCK % ("linear", "radial")
        scene = scene_call(src)
        self.assertEqual({"line": 2, "col": 1}, scene["loc"])
        fog, camera = scene["args"]
        self.assertEqual({"line": 3, "col": 3}, fog["loc"])
        self.assertEqual({"line": 4, "col": 3}, camera["loc"])
        self.assertEqual("fog(", line_of(src, 3)[2:6])

    def test_program_keeps_effect_chain_and_render(self):
        program = parse(lex(scene_program()))
        self.assertEqual(2, len(program["plans"]))
        scene_plan, noise_plan = program["plans"]
        self.assertEqual(["scene"], [c["name"] for c in scene_plan["chain"]])
        self.assertIsNone(scene_plan["write"])
        self.assertEqual(["noise", "Write"], [c["type"] if c["type"] == "Write" else c["name"]
                                             for c in noise_plan["chain"]])
        self.assertEqual({"type": "OutputRef", "name": "o0"}, noise_plan["write"])
        self.assertEqual({"type": "OutputRef", "name": "o0"}, program["render"])


class FogModeTests(unittest.TestCase):
    def test_every_mode_parses_to_its_own_string(self):
        for mode in MODES:
            with self.subTest(mode=mode):
                fog = scene_call(scene_program(mode, "radial"))["args"][0]
                node = kwargs_of(fog)["mode"]
                self.assertEqual("String", node["type"])
                self.assertEqual(mode, node["value"])

    def test_modes_are_distinct_strings(self):
        seen = {scene_call(scene_program(m, "radial"))["args"][0]["kwargs"]["mode"]["value"] for m in MODES}
        self.assertEqual(set(MODES), seen)

    def test_unknown_mode_is_not_rejected_by_the_grammar(self):
        fog = scene_call(scene_program("cubic", "radial"))["args"][0]
        self.assertEqual("cubic", fog["kwargs"]["mode"]["value"])


class FogDistanceTests(unittest.TestCase):
    def test_every_distance_parses_to_its_own_string(self):
        for distance in DISTANCES:
            with self.subTest(distance=distance):
                fog = scene_call(scene_program("linear", distance))["args"][0]
                node = kwargs_of(fog)["distance"]
                self.assertEqual("String", node["type"])
                self.assertEqual(distance, node["value"])

    def test_plane_abs_keeps_capital_a(self):
        fog = scene_call(scene_program("linear", "planeAbs"))["args"][0]
        self.assertEqual("planeAbs", fog["kwargs"]["distance"]["value"])
        self.assertNotIn("planeabs", fog["kwargs"]["distance"]["value"])

    def test_bare_identifier_distance_stays_an_ident(self):
        fog = scene_call("search synth\nscene(fog(distance: planeAbs)).write(o0)\n")["args"][0]
        self.assertEqual({"type": "Ident", "name": "planeAbs"}, fog["kwargs"]["distance"])

    def test_mode_and_distance_are_independent(self):
        for mode in MODES:
            for distance in DISTANCES:
                with self.subTest(mode=mode, distance=distance):
                    kw = scene_call(scene_program(mode, distance))["args"][0]["kwargs"]
                    self.assertEqual(mode, kw["mode"]["value"])
                    self.assertEqual(distance, kw["distance"]["value"])


class FogNumericAndColorTests(unittest.TestCase):
    def test_keyword_order_is_preserved(self):
        fog = scene_call()["args"][0]
        self.assertEqual(["mode", "distance", "near", "far", "density", "color"], list(fog["kwargs"]))

    def test_numeric_parameters(self):
        src = SCENE_BLOCK % ("linear", "radial")
        kw = scene_call(src)["args"][0]["kwargs"]
        self.assertEqual(("Number", 2), (kw["near"]["type"], kw["near"]["value"]))
        self.assertEqual(("Number", 12), (kw["far"]["type"], kw["far"]["value"]))
        self.assertEqual(("Number", 0.15), (kw["density"]["type"], kw["density"]["value"]))
        self.assertEqual(0.15, kw["density"]["value"])  # binary64, not stringified

    def test_numeric_locations_match_the_source_columns(self):
        src = SCENE_BLOCK % ("linear", "radial")
        kw = scene_call(src)["args"][0]["kwargs"]
        row = line_of(src, kw["near"]["loc"]["line"])
        for key, text in (("near", "2"), ("far", "12"), ("density", "0.15")):
            col = kw[key]["loc"]["col"]
            with self.subTest(key=key):
                self.assertEqual(text, row[col - 1:col - 1 + len(text)])
        self.assertEqual(text_span(row, kw["density"]["loc"]["col"], 4), "0.15")

    def test_color_is_a_three_element_array(self):
        color = scene_call()["args"][0]["kwargs"]["color"]
        self.assertEqual("ArrayLiteral", color["type"])
        self.assertEqual([0.1, 0.2, 0.3], [e["value"] for e in color["elements"]])
        self.assertEqual(["Number"] * 3, [e["type"] for e in color["elements"]])

    def test_color_element_columns(self):
        src = SCENE_BLOCK % ("linear", "radial")
        color = scene_call(src)["args"][0]["kwargs"]["color"]
        row = line_of(src, color["loc"]["line"])
        self.assertEqual("[", row[color["loc"]["col"] - 1])
        for element, text in zip(color["elements"], ("0.1", "0.2", "0.3")):
            col = element["loc"]["col"]
            with self.subTest(text=text):
                self.assertEqual(text, row[col - 1:col - 1 + len(text)])

    def test_negative_and_signed_numbers(self):
        fog = scene_call("search synth\nscene(fog(near: -2, far: +12, density: .15)).write(o0)\n")["args"][0]
        self.assertEqual(-2, fog["kwargs"]["near"]["value"])
        self.assertEqual(12, fog["kwargs"]["far"]["value"])
        self.assertEqual(0.15, fog["kwargs"]["density"]["value"])

    def test_four_channel_color_is_not_truncated(self):
        fog = scene_call("search synth\nscene(fog(color: [0.1, 0.2, 0.3, 1.0])).write(o0)\n")["args"][0]
        self.assertEqual(4, len(fog["kwargs"]["color"]["elements"]))
        self.assertEqual(1, fog["kwargs"]["color"]["elements"][3]["value"])


def text_span(row, col, length):
    return row[col - 1:col - 1 + length]


class CameraTests(unittest.TestCase):
    def test_orthographic_camera_kwargs(self):
        camera = scene_call()["args"][1]
        self.assertEqual("camera", camera["name"])
        self.assertEqual("orthographic", camera["kwargs"]["projection"]["value"])
        self.assertEqual(4, camera["kwargs"]["height"]["value"])
        self.assertEqual(["projection", "height"], list(camera["kwargs"]))

    def test_camera_alone_in_scene(self):
        scene = scene_call('search synth\nscene(camera(projection: "orthographic", height: 4)).write(o0)\n')
        self.assertEqual(["camera"], [arg["name"] for arg in scene["args"]])
        self.assertEqual(4, scene["args"][0]["kwargs"]["height"]["value"])

    def test_orthographic_is_not_a_keyword(self):
        toks = [t["type"] for t in lex('scene(camera(projection: "orthographic"))') if t["type"] == "STRING"]
        self.assertEqual(["STRING"], toks)


class ToleranceTests(unittest.TestCase):
    def test_comments_and_trailing_comma(self):
        src = (
            "search synth\n"
            "scene(\n"
            '  fog(mode: "exp", // line\n'
            '    /* block */ distance: "plane",\n'
            "    color: [0.1, // c\n"
            "      0.2, 0.3],\n"
            "  ),\n"
            '  camera(projection: "orthographic", height: 4),\n'
            ").write(o0)\n"
        )
        fog, camera = scene_call(src)["args"]
        self.assertEqual("exp", fog["kwargs"]["mode"]["value"])
        self.assertEqual("plane", fog["kwargs"]["distance"]["value"])
        self.assertEqual([0.1, 0.2, 0.3], [e["value"] for e in fog["kwargs"]["color"]["elements"]])
        self.assertEqual(4, camera["kwargs"]["height"]["value"])

    def test_compact_and_crlf_forms(self):
        compact = scene_call('search synth\nscene(fog(mode:"exp2",distance:"planeAbs")).write(o0)\n')
        self.assertEqual("planeAbs", compact["args"][0]["kwargs"]["distance"]["value"])
        crlf = scene_call('search synth\r\nscene(fog(mode: "exp2")).write(o0)\r\n')
        self.assertEqual("exp2", crlf["args"][0]["kwargs"]["mode"]["value"])

    def test_missing_comma_between_kwargs_is_a_located_error(self):
        with self.assertRaises(SyntaxError) as ctx:
            parse(lex('search synth\nscene(fog(mode: "exp" distance: "plane")).write(o0)\n'))
        diag = ctx.exception.diagnostic
        self.assertEqual("P002", diag["code"])
        self.assertEqual({"line": 2, "column": 23}, diag["location"])

    def test_unterminated_string_in_fog(self):
        with self.assertRaises(SyntaxError) as ctx:
            parse(lex('search synth\nscene(fog(mode: "styles)).write(o0)\n'))
        diag = ctx.exception.diagnostic
        self.assertEqual("L002", diag["code"])
        self.assertIn("Unterminated string literal", diag["message"])

    def test_unclosed_color_array(self):
        with self.assertRaises(SyntaxError) as ctx:
            parse(lex("search synth\nscene(fog(color: [0.1, 0.2)).write(o0)\n"))
        self.assertEqual("P001", ctx.exception.diagnostic["code"])


if __name__ == "__main__":
    unittest.main()
