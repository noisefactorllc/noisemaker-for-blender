#!/usr/bin/env python3
"""The injected export-kit program reaches the bake compiler (2.x only).

The kit ships one DSL file next to bake.py: ``export-kit/kit.config.json`` declares
``inject: {type: "dsl-file", target: "program.dsl"}`` and ``export-kit/kit/bake.template.py``
opens ``os.path.join(HERE, "program.dsl")``. The product side of that seam is
``NOISEMAKER_OT_bake`` -> ``_read_source(op, ...)`` -> ``compile_graph(src, with_seed=True)``
in blender/noisemaker_blender/ops/bake.py.

``ops.bake`` imports ``bpy`` at module top, which only exists inside Blender. So that intake
is exercised in a CHILD process: this module never stubs ``bpy``, never touches
``sys.modules`` and never imports ``ops.bake`` in the parent, so shared-discovery runs of
the other parity suites cannot inherit a fake ``bpy`` (that contamination is what broke
test_live_lifecycle/test_render_session). The child writes the DSL to a real
``program.dsl`` in a TemporaryDirectory and reads it back through the production loader.
"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
BLENDER = REPO / "blender"
KIT_CONFIG = REPO / "export-kit" / "kit.config.json"
BAKE_TEMPLATE = REPO / "export-kit" / "kit" / "bake.template.py"

# Runs with a stub bpy ALREADY installed in sys.modules of the child only.
CHILD = r'''
import json, sys, tempfile, types
from pathlib import Path

repo = Path(sys.argv[1]); sys.path.insert(0, str(repo / "blender"))

fake = types.ModuleType("bpy")
fake.types = types.SimpleNamespace(Operator=object)
fake.props = types.SimpleNamespace(
    StringProperty=lambda **k: "", IntProperty=lambda **k: 0,
    FloatProperty=lambda **k: 0.0, BoolProperty=lambda **k: False)
fake.path = types.SimpleNamespace(abspath=lambda p: p)
# Blender's bpy.data.texts is a name-keyed collection whose .get() returns None
# for an absent name; a dict gives the loader that same surface (and can be
# populated when a Text block is meant to exist).
fake.data = types.SimpleNamespace(images=None, texts={})
sys.modules["bpy"] = fake

from noisemaker_blender.compiler import compile, compile_graph
from noisemaker_blender.ops import bake

PROGRAM = ('search synth\nmigration 12\n'
           'noise(octaves: 2.5, _id: "hero").write(o0)\nrender(o0)\n')
# The Deck 2.5 seeded particle program: same file intake, different DSL text.
POINTS_PROGRAM = ('search synth, points, render\nseed 7\n'
                  'noise().pointsEmit(_id: "emit").life().pointsRender().write(o0)\nrender(o0)\n')
POINTS_CONTROL = ('search synth, points, render\nseed 7\n'
                  'noise().pointsEmit().life().pointsRender().write(o0)\nrender(o0)\n')
UNSUPPORTED = 'search synth\nshaders 99\nnoise(octaves: 2.5).write(o0)\nrender(o0)\n'
POINTS_LABEL = "emit"


def intake(text):
    """Write the kit program to the injected filename; let the operator read it."""
    target = json.loads((repo / "export-kit/kit.config.json").read_text())["inject"]["target"]
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / target
        path.write_text(text)
        op = types.SimpleNamespace(dsl="", text_name="", filepath=str(path))
        source, error = bake._read_source(op, None)
        assert error is None, error
        assert source == path.read_text(), "operator did not read program.dsl off disk"
        assert Path(op.filepath).name == "program.dsl"
        return source


def points_deposits(graph):
    """The pointsRender deposit passes; velocity-free draws land here."""
    return [p for p in graph["passes"]
            if p.get("func") == "pointsRender" and p.get("progName") == "deposit"]


def points_emitter_step(plan):
    """The chain's emitter step: keyed ``pointsEmit_1``, or renamed to the label."""
    for step in plan["plans"][0]["chain"]:
        key = step.get("keyName") or ""
        if "pointsEmit" in key or key == POINTS_LABEL:
            return step
    raise AssertionError("no emitter step: %r" % (plan["plans"][0]["chain"],))


