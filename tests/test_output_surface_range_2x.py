"""Blender 2.x DSL: o0-o7 output-surface range parity and ref-family parity.

Pins the port lexer/parser to the canonical noisemaker 2.x reference
(``shaders/src/lang/lexer.js`` rule 4 / ``parser.js``, live-verified against
``noisemaker-2.x shaders/tests/test_output_surface_range.js``):

  * the output-surface boundaries ``o0`` and ``o7`` compile cleanly in
    read/write/render -- ``read(o0).write(o7)`` then ``render(o7)``;
  * output surfaces outside ``o0``-``o7`` (``render(o8)``,
    ``read(o99).write(o0)``, ``read(o0).write(o10)``) are rejected by the
    lexer with L004, whose message and location name the offending surface;
  * output-shaped *member* segments (``foo.o0``/``foo.o7``/``foo.o8``/
    ``foo.o99``) stay member access and are never range-checked;
  * non-output ref families (``s99``, ``vol99``, ``geo99``, ``xyz99``,
    ``vel99``, ``rgba99``, ``mesh99``) keep their own ref token types.

Stdlib ``unittest`` only; needs ``blender`` on sys.path so
``noisemaker_blender.compiler`` imports. No Blender GUI, no GPU.
"""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BLENDER_DIR = os.path.join(ROOT, "blender")
if BLENDER_DIR not in sys.path:
    sys.path.insert(0, BLENDER_DIR)

from noisemaker_blender.compiler.compiler import compile_graph  # noqa: E402
from noisemaker_blender.compiler.lexer import lex  # noqa: E402
from noisemaker_blender.compiler.parser import parse_source  # noqa: E402

PRELUDE = "search synth\n"

VALID_RANGE_MSG = "Output surface reference '%s' is out of range; expected o0-o7 at line %d col %d"

NON_OUTPUT_REFS = (
    ("s99", "SOURCE_REF", "SourceRef"),
    ("vol99", "VOL_REF", "VolRef"),
    ("geo99", "GEO_REF", "GeoRef"),
    ("xyz99", "XYZ_REF", "XyzRef"),
    ("vel99", "VEL_REF", "VelRef"),
    ("rgba99", "RGBA_REF", "RgbaRef"),
    ("mesh99", "MESH_REF", "MeshRef"),
)

# write() accepts the spatial/color/mesh refs but not vol/geo (see P005).
WRITABLE_NON_OUTPUT_REFS = ("xyz99", "vel99", "rgba99", "mesh99")


def parse(chain):
    return parse_source(PRELUDE + chain + "\n")


def plan_of(chain):
    plans = parse(chain)["plans"]
    assert isinstance(plans, list) and len(plans) == 1, plans
    return plans[0]


def diag(chain):
    """Parse ``chain`` expecting a diagnostic; return its diagnostic dict."""
    try:
        parse(chain)
    except SyntaxError as exc:  # covers lexer's and parser's SyntaxError_
        diagnostic = getattr(exc, "diagnostic", None)
        if diagnostic is None:
            raise AssertionError("no .diagnostic on %s: %s" % (type(exc).__name__, exc))
        return diagnostic
    raise AssertionError("expected a diagnostic for %r, parsed cleanly" % (chain,))


def ref_tokens(source):
    return [t for t in lex(source) if t["type"] not in ("NEWLINE", "SEMICOLON", "EOF")]


class ValidOutputSurfaceBoundaries(unittest.TestCase):
    """o0 and o7 are the inclusive output-surface boundaries."""

    def test_read_o0_write_o7_render_o7_parses(self):
        program = parse("read(o0).write(o7)\nrender(o7)")
        self.assertEqual(program["render"], {"type": "OutputRef", "name": "o7"})
        plan = program["plans"][0]
        chain = plan["chain"]
        self.assertEqual(chain[0]["type"], "Read")
        self.assertEqual(chain[0]["surface"], {"type": "OutputRef", "name": "o0"})
        self.assertEqual(chain[-1]["type"], "Write")
        self.assertEqual(chain[-1]["surface"], {"type": "OutputRef", "name": "o7"})
        self.assertEqual(plan["write"], {"type": "OutputRef", "name": "o7"})

    def test_read_o0_write_o7_render_o7_compiles(self):
        graph = compile_graph(PRELUDE + "read(o0).write(o7)\nrender(o7)\n")
        self.assertEqual(graph["renderSurface"], "o7")
        self.assertGreaterEqual(len(graph["passes"]), 1)
        self.assertIn("global_o7", [r for p in graph["passes"] for r in p["outputs"].values()])

    def test_both_boundaries_round_trip(self):
        for surface in ("o0", "o7"):
            with self.subTest(surface=surface):
                program = parse("read(%s).write(%s)\nrender(%s)" % (surface, surface, surface))
                self.assertEqual(program["render"]["name"], surface)
                graph = compile_graph(
                    PRELUDE + "read(%s).write(%s)\nrender(%s)\n" % (surface, surface, surface)
                )
                self.assertEqual(graph["renderSurface"], surface)

    def test_every_in_range_surface_lexes_as_output_ref(self):
        for index in range(8):
            with self.subTest(index=index):
                self.assertEqual(
                    [(t["type"], t["lexeme"]) for t in ref_tokens("o%d\n" % index)],
                    [("OUTPUT_REF", "o%d" % index)],
                )


