"""Skipped inline starters compile exactly like an omitted starter step.

``_skip: true`` on an inline starter is a pure passthrough: the step consumes
a temp node id but emits no pass and allocates no volume. These cases drive
the real shipped compiler (``compile_graph``) over the two chains named in the
2.x port contract and compare each against the same chain with the starter
step omitted, and against the same chain with ``_skip: false`` -- which must
*not* be transparent, so transparency cannot pass by ignoring the flag.

Every comparison folds internal ``node_<n>`` ids, because a skipped step still
burns an id without contributing a pass.
"""

from __future__ import annotations

import os
import re
import sys
import unittest

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_BLENDER_DIR = os.path.join(_REPO, "blender")
if _BLENDER_DIR not in sys.path:
    sys.path.insert(0, _BLENDER_DIR)

from noisemaker_blender.compiler import compile_graph  # noqa: E402
from noisemaker_blender.compiler import ops, registry  # noqa: E402

_HEAD = "search synth, synth3d, mixer, render\n"

_WRITE_TAIL = ".write(o0)\nrender(o0)\n"

# noise().noise3d(volumeSize: x16, _skip: true).write(o0)
_IMAGE_SKIPPED = _HEAD + "noise().noise3d(volumeSize: x16, _skip: true)" + _WRITE_TAIL
_IMAGE_OMITTED = _HEAD + "noise()" + _WRITE_TAIL
_IMAGE_UNSKIPPED = _HEAD + "noise().noise3d(volumeSize: x16, _skip: false)" + _WRITE_TAIL

# noise3d(volumeSize: x16).solid(_skip: true).render3d().write(o0)
_VOLUME_SKIPPED = (
    _HEAD + "noise3d(volumeSize: x16).solid(_skip: true).render3d()" + _WRITE_TAIL
)
_VOLUME_OMITTED = _HEAD + "noise3d(volumeSize: x16).render3d()" + _WRITE_TAIL
_VOLUME_UNSKIPPED = (
    _HEAD + "noise3d(volumeSize: x16).solid(_skip: false).render3d()" + _WRITE_TAIL
)

_SIXTEEN = 16


