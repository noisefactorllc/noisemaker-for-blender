#!/usr/bin/env python3
"""Perlin omission vs explicit controls, emitted by the real compiled graph.

The omitted pair must come from the active catalog definition
(``effects/synth/perlin.json``), never from a literal in the compiler. No
default pair is hard-coded here: the expected values are read from the
catalog file. The explicit pair that equals omission is reported by the run,
and whichever pair the catalog ships must match it.
"""

import copy
import json
import sys
import unittest
from pathlib import Path

BLENDER = Path(__file__).resolve().parents[1] / "blender"
sys.path.insert(0, str(BLENDER))

from noisemaker_blender.compiler import compile_graph  # noqa: E402
from noisemaker_blender.compiler import ops, registry  # noqa: E402

CATALOG = BLENDER / "noisemaker_blender" / "effects" / "synth" / "perlin.json"
HEAD = "search synth, filter\n"
BARE = HEAD + "perlin().write(o0)\nrender(o0)"
WIDE = HEAD + "perlin(scale: 75, octaves: 2).write(o0)\nrender(o0)"
NARROW = HEAD + "perlin(scale: 25, octaves: 1).write(o0)\nrender(o0)"
CONTROL_PAIRS = {"75/2": (75, 2), "25/1": (25, 1)}


def active_defaults():
    """The pair the shipped catalog definition actually declares."""
    globals_ = json.loads(CATALOG.read_text(encoding="utf-8"))["globals"]
    return {"scale": globals_["scale"]["default"],
            "octaves": globals_["octaves"]["default"]}


def as_pair(defaults):
    return (defaults["scale"], defaults["octaves"])


def perlin_pass(graph):
    found = [p for p in graph["passes"] if p.get("effectKey") == "synth.perlin"]
    assert len(found) == 1, [p.get("effectKey") for p in graph["passes"]]
    emitted = found[0]["uniforms"]
    return {"scale": emitted["scale"], "octaves": emitted["octaves"]}, found[0]


def without_controls(graph):
    """Pass list minus the control uniforms, to compare graph shape."""
    return [{k: v for k, v in p.items() if k != "uniforms"} for p in graph["passes"]]


def perlin_definition(definitions):
    matches = [d for d in definitions
               if d.get("namespace") == "synth" and d.get("func") == "perlin"]
    assert len(matches) == 1, [d.get("func") for d in definitions
                               if d.get("func") == "perlin"]
    return matches[0]


def store_map(definitions):
    bound = {}
    for definition in definitions:
        for key in (definition["func"],
                    "%s.%s" % (definition["namespace"], definition["func"]),
                    "%s/%s" % (definition["namespace"], definition["func"])):
            bound[key] = definition
    return bound


class CatalogDefaultsTests(unittest.TestCase):
    def test_catalog_declares_numeric_scale_and_octaves_defaults(self):
        defaults = active_defaults()
        self.assertIsInstance(defaults["scale"], (int, float))
        self.assertIsInstance(defaults["octaves"], int)

    def test_active_definition_is_the_one_the_catalog_names(self):
        definition = perlin_definition(registry.all_effects())
        self.assertEqual(definition["globals"]["scale"]["default"],
                         active_defaults()["scale"])
        self.assertEqual(definition["globals"]["octaves"]["default"],
                         active_defaults()["octaves"])


class OmissionTests(unittest.TestCase):
    def test_bare_perlin_emits_the_catalog_defaults(self):
        emitted, pas = perlin_pass(compile_graph(BARE))
        self.assertEqual(emitted, active_defaults())
        self.assertEqual(pas["namespace"], "synth")
        self.assertEqual(pas["func"], "perlin")
        self.assertEqual(pas["defines"], {"DIMENSIONS": 2})
        self.assertEqual(pas["program"], "node_0_perlin__DIMENSIONS_2")

    def test_omission_tracks_the_definition_under_test(self):
        """Rebinding the definition moves the omission; nothing caches it.

        An isolated deep copy of the active definition with distinct values
        is bound for one compile. A compiler holding its own default table,
        or caching the first resolved pair, fails here while the catalog file
        stays untouched on disk.
        """
        shipped = as_pair(active_defaults())
        effects = [copy.deepcopy(d) for d in registry.all_effects()]
        changed = perlin_definition(effects)["globals"]
        changed["scale"]["default"] = shipped[0] + 37
        changed["octaves"]["default"] = shipped[1] + 1
        expected = (shipped[0] + 37, shipped[1] + 1)
        self.assertEqual(as_pair(perlin_pass(compile_graph(BARE))[0]), shipped)
        with registry.with_edition_store(store_map(effects), effects), \
                ops.with_edition_tables(ops.build_edition_tables(effects)):
            self.assertEqual(as_pair(perlin_pass(compile_graph(BARE))[0]), expected)
        self.assertEqual(as_pair(perlin_pass(compile_graph(BARE))[0]), shipped)
        self.assertEqual(as_pair(active_defaults()), shipped)
        self.assertEqual(as_pair(perlin_pass(compile_graph(BARE))[0]),
                         as_pair(active_defaults()))

    def test_defaults_changed_in_place_to_75_2_still_pass(self):
        """With the active defaults swapped to 75/2, omission must emit 75/2."""
        shipped = as_pair(active_defaults())
        effects = [copy.deepcopy(d) for d in registry.all_effects()]
        changed = perlin_definition(effects)["globals"]
        changed["scale"]["default"] = 75
        changed["octaves"]["default"] = 2
        with registry.with_edition_store(store_map(effects), effects), \
                ops.with_edition_tables(ops.build_edition_tables(effects)):
            emitted, _ = perlin_pass(compile_graph(BARE))
            self.assertEqual(as_pair(emitted), (75, 2))
            # 75/2 is then the equal-to-omission pair, 25/1 the distinct one.
            self.assertEqual(as_pair(perlin_pass(compile_graph(WIDE))[0]), (75, 2))
            self.assertNotEqual(as_pair(perlin_pass(compile_graph(NARROW))[0]), (75, 2))
        self.assertEqual(as_pair(active_defaults()), shipped)


