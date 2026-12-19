#!/usr/bin/env python3
"""Regression tests for packing JSON-cloned None components at the render boundary."""

import json
import math
import struct
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "blender"))

from noisemaker_blender.backend import std140  # noqa: E402
from noisemaker_blender.compiler import compile_graph  # noqa: E402


class Std140NonFinitePackingTests(unittest.TestCase):
    def test_remap_let_nonfinite_array_takes_the_parameter_default(self):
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

        # The packer keeps every component the boundary hands it, finite or not.
        nonfinite = dict(remap_pass["uniforms"])
        nonfinite["zone0_bounds"] = [float("inf"), -0.0, 3.0, 4.0]
        packed_nonfinite = std140.pack_with_layout(nonfinite, blk["layout"], slots)
        self.assertEqual(packed_nonfinite[base:base + 4].tolist(), [float("inf"), -0.0, 3.0, 4.0])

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
                # A non-finite element sends the whole array to the parameter
                # default, so the packed basis is the identity again.
                cube_basis = target_pass["uniforms"]["cubeBasis"]
                self.assertEqual(cube_basis, [1, 0, 0, 0, 1, 0, 0, 0, 1])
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
        finally:
            for k, prev in saved.items():
                if prev is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = prev


if __name__ == "__main__":
    unittest.main()
