#!/usr/bin/env python3
"""GAP-838 (#1211): let-cycle programs get S005 instead of a stack overflow.

The 2.x compiler resolves a saved call (``let``) by substituting the call into
the use site and expanding it again.  Three shapes close a loop through that
substitution:

1. self-cycle      ``let c = blendMode(blendTex: noise().c())`` used as ``.c()``
2. mutual cycle    ``let a = ... noise().b()`` / ``let b = ... noise().a()``
3. bare-alias cycle ``let a = noise().noise(); let c = a();
   let a = blendMode(blendTex: c)`` -- ``c`` holds the *earlier* ``a``, which
   is the drawn call the later ``a`` re-binds over

Each must terminate with a coded diagnostic, not with unbounded recursion
(the GAP-838 contract: a compiler stack overflow is a crash, an S005 is a
report).  Per ``reference/02-validator.md`` §5.4/§6.1(d) the refusal is the
non-starter-in-a-surface-argument rule: the substituted nested call has no
chain start once it is expanded inside the let that defines it, so
``processChain([node], null, {allowStarterless: true})`` rejects it as S005.

The port carries two guards for this: the starterless check (``validator.py``
"starterless_root and not is_starter") and the saved-expansion re-entry check
(``active_let_bindings``).  Checked by disabling each in a scratch copy: with
``active_let_bindings`` disabled the self and mutual cycles recursed and this
module failed 5 of 8 tests; with both guards disabled all three cycles
recursed and 6 tests failed.  (Disabling the starterless check alone changed
no outcome here -- re-entry already refuses all three.)  So the assertions are
not vacuous: they report ``recursion`` on a compiler that lost the guard.

Controls keep the rule positional rather than name-based: a let whose
recursive argument is never used still compiles (the expansion is never
reached), and binding the same name *before* the let captures a terminating
call.

Compilation runs in a fresh subprocess with a lowered recursion limit and a
time bound, so a resolver regression is reported as ``recursion``/``timeout``
rather than hanging the suite.
"""

import json
import subprocess
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Two header lines, so program lines start at 3.
SEARCH = "search synth, mixer\nseed 7\n"

SELF_CYCLE = ('let c = blendMode(blendTex: noise().c())\n'
              'noise().c().write(o0)\n'
              'render(o0)')

SELF_UNUSED = ('let c = blendMode(blendTex: noise().c())\n'
               'noise().write(o0)\n'
               'render(o0)')

MUTUAL_CYCLE = ('let a = blendMode(blendTex: noise().b())\n'
                'let b = blendMode(blendTex: noise().a())\n'
                'noise().a().write(o0)\n'
                'render(o0)')

MUTUAL_UNUSED = ('let a = blendMode(blendTex: noise().b())\n'
                 'let b = blendMode(blendTex: noise().a())\n'
                 'noise().write(o0)\n'
                 'render(o0)')

BARE_ALIAS_CYCLE = ('let a = noise().noise()\n'
                    'let c = a()\n'
                    'let a = blendMode(blendTex: c)\n'
                    'noise().a().write(o0)\n'
                    'render(o0)')

BARE_ALIAS_UNUSED = ('let a = noise().noise()\n'
                     'let c = a()\n'
                     'let a = blendMode(blendTex: c)\n'
                     'noise().write(o0)\n'
                     'render(o0)')

