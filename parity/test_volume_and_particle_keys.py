"""Volume buffer keys and labelled emitter state keys stay distinct.

Two isolation properties of the shipped Blender 2.x compiler, read back from
:func:`compile_graph`:

1. Volumes written with ``write3d()`` are keyed by the author's volume name,
   not by write position. The graph below writes ``vol1`` first and ``vol0``
   second, and reads ``vol1`` back paired with ``geo0`` and ``vol0`` with
   ``geo1``, so name and position are distinguishable on both lanes. Every
   ``global_vol*``/``global_geo*`` buffer must be produced by exactly one
   blit whose source is its own writer's ``volumeCache``/``geoBuffer``, and
   each reading chain must bind the volume and the geometry its own
   ``read3d()`` named, never the other chain's.

2. Labelled emitters (``pointsEmit(_id: "a")`` / ``_id: "b"``) must own
   disjoint ``xyz``/``vel``/``rgba`` state keys. Each emitter's ``life()``
   modifier and ``pointsRender()`` deposits must read exactly the keys that
   emitter's ``init`` writes, and no chain may touch the other label's keys.
"""

from __future__ import annotations

import os
import sys
import unittest

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_BLENDER_DIR = os.path.join(_REPO, "blender")
if _BLENDER_DIR not in sys.path:
    sys.path.insert(0, _BLENDER_DIR)

from noisemaker_blender.compiler import compile_graph  # noqa: E402

SIZE = 16


def passes(source):
    return compile_graph(source)["passes"]


def of_func(graph_passes, func):
    return [p for p in graph_passes if p.get("func") == func]


def outputs(graph_pass, field="color"):
    return (graph_pass.get("outputs") or {}).get(field) or ""


def producers(graph_passes, texture):
    return [p for p in graph_passes
            if texture in (p.get("outputs") or {}).values()]


def consumers(graph_passes, texture):
    return [p for p in graph_passes if texture in (p.get("inputs") or {}).values()]


def used(graph_pass):
    return set((graph_pass.get("inputs") or {}).values()) | set(
        (graph_pass.get("outputs") or {}).values()
    )


def preceding_effect(graph_passes, blit):
    """The nearest effect pass upstream of a write blit."""
    upstream = [
        p for p in graph_passes
        if p.get("passType") == "effect"
        and p.get("stepIndex") < blit.get("stepIndex")
    ]
    assert upstream, blit.get("id")
    return upstream[-1]


class VolumeBufferKeyTests(unittest.TestCase):
    """write3d() volumes are isolated by volume name, not by write position."""

    HEAD = "search synth, synth3d, render, filter3d\n"

    SOURCE = (
        HEAD
        + "noise3d(volumeSize: x%d).write3d(vol1, geo1)\n" % SIZE
        + "noise3d(volumeSize: x%d).write3d(vol0, geo0)\n" % SIZE
        # Crosswise pairing: each chain reads the volume and geometry by name,
        # and the names disagree with the chain's position.
        + "read3d(vol1, geo0).flow3d(volumeSize: x%d).render3d().write(o0)\n" % SIZE
        + "read3d(vol0, geo1).flow3d(volumeSize: x%d).render3d().write(o1)\n" % SIZE
        + "render(o0)"
    )

    def compile_graph(self):
        return passes(self.SOURCE)

    def test_writes_are_keyed_by_name_not_position(self):
        graph_passes = self.compile_graph()
        vol_blits = [p for p in of_func(graph_passes, "blit")
                     if outputs(p).startswith("global_vol")]
        geo_blits = [p for p in of_func(graph_passes, "blit")
                     if outputs(p).startswith("global_geo")]
        vol_blits.sort(key=lambda p: p["stepIndex"])
        geo_blits.sort(key=lambda p: p["stepIndex"])
        self.assertEqual([outputs(p) for p in vol_blits],
                         ["global_vol1", "global_vol0"], vol_blits)
        self.assertEqual([outputs(p) for p in geo_blits],
                         ["global_geo1", "global_geo0"], geo_blits)

        # Each write blit copies from its own producer's private cache, never
        # from the other write's producer.
        first, second = preceding_effect(graph_passes, vol_blits[0]), \
            preceding_effect(graph_passes, vol_blits[1])
        self.assertNotEqual(first.get("nodeId"), second.get("nodeId"),
                            (first, second))
        self.assertEqual(vol_blits[0]["inputs"]["src"],
                         outputs(first, "color"), vol_blits[0])
        self.assertEqual(vol_blits[1]["inputs"]["src"],
                         outputs(second, "color"), vol_blits[1])
        self.assertEqual(geo_blits[0]["inputs"]["src"],
                         outputs(first, "geoOut"), geo_blits[0])
        self.assertEqual(geo_blits[1]["inputs"]["src"],
                         outputs(second, "geoOut"), geo_blits[1])

        # Exactly one producer per exported key.
        for key in ("global_vol0", "global_vol1", "global_geo0", "global_geo1"):
            self.assertEqual(len(producers(graph_passes, key)), 1, key)

    def test_reads_bind_their_own_volume_and_geometry(self):
        graph_passes = self.compile_graph()
        agents = sorted(
            [p for p in of_func(graph_passes, "flow3d")
             if p.get("progName") == "agent"],
            key=lambda p: p["stepIndex"],
        )
        self.assertEqual(len(agents), 2, agents)
        expected = [
            ("global_vol1", "global_geo0"),
            ("global_vol0", "global_geo1"),
        ]
        got = [(p["inputs"]["mixerTex"], p["inputs"]["inputGeoTex"])
               for p in agents]
        self.assertEqual(got, expected, got)

        blends = [p for p in of_func(graph_passes, "flow3d")
                  if p.get("progName") == "blend"]
        self.assertEqual([p["inputs"]["mixerTex"] for p in blends],
                         [vol for vol, _ in expected], blends)

        render3d = [p for p in of_func(graph_passes, "render3d")]
        self.assertEqual(len(render3d), 2, render3d)
        self.assertEqual(
            [p["inputs"]["volumeCache"] for p in render3d],
            [outputs(p, "fragColor") for p in blends],
            render3d,
        )
        self.assertEqual(len({outputs(p, "geoOut") for p in render3d}), 2,
                         render3d)

        # Volume and geometry keys stay chain-local: every reader of a key is
        # one single chain step, and no chain reads two volumes.
        for key in ("global_vol0", "global_vol1", "global_geo0", "global_geo1"):
            readers = consumers(graph_passes, key)
            self.assertTrue(readers, key)
            self.assertEqual(len({p["nodeId"] for p in readers}), 1, (key, readers))
            self.assertEqual(len({p["stepIndex"] for p in readers}), 1, (key, readers))
        for blend in blends:
            self.assertNotIn("global_geo0", used(blend))
            self.assertNotIn("global_geo1", used(blend))


