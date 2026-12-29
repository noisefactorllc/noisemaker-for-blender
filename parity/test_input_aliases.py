"""Tests for 2.x renamed inputs, ALIAS_EOL_DATE (2028-06-01), MIGRATION_ENTRIES, and draw keys."""

import copy
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "blender"))

from noisemaker_blender.compiler import compile, compile_graph, lang_data, migration, ops, registry  # noqa: E402


class InputAliasAndMigrationTests(unittest.TestCase):
    def tearDown(self):
        ops.rebuild()

    def test_alias_eol_date_and_warning_format(self):
        self.assertEqual(lang_data.ALIAS_EOL_DATE, "2028-06-01")
        self.assertEqual(migration.ALIAS_EOL_DATE, "2028-06-01")
        msg = lang_data.param_alias_warning("heightMap", "heightTex")
        self.assertEqual(
            msg,
            "param 'heightMap' is deprecated, use 'heightTex' instead. "
            "Aliases will be removed on 2028-06-01.",
        )

    def test_migration_entries_and_draw_keys(self):
        self.assertEqual(migration.MIGRATION_REVISION, 9)
        self.assertEqual(len(migration.MIGRATION_ENTRIES), 84)

        # Effect moves preserve the original draw key.
        self.assertEqual(
            migration.draw_key_effect_name("mixer.coalesce"),
            "classicNoisedeck.coalesce",
        )
        self.assertEqual(
            migration.draw_key_effect_name("filter.kaleido"),
            "classicNoisedeck.kaleido",
        )
        self.assertEqual(
            migration.moved_effect_target("classicNoisedeck.refract"),
            "filter.refract",
        )
        self.assertIsNone(migration.moved_effect_target("synth.noise"))

        # Renamed inputs resolve back to their original draw key across moved effects too.
        self.assertEqual(
            migration.draw_key_param_name("mixer.coalesce", "blendTex"),
            "tex",
        )
        self.assertEqual(
            migration.draw_key_param_name("filter.lighting", "heightTex"),
            "heightMap",
        )
        self.assertEqual(
            migration.draw_key_param_name("mixer.mashup", "baseTex"),
            "source",
        )
        self.assertEqual(
            migration.draw_key_param_name("mixer.mashup", "layer7Tex"),
            "layer7_tex",
        )
        self.assertEqual(
            migration.draw_key_param_name("synth.remap", "zone0Tex"),
            "zone0_tex",
        )
        self.assertEqual(
            migration.draw_key_param_name("synth3d.cellularAutomata3d", "seedVol"),
            "source",
        )
        self.assertEqual(
            migration.draw_key_param_name("synth3d.cellularAutomata3d", "seedGeo"),
            "geoSource",
        )
        self.assertEqual(
            migration.draw_key_param_name("render.pointsBillboardRender", "spriteTex"),
            "tex",
        )

        # Two effects merged into one keep the merged target as its own draw key.
        custom = (
            {"revision": 1, "kind": "mergeEffect", "from": "a.one", "to": "b.both"},
            {"revision": 1, "kind": "mergeEffect", "from": "a.two", "to": "b.both"},
        )
        self.assertEqual(migration.draw_key_effect_name("b.both", custom), "b.both")

    def test_renamed_input_aliases_resolve_and_canonical_wins(self):
        aliases = migration.renamed_input_aliases_for("mixer.mashup")
        self.assertEqual(aliases["source"], "baseTex")
        self.assertEqual(aliases["layer0_tex"], "layer0Tex")
        self.assertEqual(len(aliases), 9)

        ops.rebuild()
        ops._PARAM_ALIASES["filter.lighting"] = migration.renamed_input_aliases_for("filter.lighting")
        kwargs = {"heightMap": "read(o1)"}
        warnings = ops.resolve_param_aliases("filter.lighting", kwargs)
        self.assertEqual(kwargs, {"heightTex": "read(o1)"})
        self.assertEqual(len(warnings), 1)
        self.assertIn("2028-06-01", warnings[0])

        both = {"heightMap": "read(o1)", "heightTex": "read(o2)"}
        warnings2 = ops.resolve_param_aliases("filter.lighting", both)
        self.assertEqual(both, {"heightTex": "read(o2)"})
        self.assertEqual(len(warnings2), 1)

    def test_catalogue_aliases_register_on_the_build_and_edition_paths(self):
        ops.rebuild()
        self.assertEqual(ops.get_param_aliases("mixer.alphaMask"), {"tex": "blendTex"})
        self.assertEqual(ops.get_param_aliases("filter.lighting"), {"heightMap": "heightTex"})
        self.assertEqual(ops.get_param_aliases("alphaMask"), {})

        tables = ops.build_edition_tables(registry.all_effects())
        self.assertEqual(tables["param_aliases"]["mixer.alphaMask"], {"tex": "blendTex"})
        with ops.with_edition_tables(tables):
            kwargs = {"tex": {"kind": "output", "name": "o0"}}
            warnings = ops.resolve_param_aliases("mixer.alphaMask", kwargs)
        self.assertEqual(kwargs, {"blendTex": {"kind": "output", "name": "o0"}})
        self.assertEqual(len(warnings), 1)

    def test_old_input_names_compile_as_canonical_on_default_path(self):
        ops.rebuild()
        cases = (
            ("mixer", "alphaMask", "tex", "blendTex", "o0"),
            ("mixer", "blendMode", "tex", "blendTex", "read(o0)"),
            ("mixer", "distortion", "tex", "displacementTex", "read(o0)"),
            ("mixer", "focusBlur", "tex", "depthTex", "read(o0)"),
            ("filter", "lighting", "heightMap", "heightTex", "read(o0)"),
        )
        for ns, func, old_name, new_name, surface_expr in cases:
            with self.subTest(effect=f"{ns}.{func}", alias=old_name):
                old_dsl = (
                    f"search synth, {ns}\n"
                    f"noise(seed: 1).write(o0)\n"
                    f"gradient(seed: 1).{func}({old_name}: {surface_expr}).write(o1)\n"
                    f"render(o1)\n"
                )
                canonical_dsl = (
                    f"search synth, {ns}\n"
                    f"noise(seed: 1).write(o0)\n"
                    f"gradient(seed: 1).{func}({new_name}: {surface_expr}).write(o1)\n"
                    f"render(o1)\n"
                )
                compiled = compile(old_dsl)
                self.assertEqual(
                    [(d.get("code"), d.get("severity")) for d in compiled["diagnostics"]],
                    [("S007", "warning")],
                    compiled["diagnostics"],
                )
                self.assertIn(f"'{old_name}'", compiled["diagnostics"][0]["message"])
                self.assertIn(f"'{new_name}'", compiled["diagnostics"][0]["message"])
                self.assertIn("2028-06-01", compiled["diagnostics"][0]["message"])
                old_graph = {
                    k: v for k, v in compile_graph(old_dsl).items()
                    if k not in ("id", "source")
                }
                canonical_graph = {
                    k: v for k, v in compile_graph(canonical_dsl).items()
                    if k not in ("id", "source")
                }
                self.assertEqual(old_graph, canonical_graph)

    def test_alias_and_draw_key_invariants_hold_for_every_entry(self):
        ops.rebuild()
        self.assertEqual(ops.get_param_aliases("no.such.effect"), {})
        # Callers mutate the returned map; the catalogue must not be clobbered.
        ops.get_param_aliases("points.flow")["fieldTex"] = "clobbered"
        self.assertEqual(ops.get_param_aliases("points.flow"), {"fieldTex": "heightTex"})
        kwargs = {"a": 1}
        self.assertEqual(ops.resolve_param_aliases("no.such.effect", kwargs), [])
        self.assertEqual(kwargs, {"a": 1})

        # A renamed input maps back to its pre-rename draw key and is idempotent;
        # an untouched input and an unknown op pass through unchanged.
        self.assertEqual(migration.draw_key_param_name("classicNoisedeck.cellNoise", "cellSmooth"), "smooth")
        self.assertEqual(migration.draw_key_param_name("synth.noise", "scaleX"), "scaleX")
        self.assertEqual(migration.draw_key_param_name("no.such.op", "a"), "a")
        self.assertEqual(migration.draw_key_effect_name("no.such.op"), "no.such.op")
        for entry in migration.MIGRATION_ENTRIES:
            if entry.get("kind") != "renameParam":
                continue
            op = entry["op"]
            self.assertEqual(migration.draw_key_param_name(op, entry["to"]), entry["from"])
            self.assertEqual(
                migration.draw_key_param_name(op, migration.draw_key_param_name(op, entry["from"])),
                entry["from"],
            )

        # A self-merge is not a move; a real move resolves forward to its target.
        self.assertIsNone(migration.moved_effect_target("synth.noise"))
        for entry in migration.MIGRATION_ENTRIES:
            if entry.get("kind") not in ("renameEffect", "mergeEffect") or entry["from"] == entry["to"]:
                continue
            self.assertEqual(migration.draw_key_effect_name(entry["from"]), entry["from"])
            self.assertEqual(migration.moved_effect_target(entry["from"]), entry["to"])

        # Every migration rename is registered in the catalogue, and every
        # catalogue alias targets a live input rather than an alias of itself.
        by_op = {f"{d['namespace']}.{d['func']}": d for d in registry.all_effects()}
        self.assertTrue(by_op)
        for op, aliases in ops._PARAM_ALIASES.items():
            definition = by_op[op]
            served = migration.renamed_input_aliases_for(op)
            for old_name, new_name in served.items():
                self.assertEqual(aliases.get(old_name), new_name, op)
            live = set(definition.get("textures") or {})
            live |= set(definition.get("uniformLayout") or {})
            live |= set(definition.get("globals") or {})
            for old_name, new_name in aliases.items():
                self.assertNotEqual(old_name, new_name, op)
                self.assertNotIn(old_name, live, op)
                self.assertIn(new_name, live, op)

    def test_self_mapping_alias_preserves_the_live_value_and_is_silent(self):
        # A catalogue alias that maps a name onto itself must not be treated as
        # a rename: deleting the source key would drop the live argument value.
        definition = copy.deepcopy([d for d in registry.all_effects()
                                    if f"{d['namespace']}.{d['func']}" == "synth.noise"][0])
        definition["paramAliases"] = {"scaleX": "scaleX", "oldName": "oldName"}
        with ops.with_edition_tables(ops.build_edition_tables([definition])):
            kwargs = {"scaleX": 2.0, "seed": 1}
            warnings = ops.resolve_param_aliases("synth.noise", kwargs)
        self.assertEqual(kwargs, {"scaleX": 2.0, "seed": 1})
        self.assertEqual(warnings, [])


if __name__ == "__main__":
    unittest.main()
