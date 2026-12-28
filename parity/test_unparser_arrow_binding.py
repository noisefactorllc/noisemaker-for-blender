#!/usr/bin/env python3
"""Arrow-function effect-binding round-trip coverage (Blender 2.x port).

Parity target: noisemaker 2.x commit 41e7449e, ``shaders/src/lang/unparser.js``,
where an effect-binding arrow function (``zoom: () => frame * 2``) could be
serialized as ``'[object Object]'`` instead of DSL source text.

API present in this port: there is no unparser module -- ``parser.py:907``
notes "only the unparser reads it, and this port has no unparser". The
arrow-function path that does exist is:

    lex/parse   -> {'type': 'Func', 'src': <arrow body text>}   (parser.py:1534)
    validator   -> {'fn': {'_func_src': <body>}}                (validator.py:2779)
    validator   -> diagnostic labels use the body text, never a bare object

``render`` below is a small DSL writer over the *parsed* AST, so the round
trip exercises real unparse-then-reparse without inventing a library API.
"""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import compile, lex, parse  # noqa: E402
from noisemaker_blender.runtime.func_expr import evaluate  # noqa: E402

HEAD = "search synth, filter\n"


def _render_expr(node):
    t = node.get("type")
    if t == "Func":
        return "() => %s" % node["src"]
    if t == "Number":
        return repr(node.get("value"))
    if t == "Boolean":
        return "true" if node.get("value") else "false"
    if t == "String":
        return json.dumps(node.get("value"))
    if t == "Ident":
        return node.get("name")
    raise AssertionError("renderer has no rule for %r" % (t,))


def _render_chain(chain):
    steps = []
    for stmt in chain:
        t = stmt.get("type")
        if t == "Write":
            steps.append("write(%s)" % stmt["surface"]["name"])
        elif t == "Use":
            steps.append("use(%s)" % stmt["target"]["name"])
        elif t == "Call":
            kwargs = ", ".join(
                "%s: %s" % (key, _render_expr(value))
                for key, value in (stmt.get("kwargs") or {}).items()
            )
            steps.append("%s(%s)" % (stmt["name"], kwargs))
        else:
            raise AssertionError("renderer has no rule for %r" % (t,))
    return ".".join(steps)


def render(program):
    """Write a parsed program back to DSL source (the unparse half)."""
    lines = ["search synth, filter"]
    for var in program.get("vars") or []:
        lines.append("let %s = %s" % (var["name"], _render_expr(var["expr"])))
    for part in program.get("parts") or []:
        lines.append("part %s {" % part["name"])
        for stmt in part["body"]:
            if stmt.get("type") == "VarAssign":
                lines.append("let %s = %s" % (stmt["name"], _render_expr(stmt["expr"])))
            elif "chain" in stmt:
                lines.append(_render_chain(stmt["chain"]))
            else:
                lines.append(_render_chain([stmt]))
        lines.append("}")
    for plan in program.get("plans") or []:
        text = _render_chain(plan["chain"])
        if text:
            lines.append(text)
    return "\n".join(lines) + "\n"


def _without_locs(node):
    """Drop authored source positions so rendering layout cannot matter."""
    if isinstance(node, dict):
        return {k: _without_locs(v) for k, v in node.items() if k != "loc"}
    if isinstance(node, list):
        return [_without_locs(value) for value in node]
    return node


def _diag_key(program):
    return [(d.get("code"), d.get("severity"), d.get("message"))
            for d in program["diagnostics"]]


def _func_sources(program):
    """Every ``{'fn': {'_func_src': ...}}`` wrapper in the compiled plans."""
    found = []

    def walk(node):
        if isinstance(node, dict):
            fn = node.get("fn")
            if isinstance(fn, dict) and "_func_src" in fn:
                found.append(node)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(program.get("plans"))
    return found


