#!/usr/bin/env python3
"""Saved noise label conflicts report at the original token, not the second use.

Regression for S011 on a let-held ``_id``: a copy (``let b = a``) is still the
same saved surface, so using ``a()`` and ``b()`` shares one label.  The
diagnostic must point at the ``_id`` literal where it was written (the engine
label location), and a lone use must stay clean and keep its declared seed.
The location is pinned for a plain copy, a two-hop copy chain, an id literal
wrapped over several lines, and for three uses of one let (one conflict per
extra use, all at that same token); the conflict also carries the label as
``identifier`` and ``error`` severity.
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

    def test_copy_chain_of_three_names_reports_once_at_original_token(self):
        # a -> b -> d then d() and a(): still one conflict, still line 3 col 20.
        self.assertEqual(
            self.s011(
                LABEL
                + "let b = a\nlet d = b\n"
                + "d().write(o1)\na().write(o0)\nrender(o0)\n"
            ),
            [("S011", {"line": 3, "column": 20})],
        )

    def test_three_uses_report_one_conflict_per_extra_use_at_that_token(self):
        # Two extra uses, both at the authored token -- never at line 4 or 5.
        self.assertEqual(
            self.s011(
                LABEL + 'a().write(o1)\na().write(o2)\na().write(o0)\nrender(o0)\n'
            ),
            [("S011", {"line": 3, "column": 20}), ("S011", {"line": 3, "column": 20})],
        )

    def test_id_literal_wrapped_over_lines_reports_its_own_line(self):
        # The _id sits on line 5 here, so the diagnostic follows the token
        # rather than the statement or the let name on line 3.
        self.assertEqual(
            self.s011(
                'let a = noise(\n  octaves: 3,\n  _id: "k")\n'
                + "a().write(o1)\na().write(o0)\nrender(o0)\n"
            ),
            [("S011", {"line": 5, "column": 8})],
        )

    def test_conflict_diagnostic_carries_label_identifier_and_error_severity(self):
        result = compile(
            SEARCH
            + LABEL
            + 'let b = a\nb().write(o1)\na().write(o0)\nrender(o0)\n'
        )
        diag = result["diagnostics"][0]
        self.assertEqual(diag["code"], "S011")
        self.assertEqual(diag["identifier"], "k")
        self.assertEqual(diag["severity"], "error")
        self.assertIn('_id: "k"', diag["message"])
        self.assertIn("used more than once", diag["message"])

    def test_single_use_through_a_copy_keeps_label_and_seed(self):
        result = compile(SEARCH + LABEL + "let b = a\nb().write(o0)\nrender(o0)\n")
        self.assertEqual(result["diagnostics"], [])
        step = result["plans"][0]["chain"][0]
        self.assertEqual(step["args"]["_id"], "k")
        self.assertEqual(step["args"]["seed"], 28)

    def test_single_use_of_saved_label_is_clean(self):
        result = compile(SEARCH + LABEL + "a().write(o0)\nrender(o0)\n")
        self.assertEqual(result["diagnostics"], [])
        step = result["plans"][0]["chain"][0]
        self.assertEqual(step["args"]["_id"], "k")
        self.assertEqual(step["args"]["seed"], 28)


if __name__ == "__main__":
    unittest.main()
