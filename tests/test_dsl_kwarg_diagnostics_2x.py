"""Keyword/positional argument diagnostics in the Blender 2.x DSL tier.

Reference contract (``reference/01-dsl-frontend.md`` §4.2 step 4, rule 13) has
two strictly separate modes: a call is either all-keyword or all-positional, and
a positional in keyword mode (or a keyword in positional mode) throws
``"Cannot mix positional and keyword arguments ..."``.  ``reference/02-validator.md``
§6.14 then sweeps every keyword not consumed by the spec into
``S001 "Unknown argument '<key>'"`` pinned to the value node's location, and
builds ``kwargs`` as a plain JS object, so a repeated key silently overwrites
(last wins, no diagnostic).

This port deliberately relaxes the first rule (GAP-034 #37, see
``parity/test_mixed_arguments.py``): mixed calls are accepted and each keyword
claims its own slot while the remaining positionals fill the still-free slots in
spec order.  The guarantees pinned here are the ones that relaxation must not
disturb:

  * a positional after a keyword is *bound*, not dropped, and an unknown keyword
    is still reported as ``S001`` at its own line/column;
  * a duplicated keyword never produces a second diagnostic and resolves to the
    last value, exactly like the reference object overwrite;
  * an unknown parameter name produces ``S001`` with the canonical message shape
    and an accurate location, including in a multi-line call;
  * valid mixed calls stay diagnostic-free and bind exactly the intended
    parameters.

Stdlib ``unittest`` only; no Blender, no GL, no reference harness.
"""
import json
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "blender"))

from noisemaker_blender.compiler import compile as compile_dsl  # noqa: E402
from noisemaker_blender.compiler.lexer import lex                # noqa: E402
from noisemaker_blender.compiler.parser import parse             # noqa: E402


def run(call, namespaces="synth"):
    source = "search %s\n%s.write(o0)\nrender(o0)\n" % (namespaces, call)
    result = compile_dsl(source)
    step = result["plans"][0]["chain"][0]
    return step, result.get("diagnostics", [])


def codes(diags):
    return [d["code"] for d in diags]


class PositionalAfterKeywordTests(unittest.TestCase):
    """Reference: throws "Cannot mix ...". Port: binds it (documented relaxation)."""

    def test_positional_after_keyword_is_bound_not_dropped(self):
        step, diags = run("noise(scale: 2, 4)")
        # 'scale' is not a noise() parameter, so its S001 survives; the
        # positional still fills the first free slot (type) instead of vanishing.
        self.assertEqual(["S001"], codes(diags))
        self.assertEqual(4, step["args"]["type"])

    def test_keyword_first_mixed_call_matches_keyword_last_form(self):
        after, after_diags = run("solid(alpha: 0.5, #ff0000)")
        before, before_diags = run("solid(#ff0000, alpha: 0.5)")
        self.assertEqual([], after_diags)
        self.assertEqual([], before_diags)
        self.assertEqual([1, 0, 0, 1], after["args"]["color"])
        self.assertEqual(0.5, after["args"]["alpha"])
        self.assertEqual(before["args"], after["args"])

    def test_keyword_claimed_slot_shifts_the_positionals(self):
        step, diags = run("noise(simplex, octaves: 3, 45)")
        self.assertEqual([], diags)
        self.assertEqual(3, step["args"]["octaves"])
        self.assertEqual(45, step["args"]["scaleX"])  # not octaves
        self.assertEqual(10, step["args"]["type"])

    def test_excess_positionals_still_report_s009(self):
        step, diags = run("solid(alpha: 0.5, #00ff00, #0000ff)")
        self.assertEqual(["S009"], codes(diags))
        self.assertIn("Too many positional arguments for solid()", diags[0]["message"])
        self.assertEqual({"line": 2, "column": 28}, diags[0]["location"])


