#!/usr/bin/env python3
"""A copy of a saved call draws under the let that saved it, with the effect that its callee names when the copy is written."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile, compile_graph  # noqa: E402

SEARCH = "search synth, mixer\nseed 7\n"

SAVED_OF_SAVED = ('let b = noise().noise()\n'
                  'let a = b()\n'
                  'let c = a()\n'
                  'let b = noise\n'
                  'let d = c\n'
                  'd().write(o0)\n'
                  'render(o0)')

COPY_BEFORE_REBIND = ('let a = noise().noise()\n'
                      'let c = a()\n'
                      'let d = c\n'
                      'let a = noise\n'
                      'let e = d\n'
                      'e().write(o0)\n'
                      'render(o0)')

WRITTEN_LABEL = ('let a = noise().noise()\n'
                 'let c = a(_id: "q")\n'
                 'let a = noise\n'
                 'let d = c\n'
                 'd().write(o0)\n'
                 'render(o0)')

LABELLED_THEN_UNLABELLED = ('let a = noise().noise()\n'
                            'let b = a(_id: "q")\n'
                            'let c = a()\n'
                            'let a = noise\n'
                            'let d = c\n'
                            'd().write(o0)\n'
                            'render(o0)')


def graph(body):
    return compile_graph(SEARCH + body)


def noise_passes(body):
    return [render_pass for render_pass in graph(body)["passes"]
            if render_pass.get("effectKey") == "synth.noise"]


def noise_seeds(body):
    return [render_pass["uniforms"]["seed"] for render_pass in noise_passes(body)]


class SavedDeclarationTests(unittest.TestCase):
    def test_saved_of_saved_keeps_declaration_draw(self):
        self.assertEqual(noise_seeds(SAVED_OF_SAVED), [7])

    def test_copy_before_rebind_keeps_its_own_draw(self):
        self.assertEqual(noise_seeds(COPY_BEFORE_REBIND), [32])

    def test_written_label_draws_its_own_seed(self):
        self.assertEqual(noise_seeds(WRITTEN_LABEL), [93])

    def test_each_body_draws_one_noise_pass(self):
        for body in (SAVED_OF_SAVED, COPY_BEFORE_REBIND, WRITTEN_LABEL):
            self.assertEqual(len(noise_passes(body)), 1)

    def test_copied_pass_is_the_declared_noise_type(self):
        for body in (SAVED_OF_SAVED, COPY_BEFORE_REBIND):
            render_pass = noise_passes(body)[0]
            self.assertEqual(render_pass["func"], "noise")
            self.assertEqual(render_pass["defines"]["NOISE_TYPE"], 10)

    def test_written_label_is_kept_on_the_copied_element(self):
        result = compile(SEARCH + WRITTEN_LABEL)
        self.assertEqual(result["diagnostics"], [])
        steps = [step for plan in result["plans"]
                 for step in plan["chain"] if step.get("op") == "synth.noise"]
        self.assertEqual([step["args"].get("_id") for step in steps], ["q"])

    def test_compiling_twice_draws_the_same_seeds(self):
        for body in (SAVED_OF_SAVED, COPY_BEFORE_REBIND, WRITTEN_LABEL):
            self.assertEqual(noise_seeds(body), noise_seeds(body))

    def test_compiled_pass_uniforms_carry_the_same_seed(self):
        # The real compiler's plan arguments and the assembled pass uniforms
        # must agree: the declaration draw reaches the compiled seed.
        for body in (SAVED_OF_SAVED, COPY_BEFORE_REBIND, WRITTEN_LABEL):
            result = compile(SEARCH + body)
            planned = [step["args"]["seed"] for plan in result["plans"]
                       for step in plan["chain"] if step.get("op") == "synth.noise"]
            self.assertEqual(planned, noise_seeds(body))

    def test_rebound_callee_draws_the_copied_element(self):
        body = COPY_BEFORE_REBIND.replace("let a = noise", "let a = perlin")
        seeds = [render_pass["uniforms"]["seed"]
                 for render_pass in graph(body)["passes"]
                 if render_pass.get("effectKey") == "synth.perlin"]
        self.assertEqual(seeds, [43])

    def test_labelled_call_consumes_an_occurrence(self):
        result = compile(SEARCH + LABELLED_THEN_UNLABELLED)
        self.assertEqual(result["diagnostics"], [])
        # The labelled call consumes the first occurrence, so the copy that
        # `d` draws is the next one: seed 66, not the 32 of an uncounted call.
        self.assertEqual(noise_seeds(LABELLED_THEN_UNLABELLED), [66])
        steps = [step for plan in result["plans"]
                 for step in plan["chain"] if step.get("op") == "synth.noise"]
        self.assertEqual([step["args"]["seed"] for step in steps], [66])
        self.assertEqual([step["args"].get("_id") for step in steps], [None])


if __name__ == "__main__":
    unittest.main()
