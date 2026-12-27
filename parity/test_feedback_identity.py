"""Feedback identity and writeback across an inserted output (2.x).

A step carrying ``_id:`` reads its previous-frame history from a name derived
from that identity (``id_<identity>@<op>__selfTex``), and the effect's writeback
pass must deposit the new frame under the *same* name. That contract must hold
whether the feedback step opens the first chain or follows an extra
``write(o1)``, which inserts another plan and shifts node numbering -- so nothing
here compares physical slot names (``node_N_out``, global surfaces).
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

_HERO_KEY = "id_hero@filter.feedback"
_HERO_HISTORY = "id_hero@filter.feedback__selfTex"

_BEFORE = 'search synth, filter\nnoise().feedback(_id: "hero").write(o0)\nrender(o0)\n'
_AFTER = (
    'search synth, filter\n'
    'noise().write(o1)\n'
    'noise().feedback(_id: "hero").write(o0)\n'
    'render(o0)\n'
)


class FeedbackIdentityTests(unittest.TestCase):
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

    def _history_contract(self, expanded):
        """Return (read pass, writeback pass) for the hero feedback element."""
        self.assertEqual(sorted(expanded["elementKeys"]), ["hero"])
        entry = expanded["elementKeys"]["hero"]
        self.assertEqual(entry["key"], _HERO_KEY)
        self.assertEqual(entry["state"], {"_selfTex": _HERO_HISTORY})

        # The identity history is the only state surface this graph allocates.
        self.assertEqual(sorted(expanded["textureSpecs"]), [_HERO_HISTORY])

        readers = [p for p in expanded["passes"]
                   if (p.get("inputs") or {}).get("selfTex") == _HERO_HISTORY]
        writers = [p for p in expanded["passes"]
                   if (p.get("outputs") or {}).get("fragColor") == _HERO_HISTORY]
        self.assertEqual(len(readers), 1)
        self.assertEqual(len(writers), 1)

        read_pass, write_pass = readers[0], writers[0]
        # Read and writeback are distinct passes of the same element.
        self.assertIsNot(read_pass, write_pass)
        self.assertEqual(read_pass.get("effectFunc"), "feedback")
        self.assertEqual(write_pass.get("effectFunc"), "feedback")
        # The writeback deposits its result under the identity name only.
        self.assertEqual(write_pass["outputs"], {"fragColor": _HERO_HISTORY})
        # ...consuming this element's own fresh frame, never the history itself.
        fresh = read_pass["outputs"]["fragColor"]
        self.assertNotEqual(fresh, _HERO_HISTORY)
        self.assertEqual(write_pass["inputs"], {"inputTex": fresh})
        return read_pass, write_pass

    def test_history_name_is_identical_before_and_after_inserted_output(self):
        _, before = self._expand(_BEFORE)
        _, after = self._expand(_AFTER)
        self.assertEqual(before["renderSurface"], "o0")

        before_read, before_write = self._history_contract(before)
        after_read, after_write = self._history_contract(after)

        # Same identity => same read name, same writeback target, in both
        # graphs, even though the extra write(o1) plan shifts node numbering.
        self.assertEqual(before_read["inputs"]["selfTex"],
                         after_read["inputs"]["selfTex"])
        self.assertEqual(before_write["outputs"], after_write["outputs"])
        self.assertEqual(sorted(before["textureSpecs"]), sorted(after["textureSpecs"]))
        self.assertEqual(before["elementKeys"], after["elementKeys"])

        # Identity, not a node/slot index.
        self.assertNotIn("node_", _HERO_HISTORY)

    def test_inserted_output_plan_is_separate_and_does_not_own_history(self):
        compiled, expanded = self._expand(_AFTER)
        self.assertGreaterEqual(len(compiled["plans"]), 2)

        # The inserted plan writes o1 and carries no identified step.
        first = compiled["plans"][0]
        self.assertEqual(first["write"]["name"], "o1")
        self.assertEqual([s for s in first["chain"]
                          if "_id" in (s.get("args") or {})], [])
        self.assertEqual(first["states"], [])

        hero_plans = [pl for pl in compiled["plans"]
                      if any("_id" in (s.get("args") or {}) for s in pl["chain"])]
        self.assertEqual(len(hero_plans), 1)
        hero_plan = hero_plans[0]
        self.assertEqual(hero_plan["write"]["name"], "o0")

        # The hero read/writeback pair still exists and the inserted o1 branch
        # neither feeds nor renames the history surface.
        read_pass, write_pass = self._history_contract(expanded)
        self.assertEqual(write_pass["inputs"], {"inputTex": read_pass["outputs"]["fragColor"]})
        self.assertNotIn("global_o1", (read_pass.get("inputs") or {}).values())
        o1_writers = [p for p in expanded["passes"]
                      if (p.get("outputs") or {}).get("color") == "global_o1"]
        self.assertEqual(len(o1_writers), 1)
        self.assertNotIn("selfTex", o1_writers[0].get("inputs") or {})
        self.assertNotIn(_HERO_HISTORY, (o1_writers[0].get("outputs") or {}).values())


if __name__ == "__main__":
    unittest.main()
