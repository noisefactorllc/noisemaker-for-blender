"""Tests for 2.x renamed inputs, ALIAS_EOL_DATE (2028-06-01), MIGRATION_ENTRIES, and draw keys."""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "blender"))

from noisemaker_blender.compiler import lang_data, migration, ops, registry  # noqa: E402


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
        self.assertEqual(ops.get_param_aliases("mixer.alphaMask"), {})
        self.assertEqual(ops.get_param_aliases("alphaMask"), {})

        tables = ops.build_edition_tables(registry.all_effects())
        self.assertEqual(tables["param_aliases"]["mixer.alphaMask"], {"tex": "blendTex"})
        with ops.with_edition_tables(tables):
            kwargs = {"tex": {"kind": "output", "name": "o0"}}
            warnings = ops.resolve_param_aliases("mixer.alphaMask", kwargs)
        self.assertEqual(kwargs, {"blendTex": {"kind": "output", "name": "o0"}})
        self.assertEqual(len(warnings), 1)


if __name__ == "__main__":
    unittest.main()