def points_facts(source):
    """One DSL text -> authored seed, draw bindings, and the plan's emitter step."""
    graph, seed = compile_graph(intake(source), with_seed=True)
    plan = compile(intake(source))
    emit = points_emitter_step(plan)
    draws = points_deposits(graph)
    assert draws, "no pointsRender deposit pass"
    return {
        "seed": seed,
        "seed_is_int": isinstance(seed, int) and not isinstance(seed, bool),
        "surface": graph["renderSurface"],
        "draw_count": len(draws),
        "draw_xyz": sorted({p["inputs"]["xyzTex"] for p in draws}),
        "draw_rgba": sorted({p["inputs"]["rgbaTex"] for p in draws}),
        "draw_inputs": sorted({k for p in draws for k in p["inputs"]}),
        "emit_key": emit["keyName"],
        "emit_id": (emit.get("args") or {}).get("_id"),
    }


out = {"target": json.loads((repo / "export-kit/kit.config.json").read_text())["inject"]["target"]}

graph, seed = compile_graph(intake(PROGRAM), with_seed=True)
out["seed_is_int"] = isinstance(seed, int) and not isinstance(seed, bool)
noise = next(p for p in graph["passes"] if p.get("effectKey") == "synth.noise")
out["octaves"] = noise["uniforms"]["octaves"]
out["octaves_is_int"] = isinstance(noise["uniforms"]["octaves"], int)
out["render_surface"] = graph["renderSurface"]
step = compile(PROGRAM)["plans"][0]["chain"][0]
out["key_name"] = step["keyName"]
out["arg_id"] = step["args"]["_id"]

out["points_labelled"] = points_facts(POINTS_PROGRAM)
out["points_control"] = points_facts(POINTS_CONTROL)

try:
    compile_graph(intake(UNSUPPORTED), with_seed=True)
except SyntaxError as exc:
    out["unsupported_code"] = (getattr(exc, "diagnostic", None) or {}).get("code")
else:
    out["unsupported_code"] = None
out["backend_imported"] = "noisemaker_blender.backend.gpu_backend" in sys.modules

# --- loader contract: precedence and error text on the same seam ------------
def compile_error(source):
    try:
        compile_graph(source, with_seed=True)
    except Exception as exc:                      # lex/parse/validate
        return str(exc)
    return None


