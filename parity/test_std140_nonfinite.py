#!/usr/bin/env python3
"""Regression tests for packing JSON-cloned None components at the render boundary."""

import json
import struct
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "blender"))

from noisemaker_blender.backend import std140  # noqa: E402
from noisemaker_blender.compiler import compile_graph  # noqa: E402

import numpy as np  # noqa: E402


class Std140NonFinitePackingTests(unittest.TestCase):
    def test_view_matrices_and_following_scalar_keep_column_alignment(self):
        fields = [("FLOAT", "before"), ("MAT3", "basis"), ("MAT4", "view"), ("FLOAT", "after")]
        entries, count = std140.layout(fields)
        self.assertEqual([offset for _, _, offset in entries], [0, 16, 64, 128])
        self.assertEqual(count, 36)
        self.assertIn("mat4 view;", std140.struct_source(fields))
        values = {"basis": list(range(1, 10)), "view": list(range(16)), "after": 7}
        packed = std140.pack(fields, values).tolist()
        self.assertEqual(packed[4:16], [1, 2, 3, 0, 4, 5, 6, 0, 7, 8, 9, 0])
        self.assertEqual(packed[16:32], list(range(16)))
        self.assertEqual(packed[32], 7)
        with self.assertRaises(ValueError):
            std140.pack(fields, {"view": [1, 2, 3]})

    def test_waveform_and_spectrum_block_layout(self):
        for name, uniform in (("scope", "audioWaveform"), ("spectrum", "audioSpectrum")):
            base = ROOT / "blender/noisemaker_blender/shaders/effects/synth" / name / name
            block = json.loads(base.with_suffix(".createinfo.json").read_text())["uniformBlock"]
            self.assertNotIn("uniform float " + uniform, base.with_suffix(".frag").read_text())
            self.assertEqual(block["members"], [["vec4", "audioSamples", 32]])
            self.assertEqual(block["source"], uniform)
            data = [i / 128 for i in range(128)]
            self.assertEqual(std140.pack_audio(block, {uniform: data}).tolist(), data)
            self.assertEqual(std140.pack_audio(block, {}).tolist(), [0.0] * 128)
            # A JSON-cloned host frame can carry null samples; a null must read as 0.0
            # (as std140.pack does for a vector component) rather than become NaN.
            holed = list(data)
            holed[5] = None
            expected = list(data)
            expected[5] = 0.0
            self.assertEqual(std140.pack_audio(block, {uniform: holed}).tolist(), expected)
            # The same frame may arrive as an object-dtype array; it must coerce
            # identically instead of falling through the list-only branch to NaN.
            as_object = np.array(holed, dtype=object)
            self.assertEqual(std140.pack_audio(block, {uniform: as_object}).tolist(), expected)
            with self.assertRaises(ValueError):
                std140.pack_audio(block, {uniform: data[:-1]})
            with self.assertRaises(ValueError):
                std140.pack_audio(block, {uniform: as_object.reshape(32, 4).tolist()})

    def test_remap_let_nonfinite_array_packs_default_bounds(self):
        graph = compile_graph(
            "search synth\n"
            "let t = [1 / 0, -0, 3, 4]\n"
            "remap(zoneCount: 1, zone0_bounds: t).write(o0)\n"
            "render(o0)\n"
        )
        remap_pass = next(p for p in graph["passes"] if p.get("effectKey") == "synth.remap")
        self.assertEqual(remap_pass["uniforms"]["zone0_bounds"], [0, 0, 1, 1])

        createinfo_path = ROOT / "blender/noisemaker_blender/shaders/effects/synth/remap/remap.createinfo.json"
        blk = json.loads(createinfo_path.read_text(encoding="utf-8"))["uniformBlock"]
        slots = blk["members"][0][2]
        packed = std140.pack_with_layout(remap_pass["uniforms"], blk["layout"], slots)

        self.assertEqual(len(packed), slots * 4)
        base = blk["layout"]["zone0_bounds"]["slot"] * 4
        self.assertEqual(packed[base:base + 4].tolist(), [0.0, 0.0, 1.0, 1.0])

        uniforms = {**remap_pass["uniforms"], "zone0_bounds": [None, 0, 3, 4]}
        packed = std140.pack_with_layout(uniforms, blk["layout"], slots)
        self.assertEqual(packed[base:base + 4].tolist(), [0.0, 0.0, 3.0, 4.0])

    def test_std140_pack_coerces_none_vector_components_to_zero(self):
        fields = [
            ("VEC2", "offset"),
            ("VEC4", "bounds"),
            ("IVEC2", "grid"),
        ]
        entries, _ = std140.layout(fields)
        packed = std140.pack(
            fields,
            {
                "offset": [None, 2.5],
                "bounds": [None, 0, 3, 4],
                "grid": [None, 7],
            },
        )
        raw = packed.tobytes()
        offsets = {name: off for _, name, off in entries}
        self.assertEqual(struct.unpack_from("<2f", raw, offsets["offset"]), (0.0, 2.5))
        self.assertEqual(struct.unpack_from("<4f", raw, offsets["bounds"]), (0.0, 0.0, 3.0, 4.0))
        self.assertEqual(struct.unpack_from("<2i", raw, offsets["grid"]), (0, 7))

    def test_std140_pack_coerces_none_matrix_components_to_zero(self):
        # The UBO path and the push-constant path share these uniforms; gpu_backend
        # _set_uniform zeroes a null component, so std140.pack must too (it used to
        # raise struct.error: required argument is not a float).
        fields = [("MAT3", "basis"), ("MAT4", "view"), ("FLOAT", "after")]
        entries, nfloats = std140.layout(fields)
        offsets = {name: off for _, name, off in entries}
        packed = std140.pack(
            fields,
            {"basis": [None] + list(range(1, 9)), "view": [None] + [0] * 14 + [1], "after": 7},
        )
        raw = packed.tobytes()
        self.assertEqual(len(packed), nfloats)
        # std140 mat3 is three 16-byte-padded COLUMNS, not 9 contiguous floats: each
        # column is <3f at +0/+16/+32 and the 4th word of each column is padding.
        self.assertEqual(
            [struct.unpack_from("<3f", raw, offsets["basis"] + 16 * c) for c in range(3)],
            [(0.0, 1.0, 2.0), (3.0, 4.0, 5.0), (6.0, 7.0, 8.0)],
        )
        for column in range(3):
            self.assertEqual(
                struct.unpack_from("<f", raw, offsets["basis"] + 16 * column + 12), (0.0,)
            )
        self.assertEqual(
            struct.unpack_from("<16f", raw, offsets["view"]), (0.0,) * 15 + (1.0,)
        )
        self.assertEqual(struct.unpack_from("<f", raw, offsets["after"]), (7.0,))
        # Layout is unchanged by the coercion: mat3 -> 16 B columns (48 total), so mat4
        # starts at basis+48 and the trailing float at view+64.
        self.assertEqual([offsets["basis"], offsets["view"], offsets["after"]], [0, 48, 112])

    def test_gpu_backend_set_uniform_coerces_none_vector_components_to_zero(self):
        class FakeShader:
            def __init__(self):
                self.floats = {}
                self.ints = {}
                self.samplers = {}

            def uniform_float(self, name, value):
                if isinstance(value, (list, tuple)):
                    self.floats[name] = [float(c) for c in value]
                else:
                    self.floats[name] = float(value)

            def uniform_int(self, name, value):
                if isinstance(value, (list, tuple)):
                    self.ints[name] = [int(c) for c in value]
                else:
                    self.ints[name] = int(value)

            def uniform_sampler(self, name, tex):
                self.samplers[name] = tex

        saved = {
            k: sys.modules.get(k)
            for k in (
                "gpu", "gpu.types", "gpu_extras", "gpu_extras.batch",
                "noisemaker_blender.backend.shader_build",
                "noisemaker_blender.backend.gpu_backend",
            )
        }
        try:
            gpu_mod = types.ModuleType("gpu")
            gpu_types = types.ModuleType("gpu.types")
            for sym in ("GPUOffScreen", "GPUFrameBuffer", "GPUVertFormat", "GPUVertBuf",
                        "GPUBatch", "GPUUniformBuf", "GPUTexture", "Buffer",
                        "GPUShaderCreateInfo", "GPUStageInterfaceInfo"):
                setattr(gpu_types, sym, object)
            gpu_extras = types.ModuleType("gpu_extras")
            gpu_batch = types.ModuleType("gpu_extras.batch")
            gpu_batch.batch_for_shader = lambda *a, **kw: None
            sys.modules["gpu"] = gpu_mod
            sys.modules["gpu.types"] = gpu_types
            sys.modules["gpu_extras"] = gpu_extras
            sys.modules["gpu_extras.batch"] = gpu_batch
            sys.modules.pop("noisemaker_blender.backend.shader_build", None)
            sys.modules.pop("noisemaker_blender.backend.gpu_backend", None)

            from noisemaker_blender.backend.gpu_backend import GpuBackend

            shader = FakeShader()
            GpuBackend._set_uniform(shader, "VEC4", "bounds", [None, 0, 3, 4])
            GpuBackend._set_uniform(shader, "VEC3", "color", [None, 0.5, 1.0, None])
            GpuBackend._set_uniform(shader, "IVEC2", "grid", [None, 5])
            GpuBackend._set_uniform(shader, "MAT4", "transform", [None] + [0] * 14 + [1])
            self.assertEqual(shader.floats["bounds"], [0.0, 0.0, 3.0, 4.0])
            self.assertEqual(shader.floats["color"], [0.0, 0.5, 1.0])
            self.assertEqual(shader.ints["grid"], [0, 5])
            self.assertEqual(shader.floats["transform"], [0.0] * 15 + [1.0])

            for effect_name in ("renderCubemap3d", "renderCubemapSurface"):
                graph = compile_graph(
                    "search render, synth3d\n"
                    "let basis = [1 / 0, 0, 0, 0, 1, 0, 0, 0, 1]\n"
                    f"noise3d(seed: 1).{effect_name}(cubeBasis: basis).write(o0)\n"
                    "render(o0)\n"
                )
                target_pass = next(
                    p for p in graph["passes"] if p.get("effectKey") == f"render.{effect_name}"
                )
                self.assertEqual(
                    target_pass["uniforms"]["cubeBasis"],
                    [1, 0, 0, 0, 1, 0, 0, 0, 1],
                )
                desc_path = (
                    ROOT
                    / "blender/noisemaker_blender/shaders/effects/render"
                    / effect_name
                    / f"{effect_name}.createinfo.json"
                )
                desc = json.loads(desc_path.read_text(encoding="utf-8"))
                merged = {
                    "resolution": [64.0, 64.0],
                    "tileOffset": [0.0, 0.0],
                    "fullResolution": [64.0, 64.0],
                    **target_pass["uniforms"],
                }
                backend = GpuBackend.__new__(GpuBackend)
                backend._read = lambda tid, g: types.SimpleNamespace(texture_color=f"tex:{tid}")
                pass_shader = FakeShader()
                backend._bind_inputs(
                    pass_shader, desc, {}, merged, target_pass["inputs"], graph
                )
                self.assertEqual(
                    pass_shader.floats["cubeBasis"],
                    [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0],
                )
                merged["cubeBasis"] = [None, 0, 0, 0, 1, 0, 0, 0, 1]
                backend._bind_inputs(
                    pass_shader, desc, {}, merged, target_pass["inputs"], graph
                )
                self.assertEqual(
                    pass_shader.floats["cubeBasis"],
                    [0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0],
                )
        finally:
            for k, prev in saved.items():
                if prev is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = prev


if __name__ == "__main__":
    unittest.main()
