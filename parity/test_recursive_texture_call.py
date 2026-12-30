#!/usr/bin/env python3
"""A recursive texture argument is refused; a captured earlier call is not.

Production Python regression for

    search synth, mixer
    seed 7
    let c = blendMode(blendTex: c())
    noise().c().write(o0)
    render(o0)

Here the ``c()`` handed to ``blendTex`` is the very call being defined: the
argument is rewritten into the let's own effect, so the nested surface has no
chain start and the resolver refuses it with S005 instead of substituting it.
Seeds do not change that (7 and 8 both refuse).  Only the *use* of the name
triggers it: leaving the recursive argument unused still compiles, and an
earlier ``let c = noise()`` captured before the rebinding let is legal.

The compiler runs in a bounded subprocess: a resolver regression that falls
into uncontrolled recursion fails as RecursionError/timeout, not as a hang.

Checked against the port pin: ``parity/reference-revision`` (0bd35aa1) and
``reference/02-validator.md`` §6.1(d) — a ``surface`` argument that is a plain
``Call`` is resolved by ``processChain([node], null, {allowStarterless:true})``,
and a non-starter call with ``current === null`` is S005 (§5.4).  The named
``c()`` is substituted into the blend's own definition, so the nested
``blendMode`` is a non-starter with no chain start.  The rule is positional: it
bans nothing by name, so a repeated name or a nested effect that *does* start a
chain still compiles.
"""

import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SEARCH = "search synth, mixer\n"

ACTIVE = ('let c = blendMode(blendTex: c())\n'
          'noise().c().write(o0)\n'
          'render(o0)')

UNUSED = ('let c = blendMode(blendTex: c())\n'
          'noise().write(o0)\n'
          'render(o0)')

EARLIER = ('let c = noise()\n'
           'let c = blendMode(blendTex: c())\n'
           'noise().c().write(o0)\n'
           'render(o0)')

CHAINED = ('let c = blendMode(blendTex: noise().c())\n'
           'noise().c().write(o0)\n'
           'render(o0)')

CHAINED_UNUSED = ('let c = blendMode(blendTex: noise().c())\n'
                  'noise().write(o0)\n'
                  'render(o0)')

MUTUAL = ('let a = blendMode(blendTex: noise().b())\n'
          'let b = blendMode(blendTex: noise().a())\n'
          'noise().a().write(o0)\n'
          'render(o0)')

MUTUAL_UNUSED = ('let a = blendMode(blendTex: noise().b())\n'
                 'let b = blendMode(blendTex: noise().a())\n'
                 'noise().write(o0)\n'
                 'render(o0)')

CHAINED_EARLIER = ('let c = noise()\n'
                   'let c = blendMode(blendTex: noise().c())\n'
                   'noise().c().write(o0)\n'
                   'render(o0)')

TERMINATING = ('let c = blendMode(blendTex: noise())\n'
               'noise().c(blendTex: noise().c()).write(o0)\n'
               'render(o0)')

CHILD = r'''
import json, sys
sys.setrecursionlimit(400)
sys.path.insert(0, sys.argv[1])
from noisemaker_blender.compiler import compile_graph, CompilationError
source = sys.stdin.read()
try:
    graph = compile_graph(source)
except CompilationError as error:
    print(json.dumps({"status": "refused", "diagnostics": error.diagnostics}))
except RecursionError:
    print(json.dumps({"status": "recursion"}))
else:
    print(json.dumps({"status": "compiled", "passes": [{
        "effect": p.get("effectKey"),
        "seed": p["uniforms"].get("seed"),
        "inputs": dict(p["inputs"]),
        "outputs": dict(p["outputs"]),
    } for p in graph["passes"]]}))
'''


def compile_bounded(body):
    """Compile ``body`` in a fresh, recursion- and time-bounded subprocess."""
    try:
        result = subprocess.run(
            [sys.executable, "-c", CHILD, str(ROOT / "blender")],
            input=SEARCH + body,
            capture_output=True,
            text=True,
            timeout=120,
        )
    except subprocess.TimeoutExpired:
        return {"status": "timeout"}
    if result.returncode != 0:
        return {"status": "crashed", "returncode": result.returncode,
                "stderr": result.stderr[-800:]}
    return json.loads(result.stdout.strip().splitlines()[-1])


