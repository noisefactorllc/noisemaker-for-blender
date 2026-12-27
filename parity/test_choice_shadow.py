"""Choice names stay ahead of same-named Blender bindings.

An effect's own choice (``scroll(wrap: repeat)``) is the choice even when a
``let`` of that name is in scope, and the registry supplies the names -- never
a list in this file. A ``let`` still supplies ordinary variable references, and
a name no parameter claims is still an undefined-name diagnostic.
"""
import os
import sys
import unittest

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if os.path.join(_REPO, "blender") not in sys.path:
    sys.path.insert(0, os.path.join(_REPO, "blender"))

from noisemaker_blender.compiler import registry  # noqa: E402
from noisemaker_blender.compiler.compile import compile as compile_stage  # noqa: E402
from noisemaker_blender.compiler.compiler import compile_graph  # noqa: E402


def uniforms(source, fragment):
    """Uniforms of the one pass whose program name contains ``fragment``."""
    graph = compile_graph(source)
    found = [p["uniforms"] for p in graph["passes"]
             if fragment in str(p.get("program"))]
    assert len(found) == 1, (fragment, [p.get("program") for p in graph["passes"]])
    return found[0]


def codes(source):
    return [d.get("code") for d in (compile_stage(source).get("diagnostics") or [])]


def params(namespace, func):
    for definition in registry.all_effects():
        if (definition.get("namespace"), definition.get("func")) == (namespace, func):
            return definition.get("globals") or {}
    raise AssertionError("effect %s.%s is not registered" % (namespace, func))


class RegistryChoiceTests(unittest.TestCase):
    def test_registry_names_the_collisions(self):
        self.assertEqual(params("filter", "scroll")["wrap"]["choices"]["repeat"], 1)
        self.assertIn("serif", params("filter", "text")["font"]["choices"])
        self.assertIn("center", params("filter", "text")["justify"]["choices"])
        self.assertEqual(params("filter", "dither")["type"]["choices"]["bayer4x4"], 1)


class ChoiceShadowTests(unittest.TestCase):
    def test_scroll_wrap_choice_wins_over_let(self):
        got = uniforms("search synth, filter\nlet repeat = 0\n"
                       "solid().scroll(wrap: repeat).write(o0)\nrender(o0)\n", "scroll")
        self.assertEqual(got["wrap"], 1)

    def test_positional_choice_wins_over_let(self):
        # The same protection reaches arguments passed by position.
        got = uniforms("search synth, filter\nlet bayer4x4 = 9\n"
                       "solid().dither(bayer4x4).write(o0)\nrender(o0)\n", "dither")
        self.assertEqual(got["ditherType"], 1)

    def test_let_still_binds_ordinary_parameters(self):
        got = uniforms("search synth, filter\nlet repeat = 0.5\n"
                       "solid().scroll(x: repeat, speedX: repeat).write(o0)\n"
                       "render(o0)\n", "scroll")
        self.assertEqual((got["x"], got["speedX"], got["wrap"]), (0.5, 0.5, 1))

    def test_mixed_call_keeps_let_and_choice_apart(self):
        got = uniforms("search synth, filter\nlet repeat = 0.5\n"
                       "solid().scroll(x: repeat, wrap: repeat).write(o0)\n"
                       "render(o0)\n", "scroll")
        self.assertEqual((got["x"], got["wrap"]), (0.5, 1))

    def test_text_font_and_justify_choices_win_over_lets(self):
        got = uniforms("search synth, filter\nlet serif = 1\nlet center = 0\n"
                       'solid().text(text: "hi", font: serif, justify: center)'
                       ".write(o0)\nrender(o0)\n", "text")
        self.assertEqual((got["font"], got["justify"]), ("serif", "center"))

    def test_nested_call_choice_wins_over_let(self):
        # A call used as an argument keeps its own choice.
        got = uniforms("search synth, mixer, filter\nlet repeat = 0\n"
                       "solid().blendMode(blendTex: solid().scroll(wrap: repeat))"
                       ".write(o0)\nrender(o0)\n", "scroll")
        self.assertEqual(got["wrap"], 1)

    def test_let_held_call_choice_wins_over_let(self):
        got = uniforms("search synth, filter\nlet repeat = 0\n"
                       "let sc = scroll(wrap: repeat)\n"
                       "solid().sc().write(o0)\nrender(o0)\n", "scroll")
        self.assertEqual(got["wrap"], 1)

    def test_unrelated_let_is_not_shadowed(self):
        # 'bayer4x4' is dither's choice, not scroll's: for scroll it is a
        # plain variable, so the let still supplies it.
        got = uniforms("search synth, filter\nlet bayer4x4 = 0.5\n"
                       "solid().scroll(x: bayer4x4).write(o0)\nrender(o0)\n", "scroll")
        self.assertEqual(got["x"], 0.5)

    def test_undefined_choice_name_is_still_a_diagnostic(self):
        self.assertIn("S003", codes(
            "search synth, filter\nsolid().scroll(wrap: nope).write(o0)\nrender(o0)\n"))

    def test_mixed_call_keyword_choice_wins_over_let(self):
        # x is filled by position, so `wrap` must still be looked up by name
        # even though the keyword set narrows the positional slots.
        got = uniforms("search synth, filter\nlet repeat = 0\n"
                       "let sc = scroll(0.5, wrap: repeat)\n"
                       "solid().sc().write(o0)\nrender(o0)\n", "scroll")
        self.assertEqual(got["wrap"], 1)

    def test_nested_mixed_call_keyword_choice_wins_over_let(self):
        got = uniforms("search synth, mixer, filter\nlet repeat = 0\n"
                       "solid().blendMode(blendTex: solid().scroll(0.5, wrap: repeat))"
                       ".write(o0)\nrender(o0)\n", "scroll")
        self.assertEqual(got["wrap"], 1)

    def test_mixed_call_positional_choices_follow_free_slots(self):
        # speedY is taken by keyword, so the fourth positional lands on wrap,
        # whose 'repeat' choice must beat `let repeat = 0`. The other lets
        # (`clamp`, `mirror`) reach x and speedY, which name no choice there.
        got = uniforms(
            "search synth, filter\nlet repeat = 0\nlet clamp = 0\n"
            "let mirror = 2\n"
            "let z = scroll(clamp, 1, clamp, repeat, speedY: mirror)\n"
            "noise().z().write(o0)\nrender(o0)\n", "scroll")
        self.assertEqual((got["x"], got["wrap"], got["speedY"]), (0, 1, 2))


if __name__ == "__main__":
    unittest.main()