def loader_facts():
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "program.dsl"
        path.write_bytes(b"\xef\xbb\xbf" + PROGRAM.encode("utf-8"))
        facts = {}

        # A UTF-8 BOM (a Windows editor writing program.dsl) must not reach the
        # compiler: it is stripped by the loader, so the graph is unchanged.
        op = types.SimpleNamespace(dsl="", text_name="", filepath=str(path))
        source, error = bake._read_source(op, None)
        facts["bom_error"] = error
        facts["bom_file_extra_bytes"] = len(path.read_bytes()) - len(source.encode("utf-8"))
        facts["plain_source"] = PROGRAM
        facts["bom_starts_midword"] = source[:1] == "\ufeff"
        facts["bom_head"] = source[:12]
        facts["bom_error_text"] = compile_error(source)
        graph, seed = compile_graph(source, with_seed=True)
        facts["bom_surface"] = graph["renderSurface"]
        facts["bom_seed"] = seed
        facts["bom_passes"] = len(graph["passes"])
        noise = next(p for p in graph["passes"] if p.get("effectKey") == "synth.noise")
        facts["bom_octaves"] = noise["uniforms"]["octaves"]

        # BOM-prefixed file == the same program compiled from plain text.
        base_graph, base_seed = compile_graph(PROGRAM, with_seed=True)
        facts["bom_matches_plain"] = [
            len(graph["passes"]) == len(base_graph["passes"]),
            seed == base_seed,
            graph["renderSurface"] == base_graph["renderSurface"],
            graph["passes"] == base_graph["passes"],
        ]

        # Without the strip the BOM reaches the lexer: that is what the loader
        # is protecting the graph from, so pin the failure it prevents.
        facts["raw_bom_error_text"] = compile_error("\ufeff" + PROGRAM)

        # Explicit op.dsl wins over a filepath that does not exist.
        op = types.SimpleNamespace(dsl=PROGRAM, text_name="", filepath="/nonexistent/x.dsl")
        facts["dsl_wins"] = bake._read_source(op, None)

        # A named Text block that is not loaded reports the name, not "no source".
        op = types.SimpleNamespace(dsl="", text_name="program.dsl", filepath="")
        facts["missing_text"] = bake._read_source(op, None)[1]

        # A missing Text block does not silently fall through to op.filepath.
        op = types.SimpleNamespace(dsl="", text_name="gone", filepath=str(path))
        facts["missing_text_beats_file"] = bake._read_source(op, None)[1]

        # No source at all.
        op = types.SimpleNamespace(dsl="", text_name="", filepath="")
        facts["no_source"] = bake._read_source(op, None)[1]

        # A set-but-absent file names the path it tried instead of "no source".
        gone = str(Path(tmp) / "absent.dsl")
        facts["missing_file"] = bake._read_source(
            types.SimpleNamespace(dsl="", text_name="", filepath=gone), None)[1]
        facts["missing_file_names_path"] = gone in facts["missing_file"]

        # Scene settings are the fallback in FILE mode when op.filepath is unset.
        st = types.SimpleNamespace(source_mode="FILE", filepath=str(path), text=None)
        scene_source, scene_error = bake._read_source(
            types.SimpleNamespace(dsl="", text_name="", filepath=""), st)
        facts["scene_file"] = [scene_error, scene_source == PROGRAM]
    return facts

out["loader"] = loader_facts()