class ParticleEmitterKeyTests(unittest.TestCase):
    """Labelled pointsEmit() chains own disjoint particle state keys."""

    HEAD = "search synth, points, render\nseed 7\n"

    def keys(self, label):
        return {
            "xyz": "global_xyz_id_%s@render.pointsEmit" % label,
            "vel": "global_vel_id_%s@render.pointsEmit" % label,
            "rgba": "global_rgba_id_%s@render.pointsEmit" % label,
        }

    def compile_pair(self, label_a, label_b):
        source = (
            self.HEAD
            + 'noise().pointsEmit(_id: "%s").life().pointsRender().write(o0)\n' % label_a
            + 'noise().pointsEmit(_id: "%s").life().pointsRender().write(o1)\n' % label_b
            + "render(o0)"
        )
        return passes(source)

    def assert_label_owns_state(self, graph_passes, label):
        expected = self.keys(label)
        inits = [
            p for p in of_func(graph_passes, "pointsEmit")
            if p.get("progName") == "init"
        ]
        own = [p for p in inits if p["outputs"].get("outXYZ") == expected["xyz"]]
        self.assertEqual(len(own), 1, (label, [p["outputs"] for p in inits]))
        init = own[0]
        self.assertEqual(init["outputs"]["outVel"], expected["vel"])
        self.assertEqual(init["outputs"]["outRGBA"], expected["rgba"])
        self.assertEqual(init["inputs"]["xyzTex"], expected["xyz"])
        self.assertEqual(init["inputs"]["velTex"], expected["vel"])
        self.assertEqual(init["inputs"]["rgbaTex"], expected["rgba"])

        life = [
            p for p in of_func(graph_passes, "life")
            if p.get("progName") == "agent"
            and p["inputs"].get("xyzTex") == expected["xyz"]
        ]
        self.assertEqual(len(life), 1, (label, life))
        self.assertEqual(life[0]["inputs"]["velTex"], expected["vel"])
        self.assertEqual(life[0]["inputs"]["rgbaTex"], expected["rgba"])
        fields = {"outXYZ": "xyz", "outVel": "vel", "outRGBA": "rgba"}
        for field, key in fields.items():
            self.assertEqual(life[0]["outputs"][field], expected[key])

        deposits = [
            p for p in of_func(graph_passes, "pointsRender")
            if p.get("progName") == "deposit"
            and p["inputs"].get("xyzTex") == expected["xyz"]
        ]
        self.assertTrue(deposits, "no deposit binds %s" % expected["xyz"])
        for deposit in deposits:
            self.assertEqual(deposit["inputs"]["rgbaTex"], expected["rgba"])

        for key in expected.values():
            self.assertIn("id_%s@" % label, key)
            self.assertNotIn("node_", key)

    def test_labels_keep_independent_state(self):
        graph_passes = self.compile_pair("a", "b")
        self.assert_label_owns_state(graph_passes, "a")
        self.assert_label_owns_state(graph_passes, "b")

        keys_a = set(self.keys("a").values())
        keys_b = set(self.keys("b").values())
        self.assertFalse(keys_a & keys_b, keys_a & keys_b)
        self.assertEqual(len(keys_a | keys_b), 6)

        inits = [
            p for p in of_func(graph_passes, "pointsEmit")
            if p.get("progName") == "init"
        ]
        self.assertEqual(len(inits), 2, inits)
        for key in keys_a | keys_b:
            introduced = [p for p in inits if key in p["outputs"].values()]
            self.assertEqual(len(introduced), 1, (key, introduced))
            own = keys_a if key in keys_a else keys_b
            self.assertEqual(set(introduced[0]["outputs"].values()), own,
                             (key, own))
            self.assertTrue(producers(graph_passes, key), key)

    def test_chains_do_not_cross_read_state(self):
        graph_passes = self.compile_pair("a", "b")
        for label, other in (("a", "b"), ("b", "a")):
            own_state = set(self.keys(label).values())
            foreign = set(self.keys(other).values())
            chain = [
                p for p in graph_passes
                if p.get("func") in ("pointsEmit", "life", "pointsRender")
                and own_state & used(p)
            ]
            self.assertTrue(chain, label)
            for p in chain:
                self.assertFalse(foreign & used(p),
                                 (label, p.get("func"), p.get("progName")))

        trails = {
            p["inputs"]["trailTex"]
            for p in of_func(graph_passes, "pointsRender")
            if p.get("progName") == "blend"
        }
        self.assertEqual(trails,
                         {"global_points_trail_chain_0",
                          "global_points_trail_chain_1"}, trails)


if __name__ == "__main__":
    unittest.main()