BARE_ALIAS_EARLIER = ('let a = noise()\n'
                      'let c = a()\n'
                      'let a = blendMode(blendTex: c)\n'
                      'noise().a().write(o0)\n'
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


def compile_bounded(body, header=SEARCH):
    """Compile ``header + body`` in a fresh, recursion- and time-bounded run."""
    try:
        result = subprocess.run(
            [sys.executable, "-c", CHILD, str(ROOT / "blender")],
            input=header + body,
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


class LetCycleTests(unittest.TestCase):
    def assert_s005(self, body, line, column):
        """Refused with exactly one S005 at the cycle-closing nested call."""
        out = compile_bounded(body)
        self.assertNotEqual(out["status"], "recursion",
                            "resolver recursed without a diagnostic")
        self.assertNotEqual(out["status"], "timeout",
                            "resolver did not finish inside the subprocess bound")
        self.assertNotEqual(out["status"], "crashed", out.get("stderr"))
        self.assertEqual(out["status"], "refused")
        self.assertNotIn("passes", out)
        self.assertEqual(
            [(d["code"], d["severity"], d["identifier"], d["message"],
              d["location"]) for d in out["diagnostics"]],
            [("S005", "error", "blendMode",
              "Illegal chain structure: 'blendMode'",
              {"line": line, "column": column})])

    # -- the three cycles --------------------------------------------------

    def test_self_cycle_is_refused_at_the_nested_call(self):
        # ``c()`` is the call being defined; expanding it inside its own let
        # leaves a non-starter surface argument with no chain start.
        self.assert_s005(SELF_CYCLE, 3, 37)

    def test_mutual_cycle_is_refused_when_the_cycle_closes(self):
        # ``a``'s argument calls ``b``, whose argument calls ``a`` again; the
        # cycle closes on the ``b`` inside ``a``'s definition, while ``a`` is
        # still being expanded.
        self.assert_s005(MUTUAL_CYCLE, 3, 37)

    def test_redeclared_bare_alias_cycle_is_refused_at_the_alias_call(self):
        # ``a()`` is the bare alias captured from the *earlier* ``a`` (a drawn
        # call).  Handing it to the rebinding ``a`` still closes the loop, so
        # the alias call is the position the refusal lands on.
        self.assert_s005(BARE_ALIAS_CYCLE, 4, 9)

    def test_all_three_cycles_refuse_rather_than_recurse(self):
        # The contract: every cycle shape ends in a coded diagnostic.  A
        # stack overflow, a timeout or a process crash fails here.
        for body in (SELF_CYCLE, MUTUAL_CYCLE, BARE_ALIAS_CYCLE):
            out = compile_bounded(body)
            self.assertEqual(
                out["status"], "refused",
                "expected S005 refusal, got %r" % (out.get("status"),))
            self.assertEqual([d["code"] for d in out["diagnostics"]], ["S005"])

    def test_refusal_does_not_depend_on_the_seed(self):
        for seed in ("seed 8\n", "seed 9\n"):
            for body in (SELF_CYCLE, MUTUAL_CYCLE, BARE_ALIAS_CYCLE):
                out = compile_bounded(body, "search synth, mixer\n" + seed)
                self.assertEqual(
                    out["status"], "refused",
                    "seed %s: expected refusal, got %r" % (seed.strip(),
                                                           out.get("status")))
                self.assertEqual([d["code"] for d in out["diagnostics"]],
                                 ["S005"])

    # -- controls ---------------------------------------------------------

    def test_unused_cycle_bindings_still_compile(self):
        # Only the *use* of the name expands the let; leaving it unused never
        # reaches the loop, so nothing is refused.
        for body in (SELF_UNUSED, MUTUAL_UNUSED, BARE_ALIAS_UNUSED):
            out = compile_bounded(body)
            self.assertEqual(out["status"], "compiled", out.get("diagnostics"))
            self.assertEqual([p["effect"] for p in out["passes"]],
                             ["synth.noise", None])
            self.assertEqual(out["passes"][0]["outputs"],
                             {"fragColor": "node_0_out"})
            self.assertEqual(out["passes"][1]["inputs"], {"src": "node_0_out"})

    def test_earlier_different_binding_compiles(self):
        # ``c`` captured ``a`` while ``a`` was a plain ``noise()``; the later
        # ``a`` blends that captured call, so the expansion terminates.
        out = compile_bounded(BARE_ALIAS_EARLIER)
        self.assertEqual(out["status"], "compiled", out.get("diagnostics"))
        self.assertEqual([p["effect"] for p in out["passes"]],
                         ["synth.noise", "synth.noise", "mixer.blendMode", None])
        self.assertEqual(out["passes"][2]["inputs"],
                         {"inputTex": "node_0_out", "tex": "node_1_out"})
        self.assertEqual(out["passes"][3]["inputs"], {"src": "node_2_out"})

    def test_use_of_the_name_is_what_triggers_the_refusal(self):
        # Same let, same seed; only ``.c()`` at the use site differs.
        self.assertEqual(compile_bounded(SELF_CYCLE)["status"], "refused")
        self.assertEqual(compile_bounded(SELF_UNUSED)["status"], "compiled")


if __name__ == "__main__":
    unittest.main()
