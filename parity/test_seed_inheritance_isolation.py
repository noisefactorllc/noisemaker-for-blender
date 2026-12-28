#!/usr/bin/env python3
"""Program-level `seed N` inheritance and sibling `_seed: K` draw isolation (2.x).

Compiles small 2.x programs through the in-Blender compiler only: no pytest, no
Blender GUI, no bpy.  Expectations are either derived from the compiler's own
hash (`draws.draw` + the effect's seed spec) or stated as relations between two
compiles, so the module pins behaviour rather than restating golden numbers.

Model under test (validator.py: element_key / parameter_key / bind_draw):
  * an unseeded effect draws its `seed` parameter from the program seed under
    `<op>@<keyName>/seed/inherit`;
  * `_seed: K` restarts that effect's keys on K, so its draws come from
    K alone and the program seed stops reaching it;
  * a `_seed:` never reaches a sibling: rebuilding on another `_seed:` or
    adding an unrelated draw leaves existing draws untouched.
"""

import math
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "blender"))

from noisemaker_blender.compiler import compile, compile_graph  # noqa: E402
from noisemaker_blender.compiler import draws, ops  # noqa: E402


HEAD = "search synth, mixer\nseed 7\n"


def effects(result):
    """Every non-builtin step as (op, keyName, args) in plan order."""
    return [
        (step["op"], step.get("keyName"), step["args"])
        for plan in result["plans"]
        for step in plan["chain"]
        if not step["op"].startswith("_")
    ]


def one(source):
    result = compile(source)
    return result, effects(result)


def head(name):
    """One labelled noise draw; the label pins its key across insertions."""
    return 'noise(_id: "%s", scaleY: rand(10, 90)).write(o0)\n' % name


def inherited_seed(seed, op, key_name):
    """Recompute the seed the compiler must inherit for one element."""
    spec = next(p for p in ops.get_op(op)["args"] if p["name"] == "seed")
    u = draws.draw(seed, f"{op}@{key_name}/seed/inherit")
    return draws.integer(u, math.ceil(spec["min"]), math.floor(spec["max"]))


def own_seed(seed_k, op):
    """Recompute the seed of an element that authored `_seed: seed_k`.

    `_seed:` restarts the keys on K under the bare `<op>` element, so the key
    carries no occurrence scope.
    """
    spec = next(p for p in ops.get_op(op)["args"] if p["name"] == "seed")
    u = draws.draw(seed_k, f"{op}/seed/inherit")
    return draws.integer(u, math.ceil(spec["min"]), math.floor(spec["max"]))


