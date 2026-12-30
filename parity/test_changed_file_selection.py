"""Exercise scripts/test's actual changed-path selector without running its gates."""

import os
import subprocess
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "test"


class ChangedFileSelectionTests(unittest.TestCase):
    def select(self, path):
        source = SCRIPT.read_text()
        selector = source.split("# --- changed-path selection", 1)[1].split(
            "\n", 1)[1].split("# --- 1. unittest suites", 1)[0]
        shell = ("set -euo pipefail\ncd \"$1\"\n" + selector +
                 "\nprintf 'run_all=%s\\n' \"$run_all\"\n" +
                 "printf 'pngread=%s\\n' \"$run_pngread\"\n" +
                 "if (( ${#unit_selection[@]} )); then "
                 "printf 'unit=%s\\n' \"${unit_selection[@]}\"; fi\n"
                 "if (( ${#gate_selection[@]} )); then "
                 "printf 'gate=%s\\n' \"${gate_selection[@]}\"; fi\n")
        env = dict(os.environ, NM_CHANGED_FILES=path)
        result = subprocess.run(["bash", "-c", shell, "bash", str(ROOT)],
                                env=env, capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout

    def test_helpers_compiler_effects_and_shaders_select_full_unit_suite(self):
        paths = (
            "parity/batch-compare.py",
            "parity/compare.py",
            "parity/artistic-expected.txt",
            "parity/3d-expected.txt",
            "blender/noisemaker_blender/compiler/parser.py",
            "blender/noisemaker_blender/compiler/transform.py",
            "blender/noisemaker_blender/compiler/resources.py",
            "blender/noisemaker_blender/effects/synth/noise.json",
            "blender/noisemaker_blender/shaders/synth/noise.frag",
        )
        for path in paths:
            with self.subTest(path=path):
                self.assertIn("run_all=1\n", self.select(path))

    def test_changed_unit_module_remains_selective(self):
        output = self.select("parity/test_compiler.py")
        self.assertIn("run_all=0\n", output)
        self.assertIn("unit=parity/test_compiler.py\n", output)

    def test_repeated_unit_path_is_selected_once(self):
        output = self.select("parity/test_compiler.py\nparity/test_compiler.py")
        self.assertEqual(output.count("unit=parity/test_compiler.py\n"), 1)

    def test_removed_unit_module_falls_back_to_every_compiler_gate(self):
        output = self.select("parity/test_removed_module.py")
        self.assertIn("run_all=0\n", output)
        self.assertNotIn("unit=", output)
        self.assertEqual(
            [line for line in output.splitlines() if line.startswith("gate=")],
            ["gate=lex", "gate=parse", "gate=compile", "gate=expanded", "gate=graph"],
        )

    def test_blank_crlf_and_unmapped_paths_keep_full_coverage(self):
        # Blank or whitespace-only streams keep the whole suite, a CRLF path
        # strips its carriage return, and a path no suite names maps to nothing
        # and therefore restores full coverage instead of an empty selection.
        for path in ("", "   \n\t\n", "docs/unreferenced.md"):
            with self.subTest(path=path):
                output = self.select(path)
                self.assertEqual(output,
                                 "run_all=1\npngread=0\n", path)
        crlf = self.select("parity/test_compiler.py\r\nparity/test_changed_file_selection.py\r")
        self.assertIn("run_all=0\n", crlf)
        self.assertEqual(
            [line for line in crlf.splitlines() if line.startswith("unit=")],
            ["unit=parity/test_compiler.py",
             "unit=parity/test_changed_file_selection.py"],
        )
        self.assertNotIn("gate=", crlf)

    def test_harness_and_named_mention_paths_select_their_suite(self):
        # blender/harness/* selects only the PNG harness, and a path that a
        # unit module names literally joins that module instead of running all.
        harness = self.select("blender/harness/test_pngread.py")
        self.assertEqual(harness, "run_all=0\npngread=1\n")
        named = self.select("README.md")
        self.assertIn("run_all=0\n", named)
        # A literal-path mention selects that module, never the whole suite.
        self.assertIn("unit=parity/test_archive_identity.py\n", named)
        self.assertNotIn("unit=parity/test_compiler.py\n", named)


if __name__ == "__main__":
    unittest.main()
