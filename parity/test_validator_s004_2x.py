#!/usr/bin/env python3
"""Validator S004: ``let x = null`` / ``let x = undefined`` on the 2.x port.

Pinned reference: ``reference/02-validator.md`` sec. 3, variable processing step
3: if the substituted value is ``null`` or an ``Ident`` named ``null`` /
``undefined``, push S004 and **continue** without binding the name.  The
diagnostic is pushed on the ``VarAssign`` node, which the parser builds as
``{type, name, expr}`` (``reference/01-dsl-frontend.md``: "Return
``{type:'VarAssign', name, expr}``", and the node list spells out
``{type:'VarAssign', name:string, expr:ExprNode, leadingComments?:string[]}`` —
no ``loc``).  ``pushDiag`` only adds ``location`` when its node has ``loc``
(sec. 7), so a faithful port reports S004 with the enriched message, severity
``error`` and identifier, and **no** location.  That absence is asserted as a
positive parity fact, next to a sibling diagnostic from the same compile that
*is* located, so a blanket loss of positions cannot pass.

The "continue" half of step 3 is observable too: reading the failed name later
resolves to an unbound identifier, which the port reports at the read's own
position.  That is the mutation-sensitive part of the suite — a port that binds
``null`` anyway silences the read diagnostic.

Stdlib only; no pytest, no Blender imports, no NM_REFERENCE_ROOT.
"""

import sys
import unittest
from pathlib import Path

PARITY = Path(__file__).resolve().parent
REPO = PARITY.parent
sys.path.insert(0, str(REPO / "blender"))

from noisemaker_blender.compiler import compile as compile_source  # noqa: E402

SEARCH = "search synth\n"
MESSAGE = "Cannot assign null or undefined: 'x'"
# Table row from reference/02-validator.md sec. 7 (semantic, error).
TABLE_ROW = "| S004 | semantic | error    | Cannot assign null or undefined"
# Node shape from reference/01-dsl-frontend.md; VarAssign carries no `loc`.
VARDECL_SHAPE = "{type:'VarAssign', name:string, expr:ExprNode"


def top_level(value, read=None):
    tail = "noise(seed).write(o0)\n" if read is None else "noise(%s).write(o0)\n" % read
    return "%slet x = %s\n%srender(o0)\n" % (SEARCH, value, tail)


def in_part(value, read=None):
    tail = "  noise(seed).write(o0)\n" if read is None else "  noise(%s).write(o0)\n" % read
    return "%spart main {\n  let x = %s\n%s}\nuse(main)\nrender(o0)\n" % (
        SEARCH,
        value,
        tail,
    )


def diagnostics(case, source):
    try:
        return compile_source(source).get("diagnostics") or []
    except Exception as error:  # noqa: BLE001 - surface as a test failure
        case.fail("compile raised %s: %s" % (type(error).__name__, error))


def s004(entries):
    return [d for d in entries if d.get("code") == "S004"]


def pos(source, needle):
    """1-based {line, column} of the single occurrence of ``needle``."""
    hits = []
    for number, line in enumerate(source.split("\n"), 1):
        start = line.find(needle)
        while start >= 0:
            hits.append({"line": number, "column": start + 1})
            start = line.find(needle, start + len(needle))
    if len(hits) != 1:
        raise AssertionError("needle %r hit %d times in %r" % (needle, len(hits), source))
    return hits[0]


class ReferenceAnchorTest(unittest.TestCase):
    """Guard the pinned facts the assertions below lean on."""

    def test_reference_table_row(self):
        text = (REPO / "reference" / "02-validator.md").read_text(encoding="utf-8")
        self.assertEqual(text.count(TABLE_ROW), 1, "pinned S004 row changed")

    def test_reference_vardecl_has_no_loc(self):
        text = (REPO / "reference" / "01-dsl-frontend.md").read_text(encoding="utf-8")
        self.assertEqual(text.count(VARDECL_SHAPE), 1, "pinned VarAssign shape changed")


class S004LetNullUndefinedTest(unittest.TestCase):
    def assertUnboundS004(self, source):
        entries = diagnostics(self, source)
        found = s004(entries)
        self.assertEqual(len(found), 1, entries)
        diag = found[0]
        self.assertEqual(diag.get("message"), MESSAGE)
        self.assertEqual(diag.get("severity"), "error")
        self.assertEqual(diag.get("identifier"), "x")
        # VarAssign has no `loc` in the pinned grammar, so no location key.
        self.assertNotIn("location", diag)
        # `continue`: the failing binding is not bound, so the later read of
        # `x` is reported at the read itself ("x)" below), not at the let.
        later = [d for d in entries if d.get("code") != "S004"]
        self.assertEqual(len(later), 1, entries)
        self.assertEqual(later[0].get("identifier"), "x")
        self.assertEqual(later[0].get("location"), pos(source, "x)"))

    def test_top_level_null(self):
        self.assertUnboundS004(top_level("null", read="x"))

    def test_top_level_undefined(self):
        self.assertUnboundS004(top_level("undefined", read="x"))

    def test_part_null(self):
        self.assertUnboundS004(in_part("null", read="x"))

    def test_part_undefined(self):
        self.assertUnboundS004(in_part("undefined", read="x"))

    def test_clean_top_level_let_is_quiet(self):
        self.assertEqual(diagnostics(self, top_level("1")), [])

    def test_clean_part_let_is_quiet(self):
        self.assertEqual(diagnostics(self, in_part("1")), [])

    def test_sibling_diagnostics_stay_located(self):
        """S004 is unlocated by node shape, not because positions were lost."""
        source = "%slet x = null\nperlin(octaves: 99, seed).write(o0)\nrender(o0)\n" % SEARCH
        entries = diagnostics(self, source)
        found = s004(entries)
        self.assertEqual(len(found), 1, entries)
        self.assertNotIn("location", found[0])
        others = [d for d in entries if d.get("code") != "S004"]
        self.assertEqual(len(others), 1, entries)
        self.assertEqual(others[0].get("location"), pos(source, "99"))
        self.assertEqual(others[0].get("severity"), "warning")


if __name__ == "__main__":
    unittest.main()
