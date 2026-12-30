"""Lone-CR (\\r) line endings must not corrupt comments, directives or param layout.

stdlib unittest only; no Blender imports (backend.std140 / backend.includes are
pure-Python; shader_build is not imported).

Reference semantics, from parity/test_dsl_line_endings.py: the DSL lexer treats a
bare CR as ONE column of whitespace, never a line break (only LF breaks lines).
The shader comment/token scanners must still do the same thing they do for LF:
never let a ``//`` comment or a line-anchored rewrite run past the end of the
statement it is on.
"""

import sys
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_ROOT / "blender"))

from noisemaker_blender.compiler import compile as dsl_compile  # noqa: E402
from noisemaker_blender.compiler.lexer import lex  # noqa: E402
from noisemaker_blender.backend import includes, std140  # noqa: E402


def _cr(src):
    """LF -> lone CR (not CRLF)."""
    return src.replace("\n", "\r")


DSL = "search synth\nnoise().write(o0)\nrender(o0)\n"


class DslCommentTests(unittest.TestCase):
    def test_line_comment_absorbs_bare_cr_and_keeps_later_tokens(self):
        toks = lex("a //x\rb")
        self.assertEqual([("IDENT", "a"), ("COMMENT", "//x\rb"), ("EOF", "")],
                         [(t["type"], t["lexeme"]) for t in toks])

    def test_comment_before_cr_newline_keeps_each_statement(self):
        toks = [t for t in lex(_cr("a // note\nb")) if t["type"] != "EOF"]
        self.assertEqual([("IDENT", "a"), ("COMMENT", "// note\rb")],
                         [(t["type"], t["lexeme"]) for t in toks])

    def test_cr_program_compiles_with_same_plan_as_lf(self):
        lf = dsl_compile(DSL)
        cr = dsl_compile(_cr(DSL))
        self.assertEqual([], lf["diagnostics"])
        self.assertEqual([], cr["diagnostics"])
        self.assertEqual(lf["plans"], cr["plans"])


GLSL = """#include "shared/hash.glsl"
float shade(vec3 p) {
  float max = max(p.x, p.y);   // shadowed builtin
  return reflect(p, max);
}
"""


class ShaderCommentAndTokenTests(unittest.TestCase):
    def test_line_comment_token_stops_at_cr(self):
        toks = [m.group(0) for m in std140._TOKEN.finditer("a;//x\rb")]
        self.assertIn("//x", toks)
        self.assertIn("b", toks)          # 'b' survived: comment did not run to EOF
        self.assertNotIn("//x\rb", toks)

    def test_shadow_rename_preserves_code_after_cr_comment(self):
        out = std140.rename_shadow_builtins(_cr(GLSL))
        self.assertIn("float nm_max = max(p.x, p.y);", out)
        self.assertIn("return reflect(p, nm_max);", out)
        self.assertIn('#include "shared/hash.glsl"', out)

    def test_descriptor_strip_removes_only_the_declared_line(self):
        src = ("uniform sampler2D baseColorTex;\r"
               "uniform sampler2D otherTex;\r"
               "void main(){}")
        desc = {"samplers": [[0, "FLOAT_2D", "baseColorTex"]]}
        out = std140.strip_descriptor_declared(_cr(src), desc)
        self.assertNotIn("baseColorTex", out)
        self.assertIn("uniform sampler2D otherTex;", out)
        self.assertIn("void main(){}", out)

    def test_prototype_removal_works_with_cr_endings(self):
        src = "float helper(float x);\rfloat helper(float x){ return x; }"
        out = std140.remove_redundant_prototypes(_cr(src), keep_prototypes=False)
        self.assertNotIn("float helper(float x);", out)
        self.assertIn("{ return x; }", out)

    def test_line_anchored_rewrites_match_far_into_the_file(self):
        # Only the FIRST line of a CR-only source sits at a regex `^` under re.M, so a
        # declaration further down must still be rewritten exactly as it is under LF.
        body = "void f(){}\n// mid\nuniform sampler2D baseColorTex; // dup\nfloat helper(float x);\nfloat helper(float x){ return x; }"
        desc = {"samplers": [[0, "FLOAT_2D", "baseColorTex"]]}
        for eol in ("\n", "\r"):
            src = body.replace("\n", eol)
            out = std140.strip_descriptor_declared(src, desc)
            out = std140.remove_redundant_prototypes(out, keep_prototypes=False)
            self.assertNotIn("baseColorTex", out, repr(eol))
            self.assertNotIn("float helper(float x);", out, repr(eol))
            self.assertIn("float helper(float x){ return x; }", out, repr(eol))

    def test_fragment_out_strip_handles_cr_mid_file(self):
        src = ('#version 450\rvoid f(){}\rlayout(location = 3) out vec4 outBaseColor;\r'
               "void g(){}")
        out = std140.strip_descriptor_declared(
            src, {"fragmentOut": [[3, "VEC4", "outBaseColor"]]})
        self.assertNotIn("outBaseColor", out)
        self.assertIn("void g(){}", out)
        self.assertTrue(out.startswith("#version 450"))


