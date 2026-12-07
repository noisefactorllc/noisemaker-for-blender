"""Tests for the 1.x shaders edition pragma (major, minor, patch) and P014."""

from __future__ import annotations

import os
import sys
import unittest

_REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_BLENDER_DIR = os.path.join(_REPO, "blender")
if _BLENDER_DIR not in sys.path:
    sys.path.insert(0, _BLENDER_DIR)

from noisemaker_blender.compiler.compile import compile as compile_dsl
from noisemaker_blender.compiler.lexer import lex
from noisemaker_blender.compiler.parser import SyntaxError_, parse
from noisemaker_blender.compiler.shaders_pragma import (
    is_legacy_1x_edition,
    is_valid_shaders_pragma,
    parse_shaders_pragma,
)


class ShadersPragmaTests(unittest.TestCase):
    def test_valid_three_precisions_parse_and_validate(self):
        cases = [
            ("1", "major", "/1/"),
            ("1.0", "minor", "/1.0/"),
            ("1.0.353", "patch", "/1.0.353/"),
            ("1.12.400", "patch", "/1.12.400/"),
        ]
        for ver, precision, expected_path in cases:
            parsed = parse_shaders_pragma(ver)
            self.assertEqual(parsed, {"value": ver, "precision": precision, "versionPath": expected_path})
            self.assertTrue(is_legacy_1x_edition(ver))

            src = f"search synth\nshaders {ver}\nnoise().write(o0)\nrender(o0)\n"
            ast = parse(lex(src))
            self.assertEqual(ast["shaders"]["value"], ver)
            self.assertTrue(is_legacy_1x_edition(ast))

            compiled = compile_dsl(src)
            self.assertEqual(compiled["shaders"], ver)
            self.assertTrue(is_legacy_1x_edition(compiled))

    def test_absent_shaders_omits_keys(self):
        src = "search synth\nnoise().write(o0)\nrender(o0)\n"
        ast = parse(lex(src))
        self.assertNotIn("shaders", ast)
        compiled = compile_dsl(src)
        self.assertNotIn("shaders", compiled)
        self.assertFalse(is_legacy_1x_edition(compiled))

    def test_invalid_shaders_pragmas_emit_p014(self):
        bad_sources = [
            "search synth\nshaders 2\nnoise().write(o0)\nrender(o0)\n",
            "search synth\nshaders 0.9\nnoise().write(o0)\nrender(o0)\n",
            "search synth\nshaders 1.01\nnoise().write(o0)\nrender(o0)\n",
            "search synth\nshaders 1.0.0.1\nnoise().write(o0)\nrender(o0)\n",
            "search synth\nshaders 1.0 .353\nnoise().write(o0)\nrender(o0)\n",
            "search synth\nshaders foo\nnoise().write(o0)\nrender(o0)\n",
            "search synth\nshaders\n1\nnoise().write(o0)\nrender(o0)\n",
            "search synth\nshaders 1 extra\nnoise().write(o0)\nrender(o0)\n",
            "search synth\nshaders 1\nshaders 1.0\nnoise().write(o0)\nrender(o0)\n",
            "shaders 1\nsearch synth\nnoise().write(o0)\nrender(o0)\n",
            "search synth\nnoise().write(o0)\nshaders 1\nrender(o0)\n",
            "search synth\nnoise().write(o0)\nrender(o0)\nshaders 1\n",
        ]
        for src in bad_sources:
            with self.assertRaises(SyntaxError_) as ctx:
                parse(lex(src))
            self.assertEqual(ctx.exception.diagnostic["code"], "P014", f"failed on:\n{src}")
        self.assertFalse(is_valid_shaders_pragma("2"))
        self.assertFalse(is_valid_shaders_pragma("1.00"))

    def test_shaders_call_syntax_is_not_intercepted(self):
        ast = parse(lex("search synth\nshaders().write(o0)\nrender(o0)\n"))
        self.assertNotIn("shaders", ast)


if __name__ == "__main__":
    unittest.main()
