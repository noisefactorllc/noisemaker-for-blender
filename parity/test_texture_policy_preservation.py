"""Texture policy survives definition conversion, expansion, and graph extraction."""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "blender"))
from noisemaker_blender.compiler import compiler, expander
from noisemaker_blender.runtime.graph_loader import Graph
from noisemaker_blender.runtime.pipeline import (
    build_texture_pooling_plan,
    feedback_surface_plan,
)


class TexturePolicyPreservationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scratch = tempfile.TemporaryDirectory()
        root = Path(cls.scratch.name)
        reference = root / "reference"
        effect = reference / "shaders" / "effects" / "user" / "policyProbe"
        effect.mkdir(parents=True)
        source = reference / "shaders" / "src"
        source.mkdir(parents=True)
        (reference / "package.json").write_text('{"type":"module"}\n')
        (source / "index.js").write_text('export {}\n')
        (effect / "definition.js").write_text("""
export default {
  namespace: 'user', func: 'policyProbe', globals: {},
  passes: [{ name: 'main', program: 'p', inputs: {}, outputs: { color: 'buf2d' } }],
  textures: {
    buf2d: { width: 'screen', height: 'screen', format: 'rgba16f',
             persistent: true, mipmaps: true },
    optional: { width: 'screen', height: 'screen', persistent: false,
                mipmaps: false, filter: 'linear' },
  },
  textures3d: {
    vol3d: { width: 64, height: 64, depth: 64, format: 'rgba16f',
             filter: 'nearest' },
  },
}
""")
        output = root / "output"
        node = shutil.which("node")
        if node is None:
            raise RuntimeError("node is required for definition conversion")
        subprocess.run(
            [node, str(ROOT / "tools" / "convert-defs-blender.mjs"), "user/policyProbe"],
            check=True,
            capture_output=True,
            text=True,
            env={
                **os.environ,
                "NM_REFERENCE_ROOT": str(reference),
                "NM_OUT_DIR": str(output),
            },
        )
        cls.definition = json.loads((output / "user" / "policyProbe.json").read_text())

    @classmethod
    def tearDownClass(cls):
        cls.scratch.cleanup()

    def test_converter_preserves_defined_texture_policy_fields(self):
        textures = self.definition["textures"]
        self.assertEqual(textures["buf2d"]["persistent"], True)
        self.assertEqual(textures["buf2d"]["mipmaps"], True)
        self.assertEqual(textures["optional"]["persistent"], False)
        self.assertEqual(textures["optional"]["mipmaps"], False)
        self.assertEqual(textures["optional"]["filter"], "linear")
        self.assertEqual(textures["vol3d"]["filter"], "nearest")
        self.assertTrue(textures["vol3d"]["is3D"])

    def test_compiler_preserves_only_reference_policy_fields_for_texture_kind(self):
        specs = {
            "two": {
                "width": "screen", "height": "screen",
                "persistent": False, "mipmaps": True, "filter": "linear",
            },
            "three": {
                "width": 64, "height": 64, "depth": 64, "is3D": True,
                "persistent": True, "mipmaps": True, "filter": "nearest",
            },
        }
        textures = compiler.extract_texture_specs([], {}, specs)
        self.assertIs(textures["two"]["persistent"], False)
        self.assertIs(textures["two"]["mipmaps"], True)
        self.assertNotIn("filter", textures["two"])
        self.assertEqual(textures["three"]["filter"], "nearest")
        self.assertNotIn("persistent", textures["three"])
        self.assertNotIn("mipmaps", textures["three"])

    def test_policy_reaches_expander_graph_and_runtime_consumers(self):
        plan = {"render": "o0", "plans": [{"chain": [
            {"op": "user.policyProbe", "temp": 0, "args": {}}
        ]}]}
        with mock.patch.object(expander, "get_effect", return_value=self.definition):
            expanded = expander.expand(plan)
        textures = compiler.extract_texture_specs(
            expanded["passes"], {}, expanded["textureSpecs"]
        )
        self.assertIs(textures["node_0_buf2d"]["persistent"], True)
        self.assertIs(textures["node_0_buf2d"]["mipmaps"], True)
        self.assertEqual(textures["node_0_vol3d"]["filter"], "nearest")
        graph = Graph({
            "passes": expanded["passes"],
            "textures": textures,
            "renderSurface": "o0",
        })
        self.assertTrue(graph.is_stateful())

        plain = {"width": "screen", "height": "screen", "format": "rgba16f"}
        pooling = Graph({
            "passes": [
                {"inputs": {}, "outputs": {"color": "node_0_buf2d"}},
                {"inputs": {}, "outputs": {"color": "plain"}},
            ],
            "textures": {"node_0_buf2d": textures["node_0_buf2d"], "plain": plain},
            "allocations": {"node_0_buf2d": "shared", "plain": "shared"},
        })
        self.assertEqual(build_texture_pooling_plan(pooling), {})

        global_textures = compiler.extract_texture_specs([], {}, {
            "global_o1": {"width": "screen", "height": "screen", "persistent": True}
        })
        feedback = Graph({
            "passes": [{"inputs": {}, "outputs": {"color": "global_o1"}}],
            "textures": global_textures,
        })
        self.assertEqual(feedback_surface_plan(feedback), (set(), {"o1"}))


if __name__ == "__main__":
    unittest.main()
