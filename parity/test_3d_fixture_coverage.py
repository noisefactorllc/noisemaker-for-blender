#!/usr/bin/env python3
"""Require a render3d chain covering every synth3d and filter3d effect."""

import json
import sys
import unittest
from pathlib import Path


PROGRAMS = Path(__file__).with_name("programs")
EXPECTED = Path(__file__).with_name("3d-expected.txt")
POLICY = Path(__file__).with_name("3d-near-policy.json")
sys.path.insert(0, str(PROGRAMS.parents[1] / "blender"))

from noisemaker_blender.compiler import compile_graph, ops, registry  # noqa: E402


FIXTURE_EFFECTS = {
    "cell3d": "cell3d",
    "cellularAutomata3d": "cellularAutomata3d",
    "flythrough3d": "flythrough3d",
    "fractal3d": "fractal3d",
    "render3d": "noise3d",
    "reactionDiffusion3d": "reactionDiffusion3d",
    "shape3d": "shape3d",
    "flow3d": "flow3d",
    "palette3d": "palette3d",
    "heightmap3d_landscape": "heightmap3d",
    "heightmap3d_landscape_isosurface": "heightmap3d",
    "heightmap3d_landscape_edge": "heightmap3d",
    "heightmap3d_landscape_perspective": "heightmap3d",
    "heightmap3d_landscape_wide": "heightmap3d",
}
# Per-fixture 3D render call: the landscape fixtures terminate in
# renderLandscape3d (their own 3D camera raymarch, the `shaders 1` bundled
# edition), everything else in render3d.
RENDER_CALLS = {
    "heightmap3d_landscape": ".renderLandscape3d(",
    "heightmap3d_landscape_isosurface": ".renderLandscape3d(",
    "heightmap3d_landscape_edge": ".renderLandscape3d(",
    "heightmap3d_landscape_perspective": ".renderLandscape3d(",
    "heightmap3d_landscape_wide": ".renderLandscape3d(",
}
FIXTURES = tuple(FIXTURE_EFFECTS)


