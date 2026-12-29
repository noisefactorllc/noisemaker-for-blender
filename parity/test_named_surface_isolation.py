#!/usr/bin/env python3
"""Named intermediate surfaces stay isolated from each other and from o0..o7.

Canonical 2.x ``write()`` accepts only OUTPUT_REF (o0..o7), XYZ_REF (xyz0..7),
VEL_REF, RGBA_REF, MESH_REF, or ``none`` (shaders/src/lang/parser.js:1392-1406).
SOURCE_REF (s0..s7) is a read-only external source and ``tex0`` is a plain
identifier, so both must be rejected by ``write()`` -- and must never be
silently aliased onto an output surface.

Every named write target lands in its own ``global_<family><n>`` texture.  The
tests below assert that:

  * a named write (xyz0/vel0/rgba0/mesh0) never renders into ``global_o0..o7``;
  * all four named families plus the eight output surfaces stay pairwise
    distinct, and each surface has exactly one distinct producer;
  * each output surface is written by exactly one blit, while a named surface
    may receive one extra *identical* copy -- the reference expander skips the
    trailing ``final_blit_<name>`` only when ``lastInlineWriteTarget.kind ===
    'output'`` (reference/03-expander.md 4.11), so a non-output target
    legitimately emits a redundant no-op copy that must never read or write
    anything else;
  * a cross-chain ``read(o1)`` resolves ``global_o1`` -- the surface actually
    written -- and named surfaces are never resolved as read sources;
  * an unused written surface does not disturb the passes feeding the rendered
    output.

Pure ``compile_graph`` assertions: no Blender, no pytest.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile_graph  # noqa: E402

SEARCH = "search synth\nseed 7\n"
NAMED_FAMILIES = ("xyz", "vel", "rgba", "mesh")
OUTPUTS = tuple("o%d" % i for i in range(8))


def compile_body(body):
    return compile_graph(SEARCH + body)


def passes(body):
    return [(p.get("id"), p.get("program"),
             dict(p.get("inputs") or {}), dict(p.get("outputs") or {}))
            for p in compile_body(body)["passes"]]


def blits(body):
    """``(pass id, src surface, target surface)`` for every blit pass."""
    return [(pid, inputs.get("src"), out["color"])
            for pid, program, inputs, out in passes(body)
            if program == "blit" and "color" in out]


def written_surfaces(body):
    return [target for _, _, target in blits(body)]


def sources_into(surface, body):
    return [src for _, src, target in blits(body) if target == surface]


def src_inputs(body):
    return [inputs.get("src") for _, _, inputs, _ in passes(body)
            if inputs.get("src")]


class NamedSurfaceIsolationTests(unittest.TestCase):
    def test_each_named_family_writes_only_its_own_global(self):
        for family in NAMED_FAMILIES:
            with self.subTest(family=family):
                body = "noise().write(%s0)\nrender(o0)" % family
                surface = "global_%s0" % family
                self.assertEqual(set(written_surfaces(body)), {surface})
                self.assertEqual(set(sources_into(surface, body)),
                                 {"node_0_out"})

    def test_named_write_never_touches_an_output_surface(self):
        for family in NAMED_FAMILIES:
            for index in range(8):
                with self.subTest(family=family, surface=index):
                    body = "noise().write(%s%d)\nrender(o0)" % (family, index)
                    surfaces = set(written_surfaces(body))
                    self.assertEqual(surfaces,
                                     {"global_%s%d" % (family, index)})
                    for out in OUTPUTS:
                        self.assertNotIn("global_%s" % out, surfaces)

    def test_named_surfaces_do_not_collide_with_output_surfaces(self):
        body = ("".join("noise().write(%s%d)\n" % (f, i)
                        for f in NAMED_FAMILIES for i in range(8))
                + "".join("noise().write(%s)\n" % o for o in OUTPUTS)
                + "render(o0)")
        expected = ({"global_%s%d" % (f, i)
                     for f in NAMED_FAMILIES for i in range(8)}
                    | {"global_%s" % o for o in OUTPUTS})
        self.assertEqual(len(expected), 40)
        self.assertEqual(set(written_surfaces(body)), expected)
        # One distinct producer per surface: no surface can shadow another.
        for surface in expected:
            with self.subTest(surface=surface):
                self.assertEqual(len(set(sources_into(surface, body))), 1)
        self.assertEqual(
            len({(src, target) for _, src, target in blits(body)}), 40)
        self.assertEqual(compile_body(body)["renderSurface"], "o0")

    def test_output_surface_one_write_named_surface_gets_identical_noop(self):
        body = "noise().write(xyz0)\nnoise().write(o0)\nrender(o0)"
        self.assertEqual(
            [(src, target) for _, src, target in blits(body)],
            [("node_0_out", "global_xyz0"),
             ("node_0_out", "global_xyz0"),
             ("node_2_out", "global_o0")])
        # The non-output target repeats the exact same copy (the 4.11 dedupe
        # only applies to kind == 'output'), from the same source pass.
        self.assertEqual(
            set(row for row in blits(body) if row[2] == "global_xyz0"),
            {("final_blit_xyz0", "node_0_out", "global_xyz0"),
             ("node_1_write_blit", "node_0_out", "global_xyz0")})
        # The output target is written exactly once.
        self.assertEqual(sources_into("global_o0", body), ["node_2_out"])
        self.assertEqual(compile_body(body)["renderSurface"], "o0")

    def test_xyz0_and_o0_do_not_alias(self):
        body = "noise().write(xyz0)\nnoise().noise().write(o0)\nrender(o0)"
        self.assertEqual(set(sources_into("global_xyz0", body)),
                         {"node_0_out"})
        self.assertEqual(sources_into("global_o0", body), ["node_3_out"])
        self.assertEqual(compile_body(body)["renderSurface"], "o0")

    def test_two_named_families_at_the_same_index_stay_distinct(self):
        body = ("noise().write(xyz0)\nnoise().noise().write(vel0)\n"
                "noise().noise().noise().write(rgba0)\nrender(o0)")
        self.assertEqual(set(sources_into("global_xyz0", body)),
                         {"node_0_out"})
        self.assertEqual(set(sources_into("global_vel0", body)),
                         {"node_3_out"})
        self.assertEqual(set(sources_into("global_rgba0", body)),
                         {"node_7_out"})
        self.assertEqual(set(written_surfaces(body)),
                         {"global_xyz0", "global_vel0", "global_rgba0"})
        self.assertEqual(compile_body(body)["renderSurface"], "o0")

    def test_cross_chain_read_resolves_the_written_output_surface(self):
        body = "noise().write(o1)\nread(o1).write(o0)\nrender(o0)"
        self.assertEqual(sources_into("global_o0", body), ["global_o1"])
        self.assertEqual(set(written_surfaces(body)),
                         {"global_o1", "global_o0"})
        self.assertEqual(compile_body(body)["renderSurface"], "o0")

    def test_named_surfaces_are_never_read_sources(self):
        # read(<named>) is not an output surface, so it must not resolve to
        # any global_* source and must never alias o0..o7.
        for family in NAMED_FAMILIES:
            with self.subTest(family=family):
                body = ("noise().write(%s1)\nread(%s1).write(o0)\nrender(o0)"
                        % (family, family))
                self.assertEqual(sources_into("global_o0", body), [])
                for out in OUTPUTS:
                    self.assertNotIn("global_%s" % out,
                                     sources_into("global_o0", body))

    def test_unused_named_write_does_not_corrupt_the_rendered_output(self):
        baseline = "noise().noise().write(o0)\nrender(o0)"
        body = "noise().write(mesh0)\nnoise().write(vel0)\n" + baseline
        self.assertEqual(sources_into("global_o0", baseline), ["node_1_out"])
        self.assertEqual(sources_into("global_o0", body), ["node_5_out"])
        src = sources_into("global_o0", body)[0]
        self.assertFalse(src.startswith("global_"),
                         "output surface fed by another surface: %s" % src)
        producer = [program for _, program, _, out in passes(body)
                    if out.get("fragColor") == src]
        self.assertEqual(len(producer), 1)
        self.assertIn("noise", producer[0])
        # Unused named surfaces are never read by anything downstream.
        for surface in ("global_mesh0", "global_vel0"):
            self.assertNotIn(surface, src_inputs(body))
        self.assertEqual(compile_body(body)["renderSurface"], "o0")

    def test_write_rejects_source_surfaces(self):
        for index in range(8):
            with self.subTest(s=index):
                with self.assertRaises(SyntaxError) as caught:
                    compile_body("noise().write(s%d)\nrender(o0)" % index)
                self.assertIn("explicit surface reference",
                              str(caught.exception))

    def test_write_rejects_arbitrary_named_textures(self):
        with self.assertRaises(SyntaxError) as caught:
            compile_body("noise().write(tex0)\nrender(o0)")
        self.assertIn("explicit surface reference", str(caught.exception))

    def test_named_write_is_not_the_render_surface(self):
        for family in NAMED_FAMILIES:
            with self.subTest(family=family):
                body = "noise().write(%s3)\nrender(o0)" % family
                self.assertEqual(compile_body(body)["renderSurface"], "o0")


if __name__ == "__main__":
    unittest.main()