CASES = {
    "inline_arrow": "reactionDiffusion(zoom: () => frame * 2, seed: 1).write(o0)",
    "inline_arrow_ident": "let a = 2\nreactionDiffusion(zoom: () => a + 1, seed: 1).write(o0)",
    "inline_arrow_ternary": "reactionDiffusion(zoom: () => a ? 1 : 2, seed: 1).write(o0)",
    "inline_arrow_call": "reactionDiffusion(zoom: () => Math.min(1, 2), seed: 1).write(o0)",
    "let_bound_arrow": "let f = () => seed + 1\nreactionDiffusion(zoom: f, seed: 1).write(o0)",
    "let_body_arrow": "let f = () => (1 + 2) * 3\nreactionDiffusion(zoom: f, seed: 1).write(o0)",
    "chain_step_arrow": "noise(scaleX: () => 2, seed: 1).write(o0)",
    "part_let_arrow": "part fill { let z = () => 3\nnoise(scaleX: z) }\nuse(fill).write(o0)",
}


class ArrowBindingSerialization(unittest.TestCase):
    def compile_case(self, body):
        return compile(HEAD + body)

    def test_bindings_keep_arrow_source_never_object_object(self):
        for label, body in CASES.items():
            with self.subTest(case=label):
                program = self.compile_case(body)
                errors = [
                    d["code"]
                    for d in program["diagnostics"]
                    if d.get("severity") == "error"
                ]
                self.assertEqual(errors, [], "%s: unexpected errors" % label)
                sources = _func_sources(program)
                self.assertTrue(sources, "%s: no fn binding survived compile" % label)
                for wrapper in sources:
                    src = wrapper["fn"]["_func_src"]
                    self.assertIsInstance(src, str)
                    self.assertNotIn("[object Object]", src)
                    self.assertNotIn("{'type'", src)
                    self.assertEqual(src, src.strip())
                    self.assertNotEqual(src, "")

    def test_unparsed_dsl_reparses_to_identical_ast_and_diagnostics(self):
        for label, body in CASES.items():
            with self.subTest(case=label):
                ast = parse(lex(HEAD + body))
                program = self.compile_case(body)
                text = render(ast)
                self.assertNotIn("[object Object]", text)
                self.assertIn("=>", text)
                self.assertEqual(_without_locs(parse(lex(text))), _without_locs(ast))
                recompiled = compile(text)
                self.assertEqual(_diag_key(recompiled), _diag_key(program))
                self.assertEqual(_func_sources(recompiled), _func_sources(program))

    def test_arrow_body_verbatim_in_ast_and_still_evaluable(self):
        for src in ("3.5", "(1 + 2) * 3", "Math.min(1, 2)", "a ? 1 : 2", "foo(bar(1), 2)"):
            with self.subTest(src=src):
                ast = parse(lex(HEAD + "let f = () => %s\nnoise(scaleX: 1).write(o0)" % src))
                self.assertEqual(ast["vars"][0]["expr"], {"type": "Func", "src": src})
        recompiled = compile(render(parse(lex(HEAD + CASES["let_body_arrow"]))))
        wrapper = _func_sources(recompiled)[0]
        self.assertEqual(evaluate(wrapper["fn"]["_func_src"], {}), 9.0)

    def test_arrow_program_diagnostics_survive_round_trip(self):
        # A diagnostic-bearing program: the arrow binding must not turn the
        # message or the render into an object dump.
        body = "noise(scaleX: () => 2, seed: 1).bogus(radiusX: () => 3).write(o0)"
        program = self.compile_case(body)
        self.assertEqual([d["code"] for d in program["diagnostics"]], ["S001"])
        text = render(parse(lex(HEAD + body)))
        self.assertNotIn("[object Object]", text)
        self.assertEqual(_diag_key(compile(text)), _diag_key(program))

    def test_explicit_arrow_binding_round_trips_through_render(self):
        program = self.compile_case(CASES["inline_arrow"])
        zoom = program["plans"][0]["chain"][0]["args"]["zoom"]
        self.assertEqual(zoom["fn"]["_func_src"], "frame * 2")
        text = render(parse(lex(HEAD + CASES["inline_arrow"])))
        self.assertIn("zoom: () => frame * 2", text)
        again = compile(text)["plans"][0]["chain"][0]["args"]["zoom"]
        self.assertEqual(again["fn"], zoom["fn"])


if __name__ == "__main__":
    unittest.main()
