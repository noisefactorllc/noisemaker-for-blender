#!/usr/bin/env python3
"""Standalone archive identity tests.

Every distributed form of the add-on must carry its license notice and identify
its source. The standalone ZIP is produced either by the documented README
command (`cd blender && zip -r noisemaker_blender.zip noisemaker_blender`) or by
the kit builder's subtree zip mode (kit.config.json: blender/noisemaker_blender
-> engine/noisemaker_blender.zip) — both package the same directory tree, so the
inventory asserted here is the inventory of both forms.
"""

import io
import json
import re
import sys
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "blender"))

import noisemaker_blender  # noqa: E402

ADDON_DIR = ROOT / "blender" / "noisemaker_blender"
LICENSE_SHA = "e502d1baf14c5fde7a7476f8a860665352d31d26f75b7a6977943606c8b51259"


# The documented command in README.md is
#   cd blender && zip -r noisemaker_blender.zip noisemaker_blender -x '*/__pycache__/*' '*.pyc'
# so interpreter caches and OS/editor droppings are never part of the inventory.
EXCLUDED_SUFFIXES = (".pyc", ".pyo", ".blend1")
EXCLUDED_NAMES = (".DS_Store",)


def packaged_files():
    """Files the documented archive command ships: the addon tree, no dev artifacts."""
    return sorted(
        p for p in ADDON_DIR.rglob("*")
        if p.is_file()
        and "__pycache__" not in p.parts
        and p.suffix not in EXCLUDED_SUFFIXES
        and p.name not in EXCLUDED_NAMES
    )


def packaged_inventory():
    """Archive member names the documented / builder packaging produces."""
    return sorted(
        p.relative_to(ADDON_DIR.parent).as_posix() for p in packaged_files()
    )


def build_standalone_zip():
    """Replicate the documented / builder packaging: zip the addon directory."""
    entries = packaged_files()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in entries:
            zf.write(p, p.relative_to(ADDON_DIR.parent).as_posix())
    return buf.getvalue()


