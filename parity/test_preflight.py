#!/usr/bin/env python3
"""Regression tests for effect preflight (reference commit 12b4d74fb4f2).

Ported from reference `shaders/tests/test_preflight.js`, adapted to the port's
single Blender backend (the reference's webgl2/webgpu pair has no analogue
here; the port's authorability is "the backend's compile step finds a source").

`preflight_effect(definition, capabilities, shaders)` statically reports,
before any pipeline initialization or compilation:
  1. authorability — a program whose shader bucket carries no source makes the
     port's backend not authorable;
  2. how device limits change formats — MRT attachments exceeding
     maxColorBytesPerSample are predicted to be demoted from rgba32f to
     rgba16f (sharing `mrt_format_bytes` with the reference budget table), and
     texture dimensions past maxTextureSize are reported as clamps;
  3. MRT passes writing more color attachments than maxDrawBuffers make the
     backend not renderable;
  plus, port-side, `volumeClamps` — the volumeSize clamps the pipeline init
  actually applies, predicted through the runtime's own clamp function.

Without shader information the source checks are skipped (unknown), so
preflight stays a structural/limit report — it never fabricates a verdict.
"""

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import MappingProxyType

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.runtime.preflight import (  # noqa: E402
    mrt_format_bytes,
    preflight_effect,
)
from noisemaker_blender.runtime.pipeline import (  # noqa: E402
    _clamp_graph_volume_sizes,
    _predict_volume_clamps,
    preflight,
)


class _Graph:
    """Minimal graph stand-in (Graph-shaped: passes list + textures dict)."""

    def __init__(self, passes, textures=None):
        self.passes = passes
        self.textures = textures or {}


class _StubBackend:
    def __init__(self, capabilities=None, shaders_root=None):
        self.capabilities = capabilities
        self.shaders_root = shaders_root
        self.size = 256

    def max_texture_size(self):
        caps = self.capabilities or {}
        return caps.get("maxTextureSize")

    def setup(self, graph, uniforms):
        pass