class RecursiveTextureCallTests(unittest.TestCase):
    def assert_refused(self, body):
        out = compile_bounded(body)
        self.assertNotEqual(out["status"], "recursion",
                            "resolver recursed without a diagnostic")
        self.assertNotEqual(out["status"], "timeout",
                            "resolver did not finish inside the subprocess bound")
        self.assertNotEqual(out["status"], "crashed", out.get("stderr"))
        self.assertEqual(out["status"], "refused")
        codes = [(d["code"], d["identifier"]) for d in out["diagnostics"]]
        self.assertEqual(codes, [("S005", "blendMode")])
        self.assertEqual(out["diagnostics"][0]["severity"], "error")
        self.assertEqual(out["diagnostics"][0]["location"], {"line": 3, "column": 29})
        self.assertNotIn("passes", out)

    def test_active_recursive_argument_is_refused_with_s005(self):
        self.assert_refused("seed 7\n" + ACTIVE)

    def test_refusal_does_not_depend_on_the_seed(self):
        self.assert_refused("seed 8\n" + ACTIVE)

    def test_refusal_is_reported_at_the_nested_argument_only(self):
        out = compile_bounded("seed 7\n" + ACTIVE)
        self.assertEqual(len(out["diagnostics"]), 1)

    def test_unused_recursive_argument_still_compiles_with_seed_8(self):
        out = compile_bounded("seed 8\n" + UNUSED)
        self.assertEqual(out["status"], "compiled")
        self.assertEqual([p["effect"] for p in out["passes"]], ["synth.noise", None])
        self.assertEqual(out["passes"][0]["outputs"], {"fragColor": "node_0_out"})
        self.assertEqual(out["passes"][1]["inputs"], {"src": "node_0_out"})
        self.assertIsNotNone(out["passes"][0]["seed"])

    def test_unused_recursive_argument_still_compiles_with_seed_7(self):
        out = compile_bounded("seed 7\n" + UNUSED)
        self.assertEqual(out["status"], "compiled")
        # Only the surface drawn by ``noise()`` survives: the unused let is
        # never expanded, so the recursion is not reached at all.
        self.assertEqual([p["effect"] for p in out["passes"]], ["synth.noise", None])
        self.assertEqual(out["passes"][0]["seed"], 8)

    def test_use_of_the_name_is_what_triggers_the_refusal(self):
        # Same let, same seed; the only difference is whether ``c`` is called.
        used = compile_bounded("seed 7\n" + ACTIVE)
        unused = compile_bounded("seed 7\n" + UNUSED)
        self.assertEqual(used["status"], "refused")
        self.assertEqual(unused["status"], "compiled")

    def test_earlier_captured_call_stays_legal(self):
        out = compile_bounded("seed 7\n" + EARLIER)
        self.assertEqual(out["status"], "compiled")
        self.assertEqual([p["effect"] for p in out["passes"]],
                         ["synth.noise", "synth.noise", "mixer.blendMode", None])
        blend = out["passes"][2]
        self.assertEqual(blend["inputs"],
                         {"inputTex": "node_0_out", "tex": "node_1_out"})

    def test_argument_naming_another_let_is_captured_not_refused(self):
        # ``d()`` is defined before the let, so the argument has a chain start
        # and resolves like any other captured call.
        out = compile_bounded(
            "seed 7\n"
            "let d = noise()\n"
            "let c = blendMode(blendTex: d())\n"
            "noise().c().write(o0)\n"
            "render(o0)")
        self.assertEqual(out["status"], "compiled")
        self.assertEqual([p["effect"] for p in out["passes"]],
                         ["synth.noise", "synth.noise", "mixer.blendMode", None])
        self.assertEqual(out["passes"][2]["inputs"],
                         {"inputTex": "node_0_out", "tex": "node_1_out"})

    def test_repeated_names_and_nested_effects_are_not_banned(self):
        repeated = compile_bounded(
            "seed 7\n"
            "let c = blendMode(blendTex: noise())\n"
            "noise().c().c().write(o0)\n"
            "render(o0)")
        self.assertEqual(repeated["status"], "compiled")
        self.assertEqual(
            [p["effect"] for p in repeated["passes"]],
            ["synth.noise", "synth.noise", "mixer.blendMode",
             "synth.noise", "mixer.blendMode", None])

        nested = compile_bounded(
            "seed 7\n"
            "noise().blendMode(blendTex: noise()).write(o0)\n"
            "render(o0)")
        self.assertEqual(nested["status"], "compiled")
        self.assertEqual([p["effect"] for p in nested["passes"]],
                         ["synth.noise", "synth.noise", "mixer.blendMode", None])
        self.assertEqual(nested["passes"][2]["inputs"],
                         {"inputTex": "node_0_out", "tex": "node_1_out"})

    def test_compiling_twice_is_stable(self):
        first = compile_bounded("seed 7\n" + UNUSED)
        second = compile_bounded("seed 7\n" + UNUSED)
        self.assertEqual(first, second)

    def assert_refused_late(self, body, line, column):
        """Late-chain shape: diagnostics land on the nested call, not the use."""
        out = compile_bounded(body)
        self.assertNotEqual(out["status"], "recursion",
                            "resolver recursed without a diagnostic")
        self.assertNotEqual(out["status"], "timeout",
                            "resolver did not finish inside the subprocess bound")
        self.assertNotEqual(out["status"], "crashed", out.get("stderr"))
        self.assertEqual(out["status"], "refused")
        codes = [(d["code"], d["identifier"]) for d in out["diagnostics"]]
        self.assertEqual(codes, [("S005", "blendMode")])
        self.assertEqual(len(out["diagnostics"]), 1)
        self.assertEqual(out["diagnostics"][0]["severity"], "error")
        self.assertEqual(out["diagnostics"][0]["location"],
                         {"line": line, "column": column})
        self.assertNotIn("passes", out)

    def test_chained_recursive_argument_is_refused_at_the_nested_call(self):
        # ``noise().c()`` restarts the chain inside the let that defines ``c``:
        # the named blend recurs on a fresh starter rather than on itself.
        self.assert_refused_late("seed 7\n" + CHAINED, 3, 37)

    def test_mutually_recursive_lets_are_refused_at_the_cycle_closing_call(self):
        # ``a``'s argument calls ``b``, whose argument calls ``a`` again.  The
        # cycle closes on the ``b`` nested inside ``a``'s definition (line 3,
        # column 37) while that binding is still being expanded; ``a`` itself
        # is reported once, at the call that re-enters it.
        self.assert_refused_late("seed 7\n" + MUTUAL, 3, 37)

    def test_unused_chained_and_mutual_lets_still_compile(self):
        chained = compile_bounded("seed 7\n" + CHAINED_UNUSED)
        self.assertEqual(chained["status"], "compiled")
        self.assertEqual([p["effect"] for p in chained["passes"]], ["synth.noise", None])
        self.assertEqual(chained["passes"][0]["outputs"], {"fragColor": "node_0_out"})
        self.assertEqual(chained["passes"][1]["inputs"], {"src": "node_0_out"})
        self.assertIsNotNone(chained["passes"][0]["seed"])

        mutual = compile_bounded("seed 7\n" + MUTUAL_UNUSED)
        self.assertEqual(mutual["status"], "compiled")
        self.assertEqual([p["effect"] for p in mutual["passes"]], ["synth.noise", None])
        self.assertEqual(mutual["passes"][0]["outputs"], {"fragColor": "node_0_out"})
        self.assertEqual(mutual["passes"][1]["inputs"], {"src": "node_0_out"})
        self.assertIsNotNone(mutual["passes"][0]["seed"])

    def test_terminating_reuse_of_a_saved_call_still_compiles(self):
        # ``c``'s saved argument is a plain ``noise()``; the *use* overrides
        # ``blendTex`` with ``noise().c()``, which resolves from the saved
        # ``noise()`` and terminates.  This must not be mistaken for recursion:
        # the guard keys on the override state, so this is a new expansion.
        out = compile_bounded("seed 7\n" + TERMINATING)
        self.assertEqual(out["status"], "compiled")
        self.assertEqual([p["effect"] for p in out["passes"]],
                         ["synth.noise", "synth.noise", "synth.noise",
                          "mixer.blendMode", "mixer.blendMode", None])
        self.assertEqual(out["passes"][3]["inputs"],
                         {"inputTex": "node_1_out", "tex": "node_2_out"})
        self.assertEqual(out["passes"][4]["inputs"],
                         {"inputTex": "node_0_out", "tex": "node_3_out"})
        self.assertEqual(out["passes"][5]["inputs"], {"src": "node_4_out"})

    def test_repeated_reuse_reports_the_cycle_once_at_one_position(self):
        # ``.c().c()`` reaches the same nested ``c()`` twice; the refusal is
        # reported once per position, not once per path into it.
        out = compile_bounded(
            "seed 7\n"
            "let c = blendMode(blendTex: c())\n"
            "noise().c().c().write(o0)\n"
            "render(o0)")
        self.assertEqual(out["status"], "refused")
        self.assertEqual(len(out["diagnostics"]), 1)
        self.assertEqual(
            [(d["code"], d["identifier"], d["location"]) for d in out["diagnostics"]],
            [("S005", "blendMode", {"line": 3, "column": 29})])

    def test_three_let_cycle_is_refused_once_at_the_closing_call(self):
        # ``a`` -> ``b`` -> ``c`` -> ``a``: the cycle only closes on the third
        # hop, so a guard that only handles a direct two-let cycle would recurse.
        # The refusal is reported once, at the ``a`` that re-enters the binding
        # being expanded (line 5, column 37 — ``noise().a()`` inside ``c``).
        out = compile_bounded(
            "seed 7\n"
            "let a = blendMode(blendTex: noise().b())\n"
            "let b = blendMode(blendTex: noise().c())\n"
            "let c = blendMode(blendTex: noise().a())\n"
            "noise().a().write(o0)\n"
            "render(o0)")
        self.assertEqual(out["status"], "refused", out.get("stderr"))
        self.assertEqual([(d["code"], d["identifier"], d["severity"], d["location"])
                          for d in out["diagnostics"]],
                         [("S005", "blendMode", "error", {"line": 5, "column": 37})])
        self.assertNotIn("passes", out)

    def test_unused_three_let_cycle_still_compiles(self):
        # Nothing calls the cycle, so the resolver never expands it: a longer
        # cycle is not rejected by name or by shape, only when reached.
        out = compile_bounded(
            "seed 7\n"
            "let a = blendMode(blendTex: noise().b())\n"
            "let b = blendMode(blendTex: noise().c())\n"
            "let c = blendMode(blendTex: noise().a())\n"
            "noise().write(o0)\n"
            "render(o0)")
        self.assertEqual(out["status"], "compiled", out.get("stderr"))
        self.assertEqual([p["effect"] for p in out["passes"]], ["synth.noise", None])
        self.assertEqual(out["passes"][1]["inputs"], {"src": "node_0_out"})
        self.assertIsNotNone(out["passes"][0]["seed"])

    def test_two_distinct_uses_report_each_position_once(self):
        # The seen-S005 guard is keyed on the *position* of the nested call, not
        # on the effect: the recursive ``c()`` is reached from the use's own
        # ``blendTex`` argument (line 4) and from the saved ``c()`` inside the
        # let (line 3).  Each position is reported exactly once, so the pair is
        # {one on the use line, one on the let line} and never a duplicate.
        out = compile_bounded(
            "seed 7\n"
            "let c = blendMode(blendTex: c())\n"
            "noise().blendMode(blendTex: c()).c().write(o0)\n"
            "render(o0)")
        self.assertEqual(out["status"], "refused", out.get("stderr"))
        self.assertEqual(
            sorted((d["code"], d["identifier"], d["location"]["line"],
                    d["location"]["column"]) for d in out["diagnostics"]),
            [("S005", "blendMode", 3, 29), ("S005", "blendMode", 4, 29)])
        self.assertNotIn("passes", out)

    def test_nested_non_starter_argument_is_refused_once_at_the_saved_call(self):
        # The recursive argument sits one level deeper here (a ``blendMode``
        # used directly as the ``blendTex`` argument), so the offending nested
        # call is an inner non-starter rather than a chained saved call.  It is
        # still a single S005 at the saved ``c()`` position.
        self.assert_refused("seed 7\n"
                            "let c = blendMode(blendTex: blendMode(blendTex: c()))\n"
                            "noise().c().write(o0)\n"
                            "render(o0)")

    def test_chained_recursive_argument_with_earlier_capture_stays_legal(self):
        # The earlier ``let c = noise()`` is captured; only the later binding
        # that shadows it is recursive, and its argument restarts the chain.
        out = compile_bounded("seed 7\n" + CHAINED_EARLIER)
        self.assertEqual(out["status"], "compiled")
        self.assertEqual([p["effect"] for p in out["passes"]],
                         ["synth.noise", "synth.noise", "synth.noise",
                          "mixer.blendMode", None])
        self.assertEqual(out["passes"][3]["inputs"],
                         {"inputTex": "node_0_out", "tex": "node_2_out"})
        self.assertEqual(out["passes"][4]["inputs"], {"src": "node_3_out"})


if __name__ == "__main__":
    unittest.main()