class OutOfRangeOutputSurfaces(unittest.TestCase):
    """Surfaces past o7 are rejected, naming the surface and position."""

    def assert_out_of_range(self, source, lexeme, line, column):
        diagnostic = diag(source)
        self.assertEqual(diagnostic["code"], "L004")
        self.assertEqual(diagnostic["stage"], "lexer")
        self.assertEqual(diagnostic["severity"], "error")
        self.assertEqual(diagnostic["location"], {"line": line, "column": column})
        self.assertEqual(
            diagnostic["message"], VALID_RANGE_MSG % (lexeme, line, column)
        )
        self.assertIn(lexeme, diagnostic["message"])

    def test_render_o8_rejected(self):
        self.assert_out_of_range("render(o8)", "o8", 2, 8)

    def test_read_o99_rejected(self):
        self.assert_out_of_range("read(o99).write(o0)", "o99", 2, 6)

    def test_write_o10_rejected(self):
        self.assert_out_of_range("read(o0).write(o10)", "o10", 2, 16)

    def test_out_of_range_surfaces_never_compile(self):
        for source in ("render(o8)", "read(o99).write(o0)", "read(o0).write(o10)"):
            with self.subTest(source=source):
                with self.assertRaises(SyntaxError):
                    compile_graph(PRELUDE + source + "\n")


class OutputShapedMemberSegments(unittest.TestCase):
    """``foo.oN`` is member access, in or out of the o0-o7 range."""

    def test_member_segments_are_not_range_checked(self):
        for segment in ("o0", "o7", "o8", "o99"):
            with self.subTest(segment=segment):
                tokens = ref_tokens("foo.%s\n" % segment)
                self.assertEqual(
                    [(t["type"], t["lexeme"]) for t in tokens],
                    [("IDENT", "foo"), ("DOT", "."), ("OUTPUT_REF", segment)],
                )

    def test_member_nodes_keep_the_full_path(self):
        for segment in ("o0", "o7", "o8", "o99"):
            with self.subTest(segment=segment):
                args = plan_of("noise(foo.%s).write(o0)" % segment)["chain"][0]["args"]
                self.assertEqual(args, [{"type": "Member", "path": ["foo", segment]}])

    def test_member_segment_after_comment_stays_member(self):
        # A comment between '.' and the ref must not re-expose it to L004.
        tokens = ref_tokens("foo. /*c*/ o99\n")
        types = [t["type"] for t in tokens]
        self.assertEqual(types, ["IDENT", "DOT", "COMMENT", "OUTPUT_REF"])


class NonOutputRefFamilies(unittest.TestCase):
    """s/vol/geo/xyz/vel/rgba/mesh refs keep their own token and node types."""

    def test_ref_families_keep_their_token_type(self):
        for lexeme, token_type, _node_type in NON_OUTPUT_REFS:
            with self.subTest(lexeme=lexeme):
                self.assertEqual(
                    [(t["type"], t["lexeme"]) for t in ref_tokens("%s\n" % lexeme)],
                    [(token_type, lexeme)],
                )

    def test_read_keeps_their_node_type(self):
        for lexeme, _token_type, node_type in NON_OUTPUT_REFS:
            with self.subTest(lexeme=lexeme):
                surface = plan_of("read(%s).write(o0)" % lexeme)["chain"][0]["surface"]
                self.assertEqual(surface, {"type": node_type, "name": lexeme})

    def test_writable_ref_families_keep_their_node_type(self):
        for lexeme in WRITABLE_NON_OUTPUT_REFS:
            with self.subTest(lexeme=lexeme):
                write = plan_of("noise().write(%s)" % lexeme)["chain"][-1]
                self.assertEqual(write["type"], "Write")
                self.assertEqual(write["surface"]["name"], lexeme)
                self.assertNotEqual(write["surface"]["type"], "OutputRef")

    def test_non_output_refs_are_not_range_checked(self):
        # Index 99 only trips L004 for the o-family; the others lex cleanly.
        for lexeme, _token_type, _node_type in NON_OUTPUT_REFS:
            with self.subTest(lexeme=lexeme):
                self.assertIsNotNone(parse("read(%s).write(o0)" % lexeme))


if __name__ == "__main__":
    unittest.main()
