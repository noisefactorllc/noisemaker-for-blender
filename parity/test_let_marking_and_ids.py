"""Regression tests for recursive let marking, letKeyName S014, and S011 _id ownership."""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "blender"))

from noisemaker_blender.compiler.compile import compile as compile_dsl  # noqa: E402


class TestLetMarkingAndIds(unittest.TestCase):
    def test_let_calls_let_rekeys_and_overrides_id_without_false_clash(self):
        # n0 owns "c"; n1 calls n0 with _id: "a", re-marking under let:n1 with own name "a";
        # calling n1(_id: "c") does not clash with n1's own name "a" and draws under let:n1/synth.noise@c.
        result = compile_dsl(
            'search synth, filter\nseed 5\n'
            'let n0 = noise(_id: "c")\n'
            'let n1 = n0(_id: "a")\n'
            'n1(_id: "c").write(o0)\n'
            'render(o0)\n'
        )
        self.assertEqual(result["diagnostics"], [])
        step = result["plans"][0]["chain"][0]
        self.assertEqual(step["args"]["seed"], 90)
        self.assertEqual(step["args"]["_id"], "c")
        self.assertNotIn("occurrence", step)
        self.assertNotIn("keyName", step)

    def test_let_callsite_id_clashing_with_let_own_name_emits_s014(self):
        # Explicit _id on let clashing with same _id at call site -> draws as a' with S014.
        r1 = compile_dsl(
            'search synth\nseed 5\n'
            'let n = noise(_id: "a")\n'
            'n(_id: "a").write(o0)\n'
            'render(o0)\n'
        )
        self.assertEqual([(d["code"], d["message"]) for d in r1["diagnostics"]], [
            ("S014", "'a' is the let's own name for an element, so this element draws as 'a''"),
        ])
        self.assertEqual(r1["plans"][0]["chain"][0]["args"]["seed"], 14)

        # Call-site _id clashing with let's occurrence name -> draws as noise_1' with S014.
        r2 = compile_dsl(
            'search synth\nseed 5\n'
            'let n = noise()\n'
            'n(_id: "noise_1").write(o0)\n'
            'render(o0)\n'
        )
        self.assertEqual([(d["code"], d["message"]) for d in r2["diagnostics"]], [
            ("S014", "'noise_1' is the let's own name for an element, so this element draws as 'noise_1''"),
        ])
        self.assertEqual(r2["plans"][0]["chain"][0]["args"]["seed"], 37)

    def test_let_chain_element_clashing_with_sibling_id_emits_s014(self):
        result = compile_dsl(
            'search synth, filter, mixer\nseed 5\n'
            'let c = blur(_id: "blur_2").invert().blur()\n'
            'noise().blendMode(blendTex: c).write(o0)\n'
            'render(o0)\n'
        )
        s014 = [d for d in result["diagnostics"] if d["code"] == "S014"]
        self.assertEqual(
            [(d["code"], d["message"]) for d in s014],
            [("S014", "'blur_2' is another element's _id: in this let, so this element draws as 'blur_2''")],
        )

    def test_callsite_duplicate_id_emits_s010_not_s011_and_claimed_id_falls_back(self):
        dup = compile_dsl(
            'search synth\nseed 5\n'
            'let n = noise()\n'
            'n(_id: "x").write(o0)\n'
            'n(_id: "x").write(o1)\n'
            'render(o0)\n'
        )
        self.assertEqual([d["code"] for d in dup["diagnostics"]], ["S010"])
        self.assertNotIn("idDuplicate", dup["plans"][0]["chain"][0])
        self.assertTrue(dup["plans"][1]["chain"][0]["idDuplicate"])

        # When "x" was already claimed before calling n(_id: "x"), letKeyName falls back to own name.
        claimed = compile_dsl(
            'search synth\nseed 5\n'
            'noise(_id: "x").write(o0)\n'
            'let n = noise()\n'
            'n(_id: "x").write(o1)\n'
            'render(o0)\n'
        )
        self.assertEqual([d["code"] for d in claimed["diagnostics"]], ["S010"])
        self.assertEqual(claimed["plans"][1]["chain"][0]["args"]["seed"], 87)

    def test_recursive_let_marking_counts_inline_surfaces_and_enforces_s011(self):
        # Inline surface noise inside a let consumes its occurrence at declaration and draws under the let's valueKey.
        r1 = compile_dsl(
            'search synth, mixer\nseed 5\n'
            'let b = blendMode(blendTex: noise(scaleX: 10))\n'
            'noise().b().write(o0)\n'
            'noise().write(o1)\n'
            'render(o0)\n'
        )
        self.assertEqual(r1["diagnostics"], [])
        self.assertEqual(r1["plans"][0]["chain"][0]["args"]["seed"], 42)
        self.assertEqual(r1["plans"][1]["chain"][0]["args"]["seed"], 69)

        # Reusing a let whose inline surface carries an _id emits S011 (not S010).
        r2 = compile_dsl(
            'search synth, mixer\nseed 5\n'
            'let b = blendMode(blendTex: noise(_id: "inner"))\n'
            'noise().b().write(o0)\n'
            'noise().b().write(o1)\n'
            'render(o0)\n'
        )
        self.assertEqual([d["code"] for d in r2["diagnostics"]], ["S011"])
        self.assertEqual(r2["plans"][0]["chain"][0]["args"]["seed"], 42)
        self.assertNotIn("occurrence", r2["plans"][0]["chain"][1])

        # Nested let inside inline surface preserves heldByLet (no occurrence/keyName) and emits S011 on second use.
        r3 = compile_dsl(
            'search synth, mixer\nseed 5\n'
            'let a = noise(_id: "inner")\n'
            'let b = blendMode(blendTex: a())\n'
            'noise().b().write(o0)\n'
            'noise().b().write(o1)\n'
            'render(o0)\n'
        )
        self.assertEqual([d["code"] for d in r3["diagnostics"]], ["S011"])
        self.assertNotIn("occurrence", r3["plans"][0]["chain"][1])
        self.assertNotIn("keyName", r3["plans"][0]["chain"][1])

        # Call-site inline surface on a let draws under the let's valueKey for blendTex -> tex.
        r4 = compile_dsl(
            'search synth, mixer\nseed 5\n'
            'let b = blendMode(blendTex: o0)\n'
            'noise().b(blendTex: noise()).write(o0)\n'
            'noise().write(o1)\n'
            'render(o0)\n'
        )
        self.assertEqual(r4["diagnostics"], [])
        self.assertEqual(r4["plans"][0]["chain"][1]["args"]["seed"], 88)

    def test_let_chaining_random_s013_and_scopes(self):
        # Multi-hop let calling let rekeys each step and preserves _letIdOrigin across hops.
        chained = compile_dsl(
            'search synth, filter\nseed 5\n'
            'let a = noise()\n'
            'let b = a(scaleX: 20)\n'
            'let c = b(scaleY: 30)\n'
            'c().write(o0)\n'
            'noise().write(o1)\n'
            'render(o0)\n'
        )
        self.assertEqual(chained["diagnostics"], [])
        self.assertEqual(chained["plans"][0]["chain"][0]["args"]["seed"], 61)

        hop_id = compile_dsl(
            'search synth\nseed 5\n'
            'let a = noise(_id: "x")\n'
            'let b = a(scaleX: 20)\n'
            'a().write(o0)\n'
            'b().write(o1)\n'
            'render(o0)\n'
        )
        self.assertEqual([d["code"] for d in hop_id["diagnostics"]], ["S011"])
        self.assertEqual(hop_id["plans"][1]["chain"][0]["args"]["seed"], 32)

        # Random call in an effect held by a let emits S013.
        rand_let = compile_dsl(
            'search synth\nseed 5\n'
            'let n = noise(scaleX: rand(1, 5))\n'
            'n().write(o0)\n'
            'render(o0)\n'
        )
        self.assertEqual([(d["code"], d["message"]) for d in rand_let["diagnostics"]], [
            ("S013", "Random calls in an effect held by a let are not supported yet: 'n'"),
        ])

        # Let inside if branch draws under if_1/b0.
        if_let = compile_dsl(
            'search synth, filter\nseed 5\n'
            'if (true) {\n'
            '  let n = noise()\n'
            '  n().write(o0)\n'
            '}\n'
            'noise().write(o1)\n'
            'render(o1)\n'
        )
        self.assertEqual(if_let["diagnostics"], [])
        self.assertEqual(if_let["plans"][0]["then"][1]["chain"][0]["args"]["seed"], 65)

        # Outer let used inside a taken maybe keeps its declaration scope (not maybe_1).
        maybe_outer = compile_dsl(
            'search synth\nseed 5\n'
            'let n = noise()\n'
            'maybe(1) {\n'
            '  let m = noise()\n'
            '  n().write(o0)\n'
            '  m().write(o1)\n'
            '}\n'
            'render(o0)\n'
        )
        self.assertEqual(maybe_outer["diagnostics"], [])
        self.assertEqual(maybe_outer["plans"][0]["then"][1]["chain"][0]["args"]["seed"], 23)

        # Outer let used inside a part draws under use@.../outer/let:n and unnamed use with _id emits S001.
        part_outer = compile_dsl(
            'search synth\nseed 5\n'
            'let n = noise()\n'
            'part p {\n'
            '  n().write(o0)\n'
            '}\n'
            'use(p)\n'
            'use(p)\n'
            'render(o0)\n'
        )
        self.assertEqual(part_outer["diagnostics"], [])
        self.assertEqual(part_outer["plans"][0]["then"][0]["chain"][0]["args"]["seed"], 44)

        part_unnamed_id = compile_dsl(
            'search synth\nseed 5\n'
            'part p {\n'
            '  noise(_id: "a").write(o0)\n'
            '}\n'
            'use(p)\n'
            'render(o0)\n'
        )
        self.assertEqual([d["code"] for d in part_unnamed_id["diagnostics"]], ["S001"])
        self.assertIn("an _id: inside a part needs an _id: on every use of that part",
                      part_unnamed_id["diagnostics"][0]["message"])

        # Part override with outer let keeps outer scope + S011 on reuse across uses.
        part_override = compile_dsl(
            'search synth\nseed 5\n'
            'let base = noise(_id: "ov")\n'
            'part p {\n'
            '  let g = noise()\n'
            '  g().write(o0)\n'
            '}\n'
            'use(p, _id: "u1", g: base())\n'
            'use(p, _id: "u2", g: base())\n'
            'render(o0)\n'
        )
        self.assertEqual([d["code"] for d in part_override["diagnostics"]], ["S011"])
        self.assertEqual(part_override["plans"][0]["then"][0]["chain"][0]["args"]["seed"], 85)

    def test_untaken_maybe_id_does_not_leak_onto_later_steps(self):
        r1 = compile_dsl(
            'search synth, filter\n'
            'noise(_id: "a").maybe(0) { .blur(_id: "a") }.write(o0)\n'
            'render(o0)\n'
        )
        self.assertEqual(r1["diagnostics"], [])
        for step in r1["plans"][0]["chain"]:
            self.assertNotIn("idDuplicate", step)

        # Untaken maybe still counts toward let _id origin use (S011 on later use).
        r2 = compile_dsl(
            'search synth\nseed 5\n'
            'let n = noise(_id: "a")\n'
            'maybe(0) { n().write(o0) }\n'
            'n().write(o1)\n'
            'render(o1)\n'
        )
        self.assertEqual([d["code"] for d in r2["diagnostics"]], ["S011"])

    def test_authored_ids_include_vars_skip_part_decl_and_dedup_part_s014(self):
        # _id in top-level let reserves the name against top-level occurrences.
        r1 = compile_dsl(
            'search synth\nseed 5\n'
            'let n = noise(_id: "noise_2")\n'
            'noise().write(o0)\n'
            'render(o0)\n'
        )
        self.assertEqual([d["code"] for d in r1["diagnostics"]], ["S014"])
        self.assertEqual(r1["plans"][0]["chain"][0]["keyName"], "noise_2'")

        # _id inside a part declaration does not reserve top-level occurrence names.
        r2 = compile_dsl(
            'search synth\nseed 5\n'
            'part p {\n'
            '  noise(_id: "noise_1").write(o0)\n'
            '}\n'
            'noise().write(o0)\n'
            'render(o0)\n'
        )
        self.assertEqual(r2["diagnostics"], [])
        self.assertEqual(r2["plans"][0]["chain"][0]["keyName"], "noise_1")

        # S014 from a let inside a part is reported once per source location across uses.
        r3 = compile_dsl(
            'search synth\nseed 5\n'
            'part p {\n'
            '  let n = noise()\n'
            '  n(_id: "noise_1").write(o0)\n'
            '}\n'
            'use(p, _id: "u1")\n'
            'use(p, _id: "u2")\n'
            'render(o0)\n'
        )
        self.assertEqual([d["code"] for d in r3["diagnostics"]], ["S014"])

        # Part declaration diagnostics (duplicate part / underscore-prefixed let) emit S012 cleanly.
        r4 = compile_dsl(
            'search synth\n'
            'part p {\n'
            '  let _bad = 1\n'
            '  noise().write(o0)\n'
            '}\n'
            'use(p)\n'
            'render(o0)\n'
        )
        self.assertEqual([d["code"] for d in r4["diagnostics"]], ["S012"])

    def test_starter_let_chain_drawop_splits_and_no_leaked_internal_marks(self):
        # Multi-element starter let chain compiles without S006 and names sibling clash via S014.
        r1 = compile_dsl(
            'search synth, filter, mixer\nseed 5\n'
            'let c = noise(_id: "noise_2").blur().noise()\n'
            'noise().blendMode(blendTex: c).write(o0)\n'
            'render(o0)\n'
        )
        self.assertEqual([d["code"] for d in r1["diagnostics"]], ["S014"])

        # _drawOp split continuation inside a let does not consume an extra occurrence.
        r2 = compile_dsl(
            'search synth, filter, mixer\nseed 5\n'
            'let b = blendMode(blendTex: noise(_drawOp: "classicNoisedeck.noise").refract(_drawOp: "classicNoisedeck.noise"))\n'
            'noise().b().write(o0)\n'
            'noise().write(o1)\n'
            'render(o0)\n'
        )
        self.assertEqual(r2["diagnostics"], [])
        self.assertEqual(r2["plans"][1]["chain"][0]["occurrence"], "noise_3")

        # No validator-internal marks leak into compiled output (including rawKwargs / plans).
        forbidden = {
            "_letKey", "_letScope", "_letBody", "_letOccurrence", "_letName", "_letCounted",
            "_letIdOrigin", "heldByLet", "letCallName", "positionalsByIndex", "letApplied",
        }
        leaked = []

        def scan(node, path="root"):
            if isinstance(node, dict):
                for k, v in node.items():
                    if k in forbidden:
                        leaked.append(f"{path}.{k}")
                    scan(v, f"{path}.{k}")
            elif isinstance(node, list):
                for i, item in enumerate(node):
                    scan(item, f"{path}[{i}]")

        for result in (r1, r2):
            scan(result)
        self.assertEqual(leaked, [])

    def test_two_let_declarations_sharing_one_id_report_s010_once(self):
        # Each let declaration claims its _id when compiled; the second claimant
        # reports S010 exactly once and is marked idDuplicate, while a sibling
        # _id in an if/else arm pair is likewise a single S010.
        shared = compile_dsl(
            'search synth\nseed 5\n'
            'let a = noise(_id: "d")\n'
            'let b = noise(_id: "d")\n'
            'a().write(o0)\n'
            'b().write(o1)\n'
            'render(o0)\n'
        )
        self.assertEqual([d["code"] for d in shared["diagnostics"]], ["S010"])
        self.assertNotIn("idDuplicate", shared["plans"][0]["chain"][0])
        self.assertTrue(shared["plans"][1]["chain"][0]["idDuplicate"])

        branches = compile_dsl(
            'search synth\nseed 5\n'
            'if (1) {\n'
            '  noise(_id: "a").write(o0)\n'
            '} else {\n'
            '  noise(_id: "a").write(o0)\n'
            '}\n'
            'render(o0)\n'
        )
        self.assertEqual([d["code"] for d in branches["diagnostics"]], ["S010"])
        self.assertTrue(branches["plans"][0]["else"][0]["chain"][0]["idDuplicate"])

    def test_n_way_duplicate_ids_report_s010_per_extra_element(self):
        # Every claimant after the first reports S010 once and is marked
        # idDuplicate; the first keeps the id and stays unmarked. Checked for
        # three lets, a three-element chain and an if/elif/else trio.
        lets = compile_dsl(
            'search synth\nseed 5\n'
            'let a = noise(_id: "d")\n'
            'let b = noise(_id: "d")\n'
            'let c = noise(_id: "d")\n'
            'a().write(o0)\n'
            'b().write(o1)\n'
            'c().write(o2)\n'
            'render(o0)\n'
        )
        self.assertEqual([d["code"] for d in lets["diagnostics"]], ["S010", "S010"])
        marks = [bool(plan["chain"][0].get("idDuplicate")) for plan in lets["plans"][:3]]
        self.assertEqual(marks, [False, True, True])

        chain = compile_dsl(
            'search synth, filter\nseed 5\n'
            'noise(_id: "a").blur(_id: "a").blur(_id: "a").write(o0)\n'
            'render(o0)\n'
        )
        self.assertEqual([d["code"] for d in chain["diagnostics"]], ["S010", "S010"])
        steps = chain["plans"][0]["chain"]
        self.assertEqual([bool(s.get("idDuplicate")) for s in steps[:3]], [False, True, True])

        branches = compile_dsl(
            'search synth\nseed 5\n'
            'if (1) {\n noise(_id: "a").write(o0)\n} elif (1) {\n'
            '  noise(_id: "a").write(o0)\n} else {\n noise(_id: "a").write(o0)\n}\n'
            'render(o0)\n'
        )
        self.assertEqual([d["code"] for d in branches["diagnostics"]], ["S010", "S010"])

    def test_let_declaration_id_claims_only_when_compiled(self):
        # A let's own _id is claimed when the let is compiled, so an unused let
        # never collides with a later top-level element that authors the same id.
        unused = compile_dsl(
            'search synth\nseed 5\n'
            'let n = noise(_id: "z")\n'
            'noise(_id: "z").write(o0)\n'
            'render(o0)\n'
        )
        self.assertEqual([d["code"] for d in unused["diagnostics"]], [])
        self.assertEqual(len(unused["plans"]), 1)
        self.assertEqual(unused["plans"][0]["chain"][0]["keyName"], "z")
        self.assertNotIn("idDuplicate", unused["plans"][0]["chain"][0])

        # Once the let is used it compiles first and keeps "z"; the later element
        # reports S010 once and is marked idDuplicate.
        used = compile_dsl(
            'search synth\nseed 5\n'
            'let n = noise(_id: "z")\n'
            'n().write(o0)\n'
            'noise(_id: "z").write(o1)\n'
            'render(o0)\n'
        )
        self.assertEqual([d["code"] for d in used["diagnostics"]], ["S010"])
        self.assertEqual(used["plans"][0]["chain"][0]["args"]["seed"], 63)
        self.assertEqual(used["plans"][1]["chain"][0]["keyName"], "z")
        self.assertTrue(used["plans"][1]["chain"][0]["idDuplicate"])

    def test_let_s014_and_s010_both_reported_for_same_callsite(self):
        # n's own name is "a"; calling n(_id: "a") draws as a' with S014. The
        # second identical call reuses the already claimed "a", so it reports
        # S010 as well and is marked idDuplicate, in source order.
        result = compile_dsl(
            'search synth\nseed 5\n'
            'let n = noise(_id: "a")\n'
            'n(_id: "a").write(o0)\n'
            'n(_id: "a").write(o1)\n'
            'render(o0)\n'
        )
        self.assertEqual([d["code"] for d in result["diagnostics"]], ["S014", "S010"])
        self.assertEqual(result["plans"][0]["chain"][0]["args"]["seed"], 14)
        self.assertNotIn("idDuplicate", result["plans"][0]["chain"][0])
        self.assertEqual(result["plans"][1]["chain"][0]["args"]["seed"], 95)
        self.assertTrue(result["plans"][1]["chain"][0]["idDuplicate"])

    def test_argument_chain_with_non_call_entries_emits_s001(self):
        # read() inside an argument chain must be refused with S001, not compiled.
        r1 = compile_dsl(
            'search synth, filter, mixer\n'
            'noise().blendMode(blendTex: read(o0).blur()).write(o1)\n'
            'render(o0)\n'
        )
        self.assertEqual(
            [(d["code"], d["message"]) for d in r1["diagnostics"]],
            [("S001", "Chain for argument 'blendTex' in blendMode() may contain only effect calls")],
        )
        self.assertIsNone(r1["plans"][0]["chain"][1]["args"]["blendTex"])

        # maybe() tail inside an argument chain must likewise be refused with S001.
        r2 = compile_dsl(
            'search synth, filter, mixer\nseed 5\n'
            'noise().blendMode(blendTex: noise().maybe(0.5) { .blur() }).write(o0)\n'
            'render(o0)\n'
        )
        self.assertEqual(
            [(d["code"], d["message"]) for d in r2["diagnostics"]],
            [("S001", "Chain for argument 'blendTex' in blendMode() may contain only effect calls")],
        )
        self.assertIsNone(r2["plans"][0]["chain"][1]["args"]["blendTex"])


if __name__ == "__main__":
    unittest.main()
