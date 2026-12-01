"""Regression tests for GpuBackend.free() — the default fallback texture.

The reference WebGL2 backend frees its defaultTexture in dispose (upstream
#452). The port's default texture lives outside the surfaces/pool maps, so
free() must release it explicitly and drop the cache entry. The lazy accessor
recreates it on reuse. A backend that never rendered (no cache entry) skips
the free path. These tests extract the free() method from the source by AST,
the same engine-free pattern parity/test_stable_sync.py uses for _blend_mode.
"""

import ast
import builtins
import unittest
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


class _Texture:
    def __init__(self):
        self.freed = False

    def free(self):
        self.freed = True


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
    def test_frees_default_texture_and_drops_the_cache_entry(self):
        free = _load_free()
        backend = _StubBackend()
        texture = _Texture()
        backend.__dict__["_default_texture_cache"] = texture
        free(backend)
        self.assertTrue(texture.freed)
        self.assertNotIn("_default_texture_cache", backend.__dict__)

    def test_backend_without_the_cache_skips_the_free_path(self):
        free = _load_free()
        backend = _StubBackend()
        free(backend)
        self.assertNotIn("_default_texture_cache", backend.__dict__)


if __name__ == "__main__":
    unittest.main()
