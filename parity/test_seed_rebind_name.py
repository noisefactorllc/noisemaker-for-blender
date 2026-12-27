#!/usr/bin/env python3
"""A rebinding let decides which saved chain a call names (2.x parity).

Engine reference for

    search synth, seed 7
    let a = noise().noise()
    let c = a()
    let a = noise            # 32 when this is `noise` ...
    let d = c
    d().write(o0)
    render(o0)

is 32 for ``let a = noise`` and 60 for ``let a = noise()``: the call goes
through the name as the *rebinding* let left it, and still resolves the saved
``a`` chain instead of re-drawing it.  A ``c()`` reached before any rebinding
names a chain, not an effect, and the reference reports S001.

These assertions pin the production ``compile_graph`` to those three reference
values so a change to the noise binding shows up here.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile_graph  # noqa: E402
from noisemaker_blender.compiler.compiler import CompilationError  # noqa: E402

SEARCH = "search synth\nseed 7\n"


def noise_seeds(body):
    graph = compile_graph(SEARCH + body)
    return [render_pass["uniforms"]["seed"]
            for render_pass in graph["passes"]
            if render_pass.get("effectKey") == "synth.noise"]


BARE = ('let a = noise().noise()\n'
        'let c = a()\n'
        'let a = noise\n'
        'let d = c\n'
        'd().write(o0)\n'
        'render(o0)')

CALLED = ('let a = noise().noise()\n'
          'let c = a()\n'
          'let a = noise()\n'
          'let d = c\n'
          'd().write(o0)\n'
          'render(o0)')

EARLY = ('let a = noise().noise()\n'
         'let c = a()\n'
         'c().write(o0)\n'
         'let a = noise\n'
         'render(o0)')


class SeedRebindNameTests(unittest.TestCase):
    def test_bare_rebinding_keeps_the_saved_chain_draw(self):
        self.assertEqual(noise_seeds(BARE), [32])

    def test_called_rebinding_keeps_the_saved_chain_draw(self):
        self.assertEqual(noise_seeds(CALLED), [60])

    def test_saved_chain_is_not_redrawn(self):
        self.assertEqual(len(noise_seeds(BARE)), 1)
        self.assertEqual(len(noise_seeds(CALLED)), 1)

    def test_call_before_any_rebinding_is_s001(self):
        with self.assertRaises(CompilationError) as caught:
            compile_graph(SEARCH + EARLY)
        self.assertIn("S001", [d["code"] for d in caught.exception.diagnostics])

    def test_compiling_twice_draws_the_same_seed(self):
        self.assertEqual(noise_seeds(BARE), noise_seeds(BARE))


if __name__ == "__main__":
    unittest.main()