class ExplicitControlTests(unittest.TestCase):
    def test_75_2_and_25_1_are_distinct_controls(self):
        wide, _ = perlin_pass(compile_graph(WIDE))
        narrow, _ = perlin_pass(compile_graph(NARROW))
        self.assertEqual((wide["scale"], wide["octaves"]), (75, 2))
        self.assertEqual((narrow["scale"], narrow["octaves"]), (25, 1))
        self.assertNotEqual(wide, narrow)

    def test_exactly_one_explicit_pair_equals_omission(self):
        """Whichever control pair the catalog ships is the one omission emits."""
        defaults = active_defaults()
        bare, bare_pass = perlin_pass(compile_graph(BARE))
        # The equal pair is derived from the catalog, never hard-coded, so a
        # catalog default of 75/2 keeps this test green while 25/1 becomes a
        # distinct control.
        shipped_label = next((label for label, pair in CONTROL_PAIRS.items()
                              if pair == as_pair(defaults)), None)
        self.assertIsNotNone(shipped_label, as_pair(defaults))
        matches = []
        for label, expected in CONTROL_PAIRS.items():
            emitted, pas = perlin_pass(compile_graph(
                HEAD + "perlin(scale: %d, octaves: %d).write(o0)\nrender(o0)" % expected))
            self.assertEqual((emitted["scale"], emitted["octaves"]), expected)
            if emitted == bare:
                matches.append(label)
                self.assertEqual(pas["uniforms"], bare_pass["uniforms"])
                self.assertEqual(pas["uniformSpecs"], bare_pass["uniformSpecs"])
        self.assertEqual(matches, [shipped_label])
        self.assertEqual(bare, defaults)

    def test_non_matching_explicit_pair_differs_only_in_the_controls(self):
        # Chosen by value, so this stays the non-matching pair whatever the
        # catalog currently declares.
        non_matching = next(pair for pair in CONTROL_PAIRS.values()
                            if pair != as_pair(active_defaults()))
        source = HEAD + "perlin(scale: %d, octaves: %d).write(o0)\nrender(o0)" % non_matching
        bare_graph = compile_graph(BARE)
        wide_graph = compile_graph(source)
        bare, bare_pass = perlin_pass(bare_graph)
        wide, wide_pass = perlin_pass(wide_graph)
        self.assertEqual((wide["scale"], wide["octaves"]), non_matching)
        self.assertNotEqual(wide, bare)
        self.assertEqual(without_controls(wide_graph), without_controls(bare_graph))
        self.assertEqual(wide_pass["uniforms"]["seed"], bare_pass["uniforms"]["seed"])
        self.assertEqual(wide_pass["uniforms"]["colorMode"],
                         bare_pass["uniforms"]["colorMode"])

    def test_omission_does_not_inherit_a_sibling_explicit_call(self):
        graph = compile_graph(HEAD + "perlin(scale: 75, octaves: 2).write(o0)\n"
                              "perlin().write(o1)\nrender(o0)")
        wide, bare = [p for p in graph["passes"] if p.get("effectKey") == "synth.perlin"]
        self.assertEqual((wide["uniforms"]["scale"], wide["uniforms"]["octaves"]), (75, 2))
        defaults = active_defaults()
        self.assertEqual((bare["uniforms"]["scale"], bare["uniforms"]["octaves"]),
                         (defaults["scale"], defaults["octaves"]))


class TransformTests(unittest.TestCase):
    def test_rotate_leaves_the_perlin_controls_alone(self):
        plain, plain_pass = perlin_pass(compile_graph(BARE))
        graph = compile_graph(HEAD + "perlin().rotate(1, 0.1).write(o0)\nrender(o0)")
        rotated, rotated_pass = perlin_pass(graph)
        self.assertEqual(rotated, plain)
        self.assertEqual(rotated_pass["uniforms"], plain_pass["uniforms"])
        self.assertEqual(rotated_pass["program"], plain_pass["program"])
        rotate = next(p for p in graph["passes"] if p.get("effectKey") == "filter.rotate")
        # The transform pass carries its own copies of the two controls.
        self.assertEqual((rotate["uniforms"]["scale"], rotate["uniforms"]["octaves"]),
                         (plain["scale"], plain["octaves"]))
        self.assertEqual(rotate["uniforms"]["rotation"], 1)
        self.assertEqual(rotate["program"], "node_1_rot")

    def test_rotate_keeps_the_non_matching_explicit_pair(self):
        graph = compile_graph(HEAD + "perlin(scale: 75, octaves: 2).rotate(1, 0.1)"
                              ".write(o0)\nrender(o0)")
        wide, wide_pass = perlin_pass(graph)
        self.assertEqual((wide["scale"], wide["octaves"]), (75, 2))
        self.assertEqual(wide_pass["program"], "node_0_perlin__DIMENSIONS_2")


if __name__ == "__main__":
    unittest.main()
