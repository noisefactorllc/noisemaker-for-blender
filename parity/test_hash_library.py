"""Bit-exact hash library and GLSL #include preprocessing tests."""

from __future__ import annotations

import json
import os
import struct
import sys
import tempfile
import unittest

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_BLENDER_DIR = os.path.join(_REPO, "blender")
if _BLENDER_DIR not in sys.path:
    sys.path.insert(0, _BLENDER_DIR)

from noisemaker_blender.backend.includes import (
    DEFAULT_SHARED_DIR,
    IncludeError,
    compute_stage_include_digest,
    expand_glsl_includes,
    validate_declared_includes,
)
from noisemaker_blender.runtime import hash_lib


def _f32_bits(value: float) -> int:
    return struct.unpack("<I", struct.pack("<f", float(value)))[0]


class HashLibraryTests(unittest.TestCase):
    def test_bitexact_fixture_vectors(self):
        fixture_path = os.path.join(_REPO, "parity", "fixtures", "hash_bitexact.json")
        with open(fixture_path, "r", encoding="utf-8") as fh:
            fixture = json.load(fh)

        for entry in fixture["hash_u32"]:
            out = hash_lib.nm_hash_u32(entry["input"])
            self.assertEqual(out, entry["output"])
            if "unorm" in entry:
                self.assertEqual(
                    _f32_bits(hash_lib.nm_hash_to_unorm(out)),
                    _f32_bits(entry["unorm"]),
                )
        for entry in fixture["hash_uvec2"]:
            x, y = entry["input"]
            self.assertEqual(hash_lib.nm_hash_uvec2(x, y), entry["output"])
        for entry in fixture["hash_uvec3"]:
            x, y, z = entry["input"]
            self.assertEqual(hash_lib.nm_hash_uvec3(x, y, z), entry["output"])
        for entry in fixture["hash_uvec4"]:
            x, y, z, w = entry["input"]
            self.assertEqual(hash_lib.nm_hash_uvec4(x, y, z, w), entry["output"])
        for entry in fixture["pcg3d"]:
            x, y, z = entry["input"]
            self.assertEqual(list(hash_lib.nm_pcg3d(x, y, z)), entry["output"])
        for entry in fixture["cell_hash2"]:
            cx, cy = entry["cell"]
            self.assertEqual(hash_lib.nm_cell_hash2(cx, cy, entry["seed"]), entry["output"])
        for entry in fixture["cell_hash3"]:
            cx, cy, cz = entry["cell"]
            self.assertEqual(hash_lib.nm_cell_hash3(cx, cy, cz, entry["seed"]), entry["output"])
        for entry in fixture["lattice_floor2"]:
            x, y = entry["coord"]
            cell = list(hash_lib.nm_lattice_ivec2(x, y))
            self.assertEqual(cell, entry["cell"])
            self.assertEqual(hash_lib.nm_cell_hash2(cell[0], cell[1], entry["seed"]), entry["output"])
        for entry in fixture["lattice_i32"]:
            out = hash_lib.nm_lattice_i32(entry["input"])
            self.assertEqual(out, entry["output"])
            self.assertEqual(out & 0xFFFFFFFF, entry["u32_bits"])
        for entry in fixture["lattice_ivec3"]:
            x, y, z = entry["coord"]
            cell = list(hash_lib.nm_lattice_ivec3(x, y, z))
            self.assertEqual(cell, entry["cell"])
            self.assertEqual(
                hash_lib.nm_cell_hash3(cell[0], cell[1], cell[2], entry["seed"]),
                entry["output"],
            )
        for entry in fixture["seed_u32"]:
            self.assertEqual(hash_lib.nm_seed_u32(entry["input"]), entry["output"])
        for entry in fixture["rand_u32"]:
            self.assertEqual(hash_lib.nm_rand_u32(entry["seed"], entry["index"]), entry["output"])
        for entry in fixture["rand_f32"]:
            actual = hash_lib.nm_rand_f32(entry["seed"], entry["index"])
            self.assertEqual(_f32_bits(actual), entry["f32_bits"])
            self.assertEqual(_f32_bits(actual), _f32_bits(entry["output"]))

    def test_validate_declared_includes(self):
        self.assertEqual(
            validate_declared_includes(["shared/hash.glsl"]),
            ["shared/hash.glsl"],
        )
        for bad in [
            "shared/hash.glsl",
            [123],
            ["../shared/hash.glsl"],
            ["/shared/hash.glsl"],
            ["shared\\hash.glsl"],
            ["shared/unknown.glsl"],
            ["shared/hash.glsl", "shared/hash.glsl"],
            ["shared/hash.wgsl", "shared/hash.glsl"],
        ]:
            with self.assertRaises(IncludeError):
                validate_declared_includes(bad)

    def test_expand_glsl_includes_and_digest_framing(self):
        src = '#include "shared/hash.glsl"\n// #include "shared/bad.glsl"\n/* #include "nope" */\nvoid main() {}\n'
        expanded, resolved = expand_glsl_includes(src, shared_dir=DEFAULT_SHARED_DIR)
        self.assertIn("nm_hash_u32", expanded)
        self.assertNotIn('#include "shared/hash.glsl"', expanded)
        self.assertEqual(len(resolved), 1)
        self.assertEqual(resolved[0][0], "shared/hash.glsl")

        d1 = compute_stage_include_digest(src, resolved, stage_path="glsl/test.glsl")
        d2 = compute_stage_include_digest(src, resolved, stage_path="glsl/test.glsl")
        d3 = compute_stage_include_digest(src + " ", resolved, stage_path="glsl/test.glsl")
        d4 = compute_stage_include_digest(src, resolved, stage_path="glsl/other.glsl")
        self.assertEqual(d1, d2)
        self.assertEqual(len(d1), 64)
        self.assertNotEqual(d1, d3)
        self.assertNotEqual(d1, d4)

        # Duplicate include in the same stage is rejected per the include contract.
        dup_src = '#include "shared/hash.glsl"\n#include "shared/hash.glsl"\nvoid main() {}\n'
        with self.assertRaises(IncludeError):
            expand_glsl_includes(dup_src)

        # Fail closed on traversal, angle brackets, or unknown paths.
        for bad_src in [
            '#include "../hash.glsl"\n',
            '#include <shared/hash.glsl>\n',
            '#include "shared/missing.glsl"\n',
            '#include "shared/hash.glsl" extra\n',
        ]:
            with self.assertRaises(IncludeError):
                expand_glsl_includes(bad_src)

        # Fail closed on nested #include or active #version inside an included file.
        with tempfile.TemporaryDirectory() as td:
            with open(os.path.join(td, "hash.glsl"), "w", encoding="utf-8") as fh:
                fh.write("#version 300 es\nuint nm_hash_u32(uint v) { return v; }\n")
            with self.assertRaises(IncludeError):
                expand_glsl_includes('#include "shared/hash.glsl"\n', shared_dir=td)
            with open(os.path.join(td, "hash.glsl"), "w", encoding="utf-8") as fh:
                fh.write('#include "shared/hash.glsl"\n')
            with self.assertRaises(IncludeError):
                expand_glsl_includes('#include "shared/hash.glsl"\n', shared_dir=td)


if __name__ == "__main__":
    unittest.main()
