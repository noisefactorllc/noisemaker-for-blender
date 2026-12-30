#!/usr/bin/env python3
"""Require parity fixtures for every interacting artistic-release branch."""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))
from noisemaker_blender.compiler import compile_graph  # noqa: E402

PROGRAMS = Path(__file__).with_name("programs")
EXPECTED = Path(__file__).with_name("artistic-expected.txt")
DEFAULTS = {
    "extrude": {"type": "blocks", "depthSource": "luminance"},
    "halftone": {"mode": "color", "pattern": "dot"},
    "morphology": {"mode": "dilate", "shape": "square"},
    "wind": {"method": "blast", "direction": "fromLeft"},
    "dither": {"type": "bayer4x4"},
}
CHOICES = {
    ("extrude", "type"): {"0": "blocks", "1": "pyramids"},
    ("extrude", "depthSource"): {"0": "luminance", "1": "random"},
    ("halftone", "mode"): {"0": "color", "1": "mono"},
    ("halftone", "pattern"): {"0": "dot", "1": "line", "2": "circle"},
    ("morphology", "mode"): {"0": "dilate", "1": "erode"},
    ("morphology", "shape"): {"0": "square", "1": "round"},
    ("wind", "method"): {"0": "wind", "1": "blast", "2": "stagger"},
    ("wind", "direction"): {"0": "fromLeft", "1": "fromRight"},
    ("dither", "type"): {
        "0": "bayer2x2", "1": "bayer4x4", "2": "bayer8x8", "3": "dot",
        "4": "line", "5": "crosshatch", "6": "noise", "7": "errorDiffusion",
    },
    ("hatch", "mode"): {"0": "pen", "1": "charcoal", "2": "chalkCharcoal", "3": "conte", "4": "crosshatch", "5": "coloredPencil"},
    ("hatch", "direction"): {"0": "rightDiag", "1": "horizontal", "2": "leftDiag", "3": "vertical"},
    ("lensFlare", "lensType"): {"0": "zoom50_300", "1": "prime35", "2": "prime105", "3": "moviePrime"},
    ("mosaicTiles", "mode"): {"0": "mosaic", "1": "shifted"},
    ("oilPaint", "mode"): {"0": "facet", "1": "daubs", "2": "dryBrush", "3": "fresco", "4": "knife", "5": "sponge"},
    ("pondRipples", "style"): {"0": "aroundCenter", "1": "outFromCenter", "2": "pondRipples"},
    ("pondRipples", "wrap"): {"0": "mirror", "1": "repeat", "2": "clamp"},
    ("relief", "mode"): {"0": "basRelief", "1": "plaster", "2": "notePaper"},
    ("scatter", "mode"): {"0": "normal", "1": "darkenOnly", "2": "lightenOnly", "3": "anisotropic", "4": "clumped"},
    ("stipple", "mode"): {"0": "pointillize", "1": "mezzoDots", "2": "mezzoLines", "3": "mezzoStrokes", "4": "reticulation"},
    ("strokes", "mode"): {"0": "angled", "1": "sprayed", "2": "dark", "3": "sumiE", "4": "smudge"},
    ("edge", "kernel"): {"0": "fine", "1": "bold", "2": "contour"},
    ("edge", "contourSide"): {"0": "lower", "1": "upper"},
    ("edge", "invert"): {"0": "off", "1": "on"},
    ("emboss", "style"): {"0": "color", "1": "gray"},
    ("invert", "mode"): {"0": "full", "1": "solarize"},
    ("lowPoly", "mode"): {"0": "flat", "1": "edges", "2": "distance2", "3": "distance3"},
    ("texture", "mode"): {str(i): value for i, value in enumerate(("canvas", "crosshatch", "halftone", "paper", "stucco", "regular", "soft", "sprinkles", "clumped", "contrasty", "enlarged", "stippled", "horizontal", "vertical", "speckle"))},
}

def effect_globals(effect):
    matches = sorted(PROGRAMS.parents[1].glob(f"blender/noisemaker_blender/effects/**/{effect}.json"))
    if len(matches) != 1:
        raise AssertionError(f"expected exactly one effect definition for {effect}, found {matches}")
    return json.loads(matches[0].read_text())["globals"]