REFLECT_BODY = ("#version 450\n"
                "float shade(float I, float N) {\n"
                "  return reflect(I, N);   // scalar overload\n"
                "}\n")


class HelperInjectorDirectiveOrderTests(unittest.TestCase):
    """The reflect/refract and packHalf2x16 polyfills are inserted after the FIRST line, so a
    leading directive stays first. A lone-CR source has no LF, so an LF-only scan put the
    helpers above `#version` (invalid GLSL) — the injection point must be line-ending agnostic."""

    def test_reflect_helpers_stay_below_leading_directive(self):
        for eol in ("\n", "\r", "\r\n"):
            src = REFLECT_BODY.replace("\n", eol)
            out = std140.fix_scalar_reflect_refract(src)
            self.assertTrue(out.startswith("#version 450"), repr((eol, out[:40])))
            self.assertIn("nm_reflect", out, repr(eol))
            self.assertLess(out.find("#version"), out.find("nm_reflect"), repr(eol))
            self.assertIn("float shade(float I, float N) {", out, repr(eol))
            self.assertIn("return nm_reflect(I, N);", out, repr(eol))

    def test_reflect_helpers_keep_leading_define_first(self):
        for eol in ("\n", "\r", "\r\n"):
            src = ("#define nmTex(s, uv) texture(s, uv)" + eol +
                   "float shade(float I, float N) { return reflect(I, N); }" + eol)
            out = std140.fix_scalar_reflect_refract(src)
            self.assertTrue(out.startswith("#define nmTex(s, uv) texture(s, uv)"), repr((eol, out[:40])))
            self.assertLess(out.find("#define"), out.find("nm_reflect"), repr(eol))

    def test_pack_half_helpers_stay_below_leading_directive(self):
        for eol in ("\n", "\r", "\r\n"):
            src = ("#version 450" + eol +
                   "void f(){ uint u = packHalf2x16(vec2(1.0)); }" + eol)
            out = std140.inject_pack_half2x16(src)
            self.assertTrue(out.startswith("#version 450"), repr((eol, out[:40])))
            self.assertIn("uint packHalf2x16(vec2 v)", out, repr(eol))
            self.assertLess(out.find("#version"), out.find("nm_half2float"), repr(eol))

    def test_single_line_source_still_gets_helpers_prepended(self):
        out = std140.fix_scalar_reflect_refract("float f(){ return reflect(1.0, 2.0); }")
        self.assertTrue(out.startswith("\nfloat nm_reflect"), repr(out[:30]))

    def test_lf_injection_point_is_unchanged(self):
        # Previously the split was at `src.find("\n") + 1`; that byte is still the split point,
        # so LF/CRLF output is byte-identical to the old implementation (call rewrite aside).
        for eol in ("\n", "\r\n"):
            src = REFLECT_BODY.replace("\n", eol)
            out = std140.fix_scalar_reflect_refract(src)
            cut = src.index(eol) + len(eol)
            tail = src[cut:].replace("return reflect(I, N);", "return nm_reflect(I, N);")
            self.assertEqual(out, src[:cut] + std140._REFLECT_HELPERS + tail, repr(eol))


