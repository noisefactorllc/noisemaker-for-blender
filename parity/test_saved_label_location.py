#!/usr/bin/env python3
"""Saved noise label conflicts report at the original token, not the second use.

Regression for S011 on a let-held ``_id``: a copy (``let b = a``) is still the
same saved surface, so using ``a()`` and ``b()`` shares one label.  The
diagnostic must point at the ``_id`` literal where it was written (the engine
label location), and a lone use must stay clean and keep its declared seed.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile  # noqa: E402

SEARCH = "search synth\nseed 7\n"
LABEL = 'let a = noise(_id: "k")\n'


class SavedLabelLocationTests(unittest.TestCase):
    def s011(self, body):
        result = compile(SEARCH + body)
        return [(d["code"], d["location"]) for d in result["diagnostics"]]

    def test_copy_and_original_report_one_conflict_at_original_token(self):
        # a() then b(): every conflict points at the "k" token on line 3, col 20.
        self.assertEqual(
            self.s011(LABEL + 'let b = a\na().write(o1)\nb().write(o0)\nrender(o0)\n'),
            [("S011", {"line": 3, "column": 20})],
        )

    def test_direct_reuse_reports_same_location_as_copy(self):
        copied = self.s011(LABEL + 'let b = a\na().write(o1)\nb().write(o0)\nrender(o0)\n')
        direct = self.s011(LABEL + 'a().write(o1)\na().write(o0)\nrender(o0)\n')
        self.assertEqual(copied, direct)
        self.assertEqual([loc for _, loc in copied], [{"line": 3, "column": 20}])

    def test_single_use_of_saved_label_is_clean(self):
        result = compile(SEARCH + LABEL + "a().write(o0)\nrender(o0)\n")
        self.assertEqual(result["diagnostics"], [])
        step = result["plans"][0]["chain"][0]
        self.assertEqual(step["args"]["_id"], "k")
        self.assertEqual(step["args"]["seed"], 28)


if __name__ == "__main__":
    unittest.main()