print(json.dumps(out))
'''


class KitProgramTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.found = cls.run_child()

    @classmethod
    def run_child(cls):
        with tempfile.TemporaryDirectory() as tmp:
            script = Path(tmp) / "kit_intake_probe.py"
            script.write_text(CHILD)
            proc = subprocess.run([sys.executable, str(script), str(REPO)],
                                  capture_output=True, text=True, timeout=300)
        if proc.returncode != 0:
            raise AssertionError("child failed:\n%s\n%s" % (proc.stdout, proc.stderr))
        return json.loads(proc.stdout.strip().splitlines()[-1])

    def test_parent_stays_clean_of_bpy_and_the_bake_operator(self):
        # Shared discovery must not see a stub module or the bake module from this test.
        self.assertNotIn("bpy", sys.modules)
        self.assertNotIn("noisemaker_blender.ops.bake", sys.modules)
        self.assertNotIn("noisemaker_blender.backend.gpu_backend", sys.modules)

    def test_injected_target_is_the_file_the_bake_opens(self):
        inject = json.loads(KIT_CONFIG.read_text())["inject"]
        self.assertEqual((inject["type"], inject["target"]), ("dsl-file", "program.dsl"))
        template = BAKE_TEMPLATE.read_text()
        self.assertIn('os.path.join(HERE, "program.dsl")', template)
        self.assertIn("filepath=DSL_PATH", template)
        self.assertEqual(self.found["target"], "program.dsl")

    def test_program_compiles_through_the_bake_intake(self):
        self.assertTrue(self.found["seed_is_int"])
        self.assertEqual(self.found["octaves"], 3)
        self.assertTrue(self.found["octaves_is_int"])
        self.assertEqual(self.found["render_surface"], "o0")
        # The graph drops _id; the compiled plan keeps the hero id.
        self.assertEqual(self.found["key_name"], "hero")
        self.assertEqual(self.found["arg_id"], "hero")

    def test_points_program_compiles_through_the_bake_intake(self):
        labelled = self.found["points_labelled"]
        self.assertTrue(labelled["seed_is_int"])
        # The authored `seed 7`, not a drawn one, reaches the graph and the plan.
        self.assertEqual(labelled["seed"], 7)
        self.assertEqual(labelled["surface"], "o0")
        # The _id survives intake to the compiled plan's emitter step.
        self.assertEqual(labelled["emit_key"], "emit")
        self.assertEqual(labelled["emit_id"], "emit")

    def test_points_render_consumes_the_labelled_xyz_and_rgba(self):
        labelled = self.found["points_labelled"]
        emit = "id_emit@render.pointsEmit"
        self.assertEqual(labelled["draw_count"], 3)
        self.assertEqual(labelled["draw_xyz"], ["global_xyz_" + emit])
        self.assertEqual(labelled["draw_rgba"], ["global_rgba_" + emit])
        # Position and colour only; the draw never binds velocity.
        self.assertEqual(labelled["draw_inputs"], ["rgbaTex", "xyzTex"])
        for run in (self.found["points_labelled"], self.found["points_control"]):
            self.assertEqual(run["seed"], 7)

    def test_plain_emitter_control_uses_node_scoped_particles(self):
        control = self.found["points_control"]
        self.assertEqual(control["seed"], 7)
        self.assertEqual(control["surface"], "o0")
        self.assertEqual(control["draw_count"], 3)
        self.assertEqual(control["draw_xyz"], ["global_xyz_node_1"])
        self.assertEqual(control["draw_rgba"], ["global_rgba_node_1"])
        self.assertEqual(control["draw_inputs"], ["rgbaTex", "xyzTex"])
        self.assertIsNone(control["emit_id"])

    def test_unsupported_shaders_version_fails_before_execution(self):
        self.assertEqual(self.found["unsupported_code"], "P014")
        self.assertFalse(self.found["backend_imported"])

    def test_loader_strips_bom_before_the_compiler_sees_it(self):
        loader = self.found["loader"]
        self.assertIsNone(loader["bom_error"])
        # The file carries the BOM but the returned text does not: exactly those
        # 3 bytes are gone, so line 1 is "search synth" and not "\ufeffsearch".
        self.assertEqual(loader["bom_file_extra_bytes"], 3)
        self.assertFalse(loader["bom_starts_midword"])
        self.assertEqual(loader["bom_head"], "search synth")
        self.assertEqual(loader["bom_head"], loader["plain_source"][:12])
        # The stripped source compiles exactly like the plain program...
        self.assertIsNone(loader["bom_error_text"])
        self.assertEqual(loader["bom_surface"], "o0")
        self.assertEqual(loader["bom_octaves"], 3)
        self.assertEqual(loader["bom_matches_plain"], [True, True, True, True])
        # ...and the same program keeps compiling when the BOM is handed to the
        # lexer directly, so the strip is a normalisation, not a repair.
        self.assertIsNone(loader["raw_bom_error_text"])

    def test_loader_resolution_order_and_error_text(self):
        loader = self.found["loader"]
        program = loader["plain_source"]
        # Explicit op.dsl is used verbatim and short-circuits a bad filepath.
        self.assertEqual(loader["dsl_wins"], [program, None])
        # An absent file names the path that was tried.
        self.assertIn("DSL file not found", loader["missing_file"])
        self.assertTrue(loader["missing_file_names_path"])
        # A named-but-absent Text block is an error in its own right, and it
        # does not fall through to a perfectly readable op.filepath.
        self.assertIn("program.dsl", loader["missing_text"])
        self.assertIn("gone", loader["missing_text_beats_file"])
        self.assertNotIn("DSL file not found", loader["missing_text_beats_file"])
        # Only when nothing at all was set is the "pick a source" message used.
        self.assertIn("No DSL source set", loader["no_source"])
        # Scene settings still supply the file in FILE mode.
        self.assertEqual(loader["scene_file"], [None, True])


if __name__ == "__main__":
    unittest.main()
