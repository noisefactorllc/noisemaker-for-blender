#!/usr/bin/env python3
"""Compiler parity tests for program transformation utilities (transform.py)."""

import sys
import unittest
from pathlib import Path


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import (  # noqa: E402
    compile,
    get_compatible_replacements,
    list_steps,
    replace_effect,
)


class TransformTests(unittest.TestCase):
    def setUp(self):
        self.source = (
            "search synth, synth3d, filter\n"
            "heightmap3d(heightTex: noise(), colorTex: gradient()).write(o0)\n"
            "render(o0)"
        )
        self.compiled = compile(self.source)

    def test_list_steps_inline_surface_producers_are_starter_position(self):
        steps = list_steps(self.compiled)
        step_by_name = {s["effectName"]: s for s in steps}

        self.assertIn("synth.noise", step_by_name)
        self.assertIn("synth.gradient", step_by_name)
        self.assertIn("synth3d.heightmap3d", step_by_name)

        noise_step = step_by_name["synth.noise"]
        gradient_step = step_by_name["synth.gradient"]
        heightmap_step = step_by_name["synth3d.heightmap3d"]

        self.assertTrue(noise_step["isStarterPosition"])
        self.assertTrue(gradient_step["isStarterPosition"])
        self.assertTrue(heightmap_step["isStarterPosition"])

        self.assertTrue(noise_step["canReplaceWithStarter"])
        self.assertFalse(noise_step["canReplaceWithNonStarter"])
        self.assertTrue(gradient_step["canReplaceWithStarter"])
        self.assertFalse(gradient_step["canReplaceWithNonStarter"])

    def test_replace_inline_surface_producer_with_starter_succeeds(self):
        steps = list_steps(self.compiled)
        gradient_step = next(s for s in steps if s["effectName"] == "synth.gradient")

        result = replace_effect(self.compiled, gradient_step["stepIndex"], "solid")
        self.assertTrue(result["success"], result.get("error"))

        replaced_step = next(
            s
            for s in result["program"]["plans"][0]["chain"]
            if s.get("temp") == gradient_step["stepIndex"]
        )
        self.assertEqual("synth.solid", replaced_step["op"])

    def test_replace_inline_surface_producer_with_non_starter_fails(self):
        steps = list_steps(self.compiled)
        gradient_step = next(s for s in steps if s["effectName"] == "synth.gradient")

        result = replace_effect(self.compiled, gradient_step["stepIndex"], "blur")
        self.assertFalse(result["success"])
        self.assertIn("starter", result["error"].lower())

    def test_get_compatible_replacements_for_inline_surface_producer(self):
        steps = list_steps(self.compiled)
        gradient_step = next(s for s in steps if s["effectName"] == "synth.gradient")

        result = get_compatible_replacements(self.compiled, gradient_step["stepIndex"])
        self.assertTrue(result["success"])
        self.assertIn("synth.solid", result["compatible"])
        self.assertIn("filter.blur", result["incompatible"])


    def test_standard_chain_replacements(self):
        compiled = compile("search synth, filter\nnoise().blur().write(o0)\nrender(o0)")
        steps = list_steps(compiled)
        self.assertTrue(steps[0]["isStarterPosition"])
        self.assertTrue(steps[0]["canReplaceWithStarter"])
        self.assertFalse(steps[0]["canReplaceWithNonStarter"])

        self.assertFalse(steps[1]["isStarterPosition"])
        self.assertFalse(steps[1]["canReplaceWithStarter"])
        self.assertTrue(steps[1]["canReplaceWithNonStarter"])

        # Replacing non-starter with non-starter succeeds
        res = replace_effect(compiled, steps[1]["stepIndex"], "invert")
        self.assertTrue(res["success"], res.get("error"))
        replaced_step = next(
            s
            for s in res["program"]["plans"][0]["chain"]
            if s.get("temp") == steps[1]["stepIndex"]
        )
        self.assertEqual("filter.invert", replaced_step["op"])

        # Replacing non-starter with starter fails
        res_fail = replace_effect(compiled, steps[1]["stepIndex"], "solid")
        self.assertFalse(res_fail["success"])
        self.assertIn("starter", res_fail["error"].lower())

        # Compatible replacements on non-starter step
        comp = get_compatible_replacements(compiled, steps[1]["stepIndex"])
        self.assertTrue(comp["success"])
        self.assertIn("filter.invert", comp["compatible"])
        self.assertIn("synth.solid", comp["incompatible"])

    def test_helpers_defensive_against_non_strings(self):
        from noisemaker_blender.compiler.transform import (
            _check_is_starter,
            _get_effect_spec,
        )

        self.assertFalse(_check_is_starter(None))
        self.assertFalse(_check_is_starter(123))
        self.assertIsNone(_get_effect_spec(None))
        self.assertIsNone(_get_effect_spec(123))

    def test_list_steps_labels_builtin_steps_as_non_replaceable(self):
        compiled = compile("search synth, filter\nnoise(10).blur().write(o0)\nrender(o0)")
        steps = list_steps(compiled)
        self.assertEqual(len(steps), 3)
        self.assertEqual(steps[0]["effectName"], "synth.noise")
        self.assertEqual(steps[0]["stepIndex"], 0)
        self.assertEqual(steps[1]["effectName"], "filter.blur")
        self.assertEqual(steps[1]["stepIndex"], 1)
        self.assertEqual(steps[2]["effectName"], "_write")
        self.assertEqual(steps[2]["kind"], "builtin")
        self.assertFalse(steps[2]["canReplaceWithStarter"])
        self.assertFalse(steps[2]["canReplaceWithNonStarter"])

    def test_replace_effect_builtin_step_fails(self):
        compiled = compile("search synth, filter\nnoise(10).write(o0)\nrender(o0)")
        builtin_step = next(s for s in compiled["plans"][0]["chain"] if s.get("builtin"))
        res = replace_effect(compiled, builtin_step["temp"], "bloom")
        self.assertFalse(res["success"])
        self.assertEqual(res["error"], "Step with index %s not found" % builtin_step["temp"])

    def test_get_compatible_replacements_builtin_step_fails(self):
        compiled = compile("search synth, filter\nnoise(10).write(o0)\nrender(o0)")
        builtin_step = next(s for s in compiled["plans"][0]["chain"] if s.get("builtin"))
        res = get_compatible_replacements(compiled, builtin_step["temp"])
        self.assertFalse(res["success"])
        self.assertEqual(res["error"], "Step with index %s not found" % builtin_step["temp"])


