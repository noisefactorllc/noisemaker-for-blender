"""Surface target validation at the expander/compiler boundary (2.x).

A ``write``/``render`` target must be a concrete surface name: ``o0``..``o7``,
a named surface (``mesh0``, ``vol1``, ``geo0``, ...), or the state surfaces the
validator allows. Malformed targets -- non-strings, empty strings, descriptors
without a ``name``, or reserved words such as ``feedback``/``read``/``write``/
``output`` -- must never be silently converted into a global/feedback surface
that the backend would then bind, and must never raise an uncaught crash out of
``expand()``.

Reference: reference/03-expander.md sections 4.11, 4.12 and 5.3 (``plan.write``
is a bare string or a ``{name, kind}`` descriptor; ``prefix`` is ``feedback``
only for ``kind === 'feedback'``).
"""

from __future__ import annotations

import os
import sys
import unittest

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_BLENDER_DIR = os.path.join(_REPO, "blender")
if _BLENDER_DIR not in sys.path:
    sys.path.insert(0, _BLENDER_DIR)

from noisemaker_blender.compiler.compile import compile as compile_dsl  # noqa: E402
from noisemaker_blender.compiler.expander import expand  # noqa: E402

_RESERVED = ("feedback", "read", "write", "output", "selfTex", "inputTex")


def _chain_result(write, render=None, step_args=None):
    """A minimal compilationResult: read a surface, then one noise step."""
    return {
        "plans": [
            {
                "type": "Chain",
                "chain": [
                    {
                        "op": "_read",
                        "args": {"tex": {"kind": "output", "name": "o0"}},
                        "from": None,
                        "temp": 0,
                        "builtin": True,
                    },
                    {"op": "noise", "args": step_args or {}, "from": 0, "temp": 1},
                ],
                "write": write,
            }
        ],
        "render": render,
        "diagnostics": [],
    }


def _written_surfaces(expanded):
    """Every texture a pass writes, plus every texture a blit reads from."""
    out = []
    for p in expanded["passes"]:
        outputs = p.get("outputs") or {}
        out.extend(v for v in outputs.values() if isinstance(v, str))
    return out


