"""Particle state dimensions follow the emitting node's authored size."""

import json
import sys
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "blender"))

from noisemaker_blender.compiler import compile_graph  # noqa: E402
from noisemaker_blender.runtime.graph_loader import Graph  # noqa: E402
from noisemaker_blender.runtime.pipeline import FrameStepper  # noqa: E402
from noisemaker_blender.runtime.session import Program, RenderSession  # noqa: E402


class RecordingBackend:
    size = 256

    def __init__(self, shaders_root=None, *, width=256, height=256):
        self.size = width

    def setup(self, graph, uniforms):
        self.uniforms = uniforms

    def compile(self, *args):
        pass


def legacy_north_star():
    original = (ROOT / "parity" / "programs" / "north_star.dsl").read_text()
    return original.replace("\n", "\nshaders 1\n", 1)


class ParticleStateSizeTests(unittest.TestCase):
    def test_current_emitter_controls_billboard_allocation(self):
        source = ("search synth, render\nnoise().pointsEmit(stateSize: x1024)"
                  ".pointsBillboardRender().write(o0)\nrender(o0)")
        graph = Graph(compile_graph(source))
        backend = RecordingBackend()
        FrameStepper(backend, graph)
        self.assertEqual(backend.uniforms["stateSize_node_1"], 1024)

    def test_emitter_size_reaches_all_consumers_and_texture_setup(self):
        source = legacy_north_star()
        graph = Graph(compile_graph(source))
        backend = RecordingBackend()

        FrameStepper(backend, graph)

        self.assertEqual(backend.uniforms["stateSize_node_2"], 1024)
        consumers = [p for p in graph.passes
                     if "stateSize_node_2" in p.get("uniforms", {})]
        self.assertTrue(consumers)
        self.assertTrue(all(p["uniforms"]["stateSize_node_2"] == 1024
                            for p in consumers))
        billboards = [p for p in consumers if p.get("func") == "pointsBillboardRender"]
        self.assertTrue(billboards)
        self.assertTrue(all(p["uniforms"]["stateSize"] == 256 for p in billboards))

    def test_render_session_allocates_authored_particle_state(self):
        source = legacy_north_star()
        program = Program.from_graph(source, compile_graph(source))

        session = RenderSession(program, size=256, backend_factory=RecordingBackend)

        self.assertEqual(session.backend.uniforms["stateSize_node_2"], 1024)

    def test_function_valued_state_size_binds_without_raising(self):
        # The runtime never evaluates a function-valued stateSize for texture
        # sizing, so the compiled pass keeps its function wrapper. The
        # reference binds that wrapper anyway: Math.round(mapping) is NaN and
        # WebGL's uniform1i turns NaN into 0. The binding must do the same
        # instead of raising TypeError on the wrapper.
        source = (
            "search synth, filter, render, points, mixer\n"
            "perlin(scale: 35, colorMode: rgb).write(o1)\n"
            "noise(scaleX: 80, scaleY: 80, seed: 5, speed: 30)"
            ".subchain(name: \"agents\", id: \"agbasecolor\") { "
            ".pointsEmit(stateSize: () => 128)"
            ".physarum(diffuseTex: read(o1)).pointsRender(density: 50, intensity: 80) "
            "}.write(o0)\n"
            "render(o0)"
        )
        graph = compile_graph(source)
        wrapper = {"fn": {"_func_src": "128", "_call_seed": 0}, "min": 64, "max": 2048}
        emit = next(p for p in graph["passes"]
                    if p.get("func") == "pointsEmit" and p.get("progName") == "init")
        self.assertEqual(emit["uniforms"]["stateSize"], wrapper)

        # Texture sizes stay at the spec default, as the reference allocates
        # them (parity/test_particle_input_textures.py:227).
        from noisemaker_blender.runtime.pipeline import (
            _resolve_pass_uniforms, resolve_dimension)
        state = next(spec for spec in graph["textures"].values()
                     if spec["width"]["param"] == emit["scopedParams"]["stateSize"])
        self.assertEqual(state["width"]["default"], 256)
        self.assertEqual(resolve_dimension(
            state["width"], 128, {emit["scopedParams"]["stateSize"]: wrapper}), 256)

        effective = _resolve_pass_uniforms(emit, 0.0, {})
        self.assertIs(effective["uniforms"]["stateSize"], emit["uniforms"]["stateSize"])

        saved = {
            key: sys.modules.get(key)
            for key in ("gpu", "gpu.types", "gpu_extras", "gpu_extras.batch",
                        "noisemaker_blender.backend.shader_build",
                        "noisemaker_blender.backend.gpu_backend")
        }
        try:
            gpu_types = types.ModuleType("gpu.types")
            for sym in ("GPUOffScreen", "GPUFrameBuffer", "GPUVertFormat", "GPUVertBuf",
                        "GPUBatch", "GPUUniformBuf", "GPUTexture", "Buffer",
                        "GPUShaderCreateInfo", "GPUStageInterfaceInfo"):
                setattr(gpu_types, sym, object)
            gpu_extras = types.ModuleType("gpu_extras")
            gpu_batch = types.ModuleType("gpu_extras.batch")
            gpu_batch.batch_for_shader = lambda *a, **kw: None
            for name, module in (("gpu", types.ModuleType("gpu")),
                                 ("gpu.types", gpu_types),
                                 ("gpu_extras", gpu_extras),
                                 ("gpu_extras.batch", gpu_batch)):
                sys.modules[name] = module
            sys.modules.pop("noisemaker_blender.backend.shader_build", None)
            sys.modules.pop("noisemaker_blender.backend.gpu_backend", None)

            from noisemaker_blender.backend.gpu_backend import GpuBackend

            class FakeShader:
                def __init__(self):
                    self.ints = {}

                def uniform_int(self, name, value):
                    self.ints[name] = int(value)

                def uniform_float(self, name, value):
                    pass

                def uniform_bool(self, name, value):
                    pass

                def uniform_sampler(self, name, tex):
                    pass

                def uniform_block(self, name, ubo):
                    pass

            desc = json.loads(
                (ROOT / "blender/noisemaker_blender/shaders/effects/render/pointsEmit"
                 "/init.createinfo.json").read_text(encoding="utf-8"))
            backend = GpuBackend.__new__(GpuBackend)
            backend._read = lambda tid, g: types.SimpleNamespace(texture_color="tex:" + tid)
            backend._default_texture = lambda: "tex:default"
            shader = FakeShader()
            backend._bind_inputs(shader, desc, {}, dict(effective["uniforms"]),
                                 emit["inputs"], graph)
            self.assertEqual(shader.ints["stateSize"], 0)
        finally:
            for key, prev in saved.items():
                if prev is None:
                    sys.modules.pop(key, None)
                else:
                    sys.modules[key] = prev


if __name__ == "__main__":
    unittest.main()
