#!/usr/bin/env python3
"""Regression tests for structured runtime diagnostics (reference
commits dd4606ea / a0e9bbff lineage, ported 2026-10 sync round).

Ported from reference `shaders/tests/test_backend_diagnostics.js` case shapes,
adapted to the port's single Blender backend (the webgl2/webgpu compile, link,
uniform-block, missing-render-target, GL-error and uncapturederror union
members have no analogue here — Blender's `gpu.types.GPUShader` raises on
compile error and exposes no info log, which test_backend_contract.py's
gpu.types probe asserts). The engine-independent members are covered:

  - DiagnosticCollector: add-returns-record, 64-cap shift, clear;
  - resolve_dimension: 'input'/'resolution' are validator-accepted keywords
    resolving to the screen dimension with NO diagnostic; unknown string and
    object forms keep the historical screen-size fallback and record one
    deduplicated ERR_DIMENSION_FALLBACK per distinct form; absent specs add
    none;
  - resolve_surface_format: unknown formats keep the historical rgba16f
    fallback and record one deduplicated ERR_UNKNOWN_FORMAT_FALLBACK; known
    formats and an absent format add none.

Red-before holds against base 93133eb: `resolve_dimension` had no
diagnostics/warned kwargs and `resolve_surface_format` did not exist.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.runtime.diagnostics import DiagnosticCollector  # noqa: E402
from noisemaker_blender.runtime.pipeline import (  # noqa: E402
    resolve_dimension,
    resolve_surface_format,
)


class TestDiagnosticCollector(unittest.TestCase):
    def test_add_returns_the_record(self):
        c = DiagnosticCollector()
        record = {"code": "ERR_DIMENSION_FALLBACK", "stage": "dimension"}
        self.assertIs(c.add(record), record)
        self.assertEqual(c.records, [record])

    def test_cap_keeps_the_latest_64_records(self):
        c = DiagnosticCollector()
        for i in range(65):
            c.add({"i": i})
        self.assertEqual(len(c.records), 64)
        self.assertEqual([r["i"] for r in c.records], list(range(1, 65)))

    def test_clear_empties_the_records(self):
        c = DiagnosticCollector()
        c.add({"i": 0})
        c.clear()
        self.assertEqual(c.records, [])

    def test_cap_boundary_is_kept_exactly_and_zero_cap_drops_every_record(self):
        # Exactly `cap` records must survive: the shift fires on `> cap`, so an
        # off-by-one (`>=`) would silently truncate the newest record.
        c = DiagnosticCollector(cap=3)
        for i in range(3):
            c.add({"i": i})
        self.assertEqual([r["i"] for r in c.records], [0, 1, 2])
        # A degenerate cap=0 collector accepts and immediately evicts; it must
        # not retain or raise, so a caller cannot read a stale record.
        zero = DiagnosticCollector(cap=0)
        record = {"i": 0}
        self.assertIs(zero.add(record), record)
        self.assertEqual(zero.records, [])


class TestDimensionDiagnostics(unittest.TestCase):
    def setUp(self):
        self.collector = DiagnosticCollector()
        self.warned = set()

    def resolve(self, spec, screen=256):
        return resolve_dimension(spec, screen, diagnostics=self.collector,
                                 warned=self.warned)

    def test_validator_accepted_keywords_resolve_to_screen_without_diagnostic(self):
        for spec in ("screen", "auto", "input", "resolution"):
            self.assertEqual(self.resolve(spec, 256), 256)
        self.assertEqual(self.collector.records, [])

    def test_numeric_and_absent_specs_add_no_diagnostic(self):
        self.assertEqual(self.resolve(128), 128)
        self.assertEqual(self.resolve("50%"), 128)
        self.assertEqual(self.resolve(None), 256)
        self.assertEqual(self.collector.records, [])

    def test_unknown_string_form_keeps_the_screen_fallback_and_records_once(self):
        self.assertEqual(self.resolve("zoom"), 256)
        self.assertEqual(self.resolve("zoom"), 256)  # deduplicated
        self.assertEqual(self.resolve("banana"), 256)
        self.assertEqual(len(self.collector.records), 2,
                         "each distinct unknown form is recorded once")
        record = self.collector.records[0]
        self.assertEqual(record["code"], "ERR_DIMENSION_FALLBACK")
        self.assertEqual(record["backend"], "blender")
        self.assertEqual(record["stage"], "dimension")
        self.assertEqual(record["spec"], "zoom")
        self.assertEqual(record["fallback"], "screen")

    def test_the_validator_keywords_floor_a_fractional_screen_like_screen_does(self):
        # 'input'/'resolution' are recognized forms (no diagnostic), yet a
        # fractional screen size must still resolve to the same floored int
        # the 'screen' keyword produces — an int is what GPUOffScreen gets.
        for spec in ("screen", "auto", "input", "resolution"):
            with self.subTest(spec=spec):
                self.assertEqual(resolve_dimension(spec, 256.7), 256)
                self.assertIsInstance(resolve_dimension(spec, 256.7), int)
        self.assertEqual(self.collector.records, [])

    def test_unknown_object_form_records_the_serialized_spec(self):
        self.assertEqual(self.resolve({"wat": 1}), 256)
        self.assertEqual(len(self.collector.records), 1)
        self.assertEqual(self.collector.records[0]["spec"], '{"wat": 1}')

    def test_percent_form_parses_a_float_prefix_like_js_parsefloat(self):
        # '50abc%' is not an unknown form: JS parseFloat consumes the leading
        # literal, so the reference resolves 128 and records nothing.
        self.assertEqual(self.resolve("50abc%"), 128)
        self.assertEqual(self.collector.records, [])
        # A percent form with no leading literal IS a fallback and must record.
        for spec in ("abc%", "%"):
            with self.subTest(spec=spec):
                self.assertEqual(self.resolve(spec), 256)
                self.assertEqual(self.collector.records[-1]["spec"], spec)
                self.assertEqual(self.collector.records[-1]["fallback"], "screen")

    def test_null_authored_default_under_screen_divide_is_not_an_unknown_form(self):
        # `divisor = uniforms[k] ?? default ?? 1` is nullish: a null authored
        # default yields 1 (the screen size passes through) and the spec stays
        # a recognized screenDivide form, so nothing is recorded.
        self.assertEqual(self.resolve({"screenDivide": "n", "default": None}), 256)
        self.assertEqual(self.resolve({"screenDivide": "n", "default": None}, 128), 128)
        self.assertEqual(self.collector.records, [])

    def test_unknown_string_fallback_matches_the_screen_keyword_contract(self):
        # Invariant: every non-numeric, non-param/screenDivide/scale form
        # resolves to a screen-sized int that honours `minimum` — the same
        # contract the recognized 'screen' keyword keeps. The unknown-form
        # branch used to `return screen_size` raw, so a float screen size
        # (Blender's resolution_percentage math yields ints, but a caller or
        # a %-derived screen can be fractional) leaked a float into
        # GPUOffScreen(w, h) and dropped the `minimum` clamp.
        for spec in ("zoom", "banana"):
            for screen in (256, 256.7):
                with self.subTest(spec=spec, screen=screen):
                    resolved = self.resolve(spec, screen)
                    self.assertIsInstance(resolved, int)
                    # Floor, not round/truncate-toward-zero: 256.7 -> 256.
                    self.assertEqual(resolved, 256)
                    self.assertEqual(resolved, resolve_dimension("screen", screen))
        for spec in ("zoom", {"wat": 1}):
            with self.subTest(spec=spec):
                # minimum is honoured by the fallback, as by 'screen'.
                self.assertEqual(resolve_dimension(spec, 4, minimum=16), 16)
                self.assertEqual(resolve_dimension("screen", 4, minimum=16), 16)
        self.assertEqual(self.collector.records and
                         self.collector.records[0]["code"],
                         "ERR_DIMENSION_FALLBACK",
                         "flooring the fallback must not silence its diagnostic")

    def test_known_object_forms_add_no_diagnostic(self):
        self.assertEqual(self.resolve({"param": "n", "default": 64}), 64)
        self.assertEqual(self.resolve({"screenDivide": "n"}), 256,
                         "no uniforms below: the default divider 1 applies")
        self.assertEqual(resolve_dimension({"screenDivide": "n"}, 256, {"n": 2}), 128)
        self.assertEqual(self.resolve({"scale": 0.5}), 128)
        self.assertEqual(self.collector.records, [])

    def test_without_a_collector_the_fallback_stays_silent(self):
        self.assertEqual(resolve_dimension("zoom", 256), 256)


class TestFormatDiagnostics(unittest.TestCase):
    def setUp(self):
        self.collector = DiagnosticCollector()
        self.warned = set()

    def fmt(self, spec):
        return resolve_surface_format(spec, diagnostics=self.collector,
                                      warned=self.warned)

    def test_known_formats_resolve_without_diagnostic(self):
        self.assertEqual(self.fmt({"format": "rgba8"}), "RGBA8")
        self.assertEqual(self.fmt({"format": "RGBA16F"}), "RGBA16F")
        self.assertEqual(self.fmt({"format": "rgba32f"}), "RGBA32F")
        self.assertEqual(self.collector.records, [])

    def test_webgpu_spellings_resolve_to_the_same_formats(self):
        # The reference WebGL2 backend resolves the WebGPU spellings the
        # definition validator accepts (filter/bloom declares rgba16float,
        # points/buddhabrot rgba32float, the blur family rgba8unorm).
        self.assertEqual(self.fmt({"format": "rgba8unorm"}), "RGBA8")
        self.assertEqual(self.fmt({"format": "rgba16float"}), "RGBA16F")
        self.assertEqual(self.fmt({"format": "rgba32float"}), "RGBA32F")
        self.assertEqual(self.collector.records, [])

    def test_absent_format_is_the_default_not_a_fallback(self):
        self.assertEqual(self.fmt({}), "RGBA16F")
        self.assertEqual(self.collector.records, [])

    def test_null_format_is_absent_in_both_spec_shapes(self):
        # The reference default is `spec.format || 'rgba16f'`, so a missing
        # format, a `{"format": None}` wrapper and a bare `None` spec all take
        # the default. Regression: `str(None)`/`str(spec)` fell into the
        # unknown branch, printed a WARN and recorded a fallback for a spec
        # that authored no format at all.
        for spec in ({"format": None}, None):
            with self.subTest(spec=spec):
                self.assertEqual(self.fmt(spec), "RGBA16F")
        self.assertEqual(self.collector.records, [])
        self.assertEqual(self.warned, set())

    def test_empty_format_is_absent_like_the_reference_falsy_default(self):
        # `spec.format || 'rgba16f'` is falsy, not nullish: authored-but-empty
        # ('') is the default, so it must add neither a record nor a warning.
        # Regression: the nullish (`is None`) guard let '' through to the
        # unknown branch, recording ERR_UNKNOWN_FORMAT_FALLBACK for a spec
        # that authored no usable format.
        for spec in ({"format": ""}, ""):
            with self.subTest(spec=spec):
                self.assertEqual(self.fmt(spec), "RGBA16F")
        self.assertEqual(self.collector.records, [])
        self.assertEqual(self.warned, set())
        # Falsy non-strings are not a usable format either, and str(0)/
        # str(False) must not re-enter the unknown branch as '0'/'false'.
        for spec in ({"format": 0}, {"format": False}):
            with self.subTest(spec=spec):
                self.assertEqual(self.fmt(spec), "RGBA16F")
        self.assertEqual(self.collector.records, [])

    def test_unknown_format_keeps_the_rgba16f_fallback_and_records_once(self):
        self.assertEqual(self.fmt({"format": "banana"}), "RGBA16F")
        self.assertEqual(self.fmt({"format": "banana"}), "RGBA16F")  # deduplicated
        self.assertEqual(len(self.collector.records), 1)
        record = self.collector.records[0]
        self.assertEqual(record["code"], "ERR_UNKNOWN_FORMAT_FALLBACK")
        self.assertEqual(record["backend"], "blender")
        self.assertEqual(record["stage"], "texture-create")
        self.assertEqual(record["format"], "banana")
        self.assertEqual(record["fallback"], "rgba16f")

    def test_without_a_collector_the_fallback_stays_silent(self):
        self.assertEqual(resolve_surface_format({"format": "banana"}), "RGBA16F")

    def test_bare_string_format_is_case_folded_like_the_wrapped_form(self):
        # Regression: a bare (unwrapped) spec took `str(spec)` without
        # `.lower()`, so the already-normalized 'RGBA8' missed the table and
        # the *known* format recorded ERR_UNKNOWN_FORMAT_FALLBACK and
        # resolved to RGBA16F. Both spec shapes must agree.
        for name in ("RGBA8", "rgba8", "RGBA16F", "RGBA32F"):
            with self.subTest(name=name):
                self.assertEqual(self.fmt(name), self.fmt({"format": name}))
        self.assertEqual(self.fmt("RGBA8"), "RGBA8")
        self.assertEqual(self.collector.records, [])
        # An unknown bare string still records, with the lowercased token.
        self.assertEqual(self.fmt("BANANA"), "RGBA16F")
        self.assertEqual(self.collector.records[0]["format"], "banana")

    def test_unknown_format_dedup_is_independent_of_spec_shape_and_case(self):
        # The record key is the normalized token, not the authored spelling or
        # the wrapper shape: 'BANANA', 'banana' and {"format": 'Banana'} are
        # the same unknown format and must not fill the cap with clones (the
        # warned set would also desync from the records if the key were the
        # raw spec). One record, and the WARN still fires per occurrence.
        for spec in ("BANANA", "banana", {"format": "Banana"}, {"format": "banana"}):
            with self.subTest(spec=spec):
                self.assertEqual(self.fmt(spec), "RGBA16F")
        self.assertEqual(len(self.collector.records), 1)
        self.assertEqual(self.collector.records[0]["format"], "banana")
        self.assertEqual(self.warned, {"banana"})


if __name__ == "__main__":
    unittest.main()