class FixtureCoverage3dTests(unittest.TestCase):
    def test_3d_expected_manifest_is_exact_unique_and_resolves(self):
        self.assertTrue(EXPECTED.exists(), f"missing expected manifest: {EXPECTED}")
        # The two hand-kept tables must stay in step: RENDER_CALLS may only
        # name a fixture that FIXTURE_EFFECTS already declares, and only the
        # landscape family may deviate from render3d. A stray key here would
        # silently switch a whole fixture onto the bundled edition.
        self.assertLessEqual(set(RENDER_CALLS), set(FIXTURE_EFFECTS))
        self.assertEqual({name for name in FIXTURE_EFFECTS
                          if name.startswith("heightmap3d_landscape")},
                         set(RENDER_CALLS))
        names = [line.strip() for line in EXPECTED.read_text().splitlines() if line.strip()]
        self.assertEqual(list(FIXTURES), names)
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual([], [name for name in names if not (PROGRAMS / f"{name}.dsl").exists()])

    def test_3d_near_policy_is_tight_and_mechanism_bound(self):
        self.assertTrue(POLICY.exists(), f"missing 3D policy: {POLICY}")
        document = json.loads(POLICY.read_text())
        self.assertEqual(1, document["version"])
        # Every policy entry must name a 3D fixture, and every fixture with a
        # measured cross-GPU divergence must have an explicit, exact policy
        # entry; nothing may ride along unbounded.
        self.assertEqual(
            {"flythrough3d", "heightmap3d_landscape",
             "heightmap3d_landscape_isosurface"},
            set(document["cases"]),
        )
        self.assertLessEqual(set(document["cases"]), set(FIXTURES))
        flythrough = document["cases"]["flythrough3d"]
        self.assertEqual(87.001, flythrough["max_abs_diff"])
        self.assertEqual(0.0103, flythrough["mean_abs_diff"])
        self.assertEqual(0.999, flythrough["ssim_min"])
        self.assertIn("raymarch surface-boundary", flythrough["mechanism"])
        # GAP-002 landscape filtering choices (voxel/default class and isosurface):
        # bounds sit above the measured values (2026-09-26:
        # 242.0/0.1403/0.99756 and 244.0/0.2583/0.99407) with explicit headroom
        # for cross-host variation, and far below any structural failure mode
        # (an all-black render measures mad~254, mean~21.5); kept exact here so
        # they cannot silently loosen.
        for name in ("heightmap3d_landscape", "heightmap3d_landscape_isosurface"):
            case = document["cases"][name]
            self.assertEqual(260.0, case["max_abs_diff"])
            self.assertEqual(0.35, case["mean_abs_diff"])
            self.assertEqual(0.992, case["ssim_min"])
            self.assertIn("voxel-presence", case["mechanism"])
        # A policy entry must never be looser than the PASS gate + epsilon.
        for name, policy in document["cases"].items():
            with self.subTest(name=name):
                self.assertLessEqual(policy["ssim_min"], 0.999)
                self.assertTrue(policy["mechanism"])

    def test_every_3d_effect_reaches_render3d(self):
        for fixture, effect in FIXTURE_EFFECTS.items():
            with self.subTest(fixture=fixture, effect=effect):
                source = (PROGRAMS / f"{fixture}.dsl").read_text()
                self.assertIn(f"{effect}(", source)
                self.assertIn(RENDER_CALLS.get(fixture, ".render3d("), source)

    def test_every_3d_fixture_compiles_its_declared_effect_as_a_pass(self):
        # The substring test above only proves the source text names the op;
        # it cannot see a fixture whose call was commented out, shadowed, or
        # dropped by the compiler. Require the compiled graph to actually carry
        # a pass for the declared effect, and exactly one of them: `flow3d`
        # chains five passes of its own op, so the count is per-fixture.
        expected_passes = {"flow3d": 5}
        for fixture, effect in FIXTURE_EFFECTS.items():
            with self.subTest(fixture=fixture, effect=effect):
                source = (PROGRAMS / f"{fixture}.dsl").read_text()
                if fixture in RENDER_CALLS:
                    source = source.replace("\n", "\nshaders 1\n", 1)
                graph = compile_graph(source)
                funcs = [p.get("func") for p in graph["passes"]]
                self.assertEqual(expected_passes.get(fixture, 1),
                                 funcs.count(effect), funcs)

    def test_every_3d_fixture_compiles_in_blender(self):
        for name in FIXTURES:
            with self.subTest(name=name):
                source = (PROGRAMS / f"{name}.dsl").read_text()
                if name in RENDER_CALLS:
                    # These originals predate the camera migration. Exercise the
                    # bundled edition separately from current landscape coverage.
                    source = source.replace("\n", "\nshaders 1\n", 1)
                graph = compile_graph(source)
                self.assertEqual("legacyEdition" in graph, name in RENDER_CALLS)

    def test_every_synth3d_choice_keyword_reaches_its_declared_slot(self):
        # Registry-driven, exact-slot check: every choice keyword in the synth3d
        # enum table must compile to its declared number in the slot its
        # declaration names -- `uniform` (or the param name) when one is
        # declared, otherwise the `define` slot. Value-membership anywhere in
        # the uniform map is too weak: a keyword that leaks onto a sibling slot
        # keeps the number but breaks the shader. No fixture names these
        # keywords; the fixtures only exercise defaults.
        declarations = {}
        for path in (Path(__file__).resolve().parents[1] / "blender" /
                     "noisemaker_blender" / "effects" / "synth3d").glob("*.json"):
            document = json.loads(path.read_text())
            declarations[document["func"]] = document["globals"]
        checked = 0
        for effect, params in ops.enums()["synth3d"].items():
            for param, tree in params.items():
                slot = declarations[effect][param]
                for keyword, meta in tree.items():
                    with self.subTest(effect=effect, param=param, keyword=keyword):
                        source = ("search synth3d, render\n"
                                  f"{effect}({param}: {keyword}).render3d().write(o0)\n"
                                  "render(o0)")
                        graph = compile_graph(source)
                        pass_ = [p for p in graph["passes"]
                                 if p.get("func") == effect][0]
                        if "uniform" in slot:
                            key = slot["uniform"]
                            self.assertEqual(meta["value"], pass_["uniforms"][key])
                        elif param in pass_["uniforms"]:
                            self.assertEqual(meta["value"],
                                             pass_["uniforms"][param])
                        else:
                            self.assertEqual(meta["value"],
                                             pass_["defines"][slot["define"]])
                        checked += 1
        self.assertEqual(87, checked)

    def test_type_choice_tree_does_not_replace_sibling_choices(self):
        effect_choices = ops.enums()["synth3d"]["fractal3d"]
        self.assertEqual(64, effect_choices["volumeSize"]["x64"]["value"])
        self.assertEqual(0, effect_choices["type"]["mandelbulb"]["value"])

    def test_every_registered_3d_effect_is_named_by_a_fixture(self):
        # FIXTURE_EFFECTS is the only hand-written 3d list; derive the expected
        # side from the registry so a newly registered synth3d/filter3d op
        # cannot land without a graded render fixture (and without an entry
        # here). Several fixtures may share one op (heightmap3d variants).
        registry.load()
        registered = {d["func"] for d in registry.all_effects()
                      if d.get("namespace") in ("synth3d", "filter3d")}
        self.assertEqual(registered, set(FIXTURE_EFFECTS.values()))
        self.assertEqual(len(FIXTURE_EFFECTS), len(FIXTURES))

    def test_choice_lookup_ignores_inherited_object_keys(self):
        # reference/02-validator.md 2.5 descends an enum tree only on
        # own-properties; JS prototype keys (constructor, toString, __proto__)
        # are not choices. They must fail like any unknown value, never resolve
        # to a value of 1 or 0 through an inherited member.
        tree = ops.enums()["synth3d"]["fractal3d"]["type"]
        for key in ("constructor", "toString", "__proto__", "hasOwnProperty"):
            with self.subTest(key=key):
                self.assertNotIn(key, tree)
        source = ("search synth3d\n"
                  "fractal3d(type: constructor).write(o0)\n"
                  "render3d(o0)")
        with self.assertRaises(Exception) as caught:
            compile_graph(source)
        message = str(caught.exception)
        self.assertIn("constructor", message)
        self.assertIn("mandelbulb", message)

    def test_zero_valued_choice_resolves_by_name_and_by_id(self):
        # reference/02-validator.md 6.10 takes an `Ident` with def.choices to
        # def.choices[name]; 0 is a *valid* id here (mandelbulb/mono/sphere).
        # A truthiness check would drop it back to the default and still pass
        # for fractal3d (default 0), so pin a param whose default is non-zero:
        # cell3d.colorMode (mono=0, default 1). Both spellings must agree, and
        # the value must be an int 0, not the string "0". The slot is read from
        # the declaration (fractal3d.type declares `uniform: noiseType`, so a
        # param-name guess would look in the wrong map).
        for effect, param, name in (("cell3d", "colorMode", "mono"),
                                    ("cell3d", "metric", "sphere"),
                                    ("fractal3d", "type", "mandelbulb")):
            with self.subTest(effect=effect, param=param):
                by_name = self._compile_3d(f"{effect}({param}: {name})")
                by_id = self._compile_3d(f"{effect}({param}: 0)")
                self.assertEqual(by_name, by_id)
                slot = self._declaration(effect, param)
                if "uniform" in slot:
                    self.assertIn(slot["uniform"], by_id["uniforms"])
                    value = by_id["uniforms"][slot["uniform"]]
                else:
                    value = by_id["defines"][slot["define"]]
                self.assertEqual(0, value)
                self.assertIsInstance(value, int)
                self.assertNotIsInstance(value, bool)

    def _compile_3d(self, call):
        source = ("search synth3d, render\n"
                  f"{call}.render3d().write(o0)\n"
                  "render(o0)")
        graph = compile_graph(source)
        func = call.split("(")[0]
        passes = [p for p in graph["passes"] if p.get("func") == func]
        self.assertEqual(1, len(passes))
        return passes[0]

    def _declaration(self, effect, param):
        """The effects.json global that declares ``param`` for ``effect``."""
        path = (Path(__file__).resolve().parents[1] / "blender" /
                "noisemaker_blender" / "effects" / "synth3d" / f"{effect}.json")
        return json.loads(path.read_text())["globals"][param]

    def test_choice_group_headers_are_not_selectable_values(self):
        # shape3d.loopAOffset interleaves group headers ("Platonic Solids:",
        # value null) with real choices in effects.json. A header must never be
        # accepted as a value: the enum tree excludes it, and both spellings
        # fail -- unquoted it is not one token (the header carries a trailing
        # colon, so the lexer ends the argument), quoted it is non-numeric
        # (reference/02-validator.md 6.10). Neither may silently become 0.
        tree = ops.enums()["synth3d"]["shape3d"]["loopAOffset"]
        self.assertNotIn("Platonic Solids:", tree)
        self.assertIn("tetrahedron", tree)
        for literal, detail in (("Platonic Solids:", "Expect ')'"),
                                ('"Platonic Solids:"', "numeric parameter 'loopAOffset'")):
            with self.subTest(literal=literal):
                source = ("search synth3d, render\n"
                          f"shape3d(loopAOffset: {literal}).render3d().write(o0)\n"
                          "render(o0)")
                with self.assertRaises(Exception) as caught:
                    compile_graph(source)
                self.assertIn(detail, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
