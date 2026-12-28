"""Shader-source CR parity: ``//`` comments must end at a lone CR as they do at LF.

Scope is the shader preflight/comment scanners only (``backend.includes`` and
``backend.std140``). The DSL lexer is deliberately untouched: its bare CR is one
column of whitespace, never a line break (test_diagnostic_locations.js:10-11).

Stdlib unittest only; no Blender/bpy import (both modules are pure Python).
"""

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "blender"))

from noisemaker_blender.backend import includes, std140  # noqa: E402

EOLS = ("\n", "\r\n", "\r")
DESC = {
    "pushConstants": [["VEC2", "resolution"], ["FLOAT", "time"], ["VEC3", "color"]],
    "samplers": [[0, "FLOAT_2D", "baseColorTex"]],
    "fragmentOut": [[3, "VEC4", "outBaseColor"]],
}


def _norm(text):
    """Line-ending independent view of a transform result (trailing EOF break aside)."""
    return text.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")


def _detect(src):
    """Entry points and uniform/sampler names, via the shared shader token scanner."""
    toks = [t for t in std140._TOKEN.findall(src)
            if not (t.isspace() or t.startswith("//") or t.startswith("/*"))]
    entries, uniforms = [], []
    for i, tok in enumerate(toks):
        if tok == "main" and i and toks[i - 1] == "void":
            entries.append("main")
        if tok == "uniform" and i + 2 < len(toks):
            uniforms.append(toks[i + 2])  # uniform <type> <name>
    return entries, uniforms


SHADER = """#version 450
// leading note
// #include "shared/hash.glsl"
#include "shared/hash.glsl"
#define NOISE_TYPE 2
float helper(float x);
float helper(float x){ float max = max(x, 1.0); return max; }
uniform sampler2D baseColorTex; // declared by the descriptor
layout(location = 3) out vec4 outBaseColor;
layout(std140) uniform { vec4 data[4]; } zones;
void main(){
  float I = helper(time); // time is a uniform
  if (NOISE_TYPE) { gl_FragColor = vec4(I) * color; }
  gl_FragColor += vec4(packHalf2x16(vec2(I)));
}
"""


class CommentScanTests(unittest.TestCase):
    def test_line_comment_never_swallows_following_code(self):
        for eol in EOLS:
            line = "uniform sampler2D tex; // note" + eol + "void main(){}"
            code = [includes._strip_comments_for_directive_scan(ln, False)[0]
                    for ln in line.splitlines()]
            self.assertEqual(["uniform sampler2D tex; ", "void main(){}"], code, repr(eol))

    def test_commented_directives_are_inactive(self):
        for eol in EOLS:
            src = '// #version 450' + eol + '// #include "shared/hash.glsl"' + eol + "void main(){}"
            self.assertEqual([], includes.expand_glsl_includes(src)[1], repr(eol))
            code = [includes._strip_comments_for_directive_scan(ln, False)[0]
                    for ln in src.splitlines()]
            self.assertFalse(any(c.strip().startswith(("#version", "#include")) for c in code), repr(eol))

    def test_block_comment_spanning_cr_hides_include_and_version(self):
        src = '/* #version 450' + "\r" + '#include "shared/hash.glsl" */' + "\r" + "void main(){}"
        self.assertEqual([], includes.expand_glsl_includes(src)[1])
        block = False
        for line in src.splitlines():
            code, block = includes._strip_comments_for_directive_scan(line, block)
            self.assertNotIn("#version", code)
            self.assertNotIn("#include", code)
        self.assertIn("void main(){}", src)

    def test_real_include_still_resolves_after_cr_comment(self):
        for eol in EOLS:
            src = ('// #include "shared/hash.glsl"' + eol
                   + '#include "shared/hash.glsl"' + eol + "void main(){}")
            expanded, resolved = includes.expand_glsl_includes(src)
            self.assertEqual(["shared/hash.glsl"], [p for p, _ in resolved], repr(eol))
            self.assertIn("nm_hash_u32", expanded, repr(eol))
            self.assertIn("void main(){}", expanded, repr(eol))


class EntryPointAndUniformTests(unittest.TestCase):
    def test_entry_point_and_uniform_detection_is_identical(self):
        lf_entries, lf_uniforms = _detect(SHADER)
        self.assertEqual(["main"], lf_entries)
        self.assertEqual(["baseColorTex", "vec4"], lf_uniforms)
        for eol in EOLS[1:]:
            self.assertEqual((lf_entries, lf_uniforms),
                             _detect(SHADER.replace("\n", eol)), repr(eol))

    def test_trailing_comment_does_not_hide_next_declaration(self):
        for eol in EOLS:
            src = ("uniform sampler2D tex; // slot 0" + eol
                   + "uniform sampler2D other; // slot 1" + eol + "void main(){}")
            self.assertEqual(["tex", "other"], _detect(src)[1], repr(eol))


class TransformParityTests(unittest.TestCase):
    def _run(self, src):
        stripped = std140.strip_descriptor_declared(src, DESC)
        return {
            "expand": includes.expand_glsl_includes(src)[0],
            "strip": stripped,
            "proto": std140.remove_redundant_prototypes(stripped, keep_prototypes=False),
            "shadow": std140.rename_shadow_builtins(src),
            "alt": std140.rename_cpp_alt_tokens(src),
            "intcond": std140.fix_int_bool_conditions(src, {"NOISE_TYPE"}),
            "reflect": std140.fix_scalar_reflect_refract(src),
            "ubo": std140.rewrite_uniform_refs(stripped, DESC["pushConstants"]),
            "block": std140.rewrite_uniform_refs(src, [("vec4", "data")], instance="zones"),
        }

    def test_cr_and_crlf_strip_like_lf(self):
        lf = self._run(SHADER)
        self.assertNotIn("baseColorTex", lf["strip"])
        self.assertNotIn("outBaseColor", lf["strip"])
        self.assertNotIn("float helper(float x);", lf["proto"])
        for eol in EOLS[1:]:
            out = self._run(SHADER.replace("\n", eol))
            for key, expected in lf.items():
                self.assertEqual(_norm(expected), _norm(out[key]), (repr(eol), key))

    def test_helpers_land_below_a_cr_only_version_header(self):
        for eol in EOLS:
            src = ("#version 450" + eol
                   + "float shade(float I, float N) { return reflect(I, N); }" + eol)
            out = std140.fix_scalar_reflect_refract(src)
            self.assertTrue(out.startswith("#version 450"), repr(eol))
            self.assertLess(out.find("#version"), out.find("nm_reflect"), repr(eol))

    def test_cr_comment_does_not_break_uniform_rewrite(self):
        for eol in EOLS:
            src = ("void main(){ float t = time; // t" + eol
                   + "gl_FragColor = vec4(1.0) * color; }")
            out = std140.rewrite_uniform_refs(src, DESC["pushConstants"])
            self.assertIn("float t = nm_ub.time;", out, repr(eol))
            self.assertIn("vec4(1.0) * nm_ub.color", out, repr(eol))


if __name__ == "__main__":
    unittest.main()
