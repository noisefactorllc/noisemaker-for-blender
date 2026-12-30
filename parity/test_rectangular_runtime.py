"""Rectangular engine uniforms and resource contracts, without a GPU context."""

import math
import struct
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender import api
from noisemaker_blender.runtime import SinkManager, pipeline
from parity.test_render_session import FakeBackend, graph


class CaptureSink:
    def __init__(self):
        self.descriptors = []

    def configure(self, descriptor):
        self.descriptors.append(dict(descriptor))

    def submit(self, texture, timestamp):
        return True

    def close(self, options=None):
        pass


def viewport_graph():
    return SimpleNamespace(render_surface="o0", passes=[{
        "id": "p0",
        "viewport": {"x": 0, "y": "50%", "w": "50%", "h": "50%"},
        "outputs": {"color": "global_o0"},
        "uniforms": {},
    }])


class RectangularRuntimeTests(unittest.TestCase):
    def assert_rectangular_frame(self, backend, sink):
        self.assertEqual(
            (sink.descriptors[0]["width"], sink.descriptors[0]["height"]),
            (320, 180),
        )
        self.assertEqual(backend.last_engine["resolution"], [320.0, 180.0])
        self.assertEqual(backend.last_engine["fullResolution"], [320.0, 180.0])
        self.assertAlmostEqual(backend.last_engine["aspect"], 320 / 180)
        self.assertAlmostEqual(backend.last_engine["aspectRatio"], 320 / 180)
        self.assertAlmostEqual(backend.last_engine["aspectInv"], 180 / 320)
        self.assertEqual(backend.last_engine["invFullResolution"], [1 / 320, 1 / 180])
        self.assertEqual(
            backend.last_pass["viewportResolved"],
            {"x": 0, "y": 90, "w": 160, "h": 90},
        )

    def test_frame_stepper_uses_rectangular_backend_dimensions(self):
        backend = FakeBackend(None, width=320, height=180)
        sink = CaptureSink()
        manager = SinkManager()
        manager.add(sink)

        stepper = pipeline.FrameStepper(backend, viewport_graph(), sink_manager=manager)
        self.assertFalse(stepper.step())

        self.assert_rectangular_frame(backend, sink)

    def test_render_uses_rectangular_backend_dimensions(self):
        backend = FakeBackend(None, width=320, height=180)
        sink = CaptureSink()
        manager = SinkManager()
        manager.add(sink)

        self.assertEqual(
            pipeline.render(backend, viewport_graph(), sink_manager=manager),
            ("quantized", "o0"),
        )

        self.assert_rectangular_frame(backend, sink)

    def test_frame_stepper_keeps_size_only_backend_compatibility(self):
        backend = FakeBackend(None, width=64, height=64)
        del backend.width
        del backend.height
        sink = CaptureSink()
        manager = SinkManager()
        manager.add(sink)

        stepper = pipeline.FrameStepper(backend, viewport_graph(), sink_manager=manager)
        self.assertFalse(stepper.step())

        self.assertEqual(
            (sink.descriptors[0]["width"], sink.descriptors[0]["height"]),
            (64, 64),
        )
        self.assertEqual(backend.last_engine["resolution"], [64.0, 64.0])
        self.assertEqual(
            backend.last_pass["viewportResolved"],
            {"x": 0, "y": 32, "w": 32, "h": 32},
        )

    def test_frame_stepper_survives_a_backend_without_any_dimension_attribute(self):
        # Width/height are the contract; `size` is the legacy fallback, read
        # lazily. A backend exposing none of the three must not raise
        # AttributeError mid-init: the session degrades to the 1px floor.
        backend = FakeBackend(None, width=64, height=64)
        for attr in ("width", "height", "size"):
            delattr(backend, attr)
        stepper = pipeline.FrameStepper(backend, viewport_graph(), sink_manager=SinkManager())
        self.assertEqual((stepper.width, stepper.height), (1, 1))
        self.assertEqual(stepper.step(), False)
        self.assertEqual(backend.last_engine["resolution"], [1.0, 1.0])

    def test_frame_stepper_falls_back_to_size_when_width_is_absent(self):
        # Only a missing axis falls back to `size`; a present one is kept.
        backend = FakeBackend(None, width=64, height=64)
        backend.size = 48
        del backend.height
        stepper = pipeline.FrameStepper(backend, viewport_graph(), sink_manager=SinkManager())
        self.assertEqual((stepper.width, stepper.height), (64, 48))

    def test_frame_stepper_renders_rectangular_without_a_legacy_size(self):
        # A modern backend may expose width/height and no `size` at all; the
        # frame body must read the legacy fallback lazily rather than raising
        # AttributeError mid-frame.
        backend = FakeBackend(None, width=320, height=180)
        del backend.size
        sink = CaptureSink()
        manager = SinkManager()
        manager.add(sink)
        stepper = pipeline.FrameStepper(backend, viewport_graph(), sink_manager=manager)
        self.assertEqual((stepper.width, stepper.height), (320, 180))
        self.assertFalse(stepper.step())
        self.assert_rectangular_frame(backend, sink)

    def test_default_view_globals_match_column_major_projection(self):
        engine = pipeline.default_engine(256, 0.25, 0, width=256, height=128)
        self.assertEqual(engine["viewMatrix"], [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, -5, 1])
        self.assertEqual(engine["viewPosition"], [0, 0, 5])
        self.assertEqual((engine["viewNear"], engine["viewFar"]), (0.1, 1000))
        self.assertEqual(engine["viewOrthoHeight"], 2)
        self.assertAlmostEqual(engine["viewTanHalfFov"], 0.5773502691896257)
        matrix = struct.unpack("<16f", struct.pack("<16f", *engine["projectionMatrix"]))
        self.assertEqual(matrix, (0.8660253882408142, 0, 0, 0, 0, 1.7320507764816284, 0, 0,
                                  0, 0, -1.0002000331878662, -1, 0, 0, -0.20002000033855438, 0))

    def test_submission_preserves_authored_rotation_and_converts_view_renderers(self):
        for func in ("renderLandscape3d", "pointsRender", "pointsBillboardRender"):
            original = {"func": func, "uniforms": {"rotation": [90, 0, 180]}}
            submitted = pipeline._resolve_pass_uniforms(original, 0, {})
            self.assertEqual(submitted["uniforms"]["rotation"], [math.pi / 2, 0, math.pi])
            self.assertEqual(original["uniforms"]["rotation"], [90, 0, 180])
        original = {"func": "rotate", "uniforms": {"rotation": 90}}
        self.assertEqual(pipeline._resolve_pass_uniforms(original, 0, {})["uniforms"]["rotation"], 90)

    def test_legacy_size_and_rectangular_engine_uniforms(self):
        square = pipeline.default_engine(64, 0.25, 2)
        self.assertEqual(square["resolution"], [64.0, 64.0])
        self.assertEqual(square["aspect"], 1.0)
        rectangular = pipeline.default_engine(257, 0.25, 2, width=257, height=129)
        self.assertEqual(rectangular["resolution"], [257.0, 129.0])
        self.assertEqual(rectangular["fullResolution"], [257.0, 129.0])
        self.assertAlmostEqual(rectangular["aspectRatio"], 257 / 129)
        # Reciprocal engine uniforms (reference Pipeline, upstream a7ba29d7):
        # the shaders multiply by these instead of dividing.
        self.assertAlmostEqual(rectangular["aspectInv"], 129 / 257)
        self.assertEqual(rectangular["invFullResolution"], [1.0 / 257, 1.0 / 129])

    def test_viewport_resolves_axis_specific_screen_dimensions(self):
        render_pass = {"viewport": {"x": 0, "y": 0, "w": "50%", "h": "50%"}}
        box = pipeline.resolve_pass_viewport(render_pass, 257, 129)
        self.assertEqual(box, {"x": 0, "y": 0, "w": 128, "h": 64})

    def test_zero_origin_viewports_resolve_to_zero(self):
        # Reference Pipeline.resolvePassViewport resolves x and y with
        # { min: 0 }: an authored zero origin stays 0 in every spec form,
        # while w and h keep their 1 floor.
        specs = (
            {"x": 0, "y": 0, "width": 32, "height": 32},
            {"x": 0, "y": 0, "width": "50%", "height": "50%"},
            {"x": "0%", "y": "0%", "w": 32, "h": 32},
            {"x": {"param": "off", "default": 0}, "y": 0, "w": 32, "h": 32},
        )
        for spec in specs:
            render_pass = {"viewport": spec, "uniforms": {"off": 0}}
            self.assertEqual(
                pipeline.resolve_pass_viewport(render_pass, 64, 64),
                {"x": 0, "y": 0, "w": 32, "h": 32},
                spec,
            )

    def test_texture_dimensions_keep_the_one_pixel_floor(self):
        # Texture size resolution (and every other resolve_dimension caller)
        # keeps the default minimum of 1.
        for spec in (0, -8, "0%", {"param": "off", "default": 0}, {"scale": 0}):
            self.assertEqual(pipeline.resolve_dimension(spec, 64, {"off": 0, "zoom": 0}), 1, spec)

    def test_backend_viewport_box_resolves_zero_origin_expressions(self):
        # _resolve_pass_viewport_box's expression path (no viewportResolved box)
        # resolves x and y with the same { min: 0 } origin floor.
        import types

        saved = {k: sys.modules.get(k) for k in (
            "gpu", "gpu.types", "gpu_extras", "gpu_extras.batch",
            "noisemaker_blender.backend.shader_build",
            "noisemaker_blender.backend.gpu_backend")}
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

            backend = GpuBackend.__new__(GpuBackend)
            backend.size = backend.width = backend.height = 64
            cases = (
                ({"x": "0%", "y": "0%", "w": 32, "h": 32}, {}),
                ({"x": {"param": "off", "default": 0}, "y": 0, "w": 32, "h": 32}, {"off": 0}),
            )
            for viewport, uniforms in cases:
                self.assertEqual(
                    backend._resolve_pass_viewport_box(
                        {"viewport": viewport}, uniforms, 64, 64),
                    (0, 0, 32, 32),
                    viewport,
                )
        finally:
            for key, prev in saved.items():
                if prev is None:
                    sys.modules.pop(key, None)
                else:
                    sys.modules[key] = prev

    def test_size_alias_matches_explicit_square_session(self):
        program = api.Program.from_graph("square", graph())
        with api.open_session(program, size=64, backend_factory=FakeBackend) as legacy:
            with api.open_session(program, width=64, height=64,
                                  backend_factory=FakeBackend) as explicit:
                left = legacy.evaluate(api.FrameRequest(frame=1))
                right = explicit.evaluate(api.FrameRequest(frame=1))
                self.assertEqual(left.descriptor, right.descriptor)
                self.assertEqual(legacy.backend.last_engine, explicit.backend.last_engine)

    def test_odd_rectangular_output_and_engine_are_consistent(self):
        program = api.Program.from_graph("rect", graph())
        with api.open_session(program, width=257, height=129,
                              backend_factory=FakeBackend) as session:
            output = session.evaluate(api.FrameRequest(frame=2))
            self.assertEqual((output.descriptor.width, output.descriptor.height), (257, 129))
            self.assertEqual(session.backend.last_engine["resolution"], [257.0, 129.0])
            self.assertAlmostEqual(session.backend.last_engine["aspect"], 257 / 129)


if __name__ == "__main__":
    unittest.main()