class DuplicateKeywordTests(unittest.TestCase):
    """Reference builds kwargs in an object: last assignment wins, no diagnostic."""

    def test_parser_keeps_only_the_last_value(self):
        ast = parse(lex("search synth\nsolid(color: #ff0000, color: #00ff00).write(o0)\n"))
        call = ast["plans"][0]["chain"][0]
        self.assertEqual(["color"], sorted(call["kwargs"]))
        self.assertEqual("Color", call["kwargs"]["color"]["type"])

    def test_duplicate_known_parameter_is_silent_and_last_wins(self):
        step, diags = run("solid(color: #ff0000, color: #00ff00, alpha: 0.5)")
        self.assertEqual([], diags)
        self.assertEqual([0, 1, 0, 1], step["args"]["color"])
        self.assertEqual(0.5, step["args"]["alpha"])

    def test_duplicate_unknown_parameter_yields_exactly_one_diagnostic(self):
        step, diags = run("noise(scale: 2, scale: 3)")
        self.assertEqual(["S001"], codes(diags))
        self.assertEqual("Unknown argument 'scale' for noise()", diags[0]["message"])
        # Location is the surviving (last) value node, matching the object
        # overwrite the reference performs.
        self.assertEqual({"line": 2, "column": 24}, diags[0]["location"])

    def test_duplicate_is_stable_across_recompiles(self):
        first = [d["message"] for d in run("noise(scale: 2, scale: 3)")[1]]
        second = [d["message"] for d in run("noise(scale: 2, scale: 3)")[1]]
        self.assertEqual(first, second)


class UnknownParameterTests(unittest.TestCase):
    def test_unknown_keyword_is_s001_with_location(self):
        step, diags = run("noise(scal: 2)")
        self.assertEqual(["S001"], codes(diags))
        self.assertEqual("Unknown argument 'scal' for noise()", diags[0]["message"])
        self.assertEqual({"line": 2, "column": 13}, diags[0]["location"])
        self.assertEqual("error", diags[0]["severity"])

    def test_unknown_keyword_does_not_bind_or_shift_known_slots(self):
        step, diags = run("noise(simplex, scal: 2)")
        self.assertEqual(["S001"], codes(diags))
        self.assertEqual(10, step["args"]["type"])
        self.assertEqual(2, step["args"]["octaves"])

    def test_unknown_keyword_location_tracks_multiline_calls(self):
        _, diags = run("noise(\n  scal: 2,\n)")
        self.assertEqual(["S001"], codes(diags))
        self.assertEqual({"line": 3, "column": 9}, diags[0]["location"])

    def test_diagnostic_is_json_serialisable(self):
        _, diags = run("noise(scal: 2)")
        self.assertIn("Unknown argument", json.dumps(diags))


class ValidMixedBindingTests(unittest.TestCase):
    def test_positional_then_keyword_binds_exactly(self):
        step, diags = run("noise(simplex, octaves: 3, 45)")
        self.assertEqual([], diags)
        self.assertEqual(3, step["args"]["octaves"])
        self.assertEqual(45, step["args"]["scaleX"])
        pure, pure_diags = run("noise(simplex, 3, 45)")
        self.assertEqual([], pure_diags)
        self.assertEqual(pure["args"], step["args"])

    def test_mixed_matches_all_keyword_form(self):
        mixed, mixed_diags = run("noise(simplex, octaves: 3, scaleX: 45)")
        named, named_diags = run("noise(type: simplex, octaves: 3, scaleX: 45)")
        self.assertEqual([], mixed_diags)
        self.assertEqual([], named_diags)
        self.assertEqual(named["args"], mixed["args"])

    def test_trailing_comma_mixed_call_is_accepted(self):
        step, diags = run("noise(simplex, octaves: 3, 45,)")
        self.assertEqual([], diags)
        self.assertEqual(3, step["args"]["octaves"])
        self.assertEqual(45, step["args"]["scaleX"])


if __name__ == "__main__":
    unittest.main()
