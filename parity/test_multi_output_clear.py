"""Multi-output clear isolation in the Blender 2.x compiler.

There is no ``clear(oN)`` surface statement in this DSL: a ``clear`` pass is
owned by the effect applied to a chain (filter/wormhole, render/meshRender,
points/lenia) and wipes only that chain's own accum texture. These tests pin
the isolation property the multi-output path depends on:

  * clearing one surface leaves every sibling ``o0..o7`` chain identical --
    same programs, inputs/outputs and uniforms as a baseline with no clearing
    chain present, in any authoring order. Pool slot names are deliberately
    excluded: equivalent sibling clears legitimately renumber them;
  * each cleared accum is wiped exactly once, at a pass strictly BEFORE the
    deposit that writes into it -- a wipe that lands mid-chain is a bug even
    though the deposit is a *writer*, so it is checked by pass index and not
    by reader lists. A clear that owns no deposit (render/meshRender) is
    ordered against the next pass that touches the texture it wipes;
  * a cleared chain whose surface is never rendered stays isolated: it still
    compiles, still wipes before its deposit, and leaves rendered surfaces
    untouched;
  * those invariants are falsifiable: re-ordering, dropping or re-targeting a
    clear in an otherwise valid graph makes them fail.

Stdlib ``unittest`` only -- no bpy, no pytest.
"""

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler.compiler import CompilationError  # noqa: E402
from noisemaker_blender.compiler.compiler import compile_graph  # noqa: E402
from noisemaker_blender.compiler.resources import analyze_liveness  # noqa: E402

HEADER = "search synth, filter, render\n"


def compile_dsl(source):
    return compile_graph(HEADER + source)


def is_clear(pass_):
    return str(pass_.get("program", "")).endswith("_clear")


def clear_textures(passes):
    return [tex for p in passes if is_clear(p)
            for tex in (p.get("outputs") or {}).values()]


def blit_for(graph, surface):
    hits = [p for p in graph["passes"]
            if (p.get("outputs") or {}).get("color") == "global_" + surface]
    return hits


def _norm(pass_, allocations, *, with_slots=True):
    def tex(name):
        slot = ""
        if with_slots and not str(name).startswith("global_"):
            slot = "|" + allocations.get(name, "-")
        return re.sub(r"node_\d+", "N", str(name)) + slot

    def value(v):
        # Uniforms are part of the program a pass runs: a seed/scale/type that
        # changes between two graphs changes the output even when the program
        # name, inputs and outputs are identical. Only node_N ids embedded in
        # string values are normalised; every scalar is compared verbatim.
        return re.sub(r"node_\d+", "N", v) if isinstance(v, str) else v

    return (
        re.sub(r"node_\d+", "N", pass_["program"]),
        tuple(sorted((k, tex(v)) for k, v in (pass_.get("inputs") or {}).items())),
        tuple(sorted(tex(v) for v in (pass_.get("outputs") or {}).values())),
        tuple(sorted((k, value(v))
                     for k, v in (pass_.get("uniforms") or {}).items())),
    )


def chain_from(graph, start, *, with_slots=True):
    """Walk back from ``start`` to its producers.

    Node ids differ between graphs, so programs, non-global inputs/outputs and
    (optionally) the physical pool slot of every texture are compared modulo
    ``node_N``. Slots are dropped when comparing two *different* graphs: the
    linear-scan allocator numbers them by definition order, so an unrelated
    chain placed earlier legitimately shifts every slot number.
    """
    allocations = graph.get("allocations") or {}
    chain, current = [], start
    while True:
        chain.append(_norm(current, allocations, with_slots=with_slots))
        upstream = None
        for tex in (current.get("inputs") or {}).values():
            if str(tex).startswith("global_"):
                continue
            upstream = next((p for p in graph["passes"]
                             if p["id"] != current["id"]
                             and tex in (p.get("outputs") or {}).values()), None)
            if upstream is not None:
                break
        if upstream is None:
            return list(reversed(chain))
        current = upstream


def surface_chain(graph, surface, *, with_slots=True):
    """Chain feeding ``surface``; requires that the surface has one blit."""
    blits = blit_for(graph, surface)
    if len(blits) != 1:
        raise AssertionError("%s has %d blits" % (surface, len(blits)))
    return chain_from(graph, blits[0], with_slots=with_slots)