# ============================================================================
# Let declaration order preservation (reference 9cd5fcd4)
# ============================================================================
# Upstream 9cd5fcd4 fixed deepClone so a deep clone of a compiled program
# preserves let declaration order: the reference stores it as a
# non-enumerable field on each VarAssign node (planIndex here), and the old
# Object.keys()-based clone dropped it, scrambling let bindings after a
# replaceEffect round-trip. The port's _deep_clone is copy.deepcopy, which
# copies every instance attribute (including planIndex) and keeps shared
# references shared, so the fixed semantics hold; these tests pin them.
# The reference tests round-trip through unparse(); this port has no
# unparser, so the structural invariants stand in for the round-trip.


class LetDeclarationOrderTests(unittest.TestCase):
    def setUp(self):
        self.source = (
            "search synth, filter\n"
            "let amount = 13\n"
            "noise().blur().write(o0)\n"
            "let amount = 97\n"
            "noise().blur().write(o1)\n"
            "render(o1)"
        )
        self.compiled = compile(self.source)
        # blur in plan 0 (non-starter position) -> filter.invert
        self.result = replace_effect(self.compiled, 1, "invert")
        self.assertTrue(self.result["success"], self.result.get("error"))
        self.new_program = self.result["program"]

    def test_let_declaration_order_survives_the_clone(self):
        cloned_order = [getattr(v, "planIndex", None) for v in self.new_program["vars"]]
        self.assertEqual([0, 1], cloned_order, "Cloned let nodes keep their declaration order")

    def test_let_nodes_are_copies_not_shared_with_the_input(self):
        input_vars = self.compiled["vars"]
        cloned_vars = self.new_program["vars"]
        self.assertEqual(len(input_vars), len(cloned_vars))
        for original, cloned in zip(input_vars, cloned_vars):
            self.assertIsNot(original, cloned, "Each cloned let node is a fresh copy")
            self.assertIsNot(original["expr"], cloned["expr"], "let expressions are copied too")
            self.assertEqual(
                getattr(original, "planIndex", None),
                getattr(cloned, "planIndex", None),
                "Cloned node keeps the original's declaration order",
            )

    def test_replacement_does_not_mutate_the_input_program(self):
        # The reference asserts unparse(compiled) is unchanged; without an
        # unparser, check the equivalent: every plan and let node of the input
        # still holds its original content, and editing the clone leaves the
        # input untouched.
        self.assertEqual("synth.noise", self.compiled["plans"][0]["chain"][0]["op"])
        self.assertEqual("filter.blur", self.compiled["plans"][0]["chain"][1]["op"])
        self.assertEqual("synth.noise", self.compiled["plans"][1]["chain"][0]["op"])
        self.assertEqual("filter.blur", self.compiled["plans"][1]["chain"][1]["op"])
        self.assertEqual(2, len(self.compiled["plans"]))

        self.new_program["vars"][0]["expr"]["value"] = 999
        self.assertEqual(13, self.compiled["vars"][0]["expr"]["value"])
        self.assertEqual(97, self.compiled["vars"][1]["expr"]["value"])

    def test_let_bindings_survive_removal_of_an_earlier_plan(self):
        # The reference replaces in plan 0, shifts plans, recompiles the
        # remaining program and checks its chain keeps the latest preceding
        # let (97). Without an unparser the port cannot recompile the
        # remaining program, so this asserts the structural equivalent:
        # the surviving chain's argument already carries its resolution
        # against the latest preceding let ("amount" -> 97), independent
        # of the removed plan's binding (13).
        source = (
            "search synth, filter\n"
            "let amount = 13\n"
            "noise(seed: amount).write(o0)\n"
            "let amount = 97\n"
            "noise(seed: amount).write(o1)\n"
            "render(o1)"
        )
        program = compile(source)
        replaced = replace_effect(program, 0, "solid")
        self.assertTrue(replaced["success"], replaced.get("error"))
        cloned = replaced["program"]
        cloned["plans"].pop(0)

        noise_step = next(
            s for s in cloned["plans"][0]["chain"] if s.get("op") == "synth.noise"
        )
        self.assertEqual(
            {"_varRef": "amount", "value": 97},
            noise_step["args"]["seed"],
            "Surviving chain resolves to the latest preceding let (97)",
        )
        self.assertEqual(
            97, cloned["vars"][1]["expr"]["value"],
            "The surviving var list keeps the latest binding, not the removed plan's",
        )
        self.assertEqual([0, 1], [getattr(v, "planIndex", None) for v in cloned["vars"]])
        self.assertEqual(2, len(program["plans"]))
        self.assertEqual(13, program["vars"][0]["expr"]["value"])
        self.assertEqual(97, program["vars"][1]["expr"]["value"])


