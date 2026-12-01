"""Regression tests for GpuBackend.free() — the default fallback texture.

The reference WebGL2 backend frees its defaultTexture in dispose (upstream
#452). The port's default texture lives outside the surfaces/pool maps, so
free() must drop the cache entry; Blender's GPUTexture has no explicit free
API (checked on 5.1.2), so dropping the reference is the release, and the
lazy accessor recreates the texture on reuse. These tests extract the free()
method from the source by AST, the same engine-free pattern
parity/test_stable_sync.py uses for _blend_mode.
"""

import ast
import builtins
import gc
import unittest
import weakref
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1] / "blender/noisemaker_blender/backend/gpu_backend.py"


def _load_free():
    tree = ast.parse(SOURCE.read_text())
    backend = next(node for node in tree.body
                   if isinstance(node, ast.ClassDef) and node.name == "GpuBackend")
    free = next(node for node in backend.body
                if isinstance(node, ast.FunctionDef) and node.name == "free")
    namespace = {"_DEFERRED_FREE": []}
    exec(builtins.compile(ast.Module(body=[free], type_ignores=[]), str(SOURCE), "exec"),
         namespace)
    return namespace["free"]


class _WeakrefTarget:
    """A heap object whose only references the free() path controls."""

class _StubBackend:
    def __init__(self):
        self.surfaces = {}
        self.pool = {}
        self.frame_read = {}
        self.frame_write = {}
        self._shader_cache = {}
        self._batch_cache = {}
        self._ubo_cache = {}
        self._fb_cache = {}
        self._vbuf_cache = {}
        self.external_inputs = {}

    def assert_context(self):
        pass


class TestFreeReleasesDefaultTexture(unittest.TestCase):
    def test_releases_the_default_texture(self):
        # Blender's GPUTexture has no free API (checked on 5.1.2: dir(GPUTexture)
        # and gpu.texture list no free/release), so dropping the backend's last
        # reference IS the release. A dying weakref proves free() removed that
        # last reference instead of parking the texture on the backend.
        free = _load_free()
        backend = _StubBackend()
        tex = _WeakrefTarget()
        backend.__dict__["_default_texture_cache"] = tex
        watch = weakref.ref(tex)
        free(backend)
        del tex
        gc.collect()
        self.assertIsNone(watch())
        self.assertNotIn("_default_texture_cache", backend.__dict__)

    def test_drops_the_default_texture_cache_entry(self):
        free = _load_free()
        backend = _StubBackend()
        backend.__dict__["_default_texture_cache"] = object()  # real GPUTexture
        free(backend)  # must not touch the texture object: no free API on 5.1.2
        self.assertNotIn("_default_texture_cache", backend.__dict__)

    def test_backend_without_the_cache_skips_the_release(self):
        free = _load_free()
        backend = _StubBackend()
        free(backend)
        self.assertNotIn("_default_texture_cache", backend.__dict__)


if __name__ == "__main__":
    unittest.main()