_SURFACE = re.compile(r"global_o[0-9]+\Z")


def accum_of(passes):
    """``{accum texture: [deposit pass indices]}`` derived from pass programs.

    Accumulation targets are found from the ``*_deposit`` passes that write
    them, never from the clear passes -- otherwise a graph with the wipe
    removed would look clean simply because the loop had nothing to walk.
    """
    targets = {}
    for index, pass_ in enumerate(passes):
        if not str(pass_.get("program", "")).endswith("_deposit"):
            continue
        for tex in (pass_.get("outputs") or {}).values():
            targets.setdefault(tex, []).append(index)
    return targets


def check_clear_order(passes):
    """Every accumulation target: exactly one wipe, strictly before its deposit."""
    problems = []
    for index, pass_ in enumerate(passes):
        if not is_clear(pass_):
            continue
        for tex in (pass_.get("outputs") or {}).values():
            if _SURFACE.match(str(tex)):
                problems.append("clear@%d wipes surface %s" % (index, tex))
    for tex, deposits in accum_of(passes).items():
        if str(tex).startswith("global_"):
            continue  # e.g. lenia: a legitimately global accumulation target
        wipes = [i for i, q in enumerate(passes)
                 if is_clear(q) and tex in (q.get("outputs") or {}).values()]
        if len(wipes) != 1:
            problems.append("%s wiped %d times, expected 1" % (tex, len(wipes)))
        elif not wipes[0] < min(deposits):
            problems.append("%s wipe@%d not before deposit@%d"
                            % (tex, wipes[0], min(deposits)))
    # A clear that owns no ``*_deposit`` pass (render/meshRender wipes its
    # target and then draws straight into that same texture) is invisible to
    # the loop above, so its ordering is pinned against the next pass that
    # touches the wiped texture -- a writer of it, or failing that a reader.
    # A wipe at or after that pass leaves the successor working on stale data.
    for index, pass_ in enumerate(passes):
        if not is_clear(pass_):
            continue
        for tex in (pass_.get("outputs") or {}).values():
            if _SURFACE.match(str(tex)):
                continue
            successors = [j for j, q in enumerate(passes)
                          if j != index
                          and (tex in (q.get("inputs") or {}).values()
                               or tex in (q.get("outputs") or {}).values())]
            if successors and not index < min(successors):
                problems.append("%s wipe@%d not before next touch@%d"
                                % (tex, index, min(successors)))
    return problems


def check_no_aliasing(graph):
    """No physical slot holds two textures that are live at the same pass."""
    allocations = graph.get("allocations") or {}
    live = analyze_liveness(graph["passes"])
    problems = []
    for index in range(len(graph["passes"])):
        occupants = {}
        for tex, window in live.items():
            if window["start"] <= index <= window["end"]:
                occupants.setdefault(allocations.get(tex, tex), []).append(tex)
        for slot, members in occupants.items():
            if len(members) > 1:
                problems.append("pass %d slot %s -> %s"
                                % (index, slot, sorted(members)))
    return problems


class ClearSyntaxTests(unittest.TestCase):
    def test_clear_is_not_a_surface_statement(self):
        # Observed: a bare clear(oN) chain is rejected for lacking a write()
        # target, and applying clear as a chained effect fails too. Surface
        # clearing only exists as an effect-owned accum wipe.
        for source in ("clear(o0)\n", "noise(seed: 1).clear().write(o0)\n"):
            with self.subTest(source=source):
                with self.assertRaises(CompilationError):
                    compile_dsl(source)