class ExpanderTargetValidationTests(unittest.TestCase):
    def _expand(self, source):
        compiled = compile_dsl(source)
        self.assertEqual(compiled["diagnostics"], [])
        return expand(compiled)

    # -- valid targets stay intact ------------------------------------------
    def test_valid_render_targets_are_untouched(self):
        for n in range(8):
            with self.subTest(surface="o%d" % n):
                src = "search synth\nnoise().write(o%d)\nrender(o%d)\n" % (n, n)
                expanded = self._expand(src)
                self.assertEqual(expanded["errors"], [])
                self.assertEqual(expanded["renderSurface"], "o%d" % n)
                self.assertIn("global_o%d" % n, _written_surfaces(expanded))
                self.assertNotIn("global_feedback", _written_surfaces(expanded))

    def test_named_and_state_surfaces_survive(self):
        expanded = self._expand("search synth\nnoise().write(mesh0)\nrender(o0)\n")
        self.assertEqual(expanded["errors"], [])
        self.assertIn("global_mesh0", _written_surfaces(expanded))

        expanded = self._expand("search synth\nnoise().write3d(vol1, geo1)\nrender(o0)\n")
        self.assertEqual(expanded["errors"], [])

    def test_render_target_wins_over_write_target(self):
        expanded = self._expand("search synth\nnoise().write(o0)\nrender(o5)\n")
        self.assertEqual(expanded["renderSurface"], "o5")
        self.assertIn("global_o0", _written_surfaces(expanded))

    def test_last_write_names_the_render_surface(self):
        expanded = self._expand("search synth\nnoise().write(o3)\n")
        self.assertEqual(expanded["renderSurface"], "o3")

    def test_out_of_range_output_ref_is_rejected(self):
        for src in (
            "search synth\nnoise().write(o8)\nrender(o0)\n",
            "search synth\nread(o9).write(o0)\nrender(o0)\n",
            "search synth\nnoise().write(o0)\nrender(o8)\n",
        ):
            with self.subTest(source=src):
                with self.assertRaises(Exception):
                    compile_dsl(src)

    # -- malformed write descriptors must not misbind or crash --------------
    def test_non_string_write_names_do_not_bind_surfaces(self):
        for bad in (42, 3.5, True, b"o1", ["o1"], {"nested": "o1"}):
            with self.subTest(write=bad):
                expanded = expand(_chain_result(bad, render="o2"))
                self.assertEqual(expanded["renderSurface"], "o2")
                written = _written_surfaces(expanded)
                self.assertNotIn("global_42", written)
                self.assertNotIn("global_True", written)
                self.assertNotIn("global_3.5", written)
                for tex in written:
                    self.assertNotIn("None", tex)
                    self.assertNotIn("[", tex)

    def test_descriptor_without_name_does_not_crash(self):
        for bad in ({"kind": "output"}, {"kind": "feedback"}, {"name": None},
                    {"kind": "output", "name": ""}, {"name": 7}):
            with self.subTest(write=bad):
                expanded = expand(_chain_result(dict(bad), render="o2"))
                self.assertEqual(expanded["renderSurface"], "o2")
                written = _written_surfaces(expanded)
                self.assertNotIn("global_None", written)
                self.assertNotIn("feedback_None", written)
                self.assertFalse([t for t in written if t.startswith("global_")])
                self.assertFalse([t for t in written if t.startswith("feedback_")])
                self.assertNotIn("global_7", written)

    def test_reserved_write_targets_do_not_reach_feedback_or_global_surfaces(self):
        for name in _RESERVED:
            with self.subTest(target=name):
                for kind in ("output", "feedback"):
                    expanded = expand(_chain_result({"kind": kind, "name": name}, render="o2"))
                    written = _written_surfaces(expanded)
                    self.assertNotIn("feedback_%s" % name, written)
                    self.assertNotIn("global_%s" % name, written)
                    self.assertEqual(expanded["renderSurface"], "o2")

    def test_reserved_render_targets_are_rejected_by_the_parser(self):
        for name in _RESERVED:
            with self.subTest(target=name):
                src = "search synth\nnoise().write(o0)\nrender(%s)\n" % name
                try:
                    expanded = self._expand(src)
                except Exception:
                    continue  # a clean parse error is an acceptable outcome
                self.assertNotEqual(expanded["renderSurface"], name)
                self.assertNotIn("global_%s" % name, _written_surfaces(expanded))

    def test_write_none_keeps_reference_global_none_semantics(self):
        # reference/03-expander.md 4.11/4.12: no `none` special case exists, so
        # write(none) yields global_none and renders it. `none` is a legal
        # surface word for the parser and must not be rewritten as malformed.
        expanded = self._expand("search synth\nnoise().write(none)\n")
        self.assertEqual(expanded["errors"], [])
        self.assertEqual(expanded["renderSurface"], "none")
        self.assertIn("global_none", _written_surfaces(expanded))
        self.assertFalse([t for t in _written_surfaces(expanded)
                          if t.startswith("feedback_")])

    def test_invalid_render_string_is_not_trusted(self):
        # A malformed render target must be ignored, falling back to the write
        # surface; it must never become a surface name itself.
        for render in (42, "", None, {"name": "o1"}):
            with self.subTest(render=render):
                expanded = expand(_chain_result({"kind": "output", "name": "o1"}, render=render))
                self.assertEqual(expanded["errors"], [])
                self.assertEqual(expanded["renderSurface"], "o1")
                written = _written_surfaces(expanded)
                for tex in written:
                    self.assertNotIn("42", tex)
                    self.assertNotIn("render", tex.lower())
                    self.assertNotIn("{", tex)


if __name__ == "__main__":
    unittest.main()
