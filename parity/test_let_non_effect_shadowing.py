"""A non-effect ``let`` never shadows a same-named catalog effect call.

Shipped-compiler contract (noisemaker 2.x b7183c17 let resolution): a ``let``
binding a number, color, oscillator or array is an ordinary value binding.  It
must not capture -- nor break -- a catalog effect that happens to share its
name, whether that effect is invoked at the chain head (``noise()``,
``solid(...)``) or after a dot (``noise().blur(...)``).  An effect-bound ``let``
(``let t = blur(radiusX: 2)``) is the opposite case: invoking ``t`` resolves the
bound effect and expands its passes, at the head of a chain and chained.

Both stages are the real engine: diagnostics from ``compile``, passes and
uniforms from ``compile_graph``.  No bpy, no pytest, no fixtures.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile as compile_stage  # noqa: E402
from noisemaker_blender.compiler import compile_graph, registry  # noqa: E402

SEARCH = "search synth, filter\n"
TAIL = ".write(o0)\nrender(o0)\n"

DEFAULT_SCALEX = 75


def plain(value):
    """Uniform payload stripped of private ``_ast`` mirrors, for comparison."""
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items() if not str(k).startswith("_")}
    if isinstance(value, (list, tuple)):
        return [plain(v) for v in value]
    return value


def signature(source):
    """(effectKey, program, uniforms) of every pass, in order."""
    graph = compile_graph(source)
    return [(entry.get("effectKey"), entry.get("program"), plain(entry.get("uniforms") or {}))
            for entry in graph.get("passes") or []]


def keys(source):
    return [entry[0] for entry in signature(source)]


def uniform(source, effect_key, name):
    """One uniform value of an effect, deduplicated across its passes.

    A multi-pass effect (blur's blurH/blurV) repeats the same uniforms on each
    pass, so distinct values -- not pass count -- is what must be unique.
    """
    filled = []
    for entry in signature(source):
        if entry[0] == effect_key and name in (entry[2] or {}):
            if entry[2][name] not in filled:
                filled.append(entry[2][name])
    assert len(filled) == 1, (effect_key, name, filled)
    return filled[0]


def codes(source):
    return [d.get("code") for d in (compile_stage(source).get("diagnostics") or [])]


def effect_passes(source):
    return [entry[0] for entry in signature(source) if entry[0] is not None]


class CatalogNamesTests(unittest.TestCase):
    """The names under test really are catalog effect names."""

    def test_names_are_registered_effects(self):
        names = {(d.get("namespace"), d.get("func")) for d in registry.all_effects()}
        for pair in (("synth", "noise"), ("synth", "solid"), ("filter", "blur")):
            self.assertIn(pair, names)

    def test_reference_head_and_dot_chains_compile_clean(self):
        for source in (SEARCH + "noise()" + TAIL,
                       SEARCH + "noise().blur(radiusX: 2)" + TAIL,
                       SEARCH + "solid(color: #101010)" + TAIL):
            self.assertEqual(codes(source), [], source)


class NonEffectLetAtHeadTests(unittest.TestCase):
    """A value ``let`` named like an effect must not capture a head call."""

    def test_numeric_let_does_not_shadow_noise(self):
        source = SEARCH + "let noise = 0.5\nnoise()" + TAIL
        self.assertEqual(codes(source), [])
        self.assertEqual(effect_passes(source), ["synth.noise"])
        # The let's 0.5 never reached an argument: defaults survive untouched.
        self.assertEqual(uniform(source, "synth.noise", "scaleX"), DEFAULT_SCALEX)

    def test_numeric_let_head_chain_matches_the_plain_call(self):
        self.assertEqual(signature(SEARCH + "let noise = 0.5\nnoise()" + TAIL),
                         signature(SEARCH + "noise()" + TAIL))

    def test_color_let_does_not_shadow_solid(self):
        shadowed = SEARCH + "let solid = #ff0000\nsolid(color: #101010)" + TAIL
        plain_call = SEARCH + "solid(color: #101010)" + TAIL
        self.assertEqual(codes(shadowed), [])
        self.assertEqual(effect_passes(shadowed), ["synth.solid"])
        self.assertEqual(uniform(shadowed, "synth.solid", "color"),
                         uniform(plain_call, "synth.solid", "color"))
        self.assertNotEqual(uniform(shadowed, "synth.solid", "color")[:3],
                            uniform(SEARCH + "solid(color: #ff0000)" + TAIL,
                                    "synth.solid", "color")[:3])

    def test_array_let_does_not_shadow_noise(self):
        source = SEARCH + "let noise = [0.1, 0.2]\nnoise().blur(radiusX: 1)" + TAIL
        self.assertEqual(codes(source), [])
        self.assertEqual(effect_passes(source), ["synth.noise", "filter.blur", "filter.blur"])
        self.assertEqual(uniform(source, "synth.noise", "scaleX"), DEFAULT_SCALEX)

    def test_oscillator_let_does_not_shadow_noise(self):
        source = SEARCH + "let noise = osc(type: oscKind.sine, speed: 4)\nnoise()" + TAIL
        self.assertEqual(codes(source), [])
        self.assertEqual(effect_passes(source), ["synth.noise"])
        # A shadowed call would carry the Oscillator here; the effect keeps its int.
        scale_x = uniform(source, "synth.noise", "scaleX")
        self.assertIsInstance(scale_x, int)
        self.assertEqual(scale_x, DEFAULT_SCALEX)

    def test_value_let_still_binds_a_plain_argument(self):
        # The value binding is real: it fills a parameter that names no choice.
        source = SEARCH + "let k = 3\nnoise(octaves: k)" + TAIL
        shadow_free = SEARCH + "noise(octaves: 3)" + TAIL
        self.assertEqual(codes(source), [])
        self.assertEqual(uniform(source, "synth.noise", "octaves"), 3)
        self.assertEqual(signature(source), signature(shadow_free))

    def test_calling_a_non_effect_let_is_still_unknown(self):
        # Non-vacuity: resolution is not permissive -- a numeric let invoked as
        # an effect is rejected, so the passes above prove real effect lookup.
        self.assertEqual(codes(SEARCH + "let t = 0.25\nnoise().t()" + TAIL), ["S001"])

    def test_shadow_let_is_bound_and_the_effect_call_is_separate(self):
        # Stage 1 keeps both: the let survives as a value assignment, and the
        # chain head is still the catalog effect, not the binding.
        bound = compile_stage(SEARCH + "let noise = 0.5\nnoise()" + TAIL)
        vars_ = bound.get("vars") or []
        self.assertEqual([(v.get("name"), (v.get("expr") or {}).get("value")) for v in vars_],
                         [("noise", 0.5)])
        chain = bound["plans"][0]["chain"]
        self.assertEqual([s.get("op") for s in chain if not s.get("builtin")],
                         ["synth.noise"])
        # The value binding is still usable as an argument where no choice
        # claims the name, so this is a live binding, not a dropped statement.
        self.assertEqual(codes(SEARCH + "let noise = 0.5\nsolid(color: vec3(noise, 0, 0))" + TAIL), [])


class NonEffectLetAfterDotTests(unittest.TestCase):
    """A value ``let`` named like an effect must not capture a dotted call."""

    def test_numeric_let_does_not_shadow_blur_after_dot(self):
        source = SEARCH + "let blur = 0.25\nnoise().blur(radiusX: 2)" + TAIL
        self.assertEqual(codes(source), [])
        self.assertEqual(effect_passes(source), ["synth.noise", "filter.blur", "filter.blur"])
        self.assertEqual(uniform(source, "filter.blur", "radiusX"), 2)
        self.assertEqual(uniform(source, "filter.blur", "radiusY"), 5)

    def test_numeric_let_dotted_chain_matches_the_plain_call(self):
        self.assertEqual(signature(SEARCH + "let blur = 0.25\nnoise().blur(radiusX: 2)" + TAIL),
                         signature(SEARCH + "noise().blur(radiusX: 2)" + TAIL))

    def test_color_let_does_not_shadow_blur_after_dot(self):
        source = SEARCH + "let blur = #000000\nnoise().blur(radiusX: 2)" + TAIL
        self.assertEqual(codes(source), [])
        self.assertEqual(uniform(source, "filter.blur", "radiusX"), 2)

    def test_array_let_does_not_shadow_blur_after_dot(self):
        source = SEARCH + "let blur = [0.1, 0.2, 0.3]\nnoise().blur(radiusX: 2)" + TAIL
        self.assertEqual(codes(source), [])
        self.assertEqual(uniform(source, "filter.blur", "radiusX"), 2)

    def test_oscillator_let_does_not_shadow_blur_after_dot(self):
        source = SEARCH + "let blur = osc(type: oscKind.sine, speed: 4)\n" \
                          "noise().blur(radiusX: 2)" + TAIL
        self.assertEqual(codes(source), [])
        self.assertEqual(uniform(source, "filter.blur", "radiusX"), 2)

    def test_dotted_call_keeps_its_own_named_arguments(self):
        # radiusX as a user let still fills the dotted effect's parameter.
        source = SEARCH + "let radiusX = 3\nnoise().blur(radiusX)" + TAIL
        self.assertEqual(codes(source), [])
        self.assertEqual(uniform(source, "filter.blur", "radiusX"), 3)

    def test_shadow_let_and_effect_let_coexist(self):
        source = SEARCH + "let blur = 0.25\nlet t = blur(radiusX: 2)\n" \
                          "noise().t()" + TAIL
        self.assertEqual(codes(source), [])
        self.assertEqual(signature(source),
                         signature(SEARCH + "noise().blur(radiusX: 2)" + TAIL))


class EffectLetTests(unittest.TestCase):
    """An effect-bound ``let`` does resolve and expand, head and dotted."""

    def test_registry_effect_let_expands_at_head(self):
        bound = SEARCH + "let t = noise(scaleX: 40)\nt()" + TAIL
        self.assertEqual(codes(bound), [])
        self.assertEqual(signature(bound), signature(SEARCH + "noise(scaleX: 40)" + TAIL))
        self.assertEqual(uniform(bound, "synth.noise", "scaleX"), 40)

    def test_registry_effect_let_expands_at_head_before_dot(self):
        bound = SEARCH + "let s = solid(color: #101010)\ns().blur(radiusX: 1)" + TAIL
        self.assertEqual(codes(bound), [])
        self.assertEqual(effect_passes(bound), ["synth.solid", "filter.blur", "filter.blur"])

    def test_registry_effect_let_expands_chained(self):
        bound = SEARCH + "let t = blur(radiusX: 2)\nnoise().t()" + TAIL
        self.assertEqual(codes(bound), [])
        # blur expands to both of its passes through the let.
        self.assertEqual(effect_passes(bound), ["synth.noise", "filter.blur", "filter.blur"])
        self.assertEqual(uniform(bound, "filter.blur", "radiusX"), 2)

    def test_effect_let_chain_matches_the_plain_call(self):
        self.assertEqual(signature(SEARCH + "let t = blur(radiusX: 2)\nnoise().t()" + TAIL),
                         signature(SEARCH + "noise().blur(radiusX: 2)" + TAIL))

    def test_effect_let_keeps_call_site_arguments(self):
        source = SEARCH + "let t = blur(radiusX: 2)\nnoise().t(radiusY: 9)" + TAIL
        self.assertEqual(codes(source), [])
        self.assertEqual(uniform(source, "filter.blur", "radiusX"), 2)
        self.assertEqual(uniform(source, "filter.blur", "radiusY"), 9)

    def test_absent_let_is_unknown_and_the_let_supplies_the_effect(self):
        # Non-vacuity for the effect-let class: with no `let t`, `.t()` is a
        # diagnostic; with the let present, the *bound* effect is what expands.
        self.assertEqual(codes(SEARCH + "noise().t()" + TAIL), ["S001"])
        bound = SEARCH + "let t = sharpen(amount: 0.5)\nnoise().t()" + TAIL
        self.assertEqual(codes(bound), [])
        self.assertEqual(effect_passes(bound), ["synth.noise", "filter.sharpen"])


if __name__ == "__main__":
    unittest.main()