class SeedInheritanceTests(unittest.TestCase):
    def test_program_seed_drives_every_unseeded_effect(self):
        result, steps = one(HEAD + "noise().write(o0)\ngradient().write(o1)\nrender(o0)")
        self.assertEqual(result["diagnostics"], [])
        self.assertEqual([s[0] for s in steps], ["synth.noise", "synth.gradient"])
        self.assertEqual([s[2]["seed"] for s in steps],
                         [inherited_seed(7, "synth.noise", "noise_1"),
                          inherited_seed(7, "synth.gradient", "gradient_1")])
        self.assertTrue(result["draws"])

    def test_inherited_seed_is_marked_and_keyed_per_element(self):
        result, steps = one(HEAD + "noise().write(o0)\nnoise().write(o1)\nrender(o0)")
        self.assertEqual([p["chain"][0]["inheritedSeeds"] for p in result["plans"]],
                         [{"seed": True}, {"seed": True}])
        self.assertEqual([s[2]["seed"] for s in steps],
                         [inherited_seed(7, "synth.noise", "noise_1"),
                          inherited_seed(7, "synth.noise", "noise_2")])
        # Same program seed, distinct element keys -> distinct draws.
        self.assertNotEqual(steps[0][2]["seed"], steps[1][2]["seed"])

    def test_surface_argument_draws_also_inherit(self):
        result, steps = one(HEAD + "noise(scaleY: rand(10, 90)).write(o0)\nrender(o0)")
        self.assertEqual(result["diagnostics"], [])
        self.assertEqual(steps[0][2]["seed"], inherited_seed(7, "synth.noise", "noise_1"))
        # 10 <= scaleY <= 90 and it moves with the program seed.
        self.assertTrue(10 <= steps[0][2]["scaleY"] <= 90)
        _, other = one("search synth, mixer\nseed 11\n"
                       "noise(scaleY: rand(10, 90)).write(o0)\nrender(o0)")
        self.assertNotEqual(steps[0][2]["scaleY"], other[0][2]["scaleY"])

    def test_changing_program_seed_changes_inherited_draws(self):
        _, seven = one(HEAD + "noise().write(o0)\nrender(o0)")
        _, eleven = one("search synth, mixer\nseed 11\nnoise().write(o0)\nrender(o0)")
        self.assertNotEqual(seven[0][2]["seed"], eleven[0][2]["seed"])

    def test_authored_seed_wins_over_the_program_seed(self):
        result, steps = one(HEAD + "noise(seed: 42).write(o0)\nrender(o0)")
        self.assertEqual(result["diagnostics"], [])
        self.assertEqual(steps[0][2]["seed"], 42)
        self.assertNotIn("inheritedSeeds", result["plans"][0]["chain"][0])
        self.assertEqual(result["plans"][0]["chain"][0].get("authoredSeeds"), ["seed"])
        # `seed 0` is a real directive, not "no seed".
        _, zero = one("search synth\nseed 0\nnoise().write(o0)\nrender(o0)")
        self.assertEqual(zero[0][2]["seed"], inherited_seed(0, "synth.noise", "noise_1"))


