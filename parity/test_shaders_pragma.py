"""Tests for the 1.x shaders edition pragma (major, minor, patch) and P014."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_BLENDER_DIR = os.path.join(_REPO, "blender")
if _BLENDER_DIR not in sys.path:
    sys.path.insert(0, _BLENDER_DIR)

from noisemaker_blender.compiler import ops as ops_mod
from noisemaker_blender.compiler import registry as registry_mod
from noisemaker_blender.compiler.compile import compile as compile_dsl
from noisemaker_blender.compiler.compiler import compile_graph
from noisemaker_blender.compiler.lexer import lex
from noisemaker_blender.compiler.parser import SyntaxError_, parse
from noisemaker_blender.compiler.shaders_pragma import (
    LegacyEditionError,
    is_legacy_1x_edition,
    is_valid_shaders_pragma,
    parse_shaders_pragma,
    resolve_shaders_pragma_source,
)


class ShadersPragmaTests(unittest.TestCase):
    def test_valid_three_precisions_parse_and_validate(self):
        cases = [
            ("1", "major", "/1/"),
            ("1.0", "minor", "/1.0/"),
            ("1.0.353", "patch", "/1.0.353/"),
            ("1.12.400", "patch", "/1.12.400/"),
        ]
        for ver, precision, expected_path in cases:
            parsed = parse_shaders_pragma(ver)
            self.assertEqual(parsed, {"value": ver, "precision": precision, "versionPath": expected_path})
            self.assertTrue(is_legacy_1x_edition(ver))

            src = f"search synth\nshaders {ver}\nnoise().write(o0)\nrender(o0)\n"
            ast = parse(lex(src))
            self.assertEqual(ast["shaders"]["value"], ver)
            self.assertTrue(is_legacy_1x_edition(ast))

            compiled = compile_dsl(src)
            self.assertEqual(compiled["shaders"], ver)
            self.assertTrue(is_legacy_1x_edition(compiled))

    def test_absent_shaders_omits_keys(self):
        src = "search synth\nnoise().write(o0)\nrender(o0)\n"
        ast = parse(lex(src))
        self.assertNotIn("shaders", ast)
        compiled = compile_dsl(src)
        self.assertNotIn("shaders", compiled)
        self.assertFalse(is_legacy_1x_edition(compiled))

    def test_invalid_shaders_pragmas_emit_p014(self):
        bad_sources = [
            "search synth\nshaders 2\nnoise().write(o0)\nrender(o0)\n",
            "search synth\nshaders 0.9\nnoise().write(o0)\nrender(o0)\n",
            "search synth\nshaders 1.01\nnoise().write(o0)\nrender(o0)\n",
            "search synth\nshaders 1.0.0.1\nnoise().write(o0)\nrender(o0)\n",
            "search synth\nshaders 1.0 .353\nnoise().write(o0)\nrender(o0)\n",
            "search synth\nshaders foo\nnoise().write(o0)\nrender(o0)\n",
            "search synth\nshaders\n1\nnoise().write(o0)\nrender(o0)\n",
            "search synth\nshaders 1 extra\nnoise().write(o0)\nrender(o0)\n",
            "search synth\nshaders 1\nshaders 1.0\nnoise().write(o0)\nrender(o0)\n",
            "shaders 1\nsearch synth\nnoise().write(o0)\nrender(o0)\n",
            "search synth\nnoise().write(o0)\nshaders 1\nrender(o0)\n",
            "search synth\nnoise().write(o0)\nrender(o0)\nshaders 1\n",
        ]
        for src in bad_sources:
            with self.assertRaises(SyntaxError_) as ctx:
                parse(lex(src))
            self.assertEqual(ctx.exception.diagnostic["code"], "P014", f"failed on:\n{src}")
        self.assertFalse(is_valid_shaders_pragma("2"))
        self.assertFalse(is_valid_shaders_pragma("1.00"))

    def test_shaders_call_syntax_is_not_intercepted(self):
        ast = parse(lex("search synth\nshaders().write(o0)\nrender(o0)\n"))
        self.assertNotIn("shaders", ast)

    def _write_bundle(self, bundles_root: str, version: str, unique_func: str, default_seed: int, shader_marker: str):
        bundle_dir = os.path.join(bundles_root, version)
        eff_dir = os.path.join(bundle_dir, "effects", "synth")
        shd_dir = os.path.join(bundle_dir, "shaders", "effects", "synth", unique_func, "glsl")
        os.makedirs(eff_dir, exist_ok=True)
        os.makedirs(shd_dir, exist_ok=True)

        definition = {
            "name": unique_func,
            "namespace": "synth",
            "func": unique_func,
            "globals": {
                "seed": {
                    "type": "int",
                    "default": default_seed,
                    "min": 0,
                    "max": 1000,
                    "uniform": "seed",
                },
                "mode": {
                    "type": "int",
                    "default": default_seed % 3,
                    "define": "LEGACY_MODE",
                    "uniform": "mode",
                },
            },
            "passes": [
                {
                    "name": "render",
                    "program": unique_func,
                    "inputs": {},
                    "outputs": {"fragColor": "outputTex"},
                }
            ],
        }
        with open(os.path.join(eff_dir, f"{unique_func}.json"), "w", encoding="utf-8") as fh:
            json.dump(definition, fh)
        with open(os.path.join(shd_dir, f"{unique_func}.frag"), "w", encoding="utf-8") as fh:
            fh.write(f"// {shader_marker}\nvoid main() {{}}\n")
        return bundle_dir

    def test_bundled_three_precisions_isolated_and_preserve_globals(self):
        baseline_count = registry_mod.effect_count()
        baseline_ops = set(ops_mod.ops().keys())

        with tempfile.TemporaryDirectory() as tmp:
            self._write_bundle(tmp, "1", "legacyMajor", 11, "edition-1-major")
            self._write_bundle(tmp, "1.0", "legacyMinor", 22, "edition-1.0-minor")
            self._write_bundle(tmp, "1.0.353", "legacyPatch", 33, "edition-1.0.353-patch")

            specs = [
                ("1", "major", "/1/", "legacyMajor", 11, "edition-1-major"),
                ("1.0", "minor", "/1.0/", "legacyMinor", 22, "edition-1.0-minor"),
                ("1.0.353", "patch", "/1.0.353/", "legacyPatch", 33, "edition-1.0.353-patch"),
            ]
            for ver, precision, ver_path, func_name, expected_seed, marker in specs:
                src = f"search synth\nshaders {ver}\n{func_name}().write(o0)\nrender(o0)\n"
                graph = compile_graph(src, {"legacyBundlesRoot": tmp})
                self.assertEqual(graph["shaders"], ver)
                self.assertEqual(graph["legacyEdition"]["version"], ver)
                self.assertEqual(graph["legacyEdition"]["precision"], precision)
                self.assertEqual(graph["legacyEdition"]["versionPath"], ver_path)

                effect_pass = graph["passes"][0]
                self.assertEqual(effect_pass["func"], func_name)
                self.assertEqual(effect_pass["uniforms"]["seed"], expected_seed)
                self.assertEqual(effect_pass["defines"]["LEGACY_MODE"], expected_seed % 3)

                frag_path = os.path.join(
                    graph["legacyEdition"]["shadersRoot"],
                    "effects",
                    "synth",
                    func_name,
                    "glsl",
                    f"{func_name}.frag",
                )
                with open(frag_path, "r", encoding="utf-8") as fh:
                    self.assertIn(marker, fh.read())

                # 2.x globals must never be mutated by compiling a 1.x edition.
                self.assertFalse(registry_mod.has_active_edition())
                self.assertFalse(registry_mod.has_effect(f"synth.{func_name}"))
                self.assertFalse(ops_mod.has_op(f"synth.{func_name}"))
                self.assertEqual(registry_mod.effect_count(), baseline_count)
                self.assertEqual(set(ops_mod.ops().keys()), baseline_ops)

            # Subsequent 2.x compilation sees only the untouched 2.x catalog.
            g2 = compile_graph("search synth\nnoise().write(o0)\nrender(o0)\n")
            self.assertNotIn("shaders", g2)
            self.assertNotIn("legacyEdition", g2)
            self.assertEqual(g2["passes"][0]["func"], "noise")

    def test_host_supplied_providers_and_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            b1 = self._write_bundle(tmp, "1", "provMajor", 41, "prov-1")
            b10 = self._write_bundle(tmp, "1.0", "provMinor", 42, "prov-1.0")
            b10353 = self._write_bundle(tmp, "1.0.353", "provPatch", 43, "prov-1.0.353")

            providers = {
                "1": b1,
                "/1.0/": {"root": b10},
                "1.0.353": lambda ver, parsed: {
                    "effectsDir": os.path.join(b10353, "effects"),
                    "shadersRoot": os.path.join(b10353, "shaders"),
                },
            }
            for ver, func_name, expected_seed in [
                ("1", "provMajor", 41),
                ("1.0", "provMinor", 42),
                ("1.0.353", "provPatch", 43),
            ]:
                src = f"search synth\nshaders {ver}\n{func_name}().write(o0)\nrender(o0)\n"
                graph = compile_graph(src, {"legacyProviders": providers})
                self.assertEqual(graph["passes"][0]["uniforms"]["seed"], expected_seed)
                self.assertFalse(registry_mod.has_effect(f"synth.{func_name}"))

            # Exact precision required: 1.0.999 must NOT fall back to 1.0 or 1.
            with self.assertRaises(LegacyEditionError) as ctx:
                compile_dsl(
                    "search synth\nshaders 1.0.999\nnoise().write(o0)\nrender(o0)\n",
                    {"legacyBundlesRoot": tmp},
                )
            self.assertEqual(ctx.exception.code, "ERR_LEGACY_EDITION_UNAVAILABLE")

            # Missing minor when only major exists fails closed too.
            with self.assertRaises(LegacyEditionError):
                resolve_shaders_pragma_source("1.2", bundled_root=tmp)

            # Empty providers fails closed (never falls back to built-in catalog).
            with self.assertRaises(LegacyEditionError):
                resolve_shaders_pragma_source("1", legacy_providers={})

    def test_legacy_1x_skips_f11_s016_discrete_int_error(self):
        # 2.x emits S016 error for int outside exact float32 integer range.
        res_2x = compile_dsl("search synth\nnoise(seed: 16777216).write(o0)\nrender(o0)\n")
        codes_2x = [d["code"] for d in res_2x["diagnostics"]]
        self.assertIn("S016", codes_2x)

        # 1.x opts out of 2.x F11 S016 and retains 1.x clamp warning (S002).
        res_1x = compile_dsl("search synth\nshaders 1\nnoise(seed: 16777216).write(o0)\nrender(o0)\n")
        codes_1x = [d["code"] for d in res_1x["diagnostics"]]
        self.assertNotIn("S016", codes_1x)
        self.assertIn("S002", codes_1x)


if __name__ == "__main__":
    unittest.main()
