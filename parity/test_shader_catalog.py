"""Engine-free checks for the native shader catalog result."""
import sys
import unittest
from pathlib import Path

BLENDER = Path(__file__).resolve().parents[1] / "blender"
sys.path.insert(0, str(BLENDER / "harness"))

from shader_catalog import grade_catalog  # noqa: E402


class ShaderCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = BLENDER / "noisemaker_blender" / "shaders" / "effects"
        cls.names = sorted(str(p.relative_to(root)) for p in root.rglob("*.createinfo.json"))

    def setUp(self):
        self.result = {
            "expected": len(self.names),
            "executed": self.names.copy(),
            "compiled": self.names.copy(),
            "known_unsupported": [],
            "unexpected_failures": [],
            "status": "failed",
        }

    def test_all_packaged_programs_compile(self):
        grade_catalog(self.result, declared_unsupported=set(self.names[:2]))
        self.assertEqual(self.result["status"], "qualified")
        self.assertEqual(self.result["known_unsupported"], [])

    def test_only_some_declared_programs_fail(self):
        failure = {"shader": self.result["compiled"].pop(0)}
        self.result["unexpected_failures"].append(failure)
        grade_catalog(self.result, declared_unsupported=set(self.names[:2]))
        self.assertEqual(self.result["status"], "qualified")
        self.assertEqual(self.result["known_unsupported"], [failure])
        self.assertEqual(self.result["unexpected_failures"], [])

    def test_undeclared_failure_rejects_even_a_partially_compiled_program(self):
        failure = {"shader": self.names[0]}
        self.result["unexpected_failures"].append(failure)
        with self.assertRaisesRegex(AssertionError, "unexpected shader compile"):
            grade_catalog(self.result)
        self.assertEqual(self.result["unexpected_failures"], [failure])
        self.assertEqual(self.result["status"], "failed")

    def test_incomplete_catalog_fails_even_if_every_present_program_compiles(self):
        self.result["expected"] -= 1
        self.result["executed"].pop()
        self.result["compiled"].pop()
        with self.assertRaisesRegex(AssertionError, "denominator"):
            grade_catalog(self.result)

    def test_duplicate_execution_cannot_replace_another_program(self):
        self.result["executed"][0] = self.names[1]
        with self.assertRaisesRegex(AssertionError, "incomplete"):
            grade_catalog(self.result)

    def test_missing_outcome_is_not_an_unsupported_program(self):
        missing = self.result["compiled"].pop()
        with self.assertRaises(AssertionError):
            grade_catalog(self.result, declared_unsupported={missing})

    def test_declared_program_that_also_compiled_still_rejects(self):
        # Compiling one variant and failing another must not be excused by the
        # permission: a permission is for programs that never build at all.
        shader = self.result["compiled"][0]
        self.result["unexpected_failures"].append({"shader": shader})
        with self.assertRaisesRegex(AssertionError, "both compiled and declared unsupported"):
            grade_catalog(self.result, declared_unsupported={shader})
        self.assertEqual(self.result["status"], "failed")