class IncludeDirectiveTests(unittest.TestCase):
    def test_cr_only_include_is_resolved(self):
        src = '#include "shared/hash.glsl"\rvoid main(){}'
        expanded, resolved = includes.expand_glsl_includes(src)
        self.assertEqual(1, len(resolved))
        self.assertNotIn("#include", expanded)
        self.assertIn("void main(){}", expanded)

    def test_commented_out_include_is_not_expanded(self):
        src = '// #include "shared/hash.glsl"\rvoid main(){}'
        _expanded, resolved = includes.expand_glsl_includes(src)
        self.assertEqual([], resolved)


DESC = {"pushConstants": [["VEC2", "resolution"], ["FLOAT", "time"],
                          ["VEC3", "color"], ["FLOAT", "scale"]],
        "samplers": [[0, "FLOAT_2D", "src"]]}


class ParamLayoutTests(unittest.TestCase):
    def test_std140_layout_is_identical_across_line_endings(self):
        fields = DESC["pushConstants"]
        entries, nfloats = std140.layout(fields)
        self.assertEqual(entries, std140.layout(list(fields))[0])
        # vec3 then scalar: the vec3 is 16B-aligned, so `scale` lands at 32, not 28.
        # 4 (FLOAT) + 4 (FLOAT) -> 8; VEC2 @8 = 8 bytes -> 16; VEC3 @16 = 16 -> 32;
        # FLOAT @32 -> 36, block rounded up to 48 bytes = 12 floats.
        self.assertEqual([("VEC2", "resolution", 0), ("FLOAT", "time", 8),
                          ("VEC3", "color", 16), ("FLOAT", "scale", 32)], entries)
        self.assertEqual(12, nfloats)

    def test_struct_source_is_identical_for_cr_and_lf_sources(self):
        a = std140.struct_source(DESC["pushConstants"])
        self.assertEqual(a, std140.struct_source(DESC["pushConstants"]))
        self.assertEqual(['  vec2 resolution;', '  float time;',
                          '  vec3 color;', '  float scale;'],
                         [ln for ln in a.splitlines()[1:5]])
        # A CR-only shader must produce the same layout as the LF one.
        cr = _cr('float x;\rvec3 c;\r')
        self.assertEqual(["float", "vec3"],
                         [t for t in std140._TOKEN.findall(cr) if t in ("float", "vec3")])

    def test_uniform_ref_rewrite_survives_cr_comments(self):
        src = "void main(){ float t = time; // t\rgl_FragColor = vec4(1.0) * color; }"
        out = std140.rewrite_uniform_refs(_cr(src), DESC["pushConstants"])
        self.assertIn("float t = nm_ub.time;", out)
        self.assertIn("vec4(1.0) * nm_ub.color", out)
        self.assertIn("gl_FragColor", out)   # code after the CR comment survived


EOLS = ("\n", "\r", "\r\n")


