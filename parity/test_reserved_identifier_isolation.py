"""Reserved/dunder identifier isolation in the Blender 2.x DSL front end.

Names that collide with Python/JS object internals (``__proto__``,
``constructor``, ``toString``, ``__class__``, ``__dict__``) used as effect
names, aliases, ``let`` bindings, surface names or attribute keys must be
ordinary dict keys: a clean DSL diagnostic or isolated dict storage, never an
uncaught AttributeError/KeyError and never a leak of live Python objects.
"""

import json
import os
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(_ROOT, "blender"))

from noisemaker_blender.compiler import compile as compile_dsl  # noqa: E402
from noisemaker_blender.compiler import compile_graph  # noqa: E402
from noisemaker_blender.compiler.compiler import CompilationError  # noqa: E402
from noisemaker_blender.compiler.parser import SyntaxError_  # noqa: E402

NAMES = ("__proto__", "constructor", "toString", "__class__", "__dict__")
HEAD = "search synth, filter, mixer\n"
TAIL = ".write(o0)\nrender(o0)\n"
DSL_ERRORS = (SyntaxError_, CompilationError, ValueError)
LEAKS = ("<function", "<bound", "<built-in", "object at 0x", "<class ", "Traceback")


class ReservedIdentifierIsolationTest(unittest.TestCase):
    def assertNoLeak(self, value):
        blob = json.dumps(value, default=repr)
        for marker in LEAKS:
            self.assertNotIn(marker, blob)

    def test_reserved_effect_names_diagnose_without_foreign_errors(self):
        for name in NAMES:
            with self.subTest(name=name):
                try:
                    result = compile_dsl(HEAD + name + "()" + TAIL)
                except DSL_ERRORS:  # a clean DSL error is acceptable
                    continue
                self.assertTrue(result["diagnostics"])
                for diag in result["diagnostics"]:
                    self.assertEqual("error", diag["severity"])
                    self.assertRegex(diag["code"], r"^S\d{3}$")
                    self.assertTrue(diag["message"])
                self.assertNoLeak(result["diagnostics"])

    def test_reserved_names_as_argument_keys_are_unknown_arguments(self):
        for name in NAMES:
            with self.subTest(name=name):
                diags = compile_dsl(
                    HEAD + "noise(%s: 2).write(o0)\nrender(o0)\n" % name)["diagnostics"]
                self.assertIn("S001", [d["code"] for d in diags])
                self.assertTrue(any(name in d["message"] for d in diags))
                self.assertNoLeak(diags)

    def test_reserved_surface_names_are_rejected_cleanly(self):
        for name in NAMES:
            with self.subTest(name=name):
                for source in (HEAD + "noise().write(%s)\nrender(o0)\n" % name,
                               HEAD + "noise().write(o0)\nrender(%s)\n" % name):
                    with self.assertRaises(SyntaxError_) as caught:
                        compile_dsl(source)
                    message = str(caught.exception)
                    self.assertTrue("surface" in message.lower()
                                    or "output reference" in message.lower())
                    self.assertNoLeak(message)

    def test_reserved_let_bindings_stay_in_isolated_dict_storage(self):
        for name in NAMES:
            with self.subTest(name=name):
                source = HEAD + "let %s = 1\nnoise(octaves: %s)" % (name, name) + TAIL
                self.assertEqual([], compile_dsl(source)["diagnostics"])
                graph = compile_graph(source)
                effects = [p for p in graph["passes"] if p.get("passType") == "effect"]
                self.assertEqual(["synth.noise"],
                                 [p.get("effectKey") for p in effects])
                self.assertEqual(1, effects[0]["uniforms"]["octaves"])
                self.assertIsInstance(effects[0]["uniforms"], dict)
                self.assertNotIn(name, graph)
                self.assertIn(name, json.dumps(graph["source"]))
                self.assertNoLeak(graph)

    def test_reserved_let_bound_chains_do_not_become_effect_keys(self):
        for name in NAMES:
            with self.subTest(name=name):
                source = HEAD + "let %s = noise()\n%s()" % (name, name) + TAIL
                self.assertEqual([], compile_dsl(source)["diagnostics"])
                graph = compile_graph(source)
                keys = [p.get("effectKey") for p in graph["passes"]]
                self.assertEqual("synth.noise", keys[0])
                self.assertNotIn(name, keys)
                self.assertNoLeak(graph)

    def test_reserved_enum_paths_and_ids_are_scoped_names(self):
        for name in NAMES:
            with self.subTest(name=name):
                diags = compile_dsl(
                    HEAD + "noise(type: oscKind.%s).write(o0)\nrender(o0)\n" % name
                )["diagnostics"]
                self.assertIn("S001", [d["code"] for d in diags])
                source = HEAD + 'noise().feedback(_id: "id_%s").write(o0)\nrender(o0)\n' % name
                self.assertEqual([], compile_dsl(source)["diagnostics"])
                graph = compile_graph(source)
                self.assertIn("id_id_" + name, json.dumps(graph))
                self.assertNoLeak(graph)

    def test_reserved_names_never_leak_python_objects_into_graphs(self):
        sources = []
        for name in NAMES:
            sources.append(HEAD + "noise(%s: 2)" % name + TAIL)
            sources.append(HEAD + "let %s = 1\nnoise(octaves: %s)" % (name, name) + TAIL)
            sources.append(HEAD + "let %s = noise()\n%s()" % (name, name) + TAIL)
        for source in sources:
            with self.subTest(source=source.splitlines()[1]):
                try:
                    result = compile_dsl(source)
                except DSL_ERRORS as exc:
                    self.assertNoLeak(str(exc))
                    continue
                self.assertNoLeak(result["diagnostics"])
                if result["diagnostics"]:
                    continue
                graph = compile_graph(source)
                for pass_ in graph["passes"]:
                    self.assertIsInstance(pass_["uniforms"], dict)
                    self.assertNotIsInstance(pass_.get("effectKey"), dict)
                self.assertNoLeak(graph)


if __name__ == "__main__":
    unittest.main()