class SiblingIsolationTests(unittest.TestCase):
    def test_o0_chain_is_identical_with_and_without_sibling_clear(self):
        # Baseline: one plain chain on o0, nothing clearing anything.
        baseline = compile_dsl("noise(seed: 2).write(o0)\nrender(o0)\n")
        expected = surface_chain(baseline, "o0", with_slots=False)
        # Sibling clear first, sibling clear last, the reversed authoring order
        # the previous suite asserted on, an equivalent *nested* clear, and a
        # no-deposit (meshRender) sibling: none of them may disturb o0. Pool
        # slots are excluded from the comparison on purpose -- the linear-scan
        # allocator numbers them by definition order, so an equivalent sibling
        # legitimately renumbers phys_N without changing the chain's meaning.
        variants = {
            "clear_written_first": "noise(seed: 1).wormhole().write(o1)\n"
                                   "noise(seed: 2).write(o0)\nrender(o0)\n",
            "clear_written_last": "noise(seed: 2).write(o0)\n"
                                  "noise(seed: 1).wormhole().write(o1)\nrender(o0)\n",
            "o0_written_last": "noise(seed: 1).wormhole().write(o1)\n"
                               "noise(seed: 2).write(o0)\nrender(o1)\n",
            "nested_clear_sibling": "noise(seed: 1).wormhole().wormhole()"
                                    ".write(o1)\nnoise(seed: 2).write(o0)\n"
                                    "render(o0)\n",
            "meshrender_sibling": "meshLoader().meshRender().write(o1)\n"
                                  "noise(seed: 2).write(o0)\nrender(o0)\n",
        }
        for label, source in variants.items():
            with self.subTest(order=label):
                graph = compile_dsl(source)
                self.assertEqual(surface_chain(graph, "o0", with_slots=False),
                                 expected)
                self.assertEqual(check_clear_order(graph["passes"]), [])
                self.assertEqual(check_no_aliasing(graph), [])

    def test_surfaces_written_once_are_unchanged_by_a_sibling_clear(self):
        # Baseline: plain chains o0..o6, each surface written once. The chain
        # that clears is *additional* and owns o7, so adding it -- first or last
        # -- must leave every baseline chain byte-identical, with no surface
        # dropped and none written twice.
        plain = "".join("noise(seed: %d).write(o%d)\n" % (i, i) for i in range(7))
        baseline = compile_dsl(plain + "render(o0)\n")
        sources = {
            "clear_written_first": "noise(seed: 9).wormhole().write(o7)\n"
                                   + plain + "render(o6)\n",
            "clear_written_last": plain + "noise(seed: 9).wormhole().write(o7)\n"
                                          "render(o6)\n",
        }
        for label, source in sources.items():
            with self.subTest(layout=label):
                graph = compile_dsl(source)
                for surface in range(7):
                    name = "o%d" % surface
                    self.assertEqual(len(blit_for(graph, name)), 1, name)
                    self.assertEqual(surface_chain(graph, name, with_slots=False),
                                     surface_chain(baseline, name, with_slots=False))
                self.assertEqual(len(blit_for(graph, "o7")), 1)
                self.assertEqual(len(clear_textures(graph["passes"])), 1)
                self.assertEqual(check_clear_order(graph["passes"]), [])
                self.assertEqual(check_no_aliasing(graph), [])

    def test_rewriting_a_cleared_surface_keeps_the_sibling_chains(self):
        # A clearing chain and a plain chain can both target o0: that yields two
        # blits and must not disturb the identical plain chain that stays on its
        # own surface, nor lose the wipe-before-deposit ordering.
        one = "noise(seed: 1).wormhole().write(o0)\n"
        plain = "".join("noise(seed: %d).write(o%d)\n" % (i, i) for i in range(7))
        baseline = compile_dsl(plain + "render(o0)\n")
        graph = compile_dsl(one + plain + "render(o0)\n")
        blits = blit_for(graph, "o0")
        self.assertEqual(len(blits), 2)
        # The plain o0 chain (the one compiled from the baseline sources) must
        # survive untouched next to the clearing chain that also writes o0.
        baseline_chain = surface_chain(baseline, "o0", with_slots=False)
        live_chains = [chain_from(graph, b, with_slots=False) for b in blits]
        self.assertIn(baseline_chain, live_chains)
        for surface in range(1, 7):
            name = "o%d" % surface
            self.assertEqual(surface_chain(graph, name, with_slots=False),
                             surface_chain(baseline, name, with_slots=False))
        # The clearing chain still has its wipe ahead of its deposit, and the
        # two o0 chains stayed on distinct pool slots (no aliasing).
        self.assertEqual(len(clear_textures(graph["passes"])), 1)
        self.assertEqual(check_clear_order(graph["passes"]), [])
        self.assertEqual(check_no_aliasing(graph), [])

    def test_nested_clear_effects_get_distinct_accums(self):
        graph = compile_dsl(
            "noise(seed: 1).wormhole().wormhole().write(o0)\nrender(o0)\n")
        cleared = clear_textures(graph["passes"])
        self.assertEqual(len(cleared), 2)
        self.assertEqual(len(set(cleared)), 2, cleared)
        self.assertEqual(check_clear_order(graph["passes"]), [])
        self.assertEqual(check_no_aliasing(graph), [])