class SiblingSeedIsolationTests(unittest.TestCase):
    # Draw keys are per authored element (`_id:` when given, else per-op
    # occurrence), so `_id: "t"` gives the observed effect an identity that no
    # sibling insert or rename can move.
    TARGET = 'noise(_id: "t", scaleY: rand(10, 90)).write(o2)\nrender(o0)'

    def target(self, before):
        result, steps = one(HEAD + before + self.TARGET)
        self.assertEqual(result["diagnostics"], [])
        self.assertEqual(steps[-1][1], "t")
        return steps[-1][2]["seed"], steps[-1][2]["scaleY"]

    def test_target_draws_match_its_own_key(self):
        seed, scale = self.target("")
        self.assertEqual(seed, inherited_seed(7, "synth.noise", "t"))
        self.assertTrue(10 <= scale <= 90)

    def test_adding_a_sibling_draw_does_not_move_the_target(self):
        alone = self.target("")
        for before in ("gradient().write(o1)\n",
                       "noise().write(o1)\n",
                       "solid().write(o1)\nsolid().write(o3)\n"):
            with self.subTest(before=before):
                self.assertEqual(self.target(before), alone)

    def test_sibling_own_seed_does_not_move_the_target(self):
        alone = self.target("")
        for before in ("gradient(_seed: 5).write(o1)\n",
                       "gradient(_seed: 0).write(o1)\n",
                       "gradient(_seed: 4294967295).write(o1)\n",
                       "noise(_seed: 6).write(o1)\n"):
            with self.subTest(before=before):
                self.assertEqual(self.target(before), alone)

    def test_two_labelled_siblings_are_isolated_both_ways(self):
        # Unlabelled effects key on their per-op occurrence, so inserting an
        # unlabelled draw ahead of a sibling renames that sibling's key and
        # moves its draws. Two labelled siblings are the case the isolation
        # property is stated over, so pin it in both directions.
        first = head("p") + head("q")
        second = head("p") + "solid().write(o2)\n" + head("q")

        def labelled(steps):
            return [s for s in steps if s[1] in ("p", "q")]

        plain, plain_steps = one(HEAD + first + "render(o1)")
        padded, padded_steps = one(HEAD + second + "render(o1)")
        self.assertEqual(plain["diagnostics"], [])
        self.assertEqual(padded["diagnostics"], [])
        self.assertEqual([s[1] for s in labelled(plain_steps)], ["p", "q"])
        self.assertEqual([s[1] for s in labelled(padded_steps)], ["p", "q"])
        self.assertEqual(labelled(padded_steps), labelled(plain_steps))
        self.assertEqual(len(padded_steps), 3)
        self.assertEqual([s[1] for s in padded_steps], ["p", "solid_1", "q"])
        self.assertNotEqual(plain_steps[0][2]["scaleY"], plain_steps[1][2]["scaleY"])

    def test_changing_one_siblings_own_seed_leaves_the_other_alone(self):
        def pair(k):
            result, steps = one(
                HEAD + f'noise(_id: "s", _seed: {k}, scaleY: rand(10, 90)).write(o1)\n'
                       + self.TARGET)
            self.assertEqual(result["diagnostics"], [])
            return steps

        five, six = pair(5), pair(6)
        self.assertEqual(six[-1][2]["seed"], five[-1][2]["seed"])
        self.assertEqual(six[-1][2]["scaleY"], five[-1][2]["scaleY"])
        # ...while the sibling that owns the `_seed:` does move with it.
        self.assertNotEqual(five[0][2]["scaleY"], six[0][2]["scaleY"])
        self.assertEqual(five[0][2]["_seed"], 5)
        self.assertEqual(six[0][2]["_seed"], 6)

    def test_target_own_seed_replaces_the_program_seed_only_for_itself(self):
        result, steps = one(
            HEAD + "noise(_seed: 5, scaleY: rand(10, 90)).write(o0)\n"
                   "noise(scaleY: rand(10, 90)).write(o1)\nrender(o0)")
        self.assertEqual(result["diagnostics"], [])
        own, sibling = steps
        self.assertEqual(own[2]["_seed"], 5)
        self.assertEqual(own[2]["seed"], own_seed(5, "synth.noise"))
        self.assertNotEqual(own[2]["seed"], inherited_seed(7, "synth.noise", "noise_1"))
        self.assertNotIn("_seed", sibling[2])
        # The sibling still draws from the program seed, not from the 5.
        self.assertEqual(sibling[2]["seed"], inherited_seed(7, "synth.noise", "noise_2"))
        self.assertNotEqual(sibling[2]["seed"], own_seed(5, "synth.noise"))

    def test_own_seed_is_independent_of_the_program_seed(self):
        _, seven = one(HEAD + "noise(_seed: 5, scaleY: rand(10, 90)).write(o0)\nrender(o0)")
        _, other = one("search synth, mixer\nseed 99\n"
                       "noise(_seed: 5, scaleY: rand(10, 90)).write(o0)\nrender(o0)")
        self.assertEqual(seven[0][2]["_seed"], 5)
        self.assertEqual(seven[0][2]["seed"], other[0][2]["seed"])
        self.assertEqual(seven[0][2]["scaleY"], other[0][2]["scaleY"])

    def test_next_link_in_the_same_chain_falls_back_to_the_program_seed(self):
        result, steps = one(HEAD + "noise(_seed: 5, scaleY: rand(1, 2))"
                                   ".noise(scaleY: rand(10, 90)).write(o0)\nrender(o0)")
        self.assertEqual(result["diagnostics"], [])
        own, follower = steps
        self.assertEqual(own[2]["_seed"], 5)
        self.assertEqual(own[2]["seed"], own_seed(5, "synth.noise"))
        self.assertNotIn("_seed", follower[2])
        self.assertEqual(follower[2]["seed"], inherited_seed(7, "synth.noise", "noise_2"))

    def test_identical_own_seeds_agree_and_distinct_ones_diverge(self):
        _, same = one(HEAD + "noise(_seed: 5).write(o0)\nnoise(_seed: 5).write(o1)\nrender(o0)")
        _, differ = one(HEAD + "noise(_seed: 5).write(o0)\nnoise(_seed: 6).write(o1)\nrender(o0)")
        self.assertEqual(same[0][2]["seed"], same[1][2]["seed"])
        self.assertNotEqual(differ[0][2]["seed"], differ[1][2]["seed"])
        self.assertEqual([s[2]["seed"] for s in differ],
                         [own_seed(5, "synth.noise"), own_seed(6, "synth.noise")])

    def test_sibling_own_seed_does_not_move_a_nested_argument_draw(self):
        # The unseeded twin is the *argument* of the blend, i.e. a separate
        # element key rather than the plan's own step, and the sibling that
        # gains a `_seed:` sorts before it.
        plain = (HEAD + "noise().blendMode(blendTex: noise(scaleY: rand(10, 90)))"
                        ".write(o0)\nrender(o0)")
        seeded = (HEAD + "gradient(_seed: 5, scaleY: rand(10, 90)).write(o1)\n"
                         "noise().blendMode(blendTex: noise(scaleY: rand(10, 90)))"
                         ".write(o0)\nrender(o0)")
        _, plain_steps = one(plain)
        _, seeded_steps = one(seeded)
        self.assertEqual(len(seeded_steps), len(plain_steps) + 1)

        def draws_of(step):
            args = step[2]
            return (step[0], step[1], args.get("seed"), args.get("scaleX"),
                    args.get("scaleY"))

        # The added sibling shifts texture slots, so compare the draws, not the
        # allocation indices.
        self.assertEqual([draws_of(s) for s in seeded_steps[1:]],
                         [draws_of(s) for s in plain_steps])
        # The added sibling does draw its own values, so the comparison is live.
        first, *rest = [draws_of(s) for s in seeded_steps]
        self.assertNotEqual(first[4], rest[0][4])
        self.assertEqual(seeded_steps[0][2]["_seed"], 5)
        self.assertNotIn("_seed", seeded_steps[1][2])

    def test_nested_own_seed_draw_ignores_the_program_seed(self):
        def nested(seed):
            result, steps = one("search synth, mixer\nseed %d\n" % seed
                                + "noise().blendMode(_seed: 4, blendTex: noise(_seed: 3,"
                                  " scaleY: rand(10, 90))).write(o0)\nrender(o0)")
            self.assertEqual(result["diagnostics"], [])
            inner = [s for s in steps if s[2].get("_seed") == 3]
            self.assertEqual(len(inner), 1)
            return inner[0][2]["scaleY"]

        self.assertEqual(nested(7), nested(99))