# ============================================================================
# Replacement preflight prediction tests (reference 403c2a4bf2cb)
# ============================================================================


class PredictionTests(unittest.TestCase):
    def setUp(self):
        self.compiled = compile("search synth, filter\nnoise(10).blur().write(o0)\nrender(o0)")
        self.steps = list_steps(self.compiled)

    def _step(self, index):
        return self.steps[index]

    def test_predictions_expose_candidate_dimensions(self):
        result = get_compatible_replacements(self.compiled, self._step(1)["stepIndex"])

        self.assertTrue(result["success"])
        self.assertIn("predictions", result)
        grain = result["predictions"]["filter.grain"]
        self.assertIsNotNone(grain)
        self.assertTrue(grain["available"], "Registered instance should be available")
        self.assertEqual(grain["arguments"]["unknown"], [], "No unknown arguments without provided args")
        self.assertEqual(grain["types"], [], "No type mismatches without provided args")
        self.assertEqual(grain["ranges"], [], "No range violations without provided args")
        self.assertEqual(grain["passes"][0]["program"], "grain", "Pass prediction should name the shader program")
        self.assertEqual(
            grain["passes"][0]["outputs"]["fragColor"], "outputTex", "Pass prediction should list outputs"
        )
        self.assertIsNone(grain["backendSupport"], "Backend support is unknown without a manifest")

    def test_manifest_predicts_backend_support(self):
        grain_manifest = {
            "filter/grain": {
                "description": "Grain",
                "glsl": {"grain": "combined"},
                "starter": False,
                # no wgsl entry: WebGPU unsupported
            }
        }
        result = get_compatible_replacements(
            self.compiled, self._step(1)["stepIndex"], {"manifest": grain_manifest}
        )
        grain = result["predictions"]["filter.grain"]
        self.assertTrue(grain["backendSupport"]["webgl2"], "GLSL-only manifest should mark WebGL2 supported")
        self.assertFalse(grain["backendSupport"]["webgpu"], "Missing WGSL entry should mark WebGPU unsupported")

        missing = get_compatible_replacements(
            self.compiled,
            self._step(1)["stepIndex"],
            {"manifest": {"filter/grain": {"glsl": {}, "wgsl": {}}}},
        )
        self.assertFalse(
            missing["predictions"]["filter.grain"]["backendSupport"]["webgl2"],
            "Empty program table is unsupported",
        )

    def test_default_classification_is_unchanged(self):
        result = get_compatible_replacements(self.compiled, self._step(1)["stepIndex"])
        self.assertIn("filter.bloom", result["compatible"], "Bloom stays compatible without preflight opt-in")
        self.assertIn("synth.noise", result["incompatible"], "Starters stay incompatible without preflight opt-in")

    def test_replace_default_behavior_unchanged_prediction_attached(self):
        # Unknown argument, out-of-range value: previously accepted, must stay accepted
        result = replace_effect(self.compiled, self._step(1)["stepIndex"], "grain", {"amnt": 9})
        self.assertTrue(result["success"], "Previously accepted input must still succeed without opt-in")
        self.assertIn("prediction", result, "Success should carry the prediction")
        self.assertIn("amnt", result["prediction"]["arguments"]["unknown"])
        self.assertEqual(result["prediction"]["ranges"], [], "Unknown arguments have no declared range to check")

    def test_replace_preflight_refuses_unknown_argument(self):
        result = replace_effect(
            self.compiled, self._step(1)["stepIndex"], "grain", {"amnt": 0.9}, {"preflight": True}
        )
        self.assertFalse(result["success"], "Preflight should refuse unknown arguments")
        self.assertIn("preflight", result["error"], "Error should mention preflight")
        self.assertIn("amnt", result["error"], "Error should name the unknown argument")
        self.assertNotIn("program", result, "No program should be produced on preflight failure")

    def test_replace_preflight_refuses_out_of_range_value(self):
        result = replace_effect(
            self.compiled, self._step(1)["stepIndex"], "grain", {"alpha": 5}, {"preflight": True}
        )
        self.assertFalse(result["success"], "Preflight should refuse out-of-range values")
        self.assertIn("outside range", result["error"], "Error should mention the range")

    def test_replace_preflight_refuses_choice_violation(self):
        # filter.invert mode choices: full=0, solarize=1
        result = replace_effect(
            self.compiled, self._step(1)["stepIndex"], "invert", {"mode": 7}, {"preflight": True}
        )
        self.assertFalse(result["success"], "Preflight should refuse invalid choice values")
        self.assertIn("not one of", result["error"], "Error should mention the choices")

    def test_replace_preflight_refuses_type_mismatch(self):
        result = replace_effect(
            self.compiled, self._step(1)["stepIndex"], "grain", {"alpha": "high"}, {"preflight": True}
        )
        self.assertFalse(result["success"], "Preflight should refuse type mismatches")
        self.assertIn("expects float", result["error"], "Error should mention the expected type")

    def test_replace_preflight_passes_valid_replacement_through_with_prediction(self):
        result = replace_effect(
            self.compiled, self._step(1)["stepIndex"], "grain", {"alpha": 0.75}, {"preflight": True}
        )
        self.assertTrue(result["success"], "Valid preflight replacement should succeed")
        chain = result["program"]["plans"][0]["chain"]
        replaced = next(s for s in chain if s.get("temp") == self._step(1)["stepIndex"])
        self.assertEqual("filter.grain", replaced["op"], "Effect should be replaced")
        self.assertEqual(0.75, replaced["args"]["alpha"], "Args should be applied")
        self.assertTrue(result["prediction"]["available"], "Prediction should mark the effect available")
        self.assertIsNotNone(result["prediction"]["samplerTopology"])

    def test_prediction_retired_param_alias_is_unknown(self):
        # Upstream a1a3fa2a retired parameter aliases (paramAliases.js deleted):
        # a deprecated name is predicted unknown and refused under preflight;
        # the canonical name compiles and is checked canonically.
        via_alias = replace_effect(self.compiled, self._step(1)["stepIndex"], "grain", {"amt": 0.9})
        self.assertTrue(via_alias["success"], "Replacement itself should succeed (prediction-only refusal)")
        self.assertEqual(
            via_alias["prediction"]["arguments"]["unknown"], ["amt"], "Retired alias name should be predicted unknown"
        )

        via_alias_preflight = replace_effect(
            self.compiled, self._step(1)["stepIndex"], "grain", {"amt": 0.9}, {"preflight": True}
        )
        self.assertFalse(via_alias_preflight["success"], "Retired alias name should be refused under preflight")
        self.assertIn("amt", via_alias_preflight["error"], "Preflight error should name the retired alias")

        canonical = replace_effect(self.compiled, self._step(1)["stepIndex"], "grain", {"alpha": 0.9})
        self.assertTrue(canonical["success"], "Canonical replacement should succeed")
        self.assertEqual(
            canonical["prediction"]["arguments"]["unknown"], [], "Canonical name should not be predicted unknown"
        )

    def test_preflight_moves_unavailable_candidates_to_blocked(self):
        # Simulate a never-registered effect definition by hiding one from the
        # registry (reference test registers a fake instance; the port's
        # registry is fully populated from effects/*.json, so an *unavailable*
        # prediction needs a temporarily-shadowed key).
        from noisemaker_blender.compiler import registry as registry_mod
        from noisemaker_blender.compiler import transform as transform_mod

        registry_mod._ensure_loaded()
        saved = registry_mod._REGISTRY.pop("filter.bloom")
        try:
            result = get_compatible_replacements(self.compiled, self._step(1)["stepIndex"], {"preflight": True})
            self.assertNotIn("filter.bloom", result["compatible"], "Bloom should leave compatible under preflight")
            self.assertIn("filter.grain", result["compatible"], "Grain should stay compatible under preflight")
            self.assertIn("blocked", result, "Preflight should return a blocked list")
            bloom_block = next((b for b in result["blocked"] if b["effect"] == "filter.bloom"), None)
            self.assertIsNotNone(bloom_block, "Bloom should be blocked")
            self.assertTrue(
                any(i["dimension"] == "shader-availability" for i in bloom_block["issues"]),
                "Block reason should be shader availability",
            )
            self.assertIs(transform_mod._get_effect_instance("filter.bloom"), None)
        finally:
            registry_mod._REGISTRY["filter.bloom"] = saved