class MutationDetectsBrokenClears(unittest.TestCase):
    """The checks above must fail on a real mid-chain / missing wipe."""

    def setUp(self):
        self.graph = compile_dsl(
            "noise(seed: 1).write(o0)\n"
            "noise(seed: 2).wormhole().write(o1)\nrender(o0)\n")
        self.passes = [dict(p) for p in self.graph["passes"]]
        self.clear_at = next(i for i, p in enumerate(self.passes) if is_clear(p))

    def test_wipe_after_its_deposit_is_rejected(self):
        late = list(self.passes)
        late.append(late.pop(self.clear_at))  # clear moves behind deposit+blit
        self.assertNotEqual(check_clear_order(late), [])

    def test_dropped_wipe_is_rejected(self):
        dropped = [p for p in self.passes if not is_clear(p)]
        self.assertNotEqual(check_clear_order(dropped), [])

    def test_wipe_retargeted_at_a_global_is_rejected(self):
        hijacked = [dict(p) for p in self.passes]
        hijacked[self.clear_at]["outputs"] = {"fragColor": "global_o1"}
        self.assertNotEqual(check_clear_order(hijacked), [])

    def test_changed_uniform_breaks_chain_identity(self):
        # Program names, inputs and outputs stay identical here; only a
        # uniform moves. A chain comparison that ignored uniforms would call
        # these two graphs identical, so this pins that it does not.
        plain = compile_dsl("noise(seed: 2).write(o0)\nrender(o0)\n")
        expected = surface_chain(plain, "o0", with_slots=False)
        grafted = [dict(p) for p in plain["passes"]]
        for pass_ in grafted:
            if "noise" in str(pass_["program"]):
                pass_["uniforms"] = dict(pass_.get("uniforms") or {}, seed=1)
        self.assertNotEqual(
            surface_chain({"passes": grafted}, "o0", with_slots=False), expected)
        self.assertEqual(check_clear_order(grafted), [])  # ordering still fine


class NoDepositClearOrderTests(unittest.TestCase):
    """``render/meshRender`` clears its target but never deposits into it.

    Observed layout for ``meshLoader().meshRender().write(o0)`` is
    preview, clear, render, blit, where the ``render`` pass draws into the same
    ``node_1_out`` texture the clear wiped and no ``*_deposit`` pass exists.
    The deposit-based check therefore cannot see this clear, so its ordering is
    pinned against the next pass that touches the wiped texture. Both halves
    are asserted -- the compiled graph is clean and moving the clear behind
    its successor is rejected -- so the positive assertion is not vacuous.
    """

    SOURCE = "meshLoader().meshRender().write(o0)\nrender(o0)\n"
    TARGET = "node_1_out"

    def setUp(self):
        self.graph = compile_dsl(self.SOURCE)
        self.passes = [dict(p) for p in self.graph["passes"]]
        self.clear_at = next(i for i, p in enumerate(self.passes) if is_clear(p))
        self.render_at = next(i for i, p in enumerate(self.passes)
                              if str(p.get("program", "")).endswith("_render"))

    def test_no_deposit_clear_is_ordered_before_its_render(self):
        self.assertEqual([p["program"] for p in self.passes],
                         ["node_0_preview", "node_1_clear", "node_1_render",
                          "blit"])
        self.assertEqual(self.clear_at, 1)
        self.assertEqual(self.render_at, 2)
        # No *_deposit pass exists, so the deposit loop alone proves nothing.
        self.assertEqual(accum_of(self.passes), {})
        wiped = list((self.passes[self.clear_at].get("outputs") or {}).values())
        self.assertEqual(wiped, [self.TARGET])
        # The render pass writes the very texture that was just wiped.
        self.assertEqual((self.passes[self.render_at].get("outputs") or {})
                         .get("fragColor"), self.TARGET)
        self.assertEqual(check_clear_order(self.passes), [])
        self.assertEqual(check_no_aliasing(self.graph), [])

    def test_moving_the_no_deposit_clear_after_its_render_is_rejected(self):
        late = list(self.passes)
        late.insert(self.render_at + 1, late.pop(self.clear_at))
        self.assertNotEqual(check_clear_order(late), [])

    def test_retargeting_the_no_deposit_clear_is_rejected(self):
        # Retarget the wipe at a texture an earlier pass already wrote: the
        # ordering check must notice the predecessor now sits after the wipe.
        # (A simply *dropped* no-deposit wipe leaves nothing behind to
        # distinguish it from a graph that never wrote that texture, so its
        # presence is pinned by the clear count in the test above.)
        hijacked = [dict(p) for p in self.passes]
        hijacked[self.clear_at]["outputs"] = {
            "fragColor": self.passes[self.clear_at - 1]["outputs"]["fragColor"]}
        self.assertNotEqual(check_clear_order(hijacked), [])


