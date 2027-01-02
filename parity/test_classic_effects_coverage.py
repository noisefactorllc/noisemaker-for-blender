"""Keep the upstream classic effects branches in the graded render set."""

import json
import re
import sys
import unittest
from pathlib import Path


PARITY = Path(__file__).resolve().parent
ROOT = PARITY.parent
sys.path.insert(0, str(ROOT / "blender"))

from noisemaker_blender.compiler import (  # noqa: E402
    CompilationError, compile_graph, ops)

DEFINITION = ROOT / "blender" / "noisemaker_blender" / "effects" / "classicNoisedeck" / "effects.json"
PREFIX = "classic_effects_"


def effect_choices():
    """The numeric id table -- effects.json is the source of truth."""
    return json.loads(DEFINITION.read_text())["globals"]["effect"]["choices"]


def graded_effects():
    """The graded classic-effects fixtures, read from the manifest.

    The manifest is the graded set, so it is also the only list of which
    branches must be covered: a hand-kept copy here would silently stop
    covering a newly graded fixture. Ids still come from ``effect_choices()``.
    """
    return [line[len(PREFIX):] for line in
            (PARITY / "artistic-expected.txt").read_text().splitlines()
            if line.startswith(PREFIX)]


EFFECT_ARGUMENT = re.compile(r"effects\(([^)]*)\)")


def effect_argument(source):
    """The ``effect:`` value a fixture DSL passes to effects().

    Read from the fixture itself, not from its filename: the two drifting is
    exactly what the graded branch check has to catch.
    """
    call = EFFECT_ARGUMENT.search(source)
    if call is None:
        raise AssertionError(f"fixture has no effects() call: {source!r}")
    for argument in call.group(1).split(","):
        key, _, value = argument.partition(":")
        if key.strip() == "effect":
            return value.strip()
    raise AssertionError(f"fixture passes no effect: argument: {source!r}")


def compile_effects(**kwargs):
    args = ", ".join(f"{key}: {value}" for key, value in kwargs.items())
    source = ("search synth, classicNoisedeck\n"
              f"noise(seed: 1, scaleX: 50).effects({args}).write(o0)\n"
              "render(o0)")
    graph = compile_graph(source)
    passes = [p for p in graph["passes"]
              if p.get("namespace") == "classicNoisedeck" and p.get("func") == "effects"]
    return passes


def program_define(pass_, slot):
    """The integer a compiled pass interpolated into its program id.

    reference/03-expander.md 4.5 builds the id as ``__${k}_${v}``, so the id is
    the second witness of the emitted define: it is what the shader cache keys
    on. Returns ``None`` when ``slot`` is absent from the id, so a missing
    define fails the value assertion instead of matching by accident.
    """
    suffix = re.search(rf"__{slot}_(-?\d+)(?=__|$)", pass_["program"])
    return None if suffix is None else int(suffix.group(1))


