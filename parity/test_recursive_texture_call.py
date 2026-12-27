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


if __name__ == "__main__":
    unittest.main()
