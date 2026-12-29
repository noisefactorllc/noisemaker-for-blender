"""Tests for the 1.x shaders edition pragma (major, minor, patch), P014, and isolated pinned bundles."""

from __future__ import annotations

import hashlib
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
    DEFAULT_LEGACY_BUNDLES_DIR,
    LegacyEditionError,
    is_legacy_1x_edition,
    is_valid_shaders_pragma,
    parse_shaders_pragma,
    resolve_shaders_pragma_source,
)

_BUILTIN_SHADERS_DIR = os.path.abspath(os.path.join(_BLENDER_DIR, "noisemaker_blender", "shaders"))
_RENDER3D_FRAG_SHA256_1_0_351 = "748d3c84b10c3daf8ac1f8ff25a68fbbf52a151a59a8eef26f0e9aa4a3bcd195"
_RENDER3D_FRAG_SHA256_1_5_0 = "bdb0fe2e99ccdb7c70a5d5e9aacb663a484ac7f2293ab4d7b0851201b1e3a488"


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        h.update(fh.read())
    return h.hexdigest()


class ShadersPragmaTests(unittest.TestCase):
    def test_valid_three_precisions_parse_and_bundled_editions_compile(self):
        # Syntax accepts major, minor, and patch forms (including unbundled ones at parse time).
        syntax_cases = [
            ("1", "major", "/1/"),
            ("1.0", "minor", "/1.0/"),
            ("1.0.351", "patch", "/1.0.351/"),
            ("1.5", "minor", "/1.5/"),
            ("1.5.0", "patch", "/1.5.0/"),
            ("1.12.400", "patch", "/1.12.400/"),
        ]
        for ver, precision, expected_path in syntax_cases:
            parsed = parse_shaders_pragma(ver)
            self.assertEqual(parsed, {"value": ver, "precision": precision, "versionPath": expected_path})
            self.assertTrue(is_legacy_1x_edition(ver))

            src = f"search synth\nshaders {ver}\nnoise().write(o0)\nrender(o0)\n"
            ast = parse(lex(src))
            self.assertEqual(ast["shaders"]["value"], ver)
            self.assertTrue(is_legacy_1x_edition(ast))

        # Bundled authentic 1.x releases compile on the default path.
        for ver in ("1", "1.0", "1.0.351", "1.5", "1.5.0"):
            src = f"search synth\nshaders {ver}\nnoise().write(o0)\nrender(o0)\n"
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

    def test_shaders_version_accepts_no_trailing_newline_or_whitespace(self):
        # The end anchor must be end-of-string: a trailing newline once validated and
        # produced a bogus versionPath like "/1.0\n/".
        for bad in ("1.0\n", "1\n", "1.5.0\n", "1.0\n\n", "1.0\r", "1.0 ", " 1.0", "\n1.0"):
            self.assertFalse(is_valid_shaders_pragma(bad), repr(bad))
            self.assertIsNone(parse_shaders_pragma(bad), repr(bad))
            self.assertFalse(is_legacy_1x_edition(bad), repr(bad))
        self.assertFalse(is_legacy_1x_edition({"shaders": "1.0\n"}))

    def test_shaders_version_rejects_split_and_non_1x_forms_with_p014(self):
        # A space-split version ("1.0.3 53") and a non-1 major ("0") must both be P014,
        # not silently accepted or truncated.
        for src in (
            "search synth\nshaders 1.0.3 53\nnoise().write(o0)\nrender(o0)\n",
            "search synth\nshaders 0\nnoise().write(o0)\nrender(o0)\n",
            "search synth\nshaders 1.0.353.4\nnoise().write(o0)\nrender(o0)\n",
        ):
            with self.assertRaises(SyntaxError_) as ctx:
                parse(lex(src))
            self.assertEqual(ctx.exception.diagnostic["code"], "P014", f"failed on:\n{src}")
        # A trailing semicolon or comment is an allowed terminator, not P014.
        for terminator in (";", " // pin", ";" + " // pin"):
            src = f"search synth\nshaders 1.5{terminator}\nnoise().write(o0)\nrender(o0)\n"
            self.assertEqual(parse(lex(src))["shaders"]["value"], "1.5", terminator)

    def test_shaders_call_syntax_is_not_intercepted(self):
        ast = parse(lex("search synth\nshaders().write(o0)\nrender(o0)\n"))
        self.assertNotIn("shaders", ast)

    def test_default_bundled_pinned_releases_select_distinct_real_definitions_and_shaders(self):
        baseline_count = registry_mod.effect_count()
        from noisemaker_blender.runtime.graph_loader import Graph
        baseline_ops = set(ops_mod.ops().keys())

        # Real pinned Noisemaker 1.0.351 (b631fc2c) vs 1.5.0 (084176b7):
        # render3d in 1.0.351 binds `analyticalGeo` in its render pass and uses
        # the 1.0.351 render3d.frag; 1.5.0 dropped `analyticalGeo` and ships
        # the updated 1.5.0 render3d.frag.
        cases = [
            ("1", "major", "/1/", "1.5.0", "084176b716a1bc779f24de79069f3e76b86277c1", False, _RENDER3D_FRAG_SHA256_1_5_0),
            ("1.5", "minor", "/1.5/", "1.5.0", "084176b716a1bc779f24de79069f3e76b86277c1", False, _RENDER3D_FRAG_SHA256_1_5_0),
            ("1.5.0", "patch", "/1.5.0/", "1.5.0", "084176b716a1bc779f24de79069f3e76b86277c1", False, _RENDER3D_FRAG_SHA256_1_5_0),
            ("1.0", "minor", "/1.0/", "1.0.351", "b631fc2c37d75f4cedbdc5e760486f7ecd3a2ca8", True, _RENDER3D_FRAG_SHA256_1_0_351),
            ("1.0.351", "patch", "/1.0.351/", "1.0.351", "b631fc2c37d75f4cedbdc5e760486f7ecd3a2ca8", True, _RENDER3D_FRAG_SHA256_1_0_351),
        ]
        seen_shader_roots = {}
        for ver, precision, ver_path, resolved_ver, expected_rev, expect_analytical_geo, expected_sha in cases:
            src = (
                "search synth3d, render\n"
                f"shaders {ver}\n"
                "noise3d().render3d().write(o0)\n"
                "render(o0)\n"
            )
            graph = compile_graph(src)
            self.assertEqual(graph["shaders"], ver)
            le = graph["legacyEdition"]
            self.assertEqual(le["version"], ver)
            self.assertEqual(le["resolvedVersion"], resolved_ver)
            self.assertEqual(le["noisemakerRevision"], expected_rev)
            self.assertEqual(le["precision"], precision)
            self.assertEqual(le["versionPath"], ver_path)
            self.assertNotEqual(os.path.abspath(le["shadersRoot"]), _BUILTIN_SHADERS_DIR)
            seen_shader_roots[resolved_ver] = le["shadersRoot"]

            render3d_pass = next(p for p in graph["passes"] if p.get("func") == "render3d")
            self.assertEqual("analyticalGeo" in render3d_pass["inputs"], expect_analytical_geo, ver)

            frag_path = os.path.join(Graph(graph).shader_effects(_BUILTIN_SHADERS_DIR), "render", "render3d", "render3d.frag")
            self.assertEqual(_sha256_file(frag_path), expected_sha, ver)

            # 2.x globals must never be mutated by compiling a 1.x edition.
            self.assertFalse(registry_mod.has_active_edition())
            self.assertEqual(registry_mod.effect_count(), baseline_count)
            self.assertEqual(set(ops_mod.ops().keys()), baseline_ops)

        self.assertNotEqual(seen_shader_roots["1.0.351"], seen_shader_roots["1.5.0"])

        # Subsequent 2.x compilation sees only the untouched default catalog.
        g2 = compile_graph("search synth\nnoise().write(o0)\nrender(o0)\n")
        self.assertNotIn("shaders", g2)
        self.assertNotIn("legacyEdition", g2)
        self.assertEqual(Graph(g2).shader_effects(_BUILTIN_SHADERS_DIR), _BUILTIN_SHADERS_DIR)
        self.assertEqual(g2["passes"][0]["func"], "noise")

    def test_unavailable_exact_releases_and_incomplete_providers_fail_closed(self):
        # Unsupported exact versions must fail closed on the default path (no builtin relabeling).
        for missing_ver in ("1.12.400", "1.0.353", "1.0.999", "1.2"):
            with self.assertRaises(LegacyEditionError) as ctx:
                compile_dsl(f"search synth\nshaders {missing_ver}\nnoise().write(o0)\nrender(o0)\n")
            self.assertEqual(ctx.exception.code, "ERR_LEGACY_EDITION_UNAVAILABLE", missing_ver)
            with self.assertRaises(LegacyEditionError):
                compile_graph(f"search synth\nshaders {missing_ver}\nnoise().write(o0)\nrender(o0)\n")

        # Definitions-only provider must NOT silently default to rolling built-in shaders.
        real_150_effects = os.path.join(DEFAULT_LEGACY_BUNDLES_DIR, "releases", "1.5.0", "effects")
        with self.assertRaises(LegacyEditionError) as ctx:
            resolve_shaders_pragma_source(
                "1.5.0",
                legacy_providers={"1.5.0": {"effectsDir": real_150_effects}},
            )
        self.assertEqual(ctx.exception.code, "ERR_LEGACY_EDITION_UNAVAILABLE")

        # Inline definitions without shadersRoot must also fail closed.
        with open(os.path.join(real_150_effects, "synth", "noise.json"), "r", encoding="utf-8") as fh:
            noise_def = json.load(fh)
        with self.assertRaises(LegacyEditionError):
            resolve_shaders_pragma_source(
                "1.5.0",
                legacy_providers={"1.5.0": {"definitions": [noise_def]}},
            )

        # Provider with nonexistent shadersRoot must fail closed.
        with tempfile.TemporaryDirectory() as empty_tmp:
            with self.assertRaises(LegacyEditionError):
                resolve_shaders_pragma_source(
                    "1.5.0",
                    legacy_providers={
                        "1.5.0": {
                            "effectsDir": real_150_effects,
                            "shadersRoot": os.path.join(empty_tmp, "missing_shaders"),
                        }
                    },
                )

        # Empty providers dict fails closed (never falls through to built-in catalog).
        with self.assertRaises(LegacyEditionError):
            resolve_shaders_pragma_source("1", legacy_providers={})

    def test_host_supplied_providers_with_real_pinned_releases(self):
        r10351 = os.path.join(DEFAULT_LEGACY_BUNDLES_DIR, "releases", "1.0.351")
        r150 = os.path.join(DEFAULT_LEGACY_BUNDLES_DIR, "releases", "1.5.0")
        providers = {
            "1": r150,
            "/1.0/": {"root": r10351},
            "1.0.351": lambda ver, parsed: {
                "effectsDir": os.path.join(r10351, "effects"),
                "shadersRoot": os.path.join(r10351, "shaders"),
            },
        }
        g1 = compile_graph(
            "search synth3d, render\nshaders 1\nnoise3d().render3d().write(o0)\nrender(o0)\n",
            {"legacyProviders": providers},
        )
        g10 = compile_graph(
            "search synth3d, render\nshaders 1.0\nnoise3d().render3d().write(o0)\nrender(o0)\n",
            {"legacyProviders": providers},
        )
        g10351 = compile_graph(
            "search synth3d, render\nshaders 1.0.351\nnoise3d().render3d().write(o0)\nrender(o0)\n",
            {"legacyProviders": providers},
        )
        p1 = next(p for p in g1["passes"] if p.get("func") == "render3d")
        p10 = next(p for p in g10["passes"] if p.get("func") == "render3d")
        p10351 = next(p for p in g10351["passes"] if p.get("func") == "render3d")
        self.assertNotIn("analyticalGeo", p1["inputs"])
        self.assertIn("analyticalGeo", p10["inputs"])
        self.assertIn("analyticalGeo", p10351["inputs"])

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