class SeedValidationTests(unittest.TestCase):
    def codes(self, source):
        return [(d["code"], d["message"]) for d in compile(HEAD + source)["diagnostics"]]

    def test_out_of_range_own_seed_is_rejected(self):
        for bad in ("4294967296", "1.5", "true", "-1"):
            with self.subTest(bad=bad):
                self.assertEqual([c for c, _ in self.codes(f"noise(_seed: {bad}).write(o0)\nrender(o0)")],
                                 ["S012"])

    def test_random_own_seed_is_rejected(self):
        self.assertEqual([c for c, _ in self.codes("noise(_seed: rand(1, 3)).write(o0)\nrender(o0)")],
                         ["S013"])

    def test_boundary_own_seeds_are_accepted(self):
        for good in ("0", "4294967295"):
            with self.subTest(good=good):
                result, steps = one(HEAD + f"noise(_seed: {good}).write(o0)\nrender(o0)")
                self.assertEqual(result["diagnostics"], [])
                self.assertEqual(steps[0][2]["_seed"], int(good))


class RepeatabilityTests(unittest.TestCase):
    SOURCE = (HEAD + "let c = blendMode(blendTex: noise())\n"
                     "noise().c().c().noise().write(o0)\nrender(o0)")

    def test_plans_are_identical_across_compiles(self):
        first, second = compile(self.SOURCE), compile(self.SOURCE)
        self.assertEqual([p["chain"] for p in first["plans"]],
                         [p["chain"] for p in second["plans"]])

    def test_graph_is_identical_across_compiles(self):
        first, second = compile_graph(self.SOURCE), compile_graph(self.SOURCE)
        self.assertEqual(first, second)

    def test_draws_are_stable_across_processes(self):
        # `draws.draw` must not depend on str hash randomisation: recompile in a
        # child interpreter started with a different PYTHONHASHSEED.
        import subprocess

        script = ("import sys; sys.path.insert(0, %r)\n"
                  "from noisemaker_blender.compiler import compile\n"
                  "import json\n"
                  "r = compile(%r)\n"
                  "print(json.dumps([p['chain'] for p in r['plans']], sort_keys=True))\n"
                  % (os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "blender"),
                     self.SOURCE))
        here = compile(self.SOURCE)
        for hash_seed in ("0", "12345"):
            env = dict(os.environ, PYTHONHASHSEED=hash_seed)
            out = subprocess.run([sys.executable, "-c", script], capture_output=True,
                                 text=True, env=env, timeout=120)
            with self.subTest(PYTHONHASHSEED=hash_seed):
                self.assertEqual(out.returncode, 0, out.stderr[-800:])
                import json
                self.assertEqual(json.loads(out.stdout),
                                 json.loads(json.dumps([p["chain"] for p in here["plans"]],
                                                       sort_keys=True)))