class ClassicEffectsCoverageTests(unittest.TestCase):
    def test_tiling_changed_branches_have_graded_render_fixtures(self):
        manifest = (PARITY / "artistic-expected.txt").read_text().splitlines()
        choices = effect_choices()
        effects = graded_effects()
        # No hand-kept list: every graded classic-effects fixture must appear
        # exactly once in the manifest and name its own branch in the DSL.
        self.assertTrue(effects, "manifest lists no classic-effects fixtures")
        for effect in effects:
            with self.subTest(effect=effect):
                name = f"{PREFIX}{effect}"
                self.assertEqual(1, manifest.count(name))
                source = (PARITY / "programs" / f"{name}.dsl").read_text()
                self.assertEqual(effect, effect_argument(source))
                graph = compile_graph(source)
                passes = [p for p in graph["passes"]
                          if p.get("namespace") == "classicNoisedeck" and p.get("func") == "effects"]
                self.assertEqual(1, len(passes))
                # The id compiled from the DSL name must equal the definition's
                # own id; a drifted table or fixture would break parity silently.
                self.assertEqual(choices[effect], passes[0]["defines"]["EFFECT"])

    def test_named_effect_ids_resolve_through_the_definition(self):
        choices = effect_choices()
        self.assertEqual(len(choices), len(set(choices.values())), "duplicate effect ids")
        effects = graded_effects()
        self.assertEqual(sorted(effects), sorted(set(effects)), "duplicate graded fixture")
        for effect in effects:
            with self.subTest(effect=effect):
                self.assertIn(effect, choices)
                passes = compile_effects(effect=effect)
                self.assertEqual(1, len(passes))
                self.assertEqual(choices[effect], passes[0]["defines"]["EFFECT"])
                # A numeric literal must reach the same define as its name.
                numeric = compile_effects(effect=choices[effect])
                self.assertEqual(passes[0]["defines"], numeric[0]["defines"])
                self.assertEqual(passes[0]["program"], numeric[0]["program"])

    def test_unknown_effect_name_is_rejected_not_silently_mapped(self):
        # reference/02-validator.md 6.10: a bare Ident with def.choices that is
        # not a choice key is S003 + default, an error here -- it must never
        # fall through to "none": 0 the way an unvalidated literal would.
        with self.assertRaises(Exception) as caught:
            compile_effects(effect="bogus")
        message = str(caught.exception)
        self.assertIn("bogus", message)
        self.assertIn("bloom", message)

    def test_effect_id_literals_pass_through_then_truncate(self):
        # `effect` declares no min/max in effects.json, so a numeric literal
        # reaches the define unclamped: 999 and -1 keep their sign and
        # magnitude, and out-of-enum ids are not re-validated against the
        # choice table. 220 is `bloom`'s id. One row per exact define *value*
        # and its program suffix -- `{"EFFECT": v}` alone would pass for a
        # program that interpolated something else.
        cases = {
            999: 999,      # no bounds -> unclamped
            -1: -1,        # negative survives; no enum re-validation
            0: 0,          # `none`
            220: 220,      # `bloom`, spelled as its id
        }
        for literal, expected in cases.items():
            with self.subTest(effect=literal):
                pass_ = compile_effects(effect=literal)[0]
                self.assertEqual({"EFFECT": expected, "FLIP": 0}, pass_["defines"])
                self.assertEqual(expected, pass_["defines"]["EFFECT"])
                self.assertIsInstance(pass_["defines"]["EFFECT"], int)
                # The define slot of the program id must carry exactly the
                # same number: no rounding, no clamp, no float spelling.
                self.assertEqual(expected, program_define(pass_, "EFFECT"))
                # Only meaningful below 1000: `str(999.0)` == "999", which is
                # already a substring of "EFFECT_999", so the check would be
                # vacuous and a float define would slip through.
                self.assertLess(abs(expected), 1000)
                self.assertNotIn(str(float(expected)), pass_["program"])

    def test_fractional_effect_id_rounds_half_up_and_is_not_truncated(self):
        # Exact rounding of a fractional id, which the truncating define writer
        # would get wrong: the port rounds inside validation with the 2.x
        # discrete-int contract (Math.round, half toward +infinity on the
        # binary64 value: 99.5 -> 100 but -99.5 -> -99), so these rows are the
        # ones that separate round-half-up from truncation. Ties in both signs
        # are pinned, and each row asserts the selected id, the hassle-free
        # int type, and the program suffix the id produces.
        # 100.5 -> 101 and -0.5 -> 0 are here for the same reason: truncation
        # would give 100 and 0-in-the-other-direction respectively, and a
        # `< 0` clamp would rewrite -0.5 to -1.
        cases = {
            99.5: 100,
            100.5: 101,
            -99.5: -99,
            -0.5: 0,
            # Non-tie and zero/crossing rows, so Python's banker's `round()`
            # and round-half-up cannot both pass by accident.
            1.9: 2,
            0.4: 0,
            -1.5: -1,
            -0.4: 0,
        }
        for literal, expected in cases.items():
            with self.subTest(effect=literal):
                pass_ = compile_effects(effect=literal)[0]
                value = pass_["defines"]["EFFECT"]
                self.assertEqual(expected, value)
                self.assertIsInstance(value, int)
                self.assertNotIsInstance(value, bool)
                self.assertEqual(expected, program_define(pass_, "EFFECT"))
                # A float define would stringify into the program id as
                # "EFFECT_100.0"; the suffix must be the bare int.
                self.assertNotIn(f"EFFECT_{expected}.", pass_["program"])

    def test_effect_id_stops_at_the_exact_f32_discrete_int_boundary(self):
        # `effect` is an int global with no min/max, so the only bound it meets
        # is the 2.x discrete-int contract: |value| < 2**24. The last exact id
        # compiles, and 2**24 itself is S016 in both signs -- the boundary that
        # decides whether the error is reported at all (a `<=` would accept
        # 16777216, and only the port has this guard, so the graded fixtures
        # that never leave 0..301 would not notice either way).
        for literal, expected in ((16777215, 16777215), (-16777215, -16777215)):
            with self.subTest(effect=literal):
                pass_ = compile_effects(effect=literal)[0]
                self.assertEqual(expected, pass_["defines"]["EFFECT"])
                self.assertEqual(expected, program_define(pass_, "EFFECT"))
        for literal in (16777216, -16777216):
            with self.subTest(rejected=literal):
                with self.assertRaises(Exception) as caught:
                    compile_effects(effect=literal)
                diagnostics = getattr(caught.exception, "diagnostics", [])
                self.assertIn("S016", [d.get("code") for d in diagnostics],
                              str(caught.exception))

    def test_effect_literal_spellings_reach_one_identical_program(self):
        # reference/03-expander.md 4.5 builds the pass program id by
        # interpolating each define value into a JS template literal, so the
        # suffix is String(v): a float literal 220.0 and an int 220 must land on
        # the same program ("EFFECT_220"), never "EFFECT_220.0". A string
        # literal is rejected by 6.10 before it can reach a define at all.
        by_name = compile_effects(effect="bloom")[0]
        by_int = compile_effects(effect=220)[0]
        by_float = compile_effects(effect="220.0")[0]
        self.assertEqual(by_name["program"], by_int["program"])
        self.assertEqual(by_int["program"], by_float["program"])
        self.assertIn("__EFFECT_220", by_float["program"])
        self.assertNotIn("220.0", by_float["program"])
        with self.assertRaises(CompilationError) as caught:
            compile_effects(effect='"220"')
        # The outer exception is generic: CompilationError always carries
        # ERR_COMPILATION_FAILED and its string is just the joined messages
        # (compiler.py:536-548), so neither the type nor the text establishes
        # S001. The diagnostic entry does (validator.py:2827-2833): pin its
        # code, severity, string identifier and value-token location, not just
        # a substring of the exception.
        error = caught.exception
        self.assertEqual("ERR_COMPILATION_FAILED", error.code)
        self.assertEqual(["S001"], [d.get("code") for d in error.diagnostics])
        diagnostic = error.diagnostics[0]
        self.assertEqual("error", diagnostic.get("severity"))
        self.assertEqual("220", diagnostic.get("identifier"))
        self.assertEqual({"line": 2, "column": 44}, diagnostic.get("location"))
        self.assertEqual(
            "String literal not allowed for numeric parameter 'effect' - "
            'strings are only valid for type: "string" parameters',
            diagnostic.get("message"))
        # Kept: the quoted 220 must still surface as a numeric-parameter error
        # at the top level.
        self.assertIn("numeric parameter 'effect'", str(error))
        self.assertEqual(str(error), error.args[0])

    def test_every_declared_choice_keyword_compiles_to_its_own_id(self):
        # The graded fixtures only cover a handful of the 19 `effect` choices.
        # Name->id resolution (reference/02-validator.md 6.10) is the same rule
        # for every keyword, so drive it from the definition instead of the
        # fixtures: each non-header keyword must reach its own define slot
        # (`effect` -> EFFECT, `flip` -> FLIP) with exactly its declared id,
        # and must agree with the same id spelled numerically. A keyword that
        # silently fell back to the default would keep the graded set green.
        declared = json.loads(DEFINITION.read_text())["globals"]
        checked = 0
        for param, slot in (("effect", "EFFECT"), ("flip", "FLIP")):
            choices = declared[param]["choices"]
            for keyword, value in choices.items():
                if value is None:
                    continue  # group header ("Flip:", "Mirror:")
                with self.subTest(param=param, keyword=keyword):
                    by_name = compile_effects(**{param: keyword})[0]
                    self.assertEqual(value, by_name["defines"][slot])
                    by_id = compile_effects(**{param: value})[0]
                    self.assertEqual(by_name["program"], by_id["program"])
                    checked += 1
        # 19 `effect` keywords plus the 12 real `flip` choices (its two
        # group headers are values of null and are skipped above).
        self.assertEqual(19 + 12, checked)

    def test_no_graded_fixture_names_an_effect_the_definition_dropped(self):
        # The manifest and effects.json are edited independently: a renamed or
        # removed choice key leaves a graded fixture that still renders (the
        # numeric id is validated, the name is not) while the branch it was
        # meant to cover is gone. Both sides must stay in step. No second list
        # here -- the manifest is the graded set, the definition the id table.
        choices = effect_choices()
        for name in sorted(set(graded_effects())):
            with self.subTest(effect=name):
                self.assertIn(name, choices)

    def test_bounded_int_and_float_globals_clamp_at_the_declared_edges(self):
        # effectAmt is int 0..20, scaleAmt float 25..400, offsetY float
        # -100..100 -- all from effects.json globals. Exact boundary values:
        # inside stays, one step outside clamps, and a float offset keeps its
        # fraction (a float global never rounds).
        cases = (
            ({"effectAmt": 20}, "effectAmt", 20),
            ({"effectAmt": 21}, "effectAmt", 20),
            ({"effectAmt": 5.5}, "effectAmt", 6),
            ({"effectAmt": -1}, "effectAmt", 0),
            ({"scaleAmt": 24.9}, "scaleAmt", 25),
            ({"scaleAmt": 400.5}, "scaleAmt", 400),
            ({"offsetY": 100.5}, "offsetY", 100),
            ({"offsetY": 99.75}, "offsetY", 99.75),
        )
        for kwargs, uniform, expected in cases:
            with self.subTest(**kwargs):
                passes = compile_effects(**kwargs)
                self.assertEqual(1, len(passes))
                self.assertEqual(expected, passes[0]["uniforms"][uniform])
                self.assertIsInstance(passes[0]["uniforms"][uniform], type(expected))

    def test_declared_choices_and_group_headers_agree_with_the_enum_tree(self):
        # One source of truth: effects.json::globals[*].choices. ops.enums() is
        # only a projection of it, and the compiler resolves a bare Ident out
        # of that projection (reference/02-validator.md 6.10 takes
        # def.choices[name]), so a number that differs in either direction is a
        # silent shader-id break. Asserting the two against each other keeps a
        # third, hand-kept id list from becoming the drifted authority.
        declared = json.loads(DEFINITION.read_text())["globals"]
        headers = []
        for param, definition in declared.items():
            choices = definition.get("choices") or {}
            if not choices:
                continue
            with self.subTest(param=param):
                resolved = {name: value for name, value in choices.items()
                            if not (name.endswith(":") and value is None)}
                headers.extend(name for name, value in choices.items()
                               if name.endswith(":") and value is None)
                tree = ops.enums()["classicNoisedeck"]["effects"][param]
                self.assertEqual(resolved,
                                 {name: meta["value"] for name, meta in tree.items()})
        # `flip` interleaves group headers with the real choices; the headers
        # are labels (value null) and must stay out of the resolvable tree.
        self.assertEqual(["Flip:", "Mirror:"], headers)
        flip = ops.enums()["classicNoisedeck"]["effects"]["flip"]
        for header in headers:
            self.assertNotIn(header, flip)
        # Spelled as a quoted string a header is still a string literal, which
        # 6.10 rejects before any define is written.
        with self.assertRaises(Exception) as caught:
            compile_effects(flip='"Flip:"')
        self.assertIn("numeric parameter 'flip'", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