def normalize(effect, param, value):
    return CHOICES.get((effect, param), {}).get(value, value)

def fixture_values(effect, params):
    found = set()
    pattern = re.compile(rf"\.{effect}\(([^()]*)\)")
    for path in PROGRAMS.glob("*.dsl"):
        match = pattern.search(path.read_text())
        if not match:
            continue
        args = dict(DEFAULTS[effect])
        for item in match.group(1).split(","):
            if ":" not in item:
                continue
            key, value = (part.strip() for part in item.split(":", 1))
            args[key] = normalize(effect, key, value)
        found.add(tuple(args[param] for param in params))
    return found


def effect_sources(effect):
    marker = f".{effect}("
    return [path.read_text() for path in PROGRAMS.glob("*.dsl") if marker in path.read_text()]


def call_arguments(effect):
    calls = []
    marker = f".{effect}("
    for source in effect_sources(effect):
        start = source.index(marker) + len(marker)
        depth = 0
        items = []
        current = []
        for char in source[start:]:
            if char == "(":
                depth += 1
            elif char == ")":
                if depth == 0:
                    if current:
                        items.append("".join(current))
                    break
                depth -= 1
            if char == "," and depth == 0:
                items.append("".join(current))
                current = []
            else:
                current.append(char)
        args = {}
        for item in items:
            if ":" in item:
                key, value = (part.strip() for part in item.split(":", 1))
                args[key] = normalize(effect, key, value)
        calls.append(args)
    return calls


NEW_EFFECTS = (
    "chrome", "craquelure", "directionalBlur", "extrude", "halftone",
    "hatch", "highPass", "lensFlare", "median", "morphology",
    "mosaicTiles", "oilPaint", "patchwork", "photocopy", "plasticWrap",
    "pondRipples", "relief", "scatter", "spinBlur", "stamp", "stipple",
    "strokes", "unsharpMask", "watercolor", "wind",
)
REFERENCE_CASES = {
    "hatch": [{"mode": mode, "direction": "rightDiag"} for mode in ("pen", "charcoal", "chalkCharcoal", "conte", "crosshatch", "coloredPencil")]
             + [{"mode": "coloredPencil", "direction": "leftDiag"}],
    "lensFlare": [{"lensType": lens, "centerX": "0.31", "centerY": "0.67"} for lens in ("zoom50_300", "prime35", "prime105", "moviePrime")],
    "mosaicTiles": [{"mode": mode} for mode in ("mosaic", "shifted")],
    "oilPaint": [{"mode": mode} for mode in ("facet", "daubs", "dryBrush", "fresco", "knife", "sponge")],
    "pondRipples": [{"style": style, "amount": "70"} for style in ("aroundCenter", "outFromCenter", "pondRipples")]
                   + [{"style": "pondRipples", "wrap": wrap, "amount": "70"} for wrap in ("repeat", "clamp")],
    "relief": [{"mode": mode, "lightAngle": "37"} for mode in ("basRelief", "plaster", "notePaper")],
    "scatter": [{"mode": mode} for mode in ("normal", "darkenOnly", "lightenOnly", "anisotropic", "clumped")],
    "stipple": [{"mode": mode} for mode in ("pointillize", "mezzoDots", "mezzoLines", "mezzoStrokes", "reticulation")],
    "strokes": [{"mode": mode} for mode in ("angled", "sprayed", "dark", "sumiE", "smudge")],
    "edge": [{"kernel": "contour", "contourSide": "upper", "invert": "on"}],
    "emboss": [{"style": "gray", "angle": "37", "height": "4", "colorAmount": "55"}],
    "invert": [{"mode": "solarize"}],
    "lowPoly": [{"mode": mode} for mode in ("flat", "edges", "distance2", "distance3")],
    "texture": [{"mode": mode} for mode in ("regular", "soft", "sprinkles", "clumped", "contrasty", "enlarged", "stippled", "horizontal", "vertical", "speckle")],
}


class ArtisticMatrixTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.inputs = cls.routes = None
        reference = os.environ.get("NM_REFERENCE_ROOT")
        if not reference or not (Path(reference) / "shaders/src/lang/migration.js").is_file():
            # The route tables come from the reference checkout pinned in
            # parity/reference-revision, which is never vendored. Keep the rest
            # of this file runnable from a bare checkout: the two tests that
            # read routed inputs say so themselves instead of failing the class.
            return
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.inputs = Path(tmp.name)
        router = PROGRAMS.parents[1] / "tools" / "fixture-routing.mjs"
        subprocess.run(["node", str(router), "native", str(PROGRAMS), tmp.name], check=True,
                       env=dict(os.environ, NM_REFERENCE_ROOT=str(reference)))
        cls.routes = json.loads((cls.inputs / "routes.json").read_text())

    def require_routes(self):
        if self.routes is None:
            self.skipTest("set NM_REFERENCE_ROOT to the pin in parity/reference-revision for routed inputs")

    def test_all_noise_types_are_graded(self):
        self.require_routes()
        definition = PROGRAMS.parents[1] / "blender/noisemaker_blender/effects/synth/noise.json"
        required = set(json.loads(definition.read_text())["globals"]["type"]["choices"].values())
        names = [line.strip() for line in EXPECTED.read_text().splitlines() if line.strip()]
        observed = {render_pass["defines"]["NOISE_TYPE"]
                    for name in names if self.routes[name]["lane"] == "stable"
                    for render_pass in compile_graph((self.inputs / f"{name}.dsl").read_text())["passes"]
                    if render_pass.get("effectKey") == "synth.noise"}
        self.assertEqual(required, observed)

    def test_classic_noise_refract_modes_migrate_to_active_refraction(self):
        self.require_routes()
        definition = (PROGRAMS.parents[1] / "blender/noisemaker_blender/legacy_shaders/releases"
                      / "1.5.0/effects/classicNoisedeck/noise.json")
        choices = json.loads(definition.read_text())["globals"]["refractMode"]["choices"]
        names = EXPECTED.read_text().splitlines()
        for mode, value in choices.items():
            name = "cnd_noise_refract_" + mode
            self.assertIn(name, names)
            self.assertEqual(self.routes[name]["lane"], "stable")
            original = (PROGRAMS / f"{name}.dsl").read_text()
            legacy = compile_graph(original.replace("\n", "\nshaders 1\n", 1))
            old = next(p for p in legacy["passes"] if p.get("effectKey") == "classicNoisedeck.noise")
            self.assertEqual(value, old["defines"]["REFRACT_MODE"])
            self.assertGreater(old["uniforms"]["refractAmt"], 0)
            migrated = compile_graph((self.inputs / f"{name}.dsl").read_text())
            new = next(p for p in migrated["passes"] if p.get("effectKey") == "filter.refract")
            self.assertEqual(old["uniforms"]["refractAmt"], new["uniforms"]["amount"])

    def test_all_grade_presets_are_graded_with_active_parameters(self):
        definition = Path(__file__).resolve().parents[1] / "blender" / "noisemaker_blender" / "effects" / "filter" / "grade.json"
        choices = json.loads(definition.read_text())["globals"]["preset"]["choices"]
        names = {line.strip() for line in EXPECTED.read_text().splitlines() if line.strip()}
        observed = set()
        for choice, value in choices.items():
            name = "filter_grade" if choice == "none" else f"filter_grade_preset_{choice}"
            self.assertIn(name, names)
            passes = [render_pass for render_pass in compile_graph((PROGRAMS / f"{name}.dsl").read_text())["passes"]
                      if render_pass.get("effectKey") == "filter.grade"]
            self.assertTrue(passes, name)
            for render_pass in passes:
                uniforms = render_pass["uniforms"]
                self.assertEqual(value, uniforms["preset"], name)
                self.assertEqual(1, uniforms["alpha"], name)
                self.assertGreater(uniforms["exposure"], 0, name)
                self.assertGreater(uniforms["contrast"], 0, name)
                observed.add(uniforms["preset"])
        self.assertEqual(set(choices.values()), observed)

    def test_expected_parity_manifest_is_unique_and_resolves(self):
        names = [line.strip() for line in EXPECTED.read_text().splitlines() if line.strip()]
        self.assertEqual(372, len(names))
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual([], [name for name in names if not (PROGRAMS / f"{name}.dsl").exists()])
        # The lens and bloom filters and the north_star chain are graded cases,
        # not just ad-hoc measurements.
        self.assertTrue({"lens", "bloom", "north_star"} <= set(names))

    def test_every_tracked_program_is_in_a_parity_manifest(self):
        names = {line.strip() for line in EXPECTED.read_text().splitlines() if line.strip()}
        three_d = Path(__file__).with_name("3d-expected.txt")
        names.update(line.strip() for line in three_d.read_text().splitlines() if line.strip())
        self.assertEqual({path.stem for path in PROGRAMS.glob("*.dsl")}, names)

    def test_all_new_effect_defaults(self):
        missing = [effect for effect in NEW_EFFECTS if {} not in call_arguments(effect)]
        self.assertEqual([], missing)

    def test_frozen_reference_cases(self):
        missing = []
        for effect, cases in REFERENCE_CASES.items():
            actual = call_arguments(effect)
            for expected in cases:
                if expected not in actual:
                    missing.append(f"{effect}:{expected}")
        self.assertEqual([], missing)

    def test_normalize_tables_match_effect_definitions(self):
        # normalize() is what turns a fixture call argument into the compared
        # value, so a stale CHOICES or DEFAULTS entry silently rewrites every
        # matrix row for that effect instead of failing.
        for (effect, param), table in CHOICES.items():
            spec = effect_globals(effect)[param]
            self.assertEqual({str(index): name for name, index in spec["choices"].items()}, table, effect)
        for effect, defaults in DEFAULTS.items():
            for param, name in defaults.items():
                self.assertIn(name, CHOICES[(effect, param)].values(), effect)
                normalized = normalize(effect, param, name)
                self.assertEqual(name, normalized, effect)

    def test_defaults_are_the_declared_effect_defaults(self):
        # A DEFAULTS entry naming another valid choice still resolves through
        # normalize(), so every row that omits the argument would silently
        # grade a different variant than the shipped effect uses.
        for effect, defaults in DEFAULTS.items():
            declared = effect_globals(effect)
            self.assertEqual(
                defaults,
                {param: {index: name for name, index in declared[param]["choices"].items()}[declared[param]["default"]]
                 for param in defaults},
                effect)

    def assert_matrix(self, effect, params, expected):
        actual = fixture_values(effect, params)
        self.assertTrue(expected <= actual, f"{effect} missing {sorted(expected - actual)}")

    def test_extrude_type_by_depth_source(self):
        self.assert_matrix("extrude", ("type", "depthSource"), {(t, d) for t in ("blocks", "pyramids") for d in ("luminance", "random")})

    def test_halftone_live_mode_by_pattern(self):
        self.assert_matrix("halftone", ("mode", "pattern"), {("color", "dot"), ("mono", "dot"), ("mono", "line"), ("mono", "circle")})

    def test_morphology_mode_by_shape(self):
        self.assert_matrix("morphology", ("mode", "shape"), {(m, s) for m in ("dilate", "erode") for s in ("square", "round")})

    def test_wind_method_by_direction(self):
        self.assert_matrix("wind", ("method", "direction"), {(m, d) for m in ("wind", "blast", "stagger") for d in ("fromLeft", "fromRight")})

    def test_error_diffusion_branch(self):
        self.assertIn("errorDiffusion", {row[0] for row in fixture_values("dither", ("type",))})

    def test_directional_blur_nondefault_parameters(self):
        self.assertTrue(any("angle: 37" in source and "distance: 75" in source for source in effect_sources("directionalBlur")))

    def test_plastic_wrap_nondefault_light_direction(self):
        self.assertTrue(any("lightDirection: vec3(" in source for source in effect_sources("plasticWrap")))

    def test_spin_blur_off_center(self):
        self.assertTrue(any("centerX: 0.35" in source and "centerY: 0.3" in source for source in effect_sources("spinBlur")))

if __name__ == "__main__":
    unittest.main()