class UniformLeakageTests(unittest.TestCase):
    SOURCE = ("search synth, mixer\nseed 7\n"
              "noise(_seed: 99, _id: \"a\").write(o0)\n"
              "read(o0).blendMode(_seed: 4).write(o1)\nrender(o1)")

    def test_no_pass_carries_a_seed_uniform(self):
        graph = compile_graph(self.SOURCE)
        self.assertTrue(graph["passes"])
        # The live `seed` uniform is on the passes, so the scan below is not
        # looking at empty surfaces.
        self.assertTrue(any("seed" in (p.get("uniforms") or {}) for p in graph["passes"]))
        for index, pass_obj in enumerate(graph["passes"]):
            with self.subTest(pass_index=index, effect=pass_obj.get("effectKey")):
                for surface in ("uniforms", "uniformSpecs", "scopedParams"):
                    names = pass_obj.get(surface) or {}
                    self.assertNotIn("_seed", names)
                    self.assertEqual([n for n in names if "_seed" in n], [])

    def test_no_seed_control_reaches_other_graph_surfaces(self):
        graph = compile_graph(self.SOURCE)
        # All three surfaces exist and are non-empty; `seed` lives in the
        # per-step plan args, not here.
        for key in ("programs", "textures", "allocations"):
            with self.subTest(surface=key):
                self.assertIsInstance(graph[key], dict)
                self.assertTrue(graph[key])
                self.assertNotIn("_seed", repr(graph[key]))
        self.assertNotIn("_seed", repr(graph["renderSurface"]))

    def test_own_seed_only_reaches_the_plan_that_authored_it(self):
        result = compile(self.SOURCE)
        self.assertEqual(result["diagnostics"], [])
        tagged = [(s.get("keyName"), s["args"].get("_seed"))
                  for p in result["plans"] for s in p["chain"]
                  if "_seed" in s.get("args", {})]
        # Each effect keeps exactly its own `_seed:`; none is replicated.
        self.assertEqual(tagged, [("a", 99), ("blendMode_1", 4)])
        noise_step = result["plans"][0]["chain"][0]
        self.assertEqual(noise_step["args"]["_seed"], 99)
        self.assertEqual(noise_step["args"]["seed"], own_seed(99, "synth.noise"))
        self.assertEqual(result["seed"], 7)
        for plan in result["plans"][1:]:
            for step in plan["chain"]:
                self.assertNotEqual(step["args"].get("_seed"), 99)


if __name__ == "__main__":
    unittest.main()
