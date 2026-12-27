#!/usr/bin/env python3
"""BL2-BRANCH-SEED: then and else branches draw from independent seeds.

The validator keys each branch's draws on its own scope segment, so a
`noise()` in the then branch and the same call in the else branch inherit
different seeds, and neither reuses the top-level chain's draw.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile  # noqa: E402


class BranchInheritedSeedTests(unittest.TestCase):
    def branch(self, result, index):
        return result["plans"][index]["then"][0]["chain"][0]

    def test_then(self):
        result = compile(
            "search synth\n"
            "seed 7\n"
            "if (1) {\n"
            "  noise().write(o0)\n"
            "}\n"
            "render(o0)"
        )
        self.assertEqual(result.get("diagnostics"), [])
        branch = result["plans"][0]
        self.assertEqual(branch["type"], "Branch")
        self.assertEqual(branch["cond"], True)
        node = self.branch(result, 0)
        self.assertEqual(node["op"], "synth.noise")
        self.assertEqual(node["args"]["seed"], 53)
        self.assertNotEqual(node["args"]["seed"], 8)
        self.assertEqual(node["inheritedSeeds"], {"seed": True})
        top = compile("search synth\nseed 7\nnoise().write(o0)\nrender(o0)")
        self.assertEqual(top.get("diagnostics"), [])
        self.assertEqual(top["plans"][0]["chain"][0]["args"]["seed"], 8)

    def test_else(self):
        result = compile(
            "search synth\n"
            "seed 7\n"
            "if (0) {\n"
            "  noise().write(o0)\n"
            "} else {\n"
            "  noise().write(o0)\n"
            "}\n"
            "render(o0)"
        )
        self.assertEqual(result.get("diagnostics"), [])
        branch = result["plans"][0]
        self.assertEqual(branch["cond"], False)
        self.assertEqual(self.branch(result, 0)["args"]["seed"], 53)
        node = branch["else"][0]["chain"][0]
        self.assertEqual(node["op"], "synth.noise")
        self.assertEqual(node["args"]["seed"], 50)
        self.assertEqual(node["inheritedSeeds"], {"seed": True})


if __name__ == "__main__":
    unittest.main()