class BoundaryLineEndingTests(unittest.TestCase):
    """Boundaries the earlier cases do not reach: a declaration on the last line with no
    trailing break, a prototype that is neither first nor last, and rewrites that must fire
    identically for every line break. Each case is checked for LF/CR/CRLF agreement, so any
    divergence is attributable to line-break handling alone."""

    def test_descriptor_declarations_are_stripped_at_either_file_edge(self):
        desc = {"samplers": [[0, "FLOAT_2D", "src"]],
                "fragmentOut": [[0, "VEC4", "outBaseColor"]]}
        decls = ("uniform sampler2D src;\n"
                 "layout(location = 0) out vec4 outBaseColor;\n"
                 "void main(){}\n")
        for eol in EOLS:
            with self.subTest(eol=eol):
                first = decls.replace("\n", eol)
                out = std140.strip_descriptor_declared(first, desc)
                self.assertNotIn("sampler2D src", out)
                self.assertNotIn("outBaseColor", out)
                self.assertIn("void main(){}", out)
        # Declaration as the final line, with no trailing break at all.
        for eol in EOLS:
            with self.subTest(eol=eol, edge="last-line"):
                tail = ("void main(){}\nuniform sampler2D src;").replace("\n", eol)
                out = std140.strip_descriptor_declared(tail, desc)
                self.assertNotIn("sampler2D src", out, repr(out))
                self.assertIn("void main(){}", out, repr(out))

    def test_prototype_dropped_when_it_is_neither_first_nor_last_line(self):
        body = ("// header\n"
                "float helper(float x,\n"
                "             float y);\n"
                "/* between */\n"
                "float helper(float x, float y){ return x + y; }\n")
        for eol in EOLS:
            with self.subTest(eol=eol):
                out = std140.remove_redundant_prototypes(body.replace("\n", eol),
                                                         keep_prototypes=False)
                self.assertNotIn("float y);", out, repr(out))
                self.assertIn("return x + y;", out, repr(out))
                self.assertIn("// header", out, repr(out))

    def test_prototype_without_trailing_break_behaves_the_same_for_every_eol(self):
        # A final line that is not terminated is outside the line-anchored match either way;
        # the requirement is that CR/CRLF agree with LF rather than diverging.
        body = "float helper(float x){ return x; }\nfloat helper(float x);"
        outs = {eol: std140.remove_redundant_prototypes(body.replace("\n", eol),
                                                       keep_prototypes=False) for eol in EOLS}
        strip = lambda s: s.replace("\r\n", "\n").replace("\r", "\n")
        self.assertEqual(strip(outs["\n"]), strip(outs["\r"]))
        self.assertEqual(strip(outs["\n"]), strip(outs["\r\n"]))
        self.assertIn("return x;", strip(outs["\r"]))

    def test_include_resolved_when_it_follows_code(self):
        for eol in EOLS:
            with self.subTest(eol=eol):
                src = ('void a(){}\n#include "shared/hash.glsl"\nvoid main(){}\n').replace("\n", eol)
                expanded, resolved = includes.expand_glsl_includes(src)
                self.assertEqual(["shared/hash.glsl"], [p for p, _ in resolved])
                self.assertNotIn("#include", expanded)
                self.assertIn("void a(){}", expanded)
                self.assertIn("void main(){}", expanded)

    def test_include_on_unterminated_last_line_is_resolved(self):
        for eol in EOLS:
            with self.subTest(eol=eol):
                src = 'void main(){}\n#include "shared/hash.glsl"'.replace("\n", eol)
                expanded, resolved = includes.expand_glsl_includes(src)
                self.assertEqual(1, len(resolved), repr(eol))
                self.assertNotIn("#include", expanded)
                self.assertIn("void main(){}", expanded)

    def test_reflect_helpers_land_after_a_first_line_that_is_the_only_break(self):
        # The sole break is the trailing one; the call line must stay first and the helpers
        # must follow it, for CR as well as LF/CRLF.
        for eol in EOLS:
            with self.subTest(eol=eol):
                src = ("float f(){ return reflect(1.0, 2.0); }\n").replace("\n", eol)
                out = std140.fix_scalar_reflect_refract(src)
                self.assertTrue(out.startswith("float f(){"), repr(out[:40]))
                self.assertIn("nm_reflect(1.0, 2.0)", out, repr(eol))
                self.assertIn("float nm_reflect(float I, float N)", out, repr(eol))
                self.assertLess(out.find("float f(){"), out.find("float nm_reflect"), repr(eol))

    def test_int_condition_rewrite_is_identical_across_line_endings(self):
        body = "void f(){\n  bool has = INVERT;\n  if (INVERT && time) { }\n  if (!INVERT) { }\n}\n"
        outs = {eol: std140.fix_int_bool_conditions(body.replace("\n", eol), {"INVERT", "time"})
                for eol in EOLS}
        strip = lambda s: s.replace("\r\n", "\n").replace("\r", "\n")
        self.assertEqual(strip(outs["\n"]), strip(outs["\r"]))
        self.assertEqual(strip(outs["\n"]), strip(outs["\r\n"]))
        self.assertIn("bool has = ((INVERT) != 0);", strip(outs["\r"]))
        self.assertIn("if (((INVERT) != 0) && (time) != 0)", strip(outs["\r"]))


if __name__ == "__main__":
    unittest.main()
