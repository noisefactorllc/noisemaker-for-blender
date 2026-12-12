"""Converter CLI failures must preserve an existing output directory."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path


CONVERTER = Path(__file__).resolve().parents[1] / "tools" / "convert-defs-blender.mjs"


class ConvertDefsCliTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        root = Path(self.scratch.name)
        self.reference = root / "reference"
        self.output = root / "out"
        (self.reference / "shaders" / "src").mkdir(parents=True)
        (self.reference / "shaders" / "effects").mkdir()
        (self.reference / "package.json").write_text('{"type":"module"}\n')
        (self.reference / "shaders" / "src" / "index.js").write_text("export {}\n")
        (self.output / "existing_ns").mkdir(parents=True)
        self.sentinel = self.output / "existing_ns" / "keep.json"
        self.sentinel.write_text('{"keep":true}\n')

    def run_converter(self, *args):
        env = dict(os.environ, NM_REFERENCE_ROOT=str(self.reference),
                   NM_OUT_DIR=str(self.output))
        return subprocess.run(["node", str(CONVERTER), *args], env=env,
                              capture_output=True, text=True, check=False)

    def assert_output_untouched(self):
        self.assertEqual(self.sentinel.read_text(), '{"keep":true}\n')
        self.assertEqual(list(self.output.iterdir()), [self.sentinel.parent])

    def test_unknown_flags_and_extra_filter_fail_before_writing(self):
        for args in (("--bogus",), ("--help",), ("--dryrun",),
                     ("synth/noise", "synth/other")):
            with self.subTest(args=args):
                result = self.run_converter(*args)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("Usage:", result.stderr)
                self.assert_output_untouched()

    def test_shader_error_does_not_leave_a_partial_catalog(self):
        source = self.reference / "shaders" / "effects" / "filter" / "example" / "glsl"
        source.mkdir(parents=True)
        (source / "a.glsl").write_text("out vec4 color;\nvoid main() { color = vec4(1.0); }\n")
        (source / "b.glsl").write_text('#include "missing.glsl"\n')
        result = subprocess.run(
            ["node", str(CONVERTER.with_name("convert-shaders-blender.mjs"))],
            env=dict(os.environ, NM_REFERENCE_ROOT=str(self.reference), NM_OUT_DIR=str(self.output)),
            capture_output=True, text=True, check=False,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("missing.glsl", result.stderr)
        self.assert_output_untouched()

    def test_only_full_shader_regeneration_removes_retired_programs(self):
        source = self.reference / "shaders" / "effects" / "filter" / "fibers" / "glsl"
        source.mkdir(parents=True)
        (source / "fibers.glsl").write_text("out vec4 color;\nvoid main() { color = vec4(1.0); }\n")
        target = self.output / "filter" / "fibers"
        target.mkdir(parents=True)
        retired = [target / ("fibersBlend" + ext) for ext in (".frag", ".createinfo.json")]
        for path in retired:
            path.write_text("{}")
        for options in (["--dry-run"], ["filter/fibers"], []):
            result = subprocess.run(
                ["node", str(CONVERTER.with_name("convert-shaders-blender.mjs")), *options],
                env=dict(os.environ, NM_REFERENCE_ROOT=str(self.reference), NM_OUT_DIR=str(self.output)),
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            for path in retired:
                self.assertEqual(path.exists(), bool(options))
            self.assertEqual((target / "fibers.frag").exists(), "--dry-run" not in options)
            self.assertTrue(self.sentinel.exists())

    def test_definition_import_error_aborts_before_clean_regen(self):
        definition = self.reference / "shaders" / "effects" / "synth" / "broken" / "definition.js"
        definition.parent.mkdir(parents=True)
        definition.write_text("throw new Error('broken import')\n")

        result = self.run_converter()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("broken import", result.stderr)
        self.assert_output_untouched()


if __name__ == "__main__":
    unittest.main()
