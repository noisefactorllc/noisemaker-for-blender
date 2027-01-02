"""Particle state dimensions follow the emitting node's authored size."""

import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "blender"))

from noisemaker_blender.compiler import compile_graph  # noqa: E402
from noisemaker_blender.compiler.compiler import CompilationError  # noqa: E402
from noisemaker_blender.runtime.pipeline import resolve_dimension as pipeline_resolve  # noqa: E402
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

    def test_function_size_is_evaluated_once_per_scope_before_allocation(self):
        from noisemaker_blender.runtime import func_expr, pipeline
        source = ("search synth\nreactionDiffusion(zoom: () => 3.5, seed: 1)"
                  ".write(o0)\nrender(o0)")
        program = Program.from_graph(source, compile_graph(source))
        with patch.object(func_expr, "evaluate", wraps=func_expr.evaluate) as evaluate:
            session = RenderSession(program, size=128, backend_factory=RecordingBackend)
            self.assertEqual(session.backend.uniforms["zoom_chain_0"], 4)
            consumers = [p for p in session.graph.passes if "zoom" in p.get("uniforms", {})]
            self.assertGreater(len(consumers), 1)
            for render_pass in consumers:
                self.assertEqual(render_pass["uniforms"]["zoom"], 4)
                for frame in (1, 2):
                    effective = pipeline._resolve_pass_uniforms(render_pass, 0, {}, frame_state={"frame": frame})
                    self.assertEqual(effective["uniforms"]["zoom"], 4)
            self.assertEqual(evaluate.call_count, 1)
            RenderSession(program, size=256, backend_factory=RecordingBackend)
            self.assertEqual(evaluate.call_count, 2)

    def test_function_volume_is_resolved_before_device_clamp_and_inherited(self):
        source = ("search synth3d, render\nnoise3d(volumeSize: () => 128, seed: 1)"
                  ".render3d().write(o0)\nrender(o0)")
        graph = Graph(compile_graph(source))
        backend = RecordingBackend()
        backend.max_texture_size = lambda: 4096
        FrameStepper(backend, graph)
        self.assertEqual(backend.uniforms["volumeSize_chain_0"], 64)
        for render_pass in graph.passes:
            uniforms = render_pass.get("uniforms", {})
            if "volumeSize" in uniforms:
                self.assertEqual(uniforms["volumeSize"], 64)
                self.assertEqual(uniforms["volumeSize_chain_0"], 64)

    def test_nonfinite_size_fails_before_setup(self):
        source = ("search synth\nreactionDiffusion(zoom: () => 1 / 0)"
                  ".write(o0)\nrender(o0)")
        graph = Graph(compile_graph(source))
        backend = RecordingBackend()
        with self.assertRaisesRegex(ValueError, "invalid discrete integer"):
            FrameStepper(backend, graph)
        self.assertFalse(hasattr(backend, "uniforms"))

    def test_function_valued_state_size_binds_the_allocated_integer(self):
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

        from noisemaker_blender.runtime.pipeline import _resolve_pass_uniforms, resolve_dimension
        backend = RecordingBackend()
        FrameStepper(backend, Graph(graph))
        scope = emit["scopedParams"]["stateSize"]
        state = graph["textures"]["global_xyz_node_4"]
        self.assertEqual(resolve_dimension(state["width"], 128, backend.uniforms), 128)
        for render_pass in graph["passes"]:
            uniforms = render_pass.get("uniforms", {})
            if scope in uniforms:
                self.assertEqual(uniforms[scope], 128)
                if "stateSize" in uniforms:
                    self.assertEqual(uniforms["stateSize"], 128)
        effective = _resolve_pass_uniforms(emit, 0.0, {})
        self.assertEqual(effective["uniforms"]["stateSize"], 128)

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
            self.assertEqual(shader.ints["stateSize"], 128)
        finally:
            for key, prev in saved.items():
                if prev is None:
                    sys.modules.pop(key, None)
                else:
                    sys.modules[key] = prev

    def test_authored_state_size_is_rounded_floor_limited_and_device_clamped(self):
        header = "search synth, render, points\n"
        cases = {
            "0": 64, "-5": 64, "1": 64, "64": 64, "65": 65,
            "64.5": 65, "100.5": 101, "2047": 2047, "2048": 2048, "2049": 2048,
        }
        for authored, expected in cases.items():
            with self.subTest(stateSize=authored):
                source = header + (
                    "noise().pointsEmit(stateSize: %s)"
                    ".pointsRender().write(o0)\nrender(o0)" % authored)
                graph = Graph(compile_graph(source))
                backend = RecordingBackend()
                FrameStepper(backend, graph)
                self.assertEqual(backend.uniforms["stateSize_node_1"], expected)
                self.assertEqual(backend.uniforms["stateSize"], expected)
                width = graph.data["textures"]["global_xyz_node_1"]["width"]
                self.assertEqual(width["param"], "stateSize_node_1")
                self.assertEqual(
                    pipeline_resolve(width, 256, backend.uniforms), expected)

    def test_authored_state_size_beyond_transport_bound_is_rejected(self):
        source = ("search synth, render, points\n"
                  "noise().pointsEmit(stateSize: 16777216)"
                  ".pointsRender().write(o0)\nrender(o0)")
        with self.assertRaisesRegex(CompilationError, "stateSize"):
            compile_graph(source)

    def test_authored_state_size_bound_is_symmetric_and_excludes_the_edge(self):
        # DISCRETE_INT_LIMIT is 2**24 and the contract is strict |value| < limit,
        # so both edges reject while the largest interior integer is accepted.
        header = "search synth, render, points\n"
        for authored in ("16777216", "-16777216", "16777215.9"):
            with self.subTest(stateSize=authored):
                source = header + (
                    "noise().pointsEmit(stateSize: %s)"
                    ".pointsRender().write(o0)\nrender(o0)" % authored)
                with self.assertRaisesRegex(CompilationError, "stateSize"):
                    compile_graph(source)

    def test_function_state_size_keeps_each_scope_independent(self):
        source = ("search synth, render, points\n"
                  "noise(seed: 1).pointsEmit(stateSize: () => 128)"
                  ".pointsBillboardRender().write(o0)\n"
                  "noise(seed: 2).pointsEmit(stateSize: () => 512)"
                  ".pointsBillboardRender().write(o1)\n"
                  "render(o0)")
        graph = Graph(compile_graph(source))
        backend = RecordingBackend()
        FrameStepper(backend, graph)
        self.assertEqual(backend.uniforms["stateSize_node_1"], 128)
        self.assertEqual(backend.uniforms["stateSize_node_5"], 512)
        for render_pass in graph.passes:
            uniforms = render_pass.get("uniforms", {})
            for scope, expected in (("stateSize_node_1", 128),
                                    ("stateSize_node_5", 512)):
                if scope in uniforms:
                    self.assertEqual(uniforms[scope], expected)
                    if "stateSize" in uniforms:
                        self.assertEqual(uniforms["stateSize"], expected)

    def test_frame_function_state_size_clamps_after_rounding(self):
        header = "search synth, render, points\n"
        cases = {"() => 100.5": 101, "() => 2049": 2048,
                 "() => 16777215": 2048, "() => 16777216": 2048}
        for expression, expected in cases.items():
            with self.subTest(stateSize=expression):
                source = header + (
                    "noise().pointsEmit(stateSize: %s)"
                    ".pointsRender().write(o0)\nrender(o0)" % expression)
                backend = RecordingBackend()
                FrameStepper(backend, Graph(compile_graph(source)))
                self.assertEqual(backend.uniforms["stateSize_node_1"], expected)
                self.assertEqual(backend.uniforms["stateSize"], expected)

    def test_frame_function_state_size_rejects_nonfinite_values(self):
        header = "search synth, render, points\n"
        for expression in ("() => 1/0", "() => 0/0"):
            with self.subTest(stateSize=expression):
                source = header + (
                    "noise().pointsEmit(stateSize: %s)"
                    ".pointsRender().write(o0)\nrender(o0)" % expression)
                with self.assertRaisesRegex(
                        ValueError, "invalid discrete integer frame value"):
                    FrameStepper(RecordingBackend(), Graph(compile_graph(source)))



if __name__ == "__main__":
    unittest.main()
