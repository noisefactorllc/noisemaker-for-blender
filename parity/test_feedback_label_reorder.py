"""A labelled feedback step keeps its history key across a reorder (2.x).

``feedback(_id: "hero")`` reads and writes its previous-frame history under a
name derived from the identity (``id_hero@filter.feedback__selfTex``), while an
unlabelled ``feedback()`` derives that name from the node index
(``node_N__selfTex``). Inserting a step ahead of the feedback -- a ``blur()`` in
the same chain, or an extra ``noise().write(o1)`` plan ahead of the chain --
shifts node numbering. The identity key must stay pinned to the label; the
unlabelled key is expected to move with the index, and two labels stay
independent of each other and of the shifted index.

Nothing here compares physical slot names (``node_N_out``), which are index
based and expected to move.

Runs against the shipped compiler in ``blender/noisemaker_blender``.
"""

from __future__ import annotations

import os
import sys
import unittest

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_BLENDER_DIR = os.path.join(_REPO, "blender")
if _BLENDER_DIR not in sys.path:
    sys.path.insert(0, _BLENDER_DIR)

from noisemaker_blender.compiler import ops, registry  # noqa: E402
from noisemaker_blender.compiler.compile import compile as compile_dsl  # noqa: E402
from noisemaker_blender.compiler.expander import expand  # noqa: E402

_HEADER = "search synth, filter\n"

_HERO_KEY = "id_hero@filter.feedback"
_HERO_HISTORY = "id_hero@filter.feedback__selfTex"
_OTHER_KEY = "id_other@filter.feedback"
_OTHER_HISTORY = "id_other@filter.feedback__selfTex"

# The labelled feedback step, alone and with a reorder ahead of it.
_HERO = _HEADER + 'noise().feedback(_id: "hero").write(o0)\nrender(o0)\n'
_HERO_AFTER_BLUR = _HEADER + 'noise().blur().feedback(_id: "hero").write(o0)\nrender(o0)\n'
_HERO_AFTER_OUTPUT = _HEADER + (
    'noise().write(o1)\nnoise().feedback(_id: "hero").write(o0)\nrender(o0)\n'
)
_HERO_AFTER_BLUR_AND_OUTPUT = _HEADER + (
    'noise().write(o1)\nnoise().blur().feedback(_id: "hero").write(o0)\nrender(o0)\n'
)

# The unlabelled feedback step, the control for the same reorder.
_PLAIN = _HEADER + "noise().feedback().write(o0)\nrender(o0)\n"
_PLAIN_AFTER_BLUR = _HEADER + "noise().blur().feedback().write(o0)\nrender(o0)\n"
_PLAIN_AFTER_OUTPUT = _HEADER + (
    "noise().write(o1)\nnoise().feedback().write(o0)\nrender(o0)\n"
)

# Two labels, with both kinds of reorder ahead of the first one.
_TWO_LABELS = _HEADER + (
    'noise().write(o1)\n'
    'noise().blur().feedback(_id: "hero").write(o0)\n'
    'noise().feedback(_id: "other").write(o2)\n'
    'render(o0)\n'
)