class PreflightTests(unittest.TestCase):
    def test_program_with_source_is_authorable(self):
        report = preflight_effect(
            {"passes": [{"name": "draw", "program": "p"}]},
            {},
            {"p": {"frag": "void main() {}"}},
        )
        self.assertTrue(report["backends"]["blender"]["authorable"], "blender")
        self.assertEqual(report["backends"]["blender"]["reasons"], [])

    def test_program_without_source_is_not_authorable(self):
        report = preflight_effect(
            {"passes": [{"name": "draw", "program": "p"}]},
            {},
            {"p": {}},
        )
        self.assertFalse(report["backends"]["blender"]["authorable"])
        self.assertEqual(len(report["backends"]["blender"]["reasons"]), 1)
        self.assertIn("p", report["backends"]["blender"]["reasons"][0])
        self.assertIn("draw", report["backends"]["blender"]["reasons"][0])

    def test_reference_glsl_bucket_shapes_count_as_authored(self):
        # The port accepts reference-shaped buckets (a glsl or fragment
        # source) so a definition carried over from the reference engine is
        # judged by the same field family its compile step consumes.
        for bucket in (
            {"glsl": "void main() {}"},
            {"fragment": "void main() {}"},
            {"vertex": "void main() {}", "fragment": "void main() {}"},
        ):
            report = preflight_effect(
                {"passes": [{"program": "p"}]}, {}, {"p": dict(bucket)}
            )
            self.assertTrue(report["backends"]["blender"]["authorable"], str(bucket))

    def test_a_vertex_shader_alone_is_not_a_program_source(self):
        # The backend compiles a fragment program; the reference WebGL2
        # compileProgram() likewise reads source, then glsl, then fragment.
        report = preflight_effect(
            {"passes": [{"program": "p"}]}, {},
            {"p": {"vertex": "#version 300 es\nvoid main() {}", "wgsl": "@fragment fn f() {}"}},
        )
        self.assertFalse(report["backends"]["blender"]["authorable"])

    def test_generic_source_is_judged_by_its_language(self):
        # A GLSL generic source beside WGSL is authorable; a WGSL generic
        # source is not, even beside a GLSL fragment (source is selected first).
        report = preflight_effect(
            {"passes": [{"program": "p"}]}, {},
            {"p": {"source": "#version 300 es\nvoid main() {}", "wgsl": "@fragment fn f() {}"}},
        )
        self.assertTrue(report["backends"]["blender"]["authorable"])
        report = preflight_effect(
            {"passes": [{"program": "p"}]}, {},
            {"p": {"source": "@fragment fn f() {}", "fragment": "#version 300 es\nvoid main() {}"}},
        )
        self.assertFalse(report["backends"]["blender"]["authorable"])

    def test_without_shader_info_source_availability_is_not_judged(self):
        report = preflight_effect({"passes": [{"program": "p"}]}, {})
        self.assertTrue(report["backends"]["blender"]["authorable"])
        self.assertEqual(report["backends"]["blender"]["reasons"], [])

    def test_mrt_outputs_past_max_draw_buffers_make_backend_not_renderable(self):
        report = preflight_effect(
            {"passes": [{"program": "p", "outputs": {"a": "t1", "b": "t2", "c": "t3"}}]},
            {"maxDrawBuffers": 2},
        )
        self.assertFalse(report["backends"]["blender"]["authorable"])
        self.assertIn("3 color attachments", report["backends"]["blender"]["reasons"][0])

    def test_over_budget_mrt_predicts_the_trailing_rgba32f_demotion(self):
        textures = {
            "xyz": {"format": "rgba32f"},
            "vel": {"format": "rgba32f"},
            "rgba": {"format": "rgba8"},
        }
        report = preflight_effect(
            {
                "passes": [{
                    "name": "emit",
                    "program": "p",
                    "outputs": {"pos": "xyz", "vel": "vel", "col": "rgba"},
                }],
                "textures": textures,
            },
            {"maxColorBytesPerSample": 32},
        )
        self.assertEqual(report["formatChanges"], [{
            "texture": "vel",
            "pass": "emit",
            "from": "rgba32f",
            "to": "rgba16f",
            "budget": 32,
        }])
        # The budget table the prediction shares with the reference runtime.
        self.assertEqual(mrt_format_bytes("rgba32f"), 16)
        self.assertEqual(mrt_format_bytes("rgba16f"), 8)
        self.assertEqual(mrt_format_bytes("rgba8"), 4)
        self.assertEqual(mrt_format_bytes(None), 8)
        # Single-channel formats cost their own size, in both spellings.
        for formats, size in ((("r32f", "r32float"), 4), (("r16f", "r16float"), 2), (("r8", "r8unorm"), 1)):
            for fmt in formats:
                self.assertEqual(mrt_format_bytes(fmt), size, fmt)

    def test_within_budget_mrt_predicts_no_format_changes(self):
        report = preflight_effect(
            {
                "passes": [{"program": "p", "outputs": {"a": "t1", "b": "t2"}}],
                "textures": {"t1": {"format": "rgba32f"}, "t2": {"format": "rgba16f"}},
            },
            {"maxColorBytesPerSample": 32},
        )
        self.assertEqual(report["formatChanges"], [])

    def test_without_a_budget_capability_no_demotion_is_predicted(self):
        # The port's Blender runtime applies no MRT byte budget; omitted
        # capabilities are simply not checked (reference contract).
        report = preflight_effect(
            {
                "passes": [{"program": "p", "outputs": {"a": "t1", "b": "t2"}}],
                "textures": {"t1": {"format": "rgba32f"}, "t2": {"format": "rgba32f"}},
            },
            {},
        )
        self.assertEqual(report["formatChanges"], [])

    def test_dimensions_past_max_texture_size_are_reported_as_clamps(self):
        report = preflight_effect({"passes": []}, {"maxTextureSize": 4096}, None)
        self.assertEqual(report["clamps"], [])
        report2 = preflight_effect(
            {
                "passes": [],
                "textures": {
                    "big": {"width": 8192, "height": 4096},
                    "ok": {"width": 1024, "height": 1024},
                    "vol": {"width": 8192, "height": 8192, "depth": 8192, "is3D": True},
                },
            },
            {"maxTextureSize": 4096},
        )
        self.assertEqual(report2["clamps"], [
            {"texture": "big", "field": "width", "requested": 8192, "limit": 4096},
            {"texture": "vol", "field": "width", "requested": 8192, "limit": 4096},
            {"texture": "vol", "field": "height", "requested": 8192, "limit": 4096},
            {"texture": "vol", "field": "depth", "requested": 8192, "limit": 4096},
        ])

    def test_preflight_never_mutates_the_definition(self):
        definition = {
            "passes": [{"program": "p", "outputs": {"a": "t1", "b": "t2"}}],
            "textures": {"t1": {"format": "rgba32f"}, "t2": {"format": "rgba32f"}},
        }
        snapshot = json.dumps(definition)
        preflight_effect(definition, {"maxColorBytesPerSample": 32}, {})
        self.assertEqual(json.dumps(definition), snapshot, "definition unchanged")

    def test_malformed_input_is_reported_not_thrown(self):
        for bad in (None, 42, "x"):
            report = preflight_effect(bad, {})
            self.assertEqual(report["formatChanges"], [])
            self.assertEqual(report["clamps"], [])
            self.assertTrue(report["backends"]["blender"]["authorable"])

    def test_malformed_shader_and_texture_specs_do_not_throw(self):
        # Contract: "never throws on malformed input". A string bucket, a
        # non-dict texture spec in the budget path, and non-dict passes must
        # degrade to the structural report instead of raising AttributeError.
        report = preflight_effect(
            {"passes": [{"program": "p", "outputs": {"a": "t1", "b": "t2"}}],
             "textures": {"t1": ["not", "a", "spec"], "t2": {"format": "rgba32f"}}},
            {"maxColorBytesPerSample": 32}, {"p": "void main() {}"},
        )
        self.assertFalse(report["backends"]["blender"]["authorable"])
        self.assertEqual(report["formatChanges"], [])
        report2 = preflight_effect({"passes": [42, "x", None]},
                                   {"maxTextureSize": 64, "maxDrawBuffers": 2})
        self.assertEqual(report2["clamps"], [])
        self.assertTrue(report2["backends"]["blender"]["authorable"])

    def test_non_numeric_budget_and_format_values_do_not_throw(self):
        # Capabilities and specs arrive from a device/definition boundary. A
        # non-numeric maxColorBytesPerSample must be "not checked" (like every
        # other malformed capability), and a non-string format must cost the
        # unlisted-format default instead of raising TypeError.
        definition = {
            "passes": [{"name": "e", "program": "p", "outputs": {"a": "t1", "b": "t2"}}],
            "textures": {"t1": {"format": "rgba32f"}, "t2": {"format": ["not", "a", "name"]}},
        }
        for budget in ("32", [32], {"bytes": 32}, None):
            self.assertEqual(
                preflight_effect(definition, {"maxColorBytesPerSample": budget})["formatChanges"],
                [], repr(budget),
            )
        self.assertEqual(mrt_format_bytes(["rgba32f"]), 8)
        self.assertEqual(mrt_format_bytes(None), 8)

    def test_malformed_pipeline_capabilities_are_not_checked(self):
        # pipeline.preflight mirrors preflight_effect's "never throws" contract
        # for a malformed capabilities argument.
        graph = _Graph([{"name": "mrt", "program": "p", "outputs": {"a": "t1", "b": "t2"}}],
                       {"t1": {"format": "rgba32f"}, "t2": {"format": "rgba32f"}})
        for caps in ("x", 3, ["maxTextureSize"], None):
            report = preflight(_StubBackend({"maxTextureSize": 8192}), graph, caps)
            self.assertEqual(report["formatChanges"], [], repr(caps))
            self.assertTrue(report["backends"]["blender"]["authorable"], repr(caps))

    def test_mapping_capabilities_are_checked_not_dropped(self):
        # Capabilities are a device boundary and reach preflight as any Mapping
        # (MappingProxyType, a frozen view). Restricting to dict silently dropped
        # every check — an authorable verdict with no reasons, no demotions and
        # no clamps — so the drop must not come back.
        caps = MappingProxyType({
            "maxColorBytesPerSample": 16, "maxTextureSize": 4096, "maxDrawBuffers": 1,
        })
        definition = MappingProxyType({
            "passes": (MappingProxyType({
                "name": "e", "program": "p",
                "outputs": MappingProxyType({"a": "t1", "b": "t2"}),
            }),),
            "textures": MappingProxyType({
                "t1": MappingProxyType({"format": "rgba32f", "width": 8192}),
                "t2": MappingProxyType({"format": "rgba32f"}),
            }),
        })
        report = preflight_effect(definition, caps)
        self.assertEqual(report["backends"]["blender"]["reasons"], [
            "pass 'e' writes 2 color attachments, device allows 1",
        ])
        self.assertEqual([c["texture"] for c in report["formatChanges"]], ["t2", "t1"])
        self.assertEqual(report["clamps"], [
            {"texture": "t1", "field": "width", "requested": 8192, "limit": 4096},
        ])

    def test_mapping_capabilities_reach_the_pipeline_wrapper(self):
        # Same at the pipeline boundary: a MappingProxyType capability must
        # produce the same report as the equivalent dict.
        passes = [{"name": "mrt", "program": "p", "outputs": {"a": "t1", "b": "t2"},
                   "uniforms": {"volumeSize": 8192}}]
        textures = {"t1": {"format": "rgba32f"}, "t2": {"format": "rgba32f"}}
        backend = _StubBackend({"maxTextureSize": 64})
        frozen = preflight(backend, _Graph(passes, textures),
                           MappingProxyType({"maxTextureSize": 64,
                                             "maxColorBytesPerSample": 16}))
        plain = preflight(backend, _Graph(passes, textures),
                          {"maxTextureSize": 64, "maxColorBytesPerSample": 16})
        self.assertEqual(frozen, plain)
        self.assertEqual([c["texture"] for c in frozen["formatChanges"]], ["t2", "t1"])
        self.assertEqual(frozen["volumeClamps"], [{
            "pass": "mrt", "uniform": "volumeSize", "requested": 8192,
            "clamped": 16, "limit": 64,
        }])

    def test_pipeline_preflight_malformed_passes_do_not_throw(self):
        # pipeline.preflight resolves shader buckets itself when `shaders` is
        # omitted, so the "never throws on malformed input" contract must hold
        # there too: an unhashable program, a non-string namespace/func/progName
        # and a non-mapping uniforms value name no compilable source and no
        # clamp — they must be reported, not raise TypeError/AttributeError.
        graph = _Graph([
            {"name": "e", "program": ["unhashable"], "outputs": {}},
            {"name": "f", "program": "q", "namespace": 5, "func": "m", "progName": "n"},
            {"name": "g", "program": "r", "uniforms": [{"volumeSize": 8192}]},
            42,
        ])
        report = preflight(_StubBackend({"maxTextureSize": 64}), graph)
        # No pass names a compilable source, so source availability is unknown
        # (skipped), exactly as with no shader info at all — never invented.
        self.assertEqual(report["backends"]["blender"], {"authorable": True, "reasons": []})
        self.assertEqual(report["volumeClamps"], [])
        # A malformed pass must not suppress a well-formed sibling's verdict:
        # with one resolvable program (the builtin `blit`) the source check is
        # informative, so every other pass is reported missing — including the
        # unhashable program, named rather than raised on.
        graph.passes.insert(0, {"name": "ok", "program": "p", "namespace": None,
                                "func": "blit", "outputs": {}})
        report = preflight(_StubBackend({"maxTextureSize": 64}), graph)
        self.assertFalse(report["backends"]["blender"]["authorable"])
        self.assertEqual([r.split(" has no compiled source")[0] for r in
                          report["backends"]["blender"]["reasons"]],
                         ["program '['unhashable']'", "program 'q'", "program 'r'"])

    def test_clamps_report_every_over_limit_axis_and_reason_order(self):
        # Diagnostic location: each offending axis is its own entry, in
        # (texture insertion, width/height/depth) order, so a caller can point
        # at the exact field.
        report = preflight_effect(
            {"passes": [{"name": "mrt", "program": "p", "outputs": {"a": "t1", "b": "t2"}}],
             "textures": {"t1": {"format": "rgba32f", "width": 10},
                          "t2": {"format": "rgba32f", "width": 8192, "height": 8192}}},
            {"maxTextureSize": 4096, "maxColorBytesPerSample": 16},
        )
        self.assertEqual(report["clamps"], [
            {"texture": "t2", "field": "width", "requested": 8192, "limit": 4096},
            {"texture": "t2", "field": "height", "requested": 8192, "limit": 4096},
        ])
        self.assertEqual([c["texture"] for c in report["formatChanges"]], ["t2", "t1"])

    def test_over_budget_demotes_until_it_fits_and_stops_at_rgba8(self):
        # The demotion walks trailing attachments and stops as soon as the
        # group fits; rgba8 attachments are never demoted (already minimal).
        three = {"passes": [{"name": "e", "program": "p",
                             "outputs": {"x": "a", "y": "b", "z": "c"}}],
                 "textures": {t: {"format": "rgba32f"} for t in "abc"}}
        changes = preflight_effect(three, {"maxColorBytesPerSample": 40})["formatChanges"]
        self.assertEqual([c["texture"] for c in changes], ["c"])
        floor = {"passes": [{"name": "e", "program": "p", "outputs": {"x": "a", "y": "b"}}],
                 "textures": {"a": {"format": "rgba8"}, "b": {"format": "rgba8"}}}
        self.assertEqual(preflight_effect(floor, {"maxColorBytesPerSample": 4})["formatChanges"], [])


