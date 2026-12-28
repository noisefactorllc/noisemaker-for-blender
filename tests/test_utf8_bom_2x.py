"""Leading UTF-8 BOM handling for DSL source and JSON loaders (Blender 2.x port).

A file saved with a UTF-8 byte-order mark decodes to a leading U+FEFF. The
DSL must still lex as if the mark were absent -- the first keyword stays a
keyword and the first identifier keeps its name, with line/column offsets
unchanged -- and every JSON loader must accept the same input. Stdlib
unittest only; no bpy, no Blender GUI.
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "blender"))

from noisemaker_blender.compiler import compile as compile_source  # noqa: E402
from noisemaker_blender.compiler.compiler import compile_graph  # noqa: E402
from noisemaker_blender.compiler.lexer import SyntaxError_  # noqa: E402
from noisemaker_blender.compiler.error_formatter import describe_failure  # noqa: E402
from noisemaker_blender.compiler.lexer import lex, strip_leading_bom  # noqa: E402
from noisemaker_blender.compiler.registry import load_from_dir  # noqa: E402
from noisemaker_blender.compiler.shaders_pragma import (  # noqa: E402
    _resolve_from_manifest,
)
from noisemaker_blender.runtime import graph_loader  # noqa: E402

BOM = "\ufeff"
SOURCE = "search synth\nlet x = 1\nnoise().write(o0)\nrender(o0)"


def _write(path, text, bom=True):
    encoding = "utf-8-sig" if bom else "utf-8"
    with open(path, "w", encoding=encoding) as fh:
        fh.write(text)


class LexerBomTests(unittest.TestCase):
    def test_strip_leading_bom_removes_only_a_leading_mark(self):
        self.assertEqual(strip_leading_bom(BOM + "x"), "x")
        self.assertEqual(strip_leading_bom(BOM), "")
        self.assertEqual(strip_leading_bom("x" + BOM), "x" + BOM)
        self.assertEqual(strip_leading_bom("x"), "x")
        self.assertEqual(strip_leading_bom(None), None)

    def test_first_keyword_is_not_corrupted(self):
        plain = lex(SOURCE)
        bommed = lex(BOM + SOURCE)
        self.assertEqual(bommed, plain)
        self.assertEqual((bommed[0]["type"], bommed[0]["lexeme"]), ("SEARCH", "search"))
        self.assertEqual((bommed[1]["type"], bommed[1]["lexeme"]), ("IDENT", "synth"))

    def test_column_offsets_are_unchanged(self):
        plain = [(t["type"], t["lexeme"], t["line"], t["col"]) for t in lex(SOURCE)]
        bommed = [(t["type"], t["lexeme"], t["line"], t["col"]) for t in lex(BOM + SOURCE)]
        self.assertEqual(bommed, plain)
        self.assertEqual(plain[1], ("IDENT", "synth", 1, 8))

    def test_compile_produces_the_same_diagnostics(self):
        plain = compile_source(SOURCE)
        bommed = compile_source(BOM + SOURCE)
        self.assertEqual(bommed["diagnostics"], plain["diagnostics"])
        self.assertEqual(bommed["render"], plain["render"])
        self.assertEqual(bommed["searchNamespaces"], plain["searchNamespaces"])

    def test_compile_graph_is_unchanged_apart_from_the_authored_text(self):
        plain = compile_graph(SOURCE)
        bommed = compile_graph(BOM + SOURCE)
        self.assertEqual(bommed["passes"], plain["passes"])
        self.assertEqual(bommed["textures"], plain["textures"])
        self.assertEqual(bommed["renderSurface"], plain["renderSurface"])


class DiagnosticCaretBomTests(unittest.TestCase):
    def test_caret_lands_on_the_reported_character(self):
        bad = "noise(@)\n"
        with self.assertRaises(SyntaxError_) as caught:
            lex(BOM + bad)
        rendered = describe_failure(BOM + bad, caught.exception)
        self.assertIsNotNone(rendered)
        lines = rendered.split("\n")
        self.assertIn("  --> line 1, column 7", rendered)
        shown = [l for l in lines if l.startswith("1 | ")][0][4:]
        caret = [l for l in lines if "^-- error here" in l][0]
        self.assertFalse(shown.startswith(BOM))
        self.assertEqual("@", shown[caret.index("^") - 4])

    def test_second_line_diagnostics_match_the_plain_source(self):
        bad = "search synth\nnoise(@)\n"
        with self.assertRaises(SyntaxError_) as plain:
            lex(bad)
        with self.assertRaises(SyntaxError_) as bommed:
            lex(BOM + bad)
        self.assertEqual(str(plain.exception), str(bommed.exception))
        self.assertEqual(describe_failure(bad, plain.exception),
                         describe_failure(BOM + bad, bommed.exception))


class DslFileBomTests(unittest.TestCase):
    def test_instance_file_source_strips_the_bom(self):
        from noisemaker_blender.integration.persistence import source_for_instance

        class _Instance:
            source_mode = "FILE"
            filepath = ""

        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "prog.dsl")
            _write(path, SOURCE)
            instance = _Instance()
            instance.filepath = path
            source = source_for_instance(instance)
        self.assertFalse(source.startswith(BOM))
        self.assertEqual(lex(source), lex(SOURCE))


class GraphJsonBomTests(unittest.TestCase):
    def test_graph_loader_accepts_a_bom(self):
        data = {"passes": [], "textures": {}, "renderSurface": "o0"}
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "graph.json")
            for bom in (True, False):
                with self.subTest(bom=bom):
                    _write(path, json.dumps(data), bom=bom)
                    graph = graph_loader.load(path)
                    self.assertEqual(graph.render_surface, "o0")
                    self.assertEqual(graph.passes, [])


class ManifestJsonBomTests(unittest.TestCase):
    def test_legacy_manifest_accepts_a_bom(self):
        parsed = {"precision": "minor", "versionPath": "/1.0/"}
        with tempfile.TemporaryDirectory() as tmp:
            release = os.path.join(tmp, "rel", "1.0")
            os.makedirs(os.path.join(release, "effects"))
            os.makedirs(os.path.join(release, "shaders", "effects"))
            manifest = {"releases": {"1.0": {"path": "rel/1.0", "version": "1.0"}},
                        "lines": {}}
            _write(os.path.join(tmp, "manifest.json"), json.dumps(manifest))
            resolved = _resolve_from_manifest("1.0", parsed, tmp)
        self.assertEqual(resolved["version"], "1.0")
        self.assertEqual(resolved["effectsDir"], os.path.abspath(
            os.path.join(release, "effects")))


class EffectsJsonBomTests(unittest.TestCase):
    def test_effect_definition_accepts_a_bom(self):
        with tempfile.TemporaryDirectory() as tmp:
            namespace = os.path.join(tmp, "nz")
            os.makedirs(namespace)
            _write(os.path.join(namespace, "fade.json"),
                   json.dumps({"func": "fade", "namespace": "nz"}))
            library, definitions = load_from_dir(tmp)
        self.assertEqual(len(definitions), 1)
        self.assertEqual(definitions[0]["func"], "fade")
        self.assertEqual(library["nz.fade"]["namespace"], "nz")


if __name__ == "__main__":
    unittest.main(verbosity=2)
