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
                 "if (( ${#unit_selection[@]} )); then "
                 "printf 'unit=%s\\n' \"${unit_selection[@]}\"; fi\n")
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


if __name__ == "__main__":
    unittest.main()
