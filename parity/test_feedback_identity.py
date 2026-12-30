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
_OTHER_KEY = "id_other@filter.feedback"
_OTHER_HISTORY = "id_other@filter.feedback__selfTex"

_BEFORE = 'search synth, filter\nnoise().feedback(_id: "hero").write(o0)\nrender(o0)\n'
# Two separately identified feedback passes in one program.
_SPLIT = (
    'search synth, filter\n'
    'noise().feedback(_id: "hero").write(o0)\n'
    'noise().feedback(_id: "other").write(o1)\n'
    'render(o0)\n'
)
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

    def test_separately_labelled_passes_keep_paired_and_distinct_history(self):
        compiled, expanded = self._expand(_SPLIT)
        self.assertEqual(len(compiled["plans"]), 2)

        # Two identities, two state surfaces, two plans -- no sharing.
        self.assertEqual(sorted(expanded["elementKeys"]), ["hero", "other"])
        self.assertEqual(sorted(expanded["textureSpecs"]),
                         sorted([_HERO_HISTORY, _OTHER_HISTORY]))
        self.assertEqual(
            [step["args"]["_id"] for plan in compiled["plans"]
             for step in plan["chain"] if "_id" in (step.get("args") or {})],
            ["hero", "other"])
        self.assertEqual([plan["states"] for plan in compiled["plans"]], [[], []])

        passes = expanded["passes"]
        pairs = {}
        for identity, key, history in (("hero", _HERO_KEY, _HERO_HISTORY),
                                       ("other", _OTHER_KEY, _OTHER_HISTORY)):
            entry = expanded["elementKeys"][identity]
            self.assertEqual(entry["key"], key)
            self.assertEqual(entry["state"], {"_selfTex": history})

            readers = [p for p in passes
                       if (p.get("inputs") or {}).get("selfTex") == history]
            writers = [p for p in passes
                       if (p.get("outputs") or {}).get("fragColor") == history]
            # Exactly one read and one writeback per identity, and they pair up.
            self.assertEqual(len(readers), 1)
            self.assertEqual(len(writers), 1)
            read_pass, write_pass = readers[0], writers[0]
            self.assertIsNot(read_pass, write_pass)
            self.assertEqual(read_pass.get("effectFunc"), "feedback")
            self.assertEqual(write_pass.get("effectFunc"), "feedback")
            self.assertEqual(write_pass["outputs"], {"fragColor": history})
            self.assertEqual(write_pass["inputs"],
                             {"inputTex": read_pass["outputs"]["fragColor"]})
            self.assertNotEqual(read_pass["outputs"]["fragColor"], history)
            pairs[identity] = (read_pass, write_pass)

        # The two pairs are distinct and never cross-wired.
        hero_read, hero_write = pairs["hero"]
        other_read, other_write = pairs["other"]
        self.assertNotEqual(_HERO_KEY, _OTHER_KEY)
        self.assertNotEqual(_HERO_HISTORY, _OTHER_HISTORY)
        self.assertIsNot(hero_read, other_read)
        self.assertIsNot(hero_write, other_write)
        self.assertNotEqual(hero_read["outputs"]["fragColor"],
                            other_read["outputs"]["fragColor"])
        self.assertEqual(hero_read["inputs"]["selfTex"], _HERO_HISTORY)
        self.assertEqual(other_read["inputs"]["selfTex"], _OTHER_HISTORY)
        self.assertNotIn(_OTHER_HISTORY, (hero_write.get("inputs") or {}).values())
        self.assertNotIn(_HERO_HISTORY, (other_write.get("inputs") or {}).values())

        # Each identity's frame is blitted once, to its own output.
        o0_writers = [p for p in passes
                      if (p.get("outputs") or {}).get("color") == "global_o0"]
        o1_writers = [p for p in passes
                      if (p.get("outputs") or {}).get("color") == "global_o1"]
        self.assertEqual(len(o0_writers), 1)
        self.assertEqual(len(o1_writers), 1)
        self.assertEqual(o0_writers[0]["inputs"],
                         {"src": hero_read["outputs"]["fragColor"]})
        self.assertEqual(o1_writers[0]["inputs"],
                         {"src": other_read["outputs"]["fragColor"]})
        self.assertNotEqual(o0_writers[0]["inputs"], o1_writers[0]["inputs"])

    def test_duplicate_id_leaves_owner_history_untouched_and_uses_a_local_one(self):
        # A reused _id is S010; the first occurrence keeps the id-keyed history
        # and the duplicate must fall back to a pass-local surface rather than
        # reading or depositing into the owner's buffer.
        compiled = compile_dsl(
            'search synth, filter\n'
            'noise().feedback(_id: "hero").write(o0)\n'
            'noise().feedback(_id: "hero").write(o1)\n'
            'render(o0)\n'
        )
        self.assertEqual([d.get("code") for d in compiled["diagnostics"]], ["S010"])
        # The diagnostic points at the duplicate's own _id: on line 3 of the
        # source, not at the owner's occurrence on line 2.
        self.assertEqual([d.get("location") for d in compiled["diagnostics"]],
                         [{"line": 3, "column": 23}])
        expanded = expand(compiled)
        self.assertEqual(expanded["errors"], [])

        self.assertEqual(list(expanded["elementKeys"]), ["hero"])
        self.assertEqual(expanded["elementKeys"]["hero"]["state"],
                         {"_selfTex": _HERO_HISTORY})

        owner_readers = [p for p in expanded["passes"]
                         if (p.get("inputs") or {}).get("selfTex") == _HERO_HISTORY]
        owner_writers = [p for p in expanded["passes"]
                         if (p.get("outputs") or {}).get("fragColor") == _HERO_HISTORY]
        self.assertEqual((len(owner_readers), len(owner_writers)), (1, 1))

        other_feedback = [p for p in expanded["passes"]
                          if p.get("effectFunc") == "feedback" and p not in owner_readers
                          and p not in owner_writers]
        self.assertEqual(len(other_feedback), 2)
        dup_read, dup_write = other_feedback
        local = dup_read["inputs"]["selfTex"]
        # One local history, self-consistent, and never the owner's.
        self.assertNotEqual(local, _HERO_HISTORY)
        self.assertIn(local, expanded["textureSpecs"])
        self.assertEqual(dup_write["outputs"], {"fragColor": local})
        self.assertNotIn(local, expanded["elementKeys"]["hero"]["state"].values())
        for step in (dup_read, dup_write):
            self.assertNotIn(_HERO_HISTORY, (step.get("outputs") or {}).values())
            self.assertNotIn(_HERO_HISTORY, (step.get("inputs") or {}).values())

    def test_each_duplicate_gets_its_own_local_history_and_its_own_diagnostic(self):
        # Three elements claim "hero": the first keeps the id-keyed surface, and
        # both later ones fall back to *distinct* local surfaces, each reported
        # at its own _id: site.
        compiled = compile_dsl(
            'search synth, filter\n'
            'noise().feedback(_id: "hero").write(o0)\n'
            'noise().feedback(_id: "hero").write(o1)\n'
            'noise().feedback(_id: "hero").write(o2)\n'
            'render(o0)\n'
        )
        duplicates = compiled["diagnostics"]
        self.assertEqual([d.get("code") for d in duplicates], ["S010", "S010"])
        self.assertEqual([d.get("location") for d in duplicates],
                         [{"line": 3, "column": 23}, {"line": 4, "column": 23}])

        expanded = expand(compiled)
        self.assertEqual(expanded["errors"], [])
        self.assertEqual(list(expanded["elementKeys"]), ["hero"])
        self.assertEqual(expanded["elementKeys"]["hero"]["state"],
                         {"_selfTex": _HERO_HISTORY})

        owner_readers = [p for p in expanded["passes"]
                         if (p.get("inputs") or {}).get("selfTex") == _HERO_HISTORY]
        owner_writers = [p for p in expanded["passes"]
                         if (p.get("outputs") or {}).get("fragColor") == _HERO_HISTORY]
        self.assertEqual((len(owner_readers), len(owner_writers)), (1, 1))

        # Every other feedback pass works on a local surface: two duplicates =>
        # two read/write pairs on two names, neither of them the owner's.
        local_surfaces = sorted(name for name in expanded["textureSpecs"]
                                if name != _HERO_HISTORY)
        self.assertEqual(len(local_surfaces), 2)
        for local in local_surfaces:
            readers = [p for p in expanded["passes"]
                       if (p.get("inputs") or {}).get("selfTex") == local]
            writers = [p for p in expanded["passes"]
                       if (p.get("outputs") or {}).get("fragColor") == local]
            self.assertEqual((len(readers), len(writers)), (1, 1))
            self.assertEqual(writers[0]["inputs"], {"inputTex": readers[0]["outputs"]["fragColor"]})
            self.assertNotIn(local, expanded["elementKeys"]["hero"]["state"].values())

    def test_empty_id_is_rejected_and_falls_back_to_a_node_scoped_history(self):
        # ``_id: ""`` names no element: it is a semantic error (S001) reported at
        # the empty literal, and the step must fall back to node-scoped state --
        # never to an id-keyed surface such as "id_@filter.feedback__selfTex".
        compiled = compile_dsl(
            'search synth, filter\n'
            'noise().feedback(_id: "").write(o0)\n'
            'render(o0)\n'
        )
        self.assertEqual([(d.get("code"), d.get("location"))
                          for d in compiled["diagnostics"]],
                         [("S001", {"line": 2, "column": 23})])

        expanded = expand(compiled)
        self.assertEqual(expanded["errors"], [])
        self.assertEqual(expanded["elementKeys"], {})
        self.assertEqual(sorted(expanded["textureSpecs"]), ["node_1__selfTex"])
        # The history is the node's own, and the pair still self-consistently
        # reads and writes that one name.
        readers = [p for p in expanded["passes"]
                   if (p.get("inputs") or {}).get("selfTex")]
        self.assertEqual(len(readers), 1)
        history = readers[0]["inputs"]["selfTex"]
        self.assertIn("node_", history)
        self.assertNotIn("@", history)
        writers = [p for p in expanded["passes"]
                   if (p.get("outputs") or {}).get("fragColor") == history]
        self.assertEqual(len(writers), 1)
        self.assertEqual(writers[0]["inputs"], {"inputTex": readers[0]["outputs"]["fragColor"]})

    def test_unlabelled_feedback_keeps_a_node_scoped_history_and_no_element(self):
        # Without ``_id:`` there is no element state at all, and two feedback
        # steps in one chain must not share a history surface.
        compiled, expanded = self._expand(
            'search synth, filter\n'
            'noise().feedback().feedback().write(o0)\n'
            'render(o0)\n'
        )
        self.assertEqual(expanded["elementKeys"], {})
        histories = sorted(expanded["textureSpecs"])
        self.assertEqual(len(histories), 2)
        for history in histories:
            self.assertTrue(history.startswith("node_"))
            self.assertNotIn("id_", history)
            readers = [p for p in expanded["passes"]
                       if (p.get("inputs") or {}).get("selfTex") == history]
            writers = [p for p in expanded["passes"]
                       if (p.get("outputs") or {}).get("fragColor") == history]
            self.assertEqual((len(readers), len(writers)), (1, 1))
            self.assertNotEqual(readers[0]["outputs"]["fragColor"], history)
        # Unlabelled steps carry no identity in the compiled plan either.
        self.assertEqual([s for plan in compiled["plans"] for s in plan["chain"]
                          if "_id" in (s.get("args") or {})], [])


if __name__ == "__main__":
    unittest.main()