class StandaloneArchiveIdentityTests(unittest.TestCase):
    def test_addon_version_identifies_an_upgrade(self):
        version = noisemaker_blender.bl_info["version"]
        self.assertIsInstance(version, tuple)
        self.assertEqual(len(version), 3)
        self.assertTrue(all(isinstance(n, int) for n in version))
        self.assertGreater(version, (0, 1, 0))
        self.assertEqual(version, noisemaker_blender.VERSION)

    def test_standalone_zip_carries_the_license_notice(self):
        data = build_standalone_zip()
        zf = zipfile.ZipFile(io.BytesIO(data))
        names = zf.namelist()
        self.assertIn("noisemaker_blender/LICENSE.txt", names)
        lic = zf.read("noisemaker_blender/LICENSE.txt")
        self.assertIn("MIT License", lic.decode("utf-8"))
        self.assertIn("Noise Factor LLC", lic.decode("utf-8"))

    def test_standalone_zip_license_matches_the_repo_notice(self):
        import hashlib

        data = build_standalone_zip()
        zf = zipfile.ZipFile(io.BytesIO(data))
        lic = zf.read("noisemaker_blender/LICENSE.txt")
        self.assertEqual(
            hashlib.sha256(lic).hexdigest(), LICENSE_SHA,
            "packaged notice must be byte-identical to the repository LICENSE",
        )

    def test_packaged_license_copy_tracks_the_repository_notice(self):
        # LICENSE_SHA pins the digest but cannot notice both copies drifting
        # together, and the kit ships the root LICENSE while the addon ships its
        # own copy: the two files must stay byte-identical.
        repo_notice = (ROOT / "LICENSE").read_bytes()
        addon_notice = (ADDON_DIR / "LICENSE.txt").read_bytes()
        self.assertEqual(
            addon_notice, repo_notice,
            "blender/noisemaker_blender/LICENSE.txt drifted from the root LICENSE",
        )

    def test_standalone_zip_entry_point_and_source_identity(self):
        import ast

        data = build_standalone_zip()
        zf = zipfile.ZipFile(io.BytesIO(data))
        init = zf.read("noisemaker_blender/__init__.py").decode("utf-8")
        self.assertIn("def register():", init)
        # Blender parses bl_info with ast.literal_eval at install time: it must be
        # a literal dict (a constant reference would break bl_info parsing).
        m = re.search(r"bl_info = (\{.*?\n\})", init, re.S)
        self.assertIsNotNone(
            m, "no literal bl_info dict matched in the packaged __init__.py")
        bl_info = ast.literal_eval(m.group(1))
        self.assertEqual(bl_info["version"], (0, 1, 43))
        self.assertEqual(bl_info["version"], noisemaker_blender.VERSION,
                         "bl_info version must stay in lockstep with VERSION")
        # The zip ships the same tree the checkout does (inventory identity),
        # but only for the files the documented command packages: a pre-existing
        # __pycache__/ or editor drop on disk must never leak into the archive.
        self.assertEqual(sorted(zf.namelist()), packaged_inventory())
        for name in zf.namelist():
            self.assertNotIn("__pycache__", name.split("/"))
            self.assertNotIn(name.rsplit(".", 1)[-1], ("pyc", "pyo"))
            self.assertNotEqual(name.rsplit("/", 1)[-1], ".DS_Store")

    def test_preexisting_interpreter_cache_stays_out_of_the_archive(self):
        # The documented zip command excludes caches, so a warm cache left behind
        # by an earlier import must not change the packaged inventory.
        cache_dir = ADDON_DIR / "__pycache__"
        stale = cache_dir / "__init__.cpython-000.pyc"
        dropped = ADDON_DIR / ".DS_Store"
        had_cache = cache_dir.exists()
        try:
            cache_dir.mkdir(exist_ok=True)
            stale.write_bytes(b"\x00stale")
            dropped.write_bytes(b"\x00junk")
            zf = zipfile.ZipFile(io.BytesIO(build_standalone_zip()))
            self.assertEqual(sorted(zf.namelist()), packaged_inventory())
            self.assertFalse(
                [n for n in zf.namelist() if n.endswith(".pyc") or ".DS_Store" in n],
                "cache/editor droppings leaked into the standalone archive",
            )
        finally:
            stale.unlink()
            if dropped.exists():
                dropped.unlink()
            if not had_cache and cache_dir.exists():
                try:
                    cache_dir.rmdir()
                except OSError:
                    pass

    def test_archive_has_one_importable_top_level_package_and_no_nested_archive(self):
        # Blender extracts the zip straight into scripts/addons, so every member
        # must live under the single `noisemaker_blender/` package directory: a
        # second top-level entry would install a stray module, a `..` member
        # would escape the addons root, and a nested .zip would ship the build
        # output inside itself. The member names are checked against the real
        # kit target too, so the identity is the one the kit ships.
        zf = zipfile.ZipFile(io.BytesIO(build_standalone_zip()))
        names = zf.namelist()
        self.assertEqual(len(names), len(set(names)), "duplicate archive members")
        tops = sorted({n.split("/", 1)[0] for n in names})
        for name in names:
            with self.subTest(name=name):
                self.assertTrue(name.startswith("noisemaker_blender/"))
                self.assertNotIn("..", name.split("/"))
                self.assertFalse(name.endswith(".zip"))
        self.assertEqual(["noisemaker_blender"], tops)
        # The kit zips this same directory to engine/<package>.zip; a rename of
        # either side would install a package Blender cannot import.
        config = json.loads((ROOT / "export-kit" / "kit.config.json").read_text())
        targets = [
            entry["to"] for entry in config["subtrees"]
            if entry.get("mode") == "zip"
        ]
        self.assertEqual(["engine/noisemaker_blender.zip"], targets)
        self.assertEqual(
            tops[0] + ".zip", Path(targets[0]).name,
            "kit zip name must match the packaged top-level directory",
        )
        # The archive must ship the package entry point and every subpackage
        # __init__.py: an inventory that silently dropped one would produce an
        # importable-looking zip with missing submodules.
        for init in sorted(ADDON_DIR.rglob("__init__.py")):
            self.assertIn(
                init.relative_to(ADDON_DIR.parent).as_posix(), names,
                "subpackage __init__.py missing from the archive",
            )

    def test_kit_config_ships_the_license_notice_to_the_enclosing_kit(self):
        config = json.loads((ROOT / "export-kit" / "kit.config.json").read_text())
        licenses = {entry["from"]: entry["to"] for entry in config["licenses"]}
        self.assertEqual(licenses.get("LICENSE"),
                         "LICENSES/noisemaker-for-blender-LICENSE.txt")
        self.assertTrue((ROOT / "LICENSE").read_bytes().startswith(b"MIT License"))
        self.assertIn(
            {"from": "blender/noisemaker_blender",
             "to": "engine/noisemaker_blender.zip", "mode": "zip"},
            config["subtrees"],
        )


if __name__ == "__main__":
    unittest.main()