def _fold(value):
    if isinstance(value, str):
        return re.sub(r"node_\d+", "node_N", value)
    if isinstance(value, dict):
        return {k: _fold(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_fold(v) for v in value]
    return value


def _graph_shape(graph):
    """Everything a downstream consumer can observe, with ids folded.

    A skipped step consumes a node id without emitting a pass, so the ids of
    everything after it shift by one (``node_2_out`` vs ``node_1_out``). Ids
    are therefore folded; pass structure, bindings and uniforms are not.
    """
    passes = [
        (
            p.get("passType"),
            _fold(p.get("effectKey")),
            _fold(p.get("program")),
            _fold(p.get("inputs") or {}),
            _fold(p.get("outputs") or {}),
            _fold(p.get("uniforms") or {}),
            p.get("inheritsVolumeSize"),
        )
        for p in graph["passes"]
    ]
    textures = {_fold(k): _fold(v) for k, v in graph["textures"].items()}
    return passes, sorted(textures), textures, _fold(graph["renderSurface"])


def _effects(graph):
    return [p.get("effectKey") for p in graph["passes"]]


def _keys(graph, effect_key):
    return [p for p in graph["passes"] if p.get("effectKey") == effect_key]


def _one(graph, effect_key):
    found = _keys(graph, effect_key)
    if len(found) != 1:
        raise AssertionError(
            "expected exactly one %r pass, found %d in %r"
            % (effect_key, len(found), _effects(graph))
        )
    return found[0]


class _Base(unittest.TestCase):
    def setUp(self):
        registry.load(force=True)
        ops.rebuild()

    def tearDown(self):
        registry.load(force=True)
        ops.rebuild()

    def compile(self, source):
        return compile_graph(source)


class ImageChainTests(_Base):
    """noise().noise3d(volumeSize: x16, _skip: true).write(o0)"""

    def test_skipped_starter_compiles_like_omitted_starter(self):
        skipped = self.compile(_IMAGE_SKIPPED)
        omitted = self.compile(_IMAGE_OMITTED)

        self.assertEqual(_graph_shape(skipped), _graph_shape(omitted))
        self.assertEqual(_effects(skipped), ["synth.noise", None])
        self.assertEqual(skipped["renderSurface"], "o0")

        blit = _one(skipped, None)
        noise = _one(skipped, "synth.noise")
        self.assertEqual(blit["program"], "blit")
        self.assertIs(skipped["passes"][-1], blit)
        self.assertEqual(blit["inputs"], {"src": noise["outputs"]["fragColor"]})

    def test_skipped_starter_emits_no_volume(self):
        skipped = self.compile(_IMAGE_SKIPPED)
        self.assertEqual(
            sorted(skipped["textures"]), sorted(
                self.compile(_IMAGE_OMITTED)["textures"]
            )
        )
        self.assertFalse([t for t in skipped["textures"] if "volume" in t])
        self.assertEqual(_keys(skipped, "synth3d.noise3d"), [])

    def test_skip_false_keeps_the_starter_step(self):
        unskipped = self.compile(_IMAGE_UNSKIPPED)
        omitted = self.compile(_IMAGE_OMITTED)

        self.assertNotEqual(_graph_shape(unskipped), _graph_shape(omitted))
        self.assertEqual(
            _effects(unskipped), ["synth.noise", "synth3d.noise3d"]
        )
        starter = _one(unskipped, "synth3d.noise3d")
        self.assertEqual(starter["uniforms"]["volumeSize"], _SIXTEEN)
        self.assertEqual(starter["uniforms"]["_skip"], False)
        self.assertEqual(
            [t for t in unskipped["textures"] if "volumeCache" in t],
            ["node_1_volumeCache"],
        )


class VolumeChainTests(_Base):
    """noise3d(volumeSize: x16).solid(_skip: true).render3d().write(o0)"""

    def test_skipped_starter_compiles_like_omitted_starter(self):
        skipped = self.compile(_VOLUME_SKIPPED)
        omitted = self.compile(_VOLUME_OMITTED)

        self.assertEqual(_graph_shape(skipped), _graph_shape(omitted))
        self.assertEqual(
            _effects(skipped), ["synth3d.noise3d", "render.render3d", None]
        )

    def test_render3d_still_samples_the_inherited_volume(self):
        skipped = self.compile(_VOLUME_SKIPPED)
        omitted = self.compile(_VOLUME_OMITTED)

        render3d = _one(skipped, "render.render3d")
        control = _one(omitted, "render.render3d")

        self.assertEqual(render3d["inputs"], {"volumeCache": "node_0_volumeCache"})
        self.assertEqual(_fold(render3d["inputs"]), _fold(control["inputs"]))
        self.assertEqual(render3d["uniforms"]["volumeSize"], _SIXTEEN)
        self.assertEqual(render3d["uniforms"]["volumeSize_chain_0"], _SIXTEEN)
        self.assertEqual(render3d["uniforms"],
                         {k: v for k, v in control["uniforms"].items()})
        self.assertIs(render3d.get("inheritsVolumeSize"), True)

    def test_skipped_starter_emits_no_pass_and_no_volume(self):
        skipped = self.compile(_VOLUME_SKIPPED)
        self.assertEqual(_keys(skipped, "synth.solid"), [])
        self.assertNotIn("node_1_volumeCache", skipped["textures"])
        self.assertIn("node_0_volumeCache", skipped["textures"])
        readers = [
            p for p in skipped["passes"]
            if "node_0_volumeCache" in (p.get("inputs") or {}).values()
        ]
        self.assertEqual([p.get("effectKey") for p in readers],
                         ["render.render3d"])

    def test_skip_false_keeps_the_starter_step(self):
        unskipped = self.compile(_VOLUME_UNSKIPPED)
        omitted = self.compile(_VOLUME_OMITTED)

        self.assertNotEqual(_graph_shape(unskipped), _graph_shape(omitted))
        self.assertEqual(
            _effects(unskipped),
            ["synth3d.noise3d", "synth.solid", "render.render3d", None],
        )
        solid = _one(unskipped, "synth.solid")
        self.assertEqual(solid["uniforms"]["_skip"], False)
        render3d = _one(unskipped, "render.render3d")
        # A real starter replaces the upstream volume, so render3d falls back.
        self.assertEqual(render3d["inputs"], {"volumeCache": "inputTex3d"})
        self.assertFalse(render3d.get("inheritsVolumeSize"))


if __name__ == "__main__":
    unittest.main()
