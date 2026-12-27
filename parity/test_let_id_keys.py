"""Distinct ``_id`` keys inside let-bound chains, and S011 on let reuse (2.x).

Two contracts are pinned here, both through the real shipped compiler:

* A distinct literal ``_id:`` authored on a ``feedback`` / ``pointsEmit`` step
  carried by a ``let`` keeps its own identity all the way through expansion
  (``id_<label>@<op>`` keys and the state textures derived from them) -- sibling
  labels inside one let chain, and labels in separate lets, never collapse.
* Calling a let-bound effect that carries an ``_id:`` more than once is rejected
  with S011, because the repeated uses would share one element id.
"""

import os
import sys
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BLENDER = os.path.join(REPO, "blender")
if BLENDER not in sys.path:
    sys.path.insert(0, BLENDER)

from noisemaker_blender.compiler import ops, registry  # noqa: E402
from noisemaker_blender.compiler.compile import compile as compile_dsl  # noqa: E402
from noisemaker_blender.compiler.expander import expand  # noqa: E402

FEEDBACK_HEAD = "search synth, filter, mixer\nseed 5\n"
POINTS_HEAD = "search synth, points, render, mixer\nseed 5\n"

HERO_KEY = "id_hero@filter.feedback"
HERO_HISTORY = "id_hero@filter.feedback__selfTex"
OTHER_KEY = "id_other@filter.feedback"
OTHER_HISTORY = "id_other@filter.feedback__selfTex"
EMIT_KEY = "id_emit@render.pointsEmit"
OTHER_EMIT_KEY = "id_other@render.pointsEmit"

S011_MESSAGE = (
    '_id: "{}" is in a \'let\' value used more than once, '
    "so its uses would share one id"
)