class PipelinePreflightTests(unittest.TestCase):
    def test_source_availability_judged_against_the_backend_compile_path(self):
        root = Path(tempfile.mkdtemp())
        try:
            present = root / "filter" / "adjust" / "adjust.frag"
            present.parent.mkdir(parents=True)
            present.write_text("void main() {}\n")
            graph = _Graph([
                {"name": "have", "program": "haveProgram",
                 "namespace": "filter", "func": "adjust", "progName": "adjust"},
                {"name": "lack", "program": "lackProgram",
                 "namespace": "filter", "func": "missing", "progName": "missing"},
                {"name": "blit", "program": "blitProgram",
                 "namespace": None, "func": "blit", "passType": "blit"},
            ])
            backend = _StubBackend(shaders_root=str(root))
            report = preflight(backend, graph)
            self.assertTrue(report["backends"]["blender"]["authorable"] is False)
            reasons = report["backends"]["blender"]["reasons"]
            self.assertEqual(len(reasons), 1, reasons)
            self.assertIn("lackProgram", reasons[0])
            self.assertIn("lack", reasons[0])
        finally:
            shutil.rmtree(root)

    def test_lockstep_volume_clamps_match_the_runtime(self):
        graph = _Graph([{
            "name": "sim",
            "program": "p",
            "uniforms": {"volumeSize": 128, "volumeSize_chain_2": 64, "scaleX": 50},
        }])
        backend = _StubBackend({"maxTextureSize": 8192})
        predicted = preflight(backend, graph)["volumeClamps"]
        self.assertEqual(predicted, [{
            "pass": "sim",
            "uniform": "volumeSize",
            "requested": 128,
            "clamped": 64,
            "limit": 8192,
        }])
        # Runtime must agree: FrameStepper.__init__ actually applies the same
        # clamp through the shared function.
        _clamp_graph_volume_sizes(graph, 8192)
        self.assertEqual(graph.passes[0]["uniforms"]["volumeSize"], 64)
        self.assertEqual(graph.passes[0]["uniforms"]["volumeSize_chain_2"], 64)

    def test_preflight_does_not_mutate_the_graph(self):
        graph = _Graph([{
            "name": "sim",
            "program": "p",
            "uniforms": {"volumeSize": 128},
        }])
        snapshot = json.dumps(graph.passes)
        preflight(_StubBackend({"maxTextureSize": 8192}), graph)
        self.assertEqual(json.dumps(graph.passes), snapshot)

    def test_port_backend_supplies_no_byte_budget(self):
        # No maxColorBytesPerSample exists on the Blender backend, so the
        # pipeline-level report predicts no demotions.
        graph = _Graph(
            [{"name": "mrt", "program": "p",
              "namespace": "filter", "func": "adjust", "progName": "adjust",
              "outputs": {"a": "t1", "b": "t2"}}],
            {"t1": {"format": "rgba32f"}, "t2": {"format": "rgba32f"}},
        )
        root = Path(tempfile.mkdtemp())
        try:
            frag = root / "filter" / "adjust" / "adjust.frag"
            frag.parent.mkdir(parents=True)
            frag.write_text("void main() {}\n")
            backend = _StubBackend({"maxTextureSize": 8192}, shaders_root=str(root))
            report = preflight(backend, graph)
            self.assertEqual(report["formatChanges"], [])
            self.assertTrue(report["backends"]["blender"]["authorable"])
        finally:
            shutil.rmtree(root)

    def test_predict_volume_clamps_helper_is_read_only(self):
        graph = _Graph([{"name": "sim", "program": "p", "uniforms": {"volumeSize": 128}}])
        snapshot = json.dumps(graph.passes)
        clamps = _predict_volume_clamps(graph, 8192)
        self.assertEqual(len(clamps), 1)
        self.assertEqual(json.dumps(graph.passes), snapshot)


if __name__ == "__main__":
    unittest.main(verbosity=2)