class LabelledFeedbackReorderTests(unittest.TestCase):
    def setUp(self):
        registry.load(force=True)
        ops.rebuild()

    def tearDown(self):
        registry.load(force=True)
        ops.rebuild()

    def _expand(self, source):
        compiled = compile_dsl(source)
        self.assertEqual(compiled["diagnostics"], [])
        expanded = expand(compiled)
        self.assertEqual(expanded["errors"], [])
        return compiled, expanded

    def _history_surfaces(self, expanded):
        return sorted(name for name in expanded["textureSpecs"]
                      if name.endswith("__selfTex"))

    def _pair(self, expanded, history):
        """Return (read pass, writeback pass) for one feedback history surface."""
        readers = [p for p in expanded["passes"]
                   if (p.get("inputs") or {}).get("selfTex") == history]
        writers = [p for p in expanded["passes"]
                   if (p.get("outputs") or {}).get("fragColor") == history]
        self.assertEqual(len(readers), 1, history)
        self.assertEqual(len(writers), 1, history)
        read_pass, write_pass = readers[0], writers[0]
        # Read and writeback are distinct passes of the same element.
        self.assertIsNot(read_pass, write_pass)
        self.assertEqual(read_pass.get("effectFunc"), "feedback")
        self.assertEqual(write_pass.get("effectFunc"), "feedback")
        # The writeback deposits its frame under the history name only, and it
        # consumes this element's own fresh frame rather than the history.
        fresh = read_pass["outputs"]["fragColor"]
        self.assertNotEqual(fresh, history)
        self.assertEqual(write_pass["inputs"], {"inputTex": fresh})
        return read_pass, write_pass

    def test_labelled_key_survives_inserted_blur_and_inserted_output(self):
        _, base = self._expand(_HERO)
        self.assertEqual(sorted(base["elementKeys"]), ["hero"])
        base_read, base_write = self._pair(base, _HERO_HISTORY)
        self.assertEqual(base_write["outputs"], {"fragColor": _HERO_HISTORY})

        for source in (_HERO_AFTER_BLUR, _HERO_AFTER_OUTPUT,
                       _HERO_AFTER_BLUR_AND_OUTPUT):
            with self.subTest(source=source):
                _, shifted = self._expand(source)

                # One label, one history surface, under the identity name.
                self.assertEqual(sorted(shifted["elementKeys"]), ["hero"])
                entry = shifted["elementKeys"]["hero"]
                self.assertEqual(entry["key"], _HERO_KEY)
                self.assertEqual(entry["state"], {"_selfTex": _HERO_HISTORY})
                self.assertEqual(self._history_surfaces(shifted), [_HERO_HISTORY])

                # The history name is identity based, never index based.
                self.assertNotIn("node_", _HERO_HISTORY)
                index_surfaces = [name for name in shifted["textureSpecs"]
                                  if name.startswith("node_")]
                self.assertNotIn(_HERO_HISTORY, index_surfaces)

                # The read/writeback pair is pinned to the same surface as the
                # unreordered program.
                read_pass, write_pass = self._pair(shifted, _HERO_HISTORY)
                self.assertEqual(read_pass["inputs"]["selfTex"],
                                 base_read["inputs"]["selfTex"])
                self.assertEqual(write_pass["outputs"], base_write["outputs"])

    def test_unlabelled_key_tracks_node_index_and_never_takes_the_label(self):
        _, base = self._expand(_PLAIN)
        _, after_blur = self._expand(_PLAIN_AFTER_BLUR)
        _, after_output = self._expand(_PLAIN_AFTER_OUTPUT)

        # Without a label no identity key is minted at all.
        self.assertEqual(base["elementKeys"], {})
        self.assertEqual(after_blur["elementKeys"], {})
        self.assertEqual(after_output["elementKeys"], {})

        # The unlabelled history name follows the node index, so a reorder
        # moves it -- and by however many nodes the reorder inserted: one for
        # an in-chain blur(), two for an extra noise().write(o1) plan.
        self.assertEqual(self._history_surfaces(base), ["node_1__selfTex"])
        self.assertEqual(self._history_surfaces(after_blur), ["node_2__selfTex"])
        self.assertEqual(self._history_surfaces(after_output),
                         ["node_3__selfTex"])

        # The shift is real: the old index name is gone, not duplicated.
        self.assertNotEqual(self._history_surfaces(base),
                            self._history_surfaces(after_blur))
        self.assertNotEqual(self._history_surfaces(after_blur),
                            self._history_surfaces(after_output))
        self.assertNotIn("node_1__selfTex", after_blur["textureSpecs"])
        self.assertNotIn("node_1__selfTex", after_output["textureSpecs"])

        # Both ends of the unlabelled pair still land on the moved name.
        self._pair(base, "node_1__selfTex")
        self._pair(after_blur, "node_2__selfTex")
        self._pair(after_output, "node_3__selfTex")

        # A label is not an index: the two naming schemes never collide.
        self.assertNotIn(_HERO_HISTORY, base["textureSpecs"])
        self.assertNotIn(_HERO_HISTORY, after_blur["textureSpecs"])

    def test_second_label_stays_independent_through_the_reorder(self):
        compiled, expanded = self._expand(_TWO_LABELS)

        # The reorder really inserted a plan ahead of the labelled chains.
        self.assertEqual([plan["write"]["name"] for plan in compiled["plans"]],
                         ["o1", "o0", "o2"])

        self.assertEqual(sorted(expanded["elementKeys"]), ["hero", "other"])
        self.assertEqual(expanded["elementKeys"]["hero"]["key"], _HERO_KEY)
        self.assertEqual(expanded["elementKeys"]["other"]["key"], _OTHER_KEY)
        self.assertEqual(expanded["elementKeys"]["hero"]["state"],
                         {"_selfTex": _HERO_HISTORY})
        self.assertEqual(expanded["elementKeys"]["other"]["state"],
                         {"_selfTex": _OTHER_HISTORY})

        # Exactly one surface per label; the second label is not dragged onto
        # the first label's key by the shifted indexes.
        self.assertEqual(self._history_surfaces(expanded),
                         [_HERO_HISTORY, _OTHER_HISTORY])
        self.assertNotEqual(_HERO_KEY, _OTHER_KEY)
        self.assertNotEqual(_HERO_HISTORY, _OTHER_HISTORY)

        hero_read, hero_write = self._pair(expanded, _HERO_HISTORY)
        other_read, other_write = self._pair(expanded, _OTHER_HISTORY)
        self.assertIsNot(hero_read, other_read)
        self.assertIsNot(hero_write, other_write)
        self.assertNotEqual(hero_read["outputs"]["fragColor"],
                            other_read["outputs"]["fragColor"])
        self.assertNotIn(_OTHER_HISTORY, (hero_write.get("inputs") or {}).values())
        self.assertNotIn(_HERO_HISTORY, (other_write.get("inputs") or {}).values())

        # Each label's fresh frame is blitted once, to its own output.
        o0_writers = [p for p in expanded["passes"]
                      if (p.get("outputs") or {}).get("color") == "global_o0"]
        o2_writers = [p for p in expanded["passes"]
                      if (p.get("outputs") or {}).get("color") == "global_o2"]
        self.assertEqual(len(o0_writers), 1)
        self.assertEqual(len(o2_writers), 1)
        self.assertEqual(o0_writers[0]["inputs"],
                         {"src": hero_read["outputs"]["fragColor"]})
        self.assertEqual(o2_writers[0]["inputs"],
                         {"src": other_read["outputs"]["fragColor"]})


if __name__ == "__main__":
    unittest.main()