class DeadChainTests(unittest.TestCase):
    """A cleared chain whose surface is never rendered must stay isolated.

    ``o3`` is cleared and written but no ``render(o3)`` exists, so nothing
    consumes its blit. It must still compile, still wipe before its deposit,
    keep its own chain intact, and leave ``o0`` -- the one surface that *is*
    rendered -- byte-identical to the baseline.
    """

    SOURCE = ("noise(seed: 1).wormhole().write(o3)\n"
              "noise(seed: 2).write(o0)\nrender(o0)\n")

    def setUp(self):
        self.graph = compile_dsl(self.SOURCE)
        self.cleared = clear_textures(self.graph["passes"])

    def test_cleared_unrendered_surface_is_isolated(self):
        baseline = compile_dsl("noise(seed: 2).write(o0)\nrender(o0)\n")
        # The dead chain still exists and is cleared exactly once.
        self.assertEqual(len(blit_for(self.graph, "o3")), 1)
        self.assertEqual(len(self.cleared), 1)
        # Its wipe targets the chain's own accum, never a surface global.
        self.assertFalse(str(self.cleared[0]).startswith("global_"))
        # Its own chain is intact (noise, wormhole blend, blit) and nothing
        # consumes the surface: no pass reads global_o3.
        chain = surface_chain(self.graph, "o3", with_slots=False)
        self.assertEqual([step[0] for step in chain],
                         ["N_noise__COLOR_MODE_1__LOOP_OFFSET_300__NOISE_TYPE_10",
                          "N_blend", "blit"])
        self.assertEqual(chain[-1][2], ("global_o3",))
        self.assertEqual([p for p in self.graph["passes"]
                          if "global_o3" in (p.get("inputs") or {}).values()], [])
        self.assertEqual(check_clear_order(self.graph["passes"]), [])
        self.assertEqual(check_no_aliasing(self.graph), [])
        # The rendered surface is unchanged by the dead cleared chain.
        self.assertEqual(surface_chain(self.graph, "o0", with_slots=False),
                         surface_chain(baseline, "o0", with_slots=False))
        # Exactly one blit reaches o0 and it carries no dead-chain texture.
        o0_blits = blit_for(self.graph, "o0")
        self.assertEqual(len(o0_blits), 1)
        self.assertNotIn(str(self.cleared[0]),
                         [str(v) for v in (o0_blits[0]["inputs"] or {}).values()])

    def test_dropping_the_dead_chains_wipe_is_rejected(self):
        dropped = [p for p in self.graph["passes"]
                   if not (is_clear(p)
                           and self.cleared[0] in
                           (p.get("outputs") or {}).values())]
        self.assertEqual(len(dropped), len(self.graph["passes"]) - 1)
        self.assertNotEqual(check_clear_order(dropped), [])

    def test_moving_the_dead_chains_wipe_behind_its_deposit_is_rejected(self):
        passes = [dict(p) for p in self.graph["passes"]]
        clear_at = next(i for i, p in enumerate(passes) if is_clear(p))
        deposit_at = next(i for i, p in enumerate(passes)
                          if str(p["program"]).endswith("_deposit"))
        late = list(passes)
        late.insert(deposit_at + 1, late.pop(clear_at))
        self.assertNotEqual(check_clear_order(late), [])


if __name__ == "__main__":
    unittest.main()