class RewriteEdgeCaseTests(unittest.TestCase):
    """Rewrite edge cases: nested chains, let-bound exprs, half-up rounding,
    source-location preservation and non-destructive pass order."""

    def setUp(self):
        # let-bound producer feeding an inline surface arg (plan 0 nested
        # producers) plus a downstream read(...).blur() chain (plan 1).
        self.source = (
            "search synth, synth3d, filter\n"
            "let a = noise(seed: 7)\n"
            "heightmap3d(heightTex: a, colorTex: gradient()).write(o0)\n"
            "read(o0).blur().write(o1)\n"
            "render(o1)"
        )
        self.compiled = compile(self.source)
        self.steps = list_steps(self.compiled)

    def _step(self, effect_name):
        return next(s for s in self.steps if s["effectName"] == effect_name)

    def _step_after(self, program, step):
        return next(
            s
            for s in program["plans"][step["planIndex"]]["chain"]
            if s.get("temp") == step["stepIndex"]
        )

    def test_fixture_compiles_without_diagnostics(self):
        self.assertEqual([], self.compiled["diagnostics"], "Fixture must be valid DSL")

    def test_injected_float_args_round_half_up_toward_positive_infinity(self):
        # Exact halves where banker's rounding differs from half-up:
        # 0.0005*1000 == 0.5 and 0.0025*1000 == 2.5.
        blur = self._step("filter.blur")
        for value, expected in ((0.0005, 0.001), (0.0025, 0.003), (0.0015, 0.002)):
            result = replace_effect(self.compiled, blur["stepIndex"], "grain", {"alpha": value})
            self.assertTrue(result["success"], result.get("error"))
            self.assertEqual(
                expected,
                self._step_after(result["program"], blur)["args"]["alpha"],
                "alpha %r must round half-up to %r" % (value, expected),
            )

    def test_injected_integers_and_non_ties_pass_through_unrounded(self):
        blur = self._step("filter.blur")
        result = replace_effect(self.compiled, blur["stepIndex"], "grain", {"alpha": 1})
        self.assertTrue(result["success"], result.get("error"))
        self.assertEqual(1, self._step_after(result["program"], blur)["args"]["alpha"])

    def test_injected_integral_floats_keep_their_float_type(self):
        # An injected 2.0 must stay a float: the reference's Math.round path
        # yields a number, never an int, and a caller that type-checks the arg
        # itself (bool excluded, int/float accepted) must see the same value
        # back. -0.0 is the sharp case: it is integral, and rounding it through
        # Math.floor would flip its sign bit.
        blur = self._step("filter.blur")
        for value in (2.0, -0.0):
            result = replace_effect(self.compiled, blur["stepIndex"], "grain", {"alpha": value})
            self.assertTrue(result["success"], "alpha %r: %s" % (value, result.get("error")))
            actual = self._step_after(result["program"], blur)["args"]["alpha"]
            self.assertIs(type(actual), float, "alpha %r stays a float" % (value,))
            self.assertEqual(repr(value), repr(actual), "alpha %r keeps its sign" % (value,))

    def test_injected_non_finite_and_out_of_range_args_do_not_raise(self):
        # The reference rounds injected floats with Math.round, which propagates
        # Infinity/NaN instead of failing; a float near the top of the double
        # range cannot even be scaled by 1000 without overflowing, and an int
        # too large for a float previously raised OverflowError in the
        # integer-valued pre-test. Every one of these must come back as a normal
        # {success} result with the value untouched, never an exception.
        blur = self._step("filter.blur")
        for value in (float("inf"), float("-inf"), float("nan"), 1e308, 10 ** 400):
            result = replace_effect(self.compiled, blur["stepIndex"], "grain", {"alpha": value})
            self.assertTrue(result["success"], "alpha %r: %s" % (value, result.get("error")))
            actual = self._step_after(result["program"], blur)["args"]["alpha"]
            self.assertIs(type(actual), type(value), "alpha %r keeps its type, got %r" % (value, actual))
            if value != value:  # NaN is the only value not equal to itself.
                self.assertNotEqual(actual, actual, "NaN must survive the rewrite as NaN")
            else:
                self.assertEqual(value, actual, "alpha %r must survive the rewrite unmodified" % (value,))

    def test_nested_chain_keeps_pipeline_links_when_a_step_is_replaced(self):
        blur = self._step("filter.blur")
        before = self._step_after(self.compiled, blur)
        result = replace_effect(self.compiled, blur["stepIndex"], "grain", {"alpha": 0.5})
        self.assertTrue(result["success"], result.get("error"))
        after = self._step_after(result["program"], blur)
        self.assertEqual(before["from"], after["from"], "incoming link is preserved")
        self.assertEqual("filter.grain", after["op"], "op is the resolved namespaced name")
        # The downstream write step still links to the replaced step's temp.
        write = next(
            s
            for s in result["program"]["plans"][blur["planIndex"]]["chain"]
            if s["op"] == "_write"
        )
        self.assertEqual(blur["stepIndex"], write["from"], "outgoing link still resolves")

    def test_let_bound_expressions_and_locations_survive_the_rewrite(self):
        before_vars = self.compiled["vars"]
        self.assertTrue(before_vars, "fixture must contain a let binding")
        self.assertEqual("a", before_vars[0]["name"])

        blur = self._step("filter.blur")
        result = replace_effect(self.compiled, blur["stepIndex"], "grain", {"alpha": 0.5})
        self.assertTrue(result["success"], result.get("error"))

        after_vars = result["program"]["vars"]
        self.assertEqual(before_vars, after_vars, "let bindings are carried over verbatim")
        # Source spans inside let expressions are untouched by the rewrite.
        self.assertEqual(
            {"line": 2, "col": 9}, after_vars[0]["expr"]["loc"], "let call location preserved"
        )
        self.assertEqual(
            {"line": 2, "col": 21},
            after_vars[0]["expr"]["kwargs"]["seed"]["loc"],
            "nested arg location preserved",
        )

    def test_rewrite_is_non_destructive_and_repeatable_in_any_order(self):
        import json

        snapshot = json.dumps(self.compiled, sort_keys=True)
        gradient = self._step("synth.gradient")
        blur = self._step("filter.blur")

        first = replace_effect(self.compiled, blur["stepIndex"], "grain", {"alpha": 0.5})
        second = replace_effect(self.compiled, gradient["stepIndex"], "solid")
        self.assertTrue(first["success"], first.get("error"))
        self.assertTrue(second["success"], second.get("error"))

        # Neither rewrite mutated the shared input, and order does not matter:
        # each pass sees the same original program.
        self.assertEqual(snapshot, json.dumps(self.compiled, sort_keys=True), "input untouched")
        repeat = replace_effect(self.compiled, blur["stepIndex"], "grain", {"alpha": 0.5})
        self.assertTrue(repeat["success"], repeat.get("error"))
        self.assertEqual(
            json.dumps(first["program"], sort_keys=True),
            json.dumps(repeat["program"], sort_keys=True),
            "rewriting the same step twice from the same input is stable",
        )
        # Order independence: a fresh single pass on the gradient step yields
        # the same result whether or not a blur pass was run first.
        reverse = replace_effect(self.compiled, gradient["stepIndex"], "solid")
        self.assertTrue(reverse["success"], reverse.get("error"))
        self.assertEqual(
            self._step_after(second["program"], gradient)["args"],
            self._step_after(reverse["program"], gradient)["args"],
            "same target yields same args regardless of prior passes",
        )

    def test_search_namespaces_are_extended_once_not_per_pass(self):
        blur = self._step("filter.blur")
        result = replace_effect(self.compiled, blur["stepIndex"], "grain", {"alpha": 0.5})
        self.assertTrue(result["success"], result.get("error"))
        namespaces = result["program"]["searchNamespaces"]
        self.assertEqual(len(namespaces), len(set(namespaces)), "no duplicate namespace entries")
        self.assertIn("filter", namespaces)

    def test_list_steps_does_not_mutate_the_program(self):
        import json

        snapshot = json.dumps(self.compiled, sort_keys=True)
        list_steps(self.compiled)
        self.assertEqual(snapshot, json.dumps(self.compiled, sort_keys=True))


if __name__ == "__main__":
    unittest.main()
