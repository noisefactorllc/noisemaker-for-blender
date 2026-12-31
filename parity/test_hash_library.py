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

    def test_boundary_vectors_float32_and_u32_extremes(self):
        # nm_hash_to_unorm takes the top 24 bits, so the u32 extremes are the
        # only inputs that pin both ends of the range: 0 -> 0.0 and all-ones
        # -> 1.0 - 2^-24 (largest single below 1.0). A port that divides by
        # 2^24 without the f32 round-trip or shifts by a different width fails.
        self.assertEqual(hash_lib.nm_hash_to_unorm(0), 0.0)
        self.assertEqual(
            _f32_bits(hash_lib.nm_hash_to_unorm(0xFFFFFFFF)), _f32_bits(0.9999999403953552)
        )
        self.assertLess(hash_lib.nm_hash_to_unorm(0xFFFFFFFF), 1.0)

        # nm_lattice_i32 converts to f32 before floor(), so 2^24 + 1 rounds
        # down to 2^24 rather than staying exact. Pins the float conversion.
        self.assertEqual(hash_lib.nm_lattice_i32(16777217.0), 16777216)
        self.assertEqual(hash_lib.nm_lattice_i32(-16777217.0), -16777216)
        # Largest double below 1.0 still rounds to f32 1.0 -> floor 1, while
        # 0.9999999 stays below and floors to 0.
        self.assertEqual(hash_lib.nm_lattice_i32(0.99999999), 1)
        self.assertEqual(hash_lib.nm_lattice_i32(0.9999999), 0)

        # All-ones lanes: every u32 multiply must wrap, no arbitrary precision.
        self.assertEqual(
            list(hash_lib.nm_pcg3d(0xFFFFFFFF, 0xFFFFFFFF, 0xFFFFFFFF)),
            [2784268096, 2756918915, 1364953698],
        )
        # i32 minimum seeds hash by its u32 bit pattern, not by its value.
        self.assertEqual(
            hash_lib.nm_cell_hash2(-2147483648, -2147483648, -1), 2630441628
        )

    def test_validate_declared_includes(self):
        self.assertEqual(
            validate_declared_includes(["shared/hash.glsl"]),
            ["shared/hash.glsl"],
        )
        # Sorted multi-entry list is the accepted case; wgsl sorts after glsl.
        self.assertEqual(
            validate_declared_includes(["shared/hash.glsl", "shared/hash.wgsl"]),
            ["shared/hash.glsl", "shared/hash.wgsl"],
        )
        self.assertEqual(validate_declared_includes([]), [])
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

    def test_whitespace_between_hash_and_directive_is_not_a_bypass(self):
        # C preprocessor grammar allows `# include` / `#\tversion`, and GLSL's
        # horizontal whitespace set also contains the vertical tab and form
        # feed, so `#\x0cinclude` is the same directive to a real compiler.
        # A scan that only matches `#include` silently passes them through as
        # inert text while the compiler still honours them.
        for spelled in ('# include "shared/hash.glsl"\n', '#\tinclude "shared/hash.glsl"\n',
                        '#\x0cinclude "shared/hash.glsl"\n', '#\x0binclude "shared/hash.glsl"\n',
                        '#\x0c\tinclude "shared/hash.glsl"\n'):
            expanded, resolved = expand_glsl_includes(spelled)
            self.assertEqual(["shared/hash.glsl"], [p for p, _ in resolved], repr(spelled))
            self.assertIn("nm_hash_u32", expanded, repr(spelled))
            self.assertNotIn("include", expanded, repr(spelled))
            # ...and an unsupported spelling still fails closed inside the stage.
            with self.assertRaises(IncludeError):
                expand_glsl_includes('#include <shared/hash.glsl>\n')

        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "hash.glsl")
            for body in ('#\tversion 300 es\n', '# version 300 es\n',
                         '#\x0cversion 300 es\n', '#\x0bversion 300 es\n',
                         '# include "shared/hash.glsl"\n',
                         '#\tinclude "shared/hash.glsl"\n',
                         '#\x0cinclude "shared/hash.glsl"\n',
                         '#\x0binclude "shared/hash.glsl"\n'):
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(body + "uint nm_hash_u32(uint v) { return v; }\n")
                with self.assertRaises(IncludeError):
                    expand_glsl_includes('#include "shared/hash.glsl"\n', shared_dir=td)

    def test_line_splitting_uses_glsl_terminators_only(self):
        # CR/LF/CRLF end a line; vertical tab, form feed, U+0085, U+2028 and
        # U+2029 do not (GLSL counts them as horizontal whitespace or rejects
        # them), so splitting on them would silently fragment a directive.
        for eol in ("\n", "\r\n", "\r"):
            for src, want in (
                ("#include " + '"shared/hash.glsl"' + eol + "void main() {}", 1),
                ("// x" + eol + "void main() {}", 0),
                ("/* a */" + eol + '/* #include "shared/hash.glsl" */' + eol + "void main() {}", 0),
            ):
                expanded, resolved = expand_glsl_includes(src)
                self.assertEqual(want, len(resolved), (repr(eol), expanded[:40]))
                self.assertIn("void main() {}", expanded, repr(eol))
                if want:
                    self.assertNotIn("#include", expanded, repr(eol))
                    self.assertIn("nm_hash_u32", expanded, repr(eol))
        # A form feed inside a *comment* is not a line break either: the
        # directive it hides must stay hidden rather than becoming active.
        src = '/* a\x0c#include "shared/hash.glsl" */\nvoid main() {}\n'
        self.assertEqual([], expand_glsl_includes(src)[1])
        # A block comment opened on an earlier CR-terminated line still closes.
        src = '/* open\r#include "nope"\r*/ #include "shared/hash.glsl"\rvoid main() {}\r'
        self.assertEqual(["shared/hash.glsl"], [p for p, _ in expand_glsl_includes(src)[1]])

    def test_source_without_any_hash_is_returned_unchanged(self):
        # No '#' at all: the fast path returns the source byte-for-byte,
        # including CRLF. (With a '#' present the expander rebuilds the source
        # with LF joins, so these LF-only inputs are the ones that round-trip.)
        for src in ("void main() {}\n", "void main() {}", "void main() {} // a#b\n"):
            expanded, resolved = expand_glsl_includes(src)
            self.assertEqual(src, expanded)
            self.assertEqual([], resolved)
        for src in ("void main() {}\r\n", "void main() {}\r"):
            self.assertEqual(src, expand_glsl_includes(src)[0], repr(src))
        # The boundary: a '#' anywhere (even in a comment) takes the slow path,
        # which normalises line endings — assert that explicitly rather than
        # implying the fast path covers it.
        self.assertEqual("void main() {} // a#b\n",
                         expand_glsl_includes("void main() {} // a#b\r\n")[0])

    def test_directive_must_start_its_line(self):
        # A compiler only treats `#` as a directive when it is the first
        # non-whitespace token on the line, so code or a closing block comment
        # in front of `#include` leaves it inert. Those spellings must be
        # passed through literally (neither expanded nor rejected): rejecting
        # them would fail closed on valid GLSL, and expanding them would
        # rewrite text the driver never reads as a directive.
        for src in ('void f(){} /* c */ #include "shared/hash.glsl"\n',
                    'int x; #include "shared/hash.glsl"\n',
                    '/* lead */ code(); #include "shared/hash.glsl"\n'):
            expanded, resolved = expand_glsl_includes(src)
            self.assertEqual([], resolved, repr(src))
            self.assertEqual(src, expanded, repr(src))
        # The leading block comment may span lines and still end before the
        # directive, in which case the directive *is* at line start.
        src = '/* a\nb */ #include "shared/hash.glsl"\nvoid main() {}\n'
        self.assertEqual(["shared/hash.glsl"],
                         [p for p, _ in expand_glsl_includes(src)[1]])

    def test_line_splicing_cannot_smuggle_a_directive(self):
        # The C/GLSL preprocessor splices a backslash-newline *before* it looks
        # for directives, so `#inc\<LF>lude "shared/hash.glsl"` is a real
        # include. A purely line-oriented scan sees only inert text and would
        # pass it through unresolved, leaving a literal `#include` (and a
        # missing hash body) in the stage while the driver still expands it.
        for spliced in ('#inc\\\nlude "shared/hash.glsl"\n',
                        '#include \\\n"shared/hash.glsl"\n',
                        '#\\\ninclude "shared/hash.glsl"\n',
                        '#inc\\\r\nlude "shared/hash.glsl"\n',
                        '#inc\\\rlude "shared/hash.glsl"\n'):
            with self.assertRaises(IncludeError, msg=repr(spliced)):
                expand_glsl_includes(spliced)

        # Same class inside an included file: splicing must not expose a nested
        # include or an active #version that the per-line scan cannot see.
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "hash.glsl")
            for body in ('#inc\\\nlude "shared/hash.glsl"\n',
                         '#\\\nversion 300 es\n',
                         '#inc\\\r\nlude "shared/hash.glsl"\n'):
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(body + "uint nm_hash_u32(uint v) { return v; }\n")
                with self.assertRaises(IncludeError, msg=repr(body)):
                    expand_glsl_includes('#include "shared/hash.glsl"\n', shared_dir=td)

        # A backslash that does not precede a line terminator splices nothing,
        # so ordinary code keeps working (no over-rejection).
        plain = 'void main() { int a = 1; } // trailing\\\n'
        expanded, resolved = expand_glsl_includes(plain)
        self.assertEqual([], resolved)
        self.assertEqual(plain, expanded)
        # And the allowlisted include still expands when a stray backslash is
        # present elsewhere in the stage.
        src = 'int x = 1; int y = 2; // c\\ void main() {}\n#include "shared/hash.glsl"\n'
        self.assertEqual(["shared/hash.glsl"],
                         [p for p, _ in expand_glsl_includes(src)[1]])

    def test_comment_continued_by_splicing_stays_inert(self):
        # The mirror image of the test above: phase-2 splicing runs *before*
        # comment removal, so a `//` comment ending in backslash-newline
        # swallows the next physical line. `// note \<LF>#include "..."` is
        # therefore comment text to a driver, while a scan over physical lines
        # sees an active include and injects the hash body into a comment
        # (which the driver then never compiles, so the stage silently loses
        # nothing but gains dead text -- and, worse, a duplicate detection
        # fires for an include the author never wrote).
        for eol in ("\n", "\r\n", "\r"):
            hidden = '// note \\' + eol + '#include "shared/hash.glsl"' + eol
            src = hidden + "void main() {}\n"
            expanded, resolved = expand_glsl_includes(src, stage_path="t.glsl")
            self.assertEqual([], resolved, repr(eol))
            self.assertNotIn("nm_hash_u32", expanded, repr(eol))
            self.assertEqual(1, expanded.count("#include"), repr(eol))

        # One `//` continuation must not shadow a real include on a later line.
        src = ('// note \\\n#include "shared/hash.glsl"\n'
               '#include "shared/hash.glsl"\nvoid main() {}\n')
        self.assertEqual(["shared/hash.glsl"],
                         [p for p, _ in expand_glsl_includes(src)[1]])

        # Same phase ordering inside an included file: a continued comment
        # hides the `#version`/`#include` it swallows, so it is not a rejection
        # trigger (rejecting it would refuse a file a driver compiles fine).
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "hash.glsl")
            for body in ('// note \\\n#version 300 es\n',
                         '// note \\\n#include "shared/hash.glsl"\n'):
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write(body + "uint nm_hash_u32(uint v) { return v; }\n")
                expanded, resolved = expand_glsl_includes(
                    '#include "shared/hash.glsl"\n', shared_dir=td)
                self.assertEqual(["shared/hash.glsl"], [p for p, _ in resolved], repr(body))
                self.assertIn("uint nm_hash_u32", expanded, repr(body))
            # ...but a spliced directive that is *not* inside a comment still
            # fails closed, so the exemption above is not a blanket amnesty.
            with open(path, "w", encoding="utf-8") as fh:
                fh.write('#\\\nversion 300 es\n')
            with self.assertRaises(IncludeError):
                expand_glsl_includes('#include "shared/hash.glsl"\n', shared_dir=td)


if __name__ == "__main__":
    unittest.main()
