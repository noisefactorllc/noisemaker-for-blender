#!/usr/bin/env python3
"""Unit tests for the native shader-catalog grade in blender/harness/shader_catalog_grade.py.

The declared unsupported set (synth/scope and synth/spectrum) is an upper bound:
a host where every packaged shader compiles is a qualified host, and only a
compile failure outside the declared set fails the gate. Both host outcomes are
fed to the same grading logic the native harness calls.
"""

import importlib.util
from pathlib import Path
import unittest

# Loaded by path: the harness directory is not a package and this suite must not
# add it to sys.path for the other suites in the same discovery run.
MODULE_PATH = Path(__file__).resolve().parents[1] / "blender" / "harness" / "shader_catalog_grade.py"
_spec = importlib.util.spec_from_file_location("shader_catalog_grade", MODULE_PATH)
shader_catalog_grade = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(shader_catalog_grade)

DECLARED_UNSUPPORTED = shader_catalog_grade.DECLARED_UNSUPPORTED
QUALIFIED = shader_catalog_grade.QUALIFIED
grade = shader_catalog_grade.grade

SCOPE = "synth/scope/scope.createinfo.json"
SPECTRUM = "synth/spectrum/spectrum.createinfo.json"
DENOMINATOR = 309


def run_result(failing=(), executed=DENOMINATOR):
    """A completed catalog run: `failing` names the shaders that raised on compile."""
    executed_names = ["synth/effect/effect%d.createinfo.json" % i for i in range(executed)]
    known = [name for name in failing if name in DECLARED_UNSUPPORTED]
    unexpected = [name for name in failing if name not in DECLARED_UNSUPPORTED]
    return {
        "status": "failed",
        "expected": DENOMINATOR,
        "executed": executed_names,
        "compiled": [name for name in executed_names if name not in known],
        "compiled_variants": DENOMINATOR,
        "known_unsupported": [{"shader": name, "defines": {}, "error": "RuntimeError()"} for name in known],
        "unexpected_failures": [{"shader": name, "defines": {}, "error": "RuntimeError()"} for name in unexpected],
    }


class TestShaderCatalogGrade(unittest.TestCase):
    def test_every_shader_compiling_is_qualified(self):
        # The measured host class: all 309 compile, the declared set fails nothing.
        self.assertEqual(grade(run_result()), QUALIFIED)

    def test_declared_shaders_failing_is_qualified(self):
        # The other host class: both declared shaders fail and nothing else does.
        self.assertEqual(grade(run_result([SCOPE, SPECTRUM])), QUALIFIED)

    def test_one_declared_shader_failing_is_qualified(self):
        self.assertEqual(grade(run_result([SPECTRUM])), QUALIFIED)

    def test_undeclared_compile_failure_fails(self):
        with self.assertRaises(AssertionError):
            grade(run_result(["synth/adjust/adjust.createinfo.json"]))

    def test_undeclared_failure_alongside_declared_failures_fails(self):
        with self.assertRaises(AssertionError):
            grade(run_result([SCOPE, SPECTRUM, "synth/adjust/adjust.createinfo.json"]))

    def test_known_unsupported_entry_outside_the_declared_set_fails(self):
        result = run_result()
        result["known_unsupported"] = [{"shader": "synth/adjust/adjust.createinfo.json",
                                        "defines": {}, "error": "RuntimeError()"}]
        with self.assertRaises(AssertionError):
            grade(result)

    def test_short_executed_list_fails(self):
        with self.assertRaises(AssertionError):
            grade(run_result(executed=DENOMINATOR - 1))


if __name__ == "__main__":
    unittest.main()
