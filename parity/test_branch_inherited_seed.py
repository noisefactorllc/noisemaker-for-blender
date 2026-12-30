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

    def test_nested_branch_draws_under_its_own_segment(self):
        # A branch inside a taken branch keys on the nested scope segment, so
        # its inherited seed is neither the outer branch's nor the top-level
        # chain's, and two sibling calls in one branch do not collide.
        result = compile(
            "search synth\n"
            "seed 7\n"
            "if (1) {\n"
            "  noise().write(o0)\n"
            "  if (1) {\n"
            "    noise().write(o1)\n"
            "  }\n"
            "}\n"
            "render(o0)"
        )
        self.assertEqual(result.get("diagnostics"), [])
        outer = result["plans"][0]["then"]
        outer_node = outer[0]["chain"][0]
        inner_node = outer[1]["then"][0]["chain"][0]
        self.assertEqual(outer_node["args"]["seed"], 53)
        self.assertEqual(inner_node["args"]["seed"], 21)
        self.assertEqual(inner_node["inheritedSeeds"], {"seed": True})

    def test_two_calls_in_one_branch_get_distinct_inherited_seeds(self):
        result = compile(
            "search synth\n"
            "seed 7\n"
            "if (1) {\n"
            "  noise().write(o0)\n"
            "  noise().write(o1)\n"
            "}\n"
            "render(o0)"
        )
        self.assertEqual(result.get("diagnostics"), [])
        then = result["plans"][0]["then"]
        seeds = [stmt["chain"][0]["args"]["seed"] for stmt in then]
        self.assertEqual(len(set(seeds)), 2)
        for stmt in then:
            self.assertEqual(stmt["chain"][0]["inheritedSeeds"], {"seed": True})

    def test_authored_seed_opts_out_of_inheritance_in_a_branch(self):
        # An explicit `seed:` is the authored value; it must not be replaced
        # by the branch draw, and the plan must record it as authored rather
        # than as inherited.
        result = compile(
            "search synth\n"
            "seed 7\n"
            "if (1) {\n"
            "  noise(seed: 5).write(o0)\n"
            "}\n"
            "render(o0)"
        )
        self.assertEqual(result.get("diagnostics"), [])
        node = self.branch(result, 0)
        self.assertEqual(node["args"]["seed"], 5)
        self.assertNotIn("inheritedSeeds", node)
        self.assertEqual(node["authoredSeeds"], ["seed"])

    def test_every_arm_of_a_four_way_chain_gets_its_own_seed(self):
        # A chain with two elifs and an else plans four independent arms, and
        # every one of them is a branch scope of its own. Two-arm tests cover
        # then/else only, so a regression that dropped the elif arms from the
        # chain (or stopped inheriting past the first one) would still pass
        # them. Each arm must be planned, marked inherited, and drawn apart.
        result = compile(
            "search synth\n"
            "seed 7\n"
            "if (0) {\n"
            "  noise().write(o0)\n"
            "} elif (0) {\n"
            "  noise().write(o0)\n"
            "} elif (1) {\n"
            "  noise().write(o0)\n"
            "} else {\n"
            "  noise().write(o0)\n"
            "}\n"
            "render(o0)"
        )
        self.assertEqual(result.get("diagnostics"), [])
        plan = result["plans"][0]
        self.assertEqual(plan["cond"], False)
        arms = [plan["then"]] + [e["then"] for e in plan["elif"]] + [plan["else"]]
        seeds = [arm[0]["chain"][0]["args"]["seed"] for arm in arms]
        self.assertEqual(len(seeds), 4)
        self.assertEqual(len(set(seeds)), 4, "arm seeds collide: %r" % (seeds,))
        for arm in arms:
            self.assertEqual(arm[0]["chain"][0]["inheritedSeeds"], {"seed": True})

    def test_sibling_branches_keep_their_seeds_when_the_condition_flips(self):
        # Both arms are planned regardless of which is taken, so the draws are
        # a property of the program, not of the runtime outcome: flipping the
        # condition must move *which* arm runs, never renumber the seeds.
        source = (
            "search synth\n"
            "seed 7\n"
            "if (%d) {\n"
            "  noise().write(o0)\n"
            "} else {\n"
            "  noise().write(o0)\n"
            "}\n"
            "render(o0)"
        )
        taken, skipped = compile(source % 1), compile(source % 0)
        for result in (taken, skipped):
            self.assertEqual(result.get("diagnostics"), [])
        self.assertIs(taken["plans"][0]["cond"], True)
        self.assertIs(skipped["plans"][0]["cond"], False)
        for arm in ("then", "else"):
            self.assertEqual(
                taken["plans"][0][arm][0]["chain"][0]["args"]["seed"],
                skipped["plans"][0][arm][0]["chain"][0]["args"]["seed"],
                "the %s arm's seed depends on the condition value" % arm,
            )
        self.assertNotEqual(
            taken["plans"][0]["then"][0]["chain"][0]["args"]["seed"],
            taken["plans"][0]["else"][0]["chain"][0]["args"]["seed"],
        )


if __name__ == "__main__":
    unittest.main()