class LetIdKeyTests(unittest.TestCase):
    def setUp(self):
        registry.load(force=True)
        ops.rebuild()

    def tearDown(self):
        registry.load(force=True)
        ops.rebuild()

    def _compiled(self, source):
        result = compile_dsl(source)
        self.assertEqual(result["diagnostics"], [], source)
        return result

    def _step(self, result, plan_index):
        steps = [
            step
            for step in result["plans"][plan_index]["chain"]
            if (step.get("args") or {}).get("_id") is not None
        ]
        self.assertEqual(len(steps), 1, steps)
        return steps[0]

    # -- distinct labels survive a let-bound chain ------------------------

    def test_separate_lets_keep_distinct_feedback_ids(self):
        result = self._compiled(
            FEEDBACK_HEAD
            + 'let a = noise().feedback(_id: "hero")\n'
            + 'let b = noise().feedback(_id: "other")\n'
            + "noise().blendMode(blendTex: a).write(o0)\n"
            + "noise().blendMode(blendTex: b).write(o1)\n"
            + "render(o0)\n"
        )
        self.assertEqual(self._step(result, 0)["args"]["_id"], "hero")
        self.assertEqual(self._step(result, 1)["args"]["_id"], "other")

        expanded = expand(result)
        self.assertEqual(expanded["errors"], [])
        self.assertEqual(sorted(expanded["elementKeys"]), ["hero", "other"])
        self.assertEqual(expanded["elementKeys"]["hero"]["key"], HERO_KEY)
        self.assertEqual(expanded["elementKeys"]["other"]["key"], OTHER_KEY)
        self.assertEqual(
            sorted(expanded["textureSpecs"]), [HERO_HISTORY, OTHER_HISTORY]
        )

    def test_sibling_ids_inside_one_let_chain_stay_distinct(self):
        result = self._compiled(
            FEEDBACK_HEAD
            + 'let a = noise().feedback(_id: "hero").refract(_id: "glow")\n'
            + "noise().blendMode(blendTex: a).write(o0)\n"
            + "render(o0)\n"
        )
        ids = {
            step["op"]: step["args"]["_id"]
            for step in result["plans"][0]["chain"]
            if (step.get("args") or {}).get("_id") is not None
        }
        self.assertEqual(ids, {"filter.feedback": "hero", "filter.refract": "glow"})

        expanded = expand(result)
        self.assertEqual(expanded["errors"], [])
        self.assertEqual(sorted(expanded["elementKeys"]), ["glow", "hero"])
        self.assertEqual(expanded["elementKeys"]["hero"]["key"], HERO_KEY)
        self.assertEqual(
            expanded["elementKeys"]["glow"]["key"], "id_glow@filter.refract"
        )
        # Only the feedback step allocates history; the sibling label does not
        # borrow or rename it.
        self.assertEqual(sorted(expanded["textureSpecs"]), [HERO_HISTORY])

    def test_separate_lets_keep_distinct_points_emit_ids(self):
        result = self._compiled(
            POINTS_HEAD
            + 'let p = noise().pointsEmit(_id: "emit")\n'
            + 'let q = noise().pointsEmit(_id: "other")\n'
            + "noise().blendMode(blendTex: p).write(o0)\n"
            + "noise().blendMode(blendTex: q).write(o1)\n"
            + "render(o0)\n"
        )
        self.assertEqual(self._step(result, 0)["args"]["_id"], "emit")
        self.assertEqual(self._step(result, 1)["args"]["_id"], "other")

        expanded = expand(result)
        self.assertEqual(expanded["errors"], [])
        self.assertEqual(expanded["elementKeys"]["emit"]["key"], EMIT_KEY)
        self.assertEqual(expanded["elementKeys"]["other"]["key"], OTHER_EMIT_KEY)
        self.assertEqual(
            sorted(expanded["elementKeys"]["emit"]["state"]),
            ["global_rgba", "global_vel", "global_xyz", "stateSize"],
        )
        self.assertEqual(
            expanded["elementKeys"]["emit"]["state"]["global_xyz"],
            "global_xyz_" + EMIT_KEY,
        )
        self.assertEqual(
            expanded["elementKeys"]["other"]["state"]["global_xyz"],
            "global_xyz_" + OTHER_EMIT_KEY,
        )

    def test_repeated_let_without_id_is_not_rejected(self):
        # Control: the same reuse shape is legal when the let carries no _id.
        result = self._compiled(
            FEEDBACK_HEAD
            + "let a = noise().feedback()\n"
            + "noise().blendMode(blendTex: a).write(o0)\n"
            + "noise().blendMode(blendTex: a).write(o1)\n"
            + "render(o0)\n"
        )
        self.assertEqual(expand(result)["elementKeys"], {})

    # -- S011 on repeated invocation of a let-bound labelled effect -------

    def test_repeated_feedback_let_emits_s011(self):
        result = compile_dsl(
            FEEDBACK_HEAD
            + 'let a = noise().feedback(_id: "hero")\n'
            + "noise().blendMode(blendTex: a).write(o0)\n"
            + "noise().blendMode(blendTex: a).write(o1)\n"
            + "render(o0)\n"
        )
        self.assertEqual(
            [(d["code"], d["identifier"], d["message"]) for d in result["diagnostics"]],
            [("S011", "hero", S011_MESSAGE.format("hero"))],
        )
        # Both uses still name the same element; no S010/idDuplicate fallout.
        for plan_index in (0, 1):
            self.assertEqual(self._step(result, plan_index)["args"]["_id"], "hero")
            self.assertNotIn("idDuplicate", self._step(result, plan_index))

    def test_repeated_points_emit_let_emits_s011(self):
        result = compile_dsl(
            POINTS_HEAD
            + 'let p = noise().pointsEmit(_id: "emit")\n'
            + "noise().blendMode(blendTex: p).write(o0)\n"
            + "noise().blendMode(blendTex: p).write(o1)\n"
            + "render(o0)\n"
        )
        self.assertEqual(
            [(d["code"], d["identifier"], d["message"]) for d in result["diagnostics"]],
            [("S011", "emit", S011_MESSAGE.format("emit"))],
        )

    def test_s011_is_reported_once_per_extra_use_and_per_label(self):
        extra_use = compile_dsl(
            FEEDBACK_HEAD
            + 'let a = noise().feedback(_id: "hero")\n'
            + "noise().blendMode(blendTex: a).write(o0)\n"
            + "noise().blendMode(blendTex: a).write(o1)\n"
            + "noise().blendMode(blendTex: a).write(o2)\n"
            + "render(o0)\n"
        )
        self.assertEqual(
            [d["code"] for d in extra_use["diagnostics"]], ["S011", "S011"]
        )

        both_labels = compile_dsl(
            FEEDBACK_HEAD
            + 'let a = noise().feedback(_id: "hero").refract(_id: "glow")\n'
            + "noise().blendMode(blendTex: a).write(o0)\n"
            + "noise().blendMode(blendTex: a).write(o1)\n"
            + "render(o0)\n"
        )
        self.assertEqual(
            [(d["code"], d["identifier"]) for d in both_labels["diagnostics"]],
            [("S011", "hero"), ("S011", "glow")],
        )


if __name__ == "__main__":
    unittest.main()
