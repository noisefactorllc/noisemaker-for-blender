#!/usr/bin/env python3
"""Compiler parity tests for DSL compilation and graph generation."""

import json
import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "blender"))

from noisemaker_blender.compiler import (  # noqa: E402
    CompilationError,
    ExpansionError,
    compile,
    compile_graph,
    lex,
    parse,
    validate,
    expand,
)


def source_position(source, line, column):
    matches = [
        token for token in lex(source)
        if getattr(token, "position", {}).get("line") == line
        and getattr(token, "position", {}).get("column") == column
    ]
    assert len(matches) == 1, f"Expected 1 match for line {line}, col {column}, got {len(matches)}"
    pos = matches[0].position
    return {"start": pos["start"], "end": pos["end"]}


class PartAndDrawTests(unittest.TestCase):
    def result(self, body):
        return compile("search synth, filter\n" + body)

    def test_keyed_part_and_local_seed(self):
        source = 'seed 7\npart fill { noise(_id: "paint") }\nuse(fill, _id: "layer").write(o0)'
        node = self.result(source)["plans"][0]["chain"][0]
        self.assertEqual((node["keyName"], node["usePath"], node["args"]["seed"]),
                         ("paint", ["layer"], 95))
        self.assertEqual(node["inheritedSeeds"], {"seed": True})
        source = 'part fill { noise() }\nuse(fill, _seed: 3).write(o0)'
        self.assertEqual(self.result(source)["plans"][0]["chain"][0]["args"]["seed"], 2)

    def test_part_let_override_and_recursion(self):
        source = 'part fill { let a = 4\nnoise(scaleX: a) }\nuse(fill, a: 6).write(o0)'
        args = self.result(source)["plans"][0]["chain"][0]["args"]
        self.assertEqual(args["scaleX"], {"_varRef": "a", "value": 6})
        bad = self.result('seed 0\npart foo { .use(foo) }\nnoise().use(foo).write(o0)')
        self.assertEqual(bad["diagnostics"][0]["code"], "S012")
        self.assertIn("foo -> foo", bad["diagnostics"][0]["message"])

    def test_maybe_and_part_choice(self):
        off = self.result('maybe(0) {noise().write(o0)}\nnoise().write(o1)')["plans"]
        self.assertEqual(off[0]["then"], [])
        self.assertEqual(off[1]["chain"][0]["occurrence"], "noise_2")
        for chance, expected in [(0, ["synth.noise", "_write"]),
                                 (1, ["synth.noise", "filter.invert", "_write"])]:
            chain = self.result(f'noise().maybe({chance}) {{ .invert() }}.write(o0)')["plans"][0]["chain"]
            self.assertEqual([step["op"] for step in chain], expected)
        src = 'seed 42\npart foo { .invert() }\npart bar { .blur() }\nnoise().use(pick(foo, bar)).write(o0)'
        self.assertEqual(self.result(src)["plans"][0]["chain"][1]["op"], "filter.invert")

    def test_deferred_arithmetic_with_locationless_identifier(self):
        result = self.result('let q=3\nnoise(scaleX:q*rand()).write(o0)')
        step = result["plans"][0]["chain"][0]
        self.assertEqual(result["diagnostics"], [])
        self.assertEqual(step["args"]["scaleX"], 1.4970025420188904)
        binary = step["randomSources"]["scaleX"]
        self.assertNotIn("loc", binary)
        self.assertEqual(binary["left"]["_varRef"], "q")
        self.assertEqual(binary["right"]["loc"], {"line": 3, "col": 16})
        nested = self.result('let q=3\nnoise(scaleX:-(q*rand())).write(o0)')
        self.assertNotIn("location", nested["diagnostics"][0])
        self.assertEqual(nested["diagnostics"][0]["identifier"], "-1.616221010684967")
        opposite = self.result('let q=3\nnoise(scaleX:rand()*q).write(o0)')
        source = opposite["plans"][0]["chain"][0]["randomSources"]["scaleX"]
        self.assertEqual(source["loc"], {"line": 3, "col": 14})
        with self.assertRaisesRegex(SyntaxError, "Expected number"):
            self.result('let q=3\nnoise(scaleX:-q).write(o0)')

    def test_color_identifiers(self):
        missing = self.result('solid(color:x).write(o0)')
        self.assertEqual(missing["diagnostics"], [{
            "code": "S003", "severity": "error", "identifier": "x",
            "message": "Variable used before assignment: 'x'",
        }])
        self.assertEqual(self.result('solid(time).write(o0)')["diagnostics"][0]["code"], "S002")
        self.assertEqual(self.result('let x=#fff\nsolid(x).write(o0)')["diagnostics"], [])

    def test_drawn_color_components(self):
        for expr, expected in (("vec3(rand(),0,0)", [0.529551088809967, 0, 0]),
                               ("vec4(0,rand(),0,1)", [0, 0.7513147592544556, 0, 1]),
                               ("[rand(),0,0]", [0.529551088809967, 0, 0])):
            with self.subTest(expr=expr):
                result = self.result(f'solid(color:{expr}).write(o0)')
                self.assertEqual(result["diagnostics"], [])
                step = result["plans"][0]["chain"][0]
                self.assertEqual(step["args"]["color"], expected)
                self.assertIn("color", step["randomSources"])
        for expr in ("vec3(rand(),1/0,0)", "[rand(),1/0,0]", "vec4(rand(),1/0,0,1)"):
            with self.subTest(expr=expr):
                result = self.result(f'solid(color:{expr}).write(o0)')
                step = result["plans"][0]["chain"][0]
                self.assertEqual(step["args"]["color"], [0.5, 0.5, 0.5])
                self.assertNotIn("argSources", step)
                self.assertIn("requires a finite number", result["diagnostics"][0]["message"])

    def test_random_argument_contexts(self):
        held = self.result("let y=blendMode(blendTex:noise().maybe(rand()) { .blur() })\nnoise().write(o0)")
        self.assertEqual(held["diagnostics"], [])
        draw = self.result('let x=noise(scaleX:rand())\nnoise().write(o0)')
        self.assertEqual(draw["diagnostics"][0]["code"], "S013")
        selected = self.result("media(imageSize:pick(x,y)).write(o0)")
        self.assertEqual(selected["diagnostics"][0]["code"], "S003")
        invalid = self.result("media(imageSize:vec2(rand(),1/0)).write(o0)")
        self.assertEqual(invalid["diagnostics"][0]["code"], "S002")
        self.assertEqual(invalid["plans"][0]["chain"][0]["args"]["imageSize"], [1024, 1024])
        volume = self.result("read3d(pick(o1,o2)).write(o0)")
        self.assertEqual(volume["diagnostics"][0]["message"], "Unknown effect: 'undefined'")

    def test_random_surface_read(self):
        result = self.result("read(pick(o1,o2)).write(o0)")
        self.assertEqual([d["code"] for d in result["diagnostics"]], ["S013", "S005"])
        self.assertEqual(result["diagnostics"][0]["message"], "A random call cannot choose a surface: '[Read]'")
        inline = self.result("noise().read(pick(o1,o2)).write(o0)")
        self.assertEqual(inline["diagnostics"][0]["code"], "S001")

    def test_random_nonfinite_scalar_and_color_identifier(self):
        result = self.result("noise(scaleX:pick(1/0,1/0)).write(o0)")
        self.assertEqual(result["plans"][0]["chain"][0]["args"]["scaleX"], 75)
        self.assertIn("got Infinity, requires a finite number", result["diagnostics"][0]["message"])
        result = self.result("let q=randInt(16777216,16777219)\nnoise(octaves:q).write(o0)")
        self.assertEqual(result["diagnostics"][0]["code"], "S016")
        self.assertEqual(result["plans"][0]["chain"][0]["args"]["octaves"], 2)
        result = self.result("solid(color:vec3(pick(#fff,#fff),0,1)).write(o0)")
        self.assertEqual(result["diagnostics"][0]["identifier"], "1,1,1,1")

    def test_nonfinite_integer_draw_diagnostics(self):
        for expr, detail in (("rand()/0", "division by zero"),
                             ("randInt(1,2)*(1/0)", "produced a non-finite number"),
                             ("1/0", "requires a finite number (got Infinity)"),
                             ("randInt(16777217,16777217)", "within |value| < 16777216 (got 16777217)")):
            with self.subTest(expr=expr):
                result = self.result(f"noise(octaves:{expr}).write(o0)")
                self.assertEqual(result["diagnostics"][0]["code"], "S016")
                self.assertIn(detail, result["diagnostics"][0]["message"])
        invalid = self.result("noise(octaves:randInt(1/0,2)).write(o0)")["diagnostics"][0]
        self.assertEqual(invalid["code"], "S012")
        self.assertIn("got min Infinity", invalid["message"])
        self.assertEqual(self.result("noise(scaleX:rand()/0).write(o0)")["diagnostics"][0]["code"], "S012")

    def test_random_let_sources_preserve_written_expression(self):
        result = self.result("let r=randColor()\nlet q=r\nsolid(q).write(o0)")
        step = result["plans"][0]["chain"][0]
        self.assertEqual(step["randomSources"]["color"], {"type": "Ident", "name": "q"})
        result = self.result("let r=rand()\nsolid(color:vec3(r,0,1)).write(o0)")
        step = result["plans"][0]["chain"][0]
        self.assertEqual(step["randomSources"]["color"], step["rawKwargs"]["color"])
        result = self.result("let b=chance(.5)\nlet r=rand()\nnoise(ridges:b,scaleX:r).write(o0)")
        step = result["plans"][0]["chain"][0]
        self.assertEqual(step["randomSources"], {"ridges": {"type": "Ident", "name": "b"}})

    def test_random_let_scope(self):
        for inner in ('part p {let r=#000\nsolid(color:r)}\nuse(p).write(o0)',
                      'if(true){let r=#000\nsolid(color:r).write(o0)}'):
            with self.subTest(inner=inner):
                result = self.result(f'let r=randColor()\n{inner}\nsolid(color:r).write(o1)')
                first, last = result["plans"]
                local = first["then"][-1] if "then" in first else first
                self.assertNotIn("randomSources", local["chain"][0])
                self.assertEqual(last["chain"][0]["randomSources"]["color"]["name"], "r")
        for value in ("randColor()", "r"):
            with self.subTest(value=value):
                result = self.result('let r=randColor()\npart p {let x=#000\nsolid(color:x)}\n'
                                     f'use(p,x:{value}).write(o0)')
                self.assertEqual(result["plans"][0]["chain"][0]["randomSources"]["color"]["name"], "x")

    def test_keyed_draw_values_and_bounds(self):
        src = 'seed 12\nnoise(scaleX: 2 + rand() * 3, scaleY: randInt(2, 90), ridges: chance(.3)).write(o0)'
        args = self.result(src)["plans"][0]["chain"][0]["args"]
        self.assertEqual((args["scaleX"], args["scaleY"], args["ridges"], args["seed"]),
                         (2.4499824047088623, 21, False, 24))
        src = 'solid(color: randColor()).write(o0)'
        self.assertEqual(self.result(src)["plans"][0]["chain"][0]["args"]["color"],
                         [7 / 255, 28 / 255, 12 / 255, 1])
        src = 'noise(colorMode: pick(choices(noise, colorMode))).write(o0)'
        self.assertEqual(self.result(src)["plans"][0]["chain"][0]["args"]["colorMode"], 4)
        for expr in ("rand(1)", "randInt(1.5, 2)"):
            self.assertEqual(self.result(f'noise(scaleX: {expr}).write(o0)')["diagnostics"][0]["code"], "S012")


class LightingHeightTextureTests(unittest.TestCase):
    """BL2-HEIGHT-TEST: filter.lighting's renamed heightTex input must sample
    the surface it names (read(o1)) rather than the chain input. Upstream
    5ee58153 confirmed the compiler accepts the renamed field; this pins the
    emitted sampler reference outside the particle cases."""

    def test_lighting_height_tex_sampler_reads_named_surface(self):
        result = compile(
            "search synth, filter\n"
            "noise().write(o1)\n"
            "noise().lighting(heightTex: read(o1)).write(o0)\n"
            "render(o0)"
        )
        self.assertEqual(result.get("diagnostics"), [])
        node = result["plans"][1]["chain"][1]
        self.assertEqual(node["op"], "filter.lighting")
        self.assertEqual(node["args"]["heightTex"], {"kind": "output", "name": "o1"})
        graph = compile_graph(
            "search synth, filter\n"
            "noise().write(o1)\n"
            "noise().lighting(heightTex: read(o1)).write(o0)\n"
            "render(o0)"
        )
        lighting = next(p for p in graph["passes"] if p.get("effectKey") == "filter.lighting")
        # The DSL field is heightTex; the shader input keeps its canonical
        # name heightMap and must bind the named surface, not inputTex.
        self.assertEqual(lighting["inputs"]["heightMap"], "global_o1")
        self.assertEqual(lighting["inputs"]["inputTex"], "node_2_out")
        self.assertNotEqual(lighting["inputs"]["heightMap"], lighting["inputs"]["inputTex"])

    def test_lighting_canonical_height_tex_wins_over_deprecated_height_map(self):
        """BL2-HEIGHT-TEST: passing the deprecated heightMap together with the
        canonical heightTex must not let the alias through. heightTex wins in
        either argument order, the deprecated name leaves only a diagnostic,
        and the lighting pass binds the same sampler as the heightTex-only
        reference (read(o2), not the alias's read(o1))."""
        reference = compile(
            "search synth, filter\n"
            "noise().write(o1)\n"
            "noise().write(o2)\n"
            "noise().lighting(heightTex: read(o2)).write(o0)\n"
            "render(o0)"
        )
        self.assertEqual(reference.get("diagnostics"), [])
        ref_graph = compile_graph(
            "search synth, filter\n"
            "noise().write(o1)\n"
            "noise().write(o2)\n"
            "noise().lighting(heightTex: read(o2)).write(o0)\n"
            "render(o0)"
        )
        ref_lighting = next(p for p in ref_graph["passes"] if p.get("effectKey") == "filter.lighting")
        self.assertEqual(ref_lighting["inputs"]["heightMap"], "global_o2")

        orders = (
            ("heightMap first", "heightMap: read(o1), heightTex: read(o2)"),
            ("heightTex first", "heightTex: read(o2), heightMap: read(o1)"),
        )
        for label, args in orders:
            with self.subTest(order=label):
                source = (
                    "search synth, filter\n"
                    "noise().write(o1)\n"
                    "noise().write(o2)\n"
                    f"noise().lighting({args}).write(o0)\n"
                    "render(o0)"
                )
                result = compile(source)
                node = next(
                    n
                    for plan in result["plans"]
                    for n in plan["chain"]
                    if n["op"] == "filter.lighting"
                )
                self.assertEqual(node["args"]["heightTex"], {"kind": "output", "name": "o2"})
                self.assertNotIn("heightMap", node["args"])
                diagnostics = result.get("diagnostics", [])
                self.assertEqual(len(diagnostics), 1, diagnostics)
                self.assertEqual(diagnostics[0]["code"], "S007")
                self.assertIn("heightMap", diagnostics[0]["message"])
                graph = compile_graph(source)
                lighting = next(
                    p for p in graph["passes"] if p.get("effectKey") == "filter.lighting"
                )
                self.assertEqual(lighting["inputs"]["heightMap"], ref_lighting["inputs"]["heightMap"])
                self.assertNotEqual(lighting["inputs"]["heightMap"], "global_o1")


class ChoiceNameShadowingTests(unittest.TestCase):
    """A parameter's own choice names win over the DSL's state values
    (upstream 29e76468, test_reserved_choice_names.mjs). The unparser writes
    choices by bare name, so `geometry: seed` and `channel: a` must compile
    back to the choice, not to the `seed` / `a` state value."""

    def test_inline_choice_named_seed_selects_the_choice(self):
        result = compile("search synth\nsacredGeometry(geometry: seed).write(o0)\nrender(o0)")
        self.assertEqual(result.get("diagnostics"), [])
        args = result["plans"][0]["chain"][0]["args"]
        self.assertEqual(args["geometry"], 4)

    def test_enum_member_named_a_selects_the_member(self):
        result = compile("search synth, filter\nsacredGeometry().channel(channel: a).write(o0)\nrender(o0)")
        self.assertEqual(result.get("diagnostics"), [])
        args = result["plans"][0]["chain"][1]["args"]
        self.assertEqual(args["channel"], 3)

    def test_state_value_still_binds_a_parameter_with_no_such_choice(self):
        result = compile("search synth\nsacredGeometry(scale: seed).write(o0)\nrender(o0)")
        self.assertEqual(result.get("diagnostics"), [])
        value = result["plans"][0]["chain"][0]["args"]["scale"]
        self.assertIsInstance(value, dict)
        self.assertEqual(value.get("fn"), {"_state": "seed"})

    def test_member_enum_parameter_state_shadowing_is_broken_by_own_enum_member(self):
        # member-typed parameters: an Ident that names the param's own enum
        # member resolves as that member even where it shadows a state value.
        result = compile("search synth, filter\nsacredGeometry().channel(channel: a).write(o0)\nrender(o0)")
        self.assertEqual(result["plans"][0]["chain"][1]["args"]["channel"], 3)


class VecComponentCallTests(unittest.TestCase):
    """Vector constructors keep their written components when the arity is valid."""

    def test_vec2_on_vec2_parameter_sets_the_components(self):
        result = compile("search synth\nmedia(imageSize: vec2(640, 480)).write(o0)\nrender(o0)")
        self.assertEqual(result.get("diagnostics"), [])
        args = result["plans"][0]["chain"][0]["args"]
        self.assertEqual(args["imageSize"], [640, 480])

    def test_vec2_on_vec2_parameter_rejects_non_numbers(self):
        result = compile("search synth\nmedia(imageSize: vec2(a, 480)).write(o0)\nrender(o0)")
        self.assertEqual([d["code"] for d in result.get("diagnostics") or []], ["S002"])
        args = result["plans"][0]["chain"][0]["args"]
        self.assertEqual(args["imageSize"], [0, 480])

    def test_wrong_component_count_takes_the_default_branch(self):
        result = compile("search synth\nmedia(imageSize: vec2(640, 480, 16)).write(o0)\nrender(o0)")
        self.assertEqual([d["code"] for d in result.get("diagnostics") or []], ["S002"])
        args = result["plans"][0]["chain"][0]["args"]
        self.assertEqual(args["imageSize"], [1024, 1024])

    def test_vec4_on_a_color_parameter_keeps_alpha(self):
        result = compile("search synth\nremap(bgColor: vec4(0.2, 0.4, 0.6, 1.0)).write(o0)\nrender(o0)")
        self.assertEqual(result["diagnostics"], [])
        self.assertEqual(result["plans"][0]["chain"][0]["args"]["bgColor"], [0.2, 0.4, 0.6, 1])

    def test_wrong_color_component_count_uses_the_default(self):
        result = compile("search synth\nremap(bgColor: vec4(0.2, 0.4, 0.6)).write(o0)\nrender(o0)")
        self.assertEqual([d["code"] for d in result.get("diagnostics") or []], ["S002"])
        args = result["plans"][0]["chain"][0]["args"]
        self.assertEqual(args["bgColor"], [0, 0, 0])


class StatementOrderTests(unittest.TestCase):
    """Upstream 9cc041d0 (GAP-011): lets are declared in statement order. A
    chain sees only the lets written before it, and the latest assignment of
    a name wins. Lets in that set may still refer to each other in any order.
    A chain that reads a variable before any let assigns it gets S003
    "Variable used before assignment" at the identifier."""

    def test_a_chain_sees_the_lets_written_before_it(self):
        result = compile(
            "search synth\n"
            "let a = 25\n"
            "noise(scaleX: a).write(o0)\n"
            "let b = 75\n"
            "noise(scaleX: b).write(o1)\n"
            "render(o0)"
        )
        self.assertEqual(result.get("diagnostics"), [])
        self.assertEqual(
            result["plans"][0]["chain"][0]["args"]["scaleX"],
            {"_varRef": "a", "value": 25},
        )
        self.assertEqual(
            result["plans"][1]["chain"][0]["args"]["scaleX"],
            {"_varRef": "b", "value": 75},
        )

    def test_a_second_let_of_a_name_changes_only_later_chains(self):
        result = compile(
            "search synth\n"
            "let a = 25\n"
            "noise(scaleX: a).write(o0)\n"
            "let a = 75\n"
            "noise(scaleX: a).write(o1)\n"
            "render(o0)"
        )
        self.assertEqual(result.get("diagnostics"), [])
        self.assertEqual(
            result["plans"][0]["chain"][0]["args"]["scaleX"]["value"], 25)
        self.assertEqual(
            result["plans"][1]["chain"][0]["args"]["scaleX"]["value"], 75)

    def test_a_chain_reading_a_later_let_gets_s003_at_the_identifier(self):
        result = compile(
            "search synth\n"
            "noise(speed: bassReact).write(o0)\n"
            "let bassReact = audio(band: 0, min: 0.9, max: 6.6)\n"
            "render(o0)"
        )
        s003 = [d for d in result.get("diagnostics") or [] if d["code"] == "S003"]
        self.assertEqual(len(s003), 1)
        self.assertEqual(s003[0].get("identifier"), "bassReact")
        self.assertEqual(s003[0].get("location"), {"line": 2, "column": 14})

    def test_lets_that_refer_to_later_lets_still_compile(self):
        # The shipped example programs declare an osc() let whose speed reads
        # an audio() let that comes after it. Lets up to the current statement
        # are declared together, so that forward reference still resolves.
        result = compile(
            "search synth, mixer\n"
            "let osc1 = osc(type: oscKind.sawInv, speed: bassReact)\n"
            "let bassReact = audio(band: 0, min: 0.9, max: 6.6)\n"
            "noise(speed: osc1).write(o0)\n"
            "render(o0)"
        )
        self.assertEqual(result.get("diagnostics"), [])
        speed = result["plans"][0]["chain"][0]["args"]["speed"]
        self.assertEqual(speed.get("type"), "Oscillator")
        self.assertEqual(speed["speed"].get("type"), "Audio")


class BlockStatementTests(unittest.TestCase):
    """Upstream 4d05e186 / 660e2680 (GAP-010): a let inside an if block
    compiles and applies to the rest of that block only, and comment lines
    inside a block parse, attaching to the next statement."""

    def test_a_let_inside_an_if_block_compiles(self):
        result = compile(
            "search synth\n"
            "let x = 25\n"
            "if (1) {\n"
            "  let x = 50\n"
            "  noise(scaleX: x).write(o0)\n"
            "}\n"
            "noise(scaleX: x).write(o1)\n"
            "render(o0)"
        )
        self.assertEqual(result.get("diagnostics"), [])
        branch = result["plans"][0]
        self.assertEqual(branch["type"], "Branch")
        inner = branch["then"][0]
        self.assertEqual(inner["type"], "VarAssign")
        self.assertEqual(inner["name"], "x")
        self.assertEqual(
            branch["then"][1]["chain"][0]["args"]["scaleX"],
            {"_varRef": "x", "value": 50},
        )
        # The block-scoped let does not leak past the closing brace.
        self.assertEqual(
            result["plans"][1]["chain"][0]["args"]["scaleX"],
            {"_varRef": "x", "value": 25},
        )

    def test_comment_lines_inside_an_if_block_parse(self):
        ast = parse(lex(
            "search synth\n"
            "if (1) {\n"
            "  // leading\n"
            "  noise().write(o0)\n"
            "}\n"
            "render(o0)"
        ))
        branch = ast["plans"][0]
        self.assertEqual(branch["then"][0].get("leadingComments"), ["// leading"])


class ControlFlowExpansionTests(unittest.TestCase):
    """Upstream 79c7f089 (GAP-010): expand() reports each control-flow plan
    ("The runtime does not yet execute control flow ('<keyword>')") instead of
    throwing a raw TypeError, so compileGraph() rejects with the documented
    ERR_EXPANSION_FAILED shape."""

    def test_expand_reports_control_flow_keywords(self):
        cases = [
            ("if (1) { }", "if"),
            ("break", "break"),
            ("continue", "continue"),
            ("return", "return"),
        ]
        for stmt_src, keyword in cases:
            with self.subTest(stmt=stmt_src):
                src = "search synth\nnoise().write(o0)\n%s\nrender(o0)" % stmt_src
                result = validate(parse(lex(src)))
                expanded = expand(result)
                messages = [e["message"] for e in expanded.get("errors") or []]
                self.assertIn(
                    "The runtime does not yet execute control flow ('%s')" % keyword,
                    messages,
                )

    def test_compile_graph_rejects_control_flow(self):
        with self.assertRaises(ExpansionError) as ctx:
            compile_graph("search synth\nnoise().write(o0)\nbreak\nrender(o0)")
        self.assertEqual(ctx.exception.code, "ERR_EXPANSION_FAILED")


class UniformAliasExpansionTests(unittest.TestCase):
    """The expander records a renamed pass-level uniform mapping on the pass
    (upstream bd773801, runtime/uniform-aliases.js) so runtime parameter
    updates can reach the shader uniform (pointsEmit's
    ``uniforms: { layoutMode: "layout" }``)."""

    def test_expander_records_the_renamed_uniform_on_the_pass(self):
        graph = expand(compile(
            "search points, synth, render\nnoise().pointsEmit().pointsRender().write(o0)\nrender(o0)"
        ))
        init = next(
            p for p in graph["passes"]
            if p.get("effectKey") == "render.pointsEmit" and "layoutMode" in p["uniforms"]
        )
        self.assertEqual(init["uniformAliases"], {"layoutMode": "layout"})
        self.assertEqual(init["uniforms"]["layoutMode"], 0)

    def test_passes_without_renamed_mappings_carry_no_uniform_aliases(self):
        graph = expand(compile(
            "search points, synth, render\nnoise().pointsEmit().pointsRender().write(o0)\nrender(o0)"
        ))
        for p in graph["passes"]:
            if p.get("effectKey") == "render.pointsRender":
                self.assertNotIn("uniformAliases", p)
            if p.get("id") == "node_1_pass_1":
                # pointsEmit's second pass has no pass-level uniforms mapping.
                self.assertNotIn("uniformAliases", p)


class CompilerTests(unittest.TestCase):
    def test_seeded_element_identities(self):
        source = "search synth\nseed 12\nlet n = noise()\nn().write(o0)\nnoise().write(o1)"
        result = compile(source)
        first, second = (plan["chain"][0] for plan in result["plans"])
        self.assertEqual(first["args"]["seed"], 47)
        self.assertNotIn("occurrence", first)
        self.assertEqual(second["occurrence"], "noise_2")
        self.assertEqual(second["args"]["seed"], 16)
        self.assertTrue(result["draws"])
        self.assertEqual(second["inheritedSeeds"], {"seed": True})

    def test_seeded_surface_args_on_compiled_blend_graph(self):
        dsl = (
            "search synth, mixer\n"
            "seed 7\n"
            "let c = blendMode(blendTex: noise())\n"
            "noise().c().c().noise().write(o0)"
        )
        graph = compile_graph(dsl)
        seeds = [
            p["uniforms"]["seed"] for p in graph["passes"]
            if p.get("effectKey") == "synth.noise"
        ]
        self.assertEqual(seeds, [22, 60, 60, 61])

    def test_call_seed_and_parameter_draws(self):
        cases = [
            ("seed 12\nnoise()", "seed", 24),
            ("seed 12\nnoise(seed: 7)", "seed", 7),
            ("noise(_seed: 5)", "seed", 61),
            ("noise(scaleX: rand(2, 5))", "scaleX", 4.609916865825653),
        ]
        for source, name, expected in cases:
            result = compile("search synth\n" + source + ".write(o0)")
            self.assertEqual(result["diagnostics"], [])
            step = result["plans"][0]["chain"][0]
            self.assertEqual(step["args"][name], expected)
            self.assertTrue(result["draws"])
            if "rand(" in source:
                self.assertEqual(step["randomSources"][name]["fn"], "rand")
            if "seed: 7" in source:
                self.assertEqual(step["authoredSeeds"], ["seed"])

    def test_read_and_write_element_ids(self):
        for chain in ('read(tex: o0, _id: "a").write(o1, _id: "b")',
                      'read3d(tex3d: vol0, geo: geo0, _id: "a").write3d(vol1, geo1, _id: "b")'):
            result = compile("search synth\n" + chain)
            self.assertEqual(result["diagnostics"], [])
            self.assertEqual([s["args"]["_id"] for s in result["plans"][0]["chain"]], ["a", "b"])
        duplicate = compile('search synth\nnoise(_id: "foo").write(o1, _id: "foo")')
        self.assertEqual(duplicate["diagnostics"][0]["code"], "S010")
        self.assertTrue(duplicate["plans"][0]["chain"][-1]["idDuplicate"])
        invalid = compile('search synth\nnoise().write(o0, _id: 22)')
        self.assertEqual(invalid["diagnostics"][0]["code"], "S001")
        self.assertEqual(invalid["diagnostics"][0]["location"], {"line": 2, "column": 24})

    def test_duplicate_id_and_reserved_occurrence(self):
        for second, code, key in [('noise(_id: "noise_2")', "S010", "noise_2'"),
                                  ('noise()', "S014", "noise_2'")]:
            result = compile('search synth\nnoise(_id: "noise_2").write(o0)\n' + second + '.write(o1)')
            self.assertIn(code, [d["code"] for d in result["diagnostics"]])
            step = result["plans"][1]["chain"][0]
            self.assertEqual(step["keyName"], key)
            self.assertEqual(bool(step.get("idDuplicate")), code == "S010")

    def test_boundary_directives(self):
        source = "search synth\nseed 4294967295; gamut p3; migration 9\nnoise().write(o0)"
        ast = parse(lex(source))
        result = compile(source)
        for name, value in (("seed", 4294967295), ("gamut", "p3"), ("migration", 9)):
            self.assertEqual(ast[name]["value"], value)
            self.assertEqual(ast[name]["loc"]["line"], 2)
            self.assertEqual(result[name], value)
        self.assertEqual(compile("search synth\nseed 0\nnoise().write(o0)")["seed"], 0)
        self.assertNotIn("seed", compile("search synth\nnoise().write(o0)"))

    def test_invalid_boundary_directives(self):
        for code, directive, bad in (("P011", "seed 1", ["seed -1", "seed 4294967296", "seed 1.5"]),
                                     ("P012", "gamut p3", ["gamut srgb", "gamut 2"]),
                                     ("P013", "migration 9", ["migration 0", "migration 4294967296"])):
            for source in [directive + "\nsearch synth",
                           "search synth\nnoise().write(o0)\n" + directive,
                           "search synth\n" + directive + "; " + directive,
                           *["search synth\n" + value for value in bad]]:
                with self.subTest(source=source), self.assertRaises(SyntaxError) as ctx:
                    parse(lex(source))
                self.assertEqual(ctx.exception.diagnostic["code"], code)

    def test_use_mixed_form_does_not_enable_other_mixed_calls(self):
        # Mixed positional + keyword arguments bind for every call, not only
        # use(): the keyword fills its own parameter and each remaining
        # positional fills the next still-unbound slot in spec order.
        use = parse(lex('search synth\nuse(layer, _id: "a").write(o0)'))
        self.assertEqual(use["plans"][0]["chain"][0]["type"], "Use")
        read = parse(lex('search synth\nread(o1, _id: "a").write(o0)'))
        self.assertEqual(read["plans"][0]["chain"][0]["type"], "Read")
        self.assertEqual(read["plans"][0]["chain"][0]["_id"]["value"], "a")
        # use() still takes exactly one part; a second positional stays invalid.
        with self.assertRaises(SyntaxError) as ctx:
            parse(lex("search synth\nnoise().use(o0, o1)"))
        self.assertEqual(ctx.exception.diagnostic["code"], "P007")

    def test_chained_variable_alias_syntax(self):
        dsl = (
            "search synth, filter\n"
            "let eff = rotate(1, 0.1)\n"
            "noise().eff().write(o0)\n"
            "render(o0)"
        )
        result = compile(dsl)
        self.assertEqual(result.get("diagnostics", []), [])
        self.assertIn("plans", result)
        plan = result["plans"][0]
        self.assertEqual(len(plan["chain"]), 3)
        self.assertEqual(plan["chain"][0]["op"], "synth.noise")
        self.assertEqual(plan["chain"][1]["op"], "filter.rotate")
        self.assertEqual(plan["chain"][2]["op"], "_write")

    def test_multiple_chained_variable_aliases(self):
        dsl = (
            "search synth, filter\n"
            "let gen = noise(scaleX: 50)\n"
            "let eff = rotate(1, 0.1)\n"
            "gen().eff().write(o0)\n"
            "render(o0)"
        )
        result = compile(dsl)
        self.assertEqual(result.get("diagnostics", []), [])
        self.assertIn("plans", result)
        plan = result["plans"][0]
        self.assertEqual(len(plan["chain"]), 3)
        self.assertEqual(plan["chain"][0]["op"], "synth.noise")
        self.assertEqual(plan["chain"][1]["op"], "filter.rotate")
        self.assertEqual(plan["chain"][2]["op"], "_write")

    def test_chained_variable_compiles_valid_graph_with_terminal_write(self):
        dsl = (
            "search synth, filter\n"
            "let eff = rotate(1, 0.1)\n"
            "noise().eff().write(o0)\n"
            "render(o0)"
        )
        graph = compile_graph(dsl)
        self.assertEqual(graph["renderSurface"], "o0")
        self.assertEqual(len(graph["passes"]), 3)
        pass_ids = [p["id"] for p in graph["passes"]]
        self.assertEqual(pass_ids, ["node_0_pass_0", "node_1_pass_0", "node_2_write_blit"])

        self.assertIn("blit", graph["programs"])
        for prog_id, program in graph["programs"].items():
            self.assertIn("uniformLayout", program, f"Program {prog_id} missing uniformLayout")
            self.assertIn("defines", program, f"Program {prog_id} missing defines")

        self.assertEqual(graph["passes"][0]["defines"], {"COLOR_MODE": 1, "LOOP_OFFSET": 300, "NOISE_TYPE": 10})
        self.assertEqual(graph["passes"][1]["uniforms"]["rotation"], 1)
        self.assertEqual(graph["passes"][1]["inputs"]["inputTex"], "node_0_out")
        self.assertEqual(graph["passes"][2]["inputs"]["src"], "node_1_out")
        self.assertEqual(graph["passes"][2]["outputs"]["color"], "global_o0")

    def test_compilation_failure_raises_compilation_error(self):
        with self.assertRaises(CompilationError) as ctx:
            compile_graph("search synth\nunknown_effect().write(o0)\nrender(o0)")
        self.assertEqual(ctx.exception.code, "ERR_COMPILATION_FAILED")
        self.assertTrue(any(d.get("code") == "S001" for d in ctx.exception.diagnostics))

    def test_compiler_rejects_output_surfaces_outside_o0_to_o7(self):
        cases = [
            ("render target", "search synth\nnoise().write(o0)\nrender(o8)", "o8"),
            ("read source", "search synth\nread(o99).write(o0)\nrender(o0)", "o99"),
            ("write target", "search synth\nnoise().write(o10)\nrender(o0)", "o10"),
        ]
        for name, dsl, ref in cases:
            with self.subTest(name=name):
                with self.assertRaises(SyntaxError) as ctx:
                    compile(dsl)
                self.assertIn(
                    f"Output surface reference '{ref}' is out of range; expected o0-o7",
                    str(ctx.exception),
                )

    def test_compiler_preserves_o0_and_o7_boundary_behavior(self):
        dsl = "search synth\nread(o0).write(o7)\nrender(o7)"
        result = compile(dsl)
        self.assertEqual(
            result["plans"][0]["chain"][0]["args"]["tex"],
            {"kind": "output", "name": "o0"},
        )
        self.assertEqual(result["plans"][0]["write"], {"kind": "output", "name": "o7"})
        self.assertEqual(result["render"], "o7")

    def test_output_shaped_member_segments_and_other_reference_families(self):
        dsl = (
            "search synth\n"
            "let low = foo.o0\n"
            "let high = foo.o7\n"
            "let extended = foo.o8\n"
            "let many = foo.o99\n"
            "let source = s99\n"
            "let vol = vol99\n"
            "let geo = geo99\n"
            "let xyz = xyz99\n"
            "let vel = vel99\n"
            "let rgba = rgba99\n"
            "let mesh = mesh99\n"
        )
        result = compile(dsl)
        vars_ = [
            v["expr"].get("path") or v["expr"].get("name")
            for v in result.get("vars", [])
        ]
        self.assertEqual(
            vars_,
            [
                ["foo", "o0"],
                ["foo", "o7"],
                ["foo", "o8"],
                ["foo", "o99"],
                "s99",
                "vol99",
                "geo99",
                "xyz99",
                "vel99",
                "rgba99",
                "mesh99",
            ],
        )

    def test_compile_preserves_exact_read_and_write_diagnostic_columns(self):
        result = compile("search synth\n  read(123).write(o0)")
        self.assertEqual(
            [(d["code"], d.get("location")) for d in result["diagnostics"]],
            [
                ("S001", {"line": 2, "column": 3}),
                ("S005", {"line": 2, "column": 13}),
            ],
        )

    def test_compile_locates_inline_read_after_blank_lines_and_indentation(self):
        result = compile("search synth\n\n    noise().read(o0).write(o1)")
        self.assertEqual(len(result["diagnostics"]), 1)
        self.assertEqual(
            result["diagnostics"][0],
            {
                "code": "S001",
                "message": "read() is a starter node and cannot be chained inline. Use standalone read() to start a new chain.: '[Read]'",
                "severity": "error",
                "location": {"line": 3, "column": 13},
                "identifier": "[Read]",
            },
        )

    def test_compile_reports_crlf_and_tab_columns_like_equivalent_lf_source(self):
        # S001/S005 columns are character offsets on the line, so a CRLF edit
        # and a tab indent must shift exactly as the equivalent LF source does.
        inline = [(d["code"], d.get("location"))
                  for d in compile("search synth\r\n  read(123).write(o0)")["diagnostics"]]
        self.assertEqual(inline, [("S001", {"line": 2, "column": 3}),
                                  ("S005", {"line": 2, "column": 13})])
        tabbed = [(d["code"], d.get("location"))
                  for d in compile("search synth\n\tread(123).write(o0)")["diagnostics"]]
        self.assertEqual(tabbed, [("S001", {"line": 2, "column": 2}),
                                  ("S005", {"line": 2, "column": 12})])

    def test_compile_columns_count_utf16_code_units_after_an_astral_literal(self):
        # Columns are 1-based UTF-16 code units, mirroring the reference JS
        # compiler: the emoji in a preceding string literal spans two columns.
        source = 'search synth\nlet x = "\U0001F600"; render o0'
        with self.assertRaises(SyntaxError) as cm:
            compile(source)
        diagnostic = cm.exception.diagnostic
        self.assertEqual(diagnostic["code"], "P001")
        self.assertEqual(diagnostic["location"], {"line": 2, "column": 22})
        # location/span are UTF-16 code units, not Python code points: the
        # emoji earlier on line 2 shifts both by one, and span.start matches
        # the UTF-16 offset of the offending `o0` token.
        python_column = source.split("\n")[1].index("o0") + 1
        self.assertEqual(python_column, 21)
        self.assertEqual(
            diagnostic["span"]["start"],
            len(source[:source.index("o0")].encode("utf-16-le")) // 2,
        )
        self.assertEqual(diagnostic["span"], {"start": 34, "end": 36})

    def test_search_only_program_compiles_to_an_empty_plan(self):
        result = compile("search synth")
        self.assertEqual(result["plans"], [])
        self.assertEqual(result["diagnostics"], [])
        self.assertIsNone(result["render"])
        self.assertEqual(result["searchNamespaces"], ["synth"])
        with self.assertRaises(SyntaxError) as cm:
            compile("noise().write(o0)")
        self.assertEqual(cm.exception.diagnostic["code"], "P004")
        self.assertEqual(cm.exception.diagnostic["location"], {"line": 1, "column": 18})

    def test_validate_preserves_explicit_column_on_caller_supplied_ast_locations(self):
        ast = parse(lex("search synth\n  read(123).write(o0)"))
        ast["plans"][0]["chain"][0]["loc"]["column"] = 9
        result = validate(ast)
        self.assertEqual(result["diagnostics"][0]["location"], {"line": 2, "column": 9})

    def test_validate_does_not_invent_location_for_unlocated_ast_node(self):
        ast = parse(lex("search synth\n  missing().write(o0)"))
        del ast["plans"][0]["chain"][0]["loc"]
        result = validate(ast)
        diagnostic = next(d for d in result["diagnostics"] if d.get("identifier") == "missing")
        self.assertEqual(diagnostic["code"], "S001")
        self.assertNotIn("location", diagnostic)

    def test_lexer_diagnostic_payloads(self):
        cases = [
            {
                "name": "unexpected character after CRLF, tab, and UTF-16 text",
                "source": "// 😀\r\n\t@",
                "code": "L001",
                "message": "Unexpected character '@' at line 2 col 2",
                "location": {"line": 2, "column": 2},
                "span": {"start": 8, "end": 9},
            },
            {
                "name": "unterminated double-quoted string at EOF",
                "source": '"abc',
                "code": "L002",
                "message": "Unterminated string literal at line 1 col 1",
                "location": {"line": 1, "column": 1},
                "span": {"start": 0, "end": 4},
            },
            {
                "name": "unterminated single-quoted string at LF",
                "source": " 'abc\nnext",
                "code": "L002",
                "message": "Unterminated string literal at line 1 col 2",
                "location": {"line": 1, "column": 2},
                "span": {"start": 1, "end": 5},
            },
            {
                "name": "unterminated triple-quoted string across lines",
                "source": '\n  """a\nb',
                "code": "L002",
                "message": "Unterminated triple-quoted string at line 2 col 3",
                "location": {"line": 2, "column": 3},
                "span": {"start": 3, "end": 9},
            },
            {
                "name": "unterminated block comment across lines",
                "source": "\n /* a\nb",
                "code": "L003",
                "message": "Unterminated comment at line 2 col 2",
                "location": {"line": 2, "column": 2},
                "span": {"start": 2, "end": 8},
            },
            {
                "name": "out-of-range output reference",
                "source": "search synth\nrender(o99)",
                "code": "L004",
                "message": "Output surface reference 'o99' is out of range; expected o0-o7 at line 2 col 8",
                "location": {"line": 2, "column": 8},
                "span": {"start": 20, "end": 23},
            },
            {
                "name": "UTF-16 columns after a string",
                "source": '"😀" @',
                "code": "L001",
                "message": "Unexpected character '@' at line 1 col 6",
                "location": {"line": 1, "column": 6},
                "span": {"start": 5, "end": 6},
            },
            {
                "name": "source coordinates after a multiline function token",
                "source": "() => (1\n + 2), @",
                "code": "L001",
                "message": "Unexpected character '@' at line 2 col 8",
                "location": {"line": 2, "column": 8},
                "span": {"start": 16, "end": 17},
            },
            {
                "name": "source coordinates after an escaped LF in a string",
                "source": '"a\\\nb" @',
                "code": "L001",
                "message": "Unexpected character '@' at line 2 col 4",
                "location": {"line": 2, "column": 4},
                "span": {"start": 7, "end": 8},
            },
        ]

        for case in cases:
            for entry_point in (lex, compile):
                with self.subTest(case=case["name"], entry_point=entry_point.__name__):
                    with self.assertRaises(SyntaxError) as cm:
                        entry_point(case["source"])
                    err = cm.exception
                    self.assertEqual(str(err), case["message"])
                    self.assertTrue(hasattr(err, "diagnostic"))
                    self.assertEqual(
                        err.diagnostic,
                        {
                            "code": case["code"],
                            "stage": "lexer",
                            "severity": "error",
                            "message": case["message"],
                            "location": case["location"],
                            "span": case["span"],
                        },
                    )

    def test_structured_lexer_failures_leave_successful_tokens_unchanged(self):
        self.assertEqual(
            lex('/*x*/\nfoo.o99 "😀"'),
            [
                {"type": "COMMENT", "lexeme": "/*x*/", "line": 1, "col": 1},
                {"type": "IDENT", "lexeme": "foo", "line": 2, "col": 1},
                {"type": "DOT", "lexeme": ".", "line": 2, "col": 4},
                {"type": "OUTPUT_REF", "lexeme": "o99", "line": 2, "col": 5},
                {"type": "STRING", "lexeme": "😀", "line": 2, "col": 9},
                {"type": "EOF", "lexeme": "", "line": 2, "col": 13},
            ],
        )

    def test_parser_expectation_diagnostics(self):
        cases = [
            ("opening parenthesis", "search synth\nrender o0", "P001", "Expect '(' at line 2 col 8", 2, 8),
            ("closing parenthesis at EOF", "search synth\nrender(o0", "P002", "Expect ')' at line 2 col 10", 2, 10),
            ("identifier", "search synth\nlet = 1", "P001", "Expected identifier at line 2 col 5", 2, 5),
            ("assignment sign", "search synth\nlet x 1", "P001", "Expect '=' at line 2 col 7", 2, 7),
            ("block opening", "search synth\nif(true) return 1", "P001", "Expect '{' at line 2 col 10", 2, 10),
            ("end of input", "search synth\nrender(o0) xyz", "P001", "Expected end of input at line 2 col 12", 2, 12),
            ("call closing parenthesis", "search synth\nfoo(1", "P002", "Expect ')' at line 2 col 6", 2, 6),
            ("write3d separator", "search synth\nfoo().write3d(tex3d0 geo0)", "P001", "Expect ',' between tex3d and geo in write3d() at line 2 col 22", 2, 22),
            ("CRLF and tab", "// 😀\r\nsearch synth\r\n\trender(o0", "P002", "Expect ')' at line 3 col 11", 3, 11),
            ("UTF-16 column", 'search synth\nlet x = "😀"; render o0', "P001", "Expect '(' at line 2 col 22", 2, 22),
        ]
        parse_entry = lambda s: parse(lex(s))
        parse_entry.__name__ = "parse"
        for name, source, code, message, line, column in cases:
            for entry_point in (parse_entry, compile):
                with self.subTest(case=name, entry_point=entry_point.__name__):
                    with self.assertRaises(SyntaxError) as cm:
                        entry_point(source)
                    err = cm.exception
                    self.assertEqual(str(err), message)
                    self.assertTrue(hasattr(err, "diagnostic"))
                    self.assertEqual(
                        err.diagnostic,
                        {
                            "code": code,
                            "stage": "parser",
                            "severity": "error",
                            "message": message,
                            "location": {"line": line, "column": column},
                            "span": source_position(source, line, column),
                        },
                    )

    def test_parser_diagnostics_preserve_null_span_for_caller_supplied_tokens_without_positions(self):
        tokens = [
            {"type": tok["type"], "lexeme": tok["lexeme"], "line": tok["line"], "col": tok["col"]}
            for tok in lex("search synth\nrender o0")
        ]
        with self.assertRaises(SyntaxError) as cm:
            parse(tokens)
        err = cm.exception
        self.assertEqual(str(err), "Expect '(' at line 2 col 8")
        self.assertEqual(
            err.diagnostic,
            {
                "code": "P001",
                "stage": "parser",
                "severity": "error",
                "message": "Expect '(' at line 2 col 8",
                "location": {"line": 2, "column": 8},
                "span": None,
            },
        )

    def test_render_landscape_filtering_define(self):
        dsl_iso = (
            "search synth, synth3d, render\n"
            "noise(colorMode: mono).write(o1)\n"
            "gradient().write(o2)\n"
            "heightmap3d(heightTex: read(o1), colorTex: read(o2))\n"
            "  .renderLandscape3d(filtering: isosurface).write(o0)\n"
            "render(o0)\n"
        )
        graph_iso = compile_graph(dsl_iso)
        pass_iso = next(p for p in graph_iso["passes"] if "landscape" in p.get("program", ""))
        self.assertEqual(pass_iso["defines"], {"FILTERING": 0, "VIEW_MODE": 1})

        dsl_vox = (
            "search synth, synth3d, render\n"
            "noise(colorMode: mono).write(o1)\n"
            "gradient().write(o2)\n"
            "heightmap3d(heightTex: read(o1), colorTex: read(o2))\n"
            "  .renderLandscape3d(filtering: voxel).write(o0)\n"
            "render(o0)\n"
        )
        graph_vox = compile_graph(dsl_vox)
        pass_vox = next(p for p in graph_vox["passes"] if "landscape" in p.get("program", ""))
        self.assertEqual(pass_vox["defines"], {"FILTERING": 1, "VIEW_MODE": 1})

    def test_parser_expectation_diagnostics_represent_unavailable_caller_token_coordinates_explicitly(self):
        for coordinates in [{}, {"line": 1}, {"line": 0, "col": 1}, {"line": 1, "col": float("nan")}]:
            tokens = [
                {"type": tok["type"], "lexeme": tok["lexeme"], **coordinates} if tok["type"] == "OUTPUT_REF" else tok
                for tok in lex("search synth\nrender o0")
            ]
            with self.assertRaises(SyntaxError) as cm:
                parse(tokens)
            err = cm.exception
            expected_line = coordinates.get("line", "undefined")
            expected_col = coordinates.get("col", "undefined")
            self.assertEqual(str(err), f"Expect '(' at line {expected_line} col {expected_col}")
            self.assertEqual(
                err.diagnostic,
                {
                    "code": "P001",
                    "stage": "parser",
                    "severity": "error",
                    "message": str(err),
                    "location": None,
                    "span": None,
                },
            )

    def test_automation_argument_diagnostics(self):
        automation_failures = [
            ("osc(type: oscKind.sine, bogus: 1)", "osc() unknown parameter 'bogus'", ". Valid: type, min, max, speed, offset, seed"),
            ("midi(1, 2, 3, 4, 5, 6)", "midi() name, id, cc, nrpn, zone and members are keyword-only", ""),
            ("midi(bogus: 1)", "midi() unknown parameter 'bogus'", ". Valid: channel, mode, min, max, sensitivity, name, id, cc, nrpn, zone, members"),
            ("midi(1, 2, 3, 4, 5, channel: 1)", "midi() has an excess positional argument", ""),
            ("midi()", "midi() requires 'channel' or 'zone' argument", ""),
            ("midi(1, zone: 1)", "midi() 'channel' and 'zone' are mutually exclusive", ""),
            ("midi(1, members: 2)", "midi() 'members' requires 'zone'", ""),
            ('midi(1, id: "port")', "midi() 'id' requires readable 'name'", ""),
            ("midi(1, name: 1)", "midi() 'name' requires a quoted string", ""),
            ('midi(1, name: "")', "midi() 'name' must not be empty", ""),
            ('midi(1, name: "port", id: 1)', "midi() 'id' requires a quoted string", ""),
            ('midi(1, name: "port", id: "")', "midi() 'id' must not be empty", ""),
            ("audio(1, 2, 3, 4)", "audio() channel, name and id are keyword-only", ""),
            ("audio(bogus: 1)", "audio() unknown parameter 'bogus'", ". Valid: band, min, max, channel, name, id"),
            ("audio(1, 2, 3, band: 1)", "audio() has an excess positional argument", ""),
            ("audio()", "audio() requires 'band' argument", ""),
            ('audio(1, id: "device")', "audio() 'id' requires readable 'name'", ""),
            ('audio(1, name: "device")', "audio() selected device requires both 'name' and 'channel'", ""),
            ("audio(1, channel: 1, name: 1)", "audio() 'name' requires a quoted string", ""),
            ('audio(1, channel: 1, name: "")', "audio() 'name' must not be empty", ""),
            ('audio(1, channel: 1, name: "device", id: 1)', "audio() 'id' requires a quoted string", ""),
            ('audio(1, channel: 1, name: "device", id: "")', "audio() 'id' must not be empty", ""),
        ]
        parse_entry = lambda s: parse(lex(s))
        parse_entry.__name__ = "parse"
        for invocation, prefix, suffix in automation_failures:
            source = f"search synth\nlet x = {invocation}"
            message = f"{prefix} at line 2 col 9{suffix}"
            for entry_point in (parse_entry, compile):
                with self.subTest(invocation=invocation, entry_point=entry_point.__name__):
                    with self.assertRaises(SyntaxError) as cm:
                        entry_point(source)
                    err = cm.exception
                    self.assertEqual(str(err), message)
                    self.assertTrue(hasattr(err, "diagnostic"))
                    self.assertEqual(
                        err.diagnostic,
                        {
                            "code": "P003",
                            "stage": "parser",
                            "severity": "error",
                            "message": message,
                            "location": {"line": 2, "column": 9},
                            "span": source_position(source, 2, 9),
                        },
                    )

    def test_automation_argument_diagnostics_crlf_tabs_and_coordinates(self):
        source = 'search synth\r\n\tlet x = "😀"; let y = midi()'
        parse_entry = lambda s: parse(lex(s))
        parse_entry.__name__ = "parse"
        for entry_point in (parse_entry, compile):
            with self.subTest(entry_point=entry_point.__name__):
                with self.assertRaises(SyntaxError) as cm:
                    entry_point(source)
                err = cm.exception
                self.assertEqual(str(err), "midi() requires 'channel' or 'zone' argument at line 2 col 24")
                self.assertEqual(
                    err.diagnostic,
                    {
                        "code": "P003",
                        "stage": "parser",
                        "severity": "error",
                        "message": str(err),
                        "location": {"line": 2, "column": 24},
                        "span": source_position(source, 2, 24),
                    },
                )

        for invocation in ["osc(type: 1, bogus: 1)", "midi()", "audio()"]:
            for coordinates in [{}, {"line": 1}, {"line": 0, "col": 1}, {"line": 1, "col": float("nan")}]:
                tokens = [
                    {"type": tok["type"], "lexeme": tok["lexeme"], **coordinates}
                    if tok["lexeme"] in ("osc", "midi", "audio")
                    else tok
                    for tok in lex(f"search synth\nlet x = {invocation}")
                ]
                with self.subTest(invocation=invocation, coordinates=coordinates):
                    with self.assertRaises(SyntaxError) as cm:
                        parse(tokens)
                    err = cm.exception
                    expected_line = coordinates.get("line", "undefined")
                    expected_col = coordinates.get("col", "undefined")
                    self.assertIn(f"at line {expected_line} col {expected_col}", str(err))
                    self.assertEqual(
                        err.diagnostic,
                        {
                            "code": "P003",
                            "stage": "parser",
                            "severity": "error",
                            "message": str(err),
                            "location": None,
                            "span": None,
                        },
                    )

    def test_valid_automation_invocations_retain_ast_defaults(self):
        source = "search synth\nlet a = osc(); let b = midi(1); let c = audio(audioBand.low)"
        vars_ = parse(lex(source))["vars"]
        self.assertEqual(
            [v["expr"] for v in vars_],
            [
                {
                    "type": "Oscillator",
                    "oscType": {"type": "Member", "path": ["oscKind", "sine"]},
                    "min": {"type": "Number", "value": 0},
                    "max": {"type": "Number", "value": 1},
                    "speed": {"type": "Number", "value": 1},
                    "offset": {"type": "Number", "value": 0},
                    "seed": {"type": "Number", "value": 1},
                    "loc": {"line": 2, "col": 9},
                },
                {
                    "type": "Midi",
                    "channel": {"type": "Number", "value": 1, "loc": {"line": 2, "col": 29}},
                    "mode": {"type": "Member", "path": ["midiMode", "velocity"]},
                    "min": {"type": "Number", "value": 0},
                    "max": {"type": "Number", "value": 1},
                    "sensitivity": {"type": "Number", "value": 1},
                    "loc": {"line": 2, "col": 24},
                },
                {
                    "type": "Audio",
                    "band": {"type": "Member", "path": ["audioBand", "low"]},
                    "min": {"type": "Number", "value": 0},
                    "max": {"type": "Number", "value": 1},
                    "loc": {"line": 2, "col": 41},
                },
            ],
        )

    def test_parser_search_directive_diagnostics(self):
        missing_msg = (
            "Missing required 'search' directive. Every program must start with "
            "'search <namespace>, ...' to specify namespace search order."
        )
        cases = [
            ("empty program", "", missing_msg, 1, 1),
            ("missing directive after statements", "let x = 1", missing_msg, 1, 10),
            ("duplicate directive", "search synth search filter", "Only one search directive is allowed per program at line 1 col 14", 1, 14),
            ("invalid namespace", "search bogus", "Invalid namespace 'bogus' at line 1 col 8. Valid namespaces: io, classicNoisedeck, synth, mixer, filter, render, points, synth3d, filter3d, tiles, user", 1, 8),
            ("missing first namespace", "search", "Expected namespace identifier after search at line 1 col 7", 1, 7),
            ("missing additional namespace", "search synth,", "Expected namespace identifier after comma at line 1 col 14", 1, 14),
            ("misplaced directive", "let x = 1; search synth", "'search' directive must appear before other statements at line 1 col 12", 1, 12),
            ("nested directive", "search synth\nif(true) { search filter }", "'search' directive is only allowed at the start of the program at line 2 col 12", 2, 12),
            ("CRLF and tab", "// 😀\r\n\tsearch 1", "Expected namespace identifier after search at line 2 col 9", 2, 9),
            ("UTF-16 column", 'search synth\nlet x = "😀"; search filter', "'search' directive must appear before other statements at line 2 col 15", 2, 15),
        ]
        for name, source, message, expected_line, expected_col in cases:
            with self.subTest(name=name):
                with self.assertRaises(SyntaxError) as cm:
                    parse(lex(source))
                err = cm.exception
                self.assertEqual(str(err), message)
                self.assertEqual(
                    err.diagnostic,
                    {
                        "code": "P004",
                        "stage": "parser",
                        "severity": "error",
                        "message": message,
                        "location": {"line": expected_line, "column": expected_col},
                        "span": source_position(source, expected_line, expected_col),
                    },
                )

    def test_parser_search_diagnostics_preserve_unavailable_caller_token_coordinates(self):
        cases = [
            "",
            "search bogus",
            "search",
            "search synth search filter",
        ]
        for source in cases:
            for coords in [{}, {"line": 1}, {"line": 0, "col": 1}, {"line": 1, "col": float("nan")}]:
                tokens = [
                    {k: v for k, v in t.items() if k not in ("line", "col", "column")} | coords
                    for t in lex(source)
                ]
                with self.assertRaises(SyntaxError) as cm:
                    parse(tokens)
                err = cm.exception
                self.assertEqual(
                    err.diagnostic,
                    {
                        "code": "P004",
                        "stage": "parser",
                        "severity": "error",
                        "message": str(err),
                        "location": None,
                        "span": None,
                    },
                )


    def test_parser_output_operation_diagnostics(self):
        cases = [
            ("invalid render target", "search synth\nrender(1)", "Expected output reference in render()", 2, 8),
            ("render target at EOF", "search synth\nrender(", "Expected output reference in render()", 2, 8),
            (
                "write in expression",
                "search synth\nlet x = diagProbe().write(o0)",
                "'.write()' is only allowed in statement context at line 2 col 21",
                2,
                21,
            ),
            (
                "write3d in expression",
                "search synth\nlet x = diagProbe().write3d(vol0, geo0)",
                "'.write()' is only allowed in statement context at line 2 col 21",
                2,
                21,
            ),
            (
                "missing write surface",
                "search synth\ndiagProbe().write()",
                "write() requires an explicit surface reference (e.g., o0, o1, xyz0, vel0, rgba0, mesh0, none) at line 2 col 19",
                2,
                19,
            ),
            (
                "write surface at EOF",
                "search synth\ndiagProbe().write(",
                "write() requires an explicit surface reference (e.g., o0, o1, xyz0, vel0, rgba0, mesh0, none) at line 2 col 19",
                2,
                19,
            ),
            (
                "invalid write surface",
                "search synth\ndiagProbe().write(1)",
                "write() requires an explicit surface reference (e.g., o0, o1, xyz0, vel0, rgba0, mesh0, none) at line 2 col 19",
                2,
                19,
            ),
            (
                "invalid write3d texture",
                "search synth\ndiagProbe().write3d(1, geo0)",
                "Expected tex3d reference in write3d() at line 2 col 21",
                2,
                21,
            ),
            (
                "write3d texture at EOF",
                "search synth\ndiagProbe().write3d(",
                "Expected tex3d reference in write3d() at line 2 col 21",
                2,
                21,
            ),
            (
                "invalid write3d geometry",
                "search synth\ndiagProbe().write3d(vol0, 1)",
                "Expected geo reference in write3d() at line 2 col 27",
                2,
                27,
            ),
            (
                "write3d geometry at EOF",
                "search synth\ndiagProbe().write3d(vol0,",
                "Expected geo reference in write3d() at line 2 col 26",
                2,
                26,
            ),
            (
                "CRLF and tab render target",
                "// 😀\r\nsearch synth\r\n\trender(\"😀\")",
                "Expected output reference in render()",
                3,
                9,
            ),
            (
                "UTF-16 render target column",
                'search synth\nlet x = "😀"; render(none)',
                "Expected output reference in render()",
                2,
                22,
            ),
        ]
        for name, source, message, expected_line, expected_col in cases:
            with self.subTest(name=name):
                with self.assertRaises(SyntaxError) as cm:
                    parse(lex(source))
                err = cm.exception
                self.assertEqual(str(err), message)
                self.assertEqual(
                    err.diagnostic,
                    {
                        "code": "P005",
                        "stage": "parser",
                        "severity": "error",
                        "message": message,
                        "location": {"line": expected_line, "column": expected_col},
                        "span": source_position(source, expected_line, expected_col),
                    },
                )

    def test_parser_output_diagnostics_preserve_unavailable_caller_token_coordinates(self):
        cases = [
            "search synth\nrender(1)",
            "search synth\nlet x = diagProbe().write(o0)",
            "search synth\ndiagProbe().write(1)",
            "search synth\ndiagProbe().write3d(1, geo0)",
            "search synth\ndiagProbe().write3d(vol0, 1)",
        ]
        for source in cases:
            for coords in [{}, {"line": 1}, {"line": 0, "col": 1}, {"line": 1, "col": float("nan")}]:
                tokens = [
                    {k: v for k, v in t.items() if k not in ("line", "col", "column")} | coords
                    for t in lex(source)
                ]
                with self.assertRaises(SyntaxError) as cm:
                    parse(tokens)
                err = cm.exception
                self.assertEqual(
                    err.diagnostic,
                    {
                        "code": "P005",
                        "stage": "parser",
                        "severity": "error",
                        "message": str(err),
                        "location": None,
                        "span": None,
                    },
                )

    def test_parser_subchain_diagnostics_attach_metadata(self):
        cases = [
            (
                "non-string argument",
                "search synth\nread(o0).subchain(name: 1) { .diagProbe() }",
                "Expected string value for subchain name at line 2 col 25",
                2,
                25,
            ),
            (
                "argument at EOF",
                "search synth\nread(o0).subchain(name:",
                "Expected string value for subchain name at line 2 col 24",
                2,
                24,
            ),
            (
                "missing body dot",
                "search synth\nread(o0).subchain() { diagProbe() }",
                "Expected '.' before chain element in subchain body at line 2 col 23",
                2,
                23,
            ),
            (
                "body at EOF",
                "search synth\nread(o0).subchain() {",
                "Expected '.' before chain element in subchain body at line 2 col 22",
                2,
                22,
            ),
            (
                "empty body",
                "search synth\nread(o0).subchain() {}",
                "Subchain body cannot be empty at line 2 col 10",
                2,
                10,
            ),
            (
                "comment-only body",
                "search synth\nread(o0).subchain() { /* empty */ }",
                "Subchain body cannot be empty at line 2 col 10",
                2,
                10,
            ),
            (
                "CRLF tab and UTF-16 argument",
                '// 😀\r\nsearch synth\r\n\tread(o0).subchain(name: "😀", id: 1) { .diagProbe() }',
                "Expected string value for subchain id at line 3 col 36",
                3,
                36,
            ),
            (
                "missing dot after comment",
                "search synth\nread(o0).subchain() { /* 😀 */ missing() }",
                "Expected '.' before chain element in subchain body at line 2 col 32",
                2,
                32,
            ),
            (
                "unclosed nonempty body",
                "search synth\nread(o0).subchain() { .diagProbe()",
                "Expected '.' before chain element in subchain body at line 2 col 35",
                2,
                35,
            ),
        ]
        for name, source, message, expected_line, expected_col in cases:
            with self.subTest(name=name):
                with self.assertRaises(SyntaxError) as cm:
                    parse(lex(source))
                err = cm.exception
                self.assertEqual(str(err), message)
                self.assertEqual(
                    err.diagnostic,
                    {
                        "code": "P006",
                        "stage": "parser",
                        "severity": "error",
                        "message": message,
                        "location": {"line": expected_line, "column": expected_col},
                        "span": source_position(source, expected_line, expected_col),
                    },
                )

    def test_parser_subchain_diagnostics_preserve_unavailable_caller_token_coordinates(self):
        cases = [
            "search synth\nread(o0).subchain(name: 1) { .diagProbe() }",
            "search synth\nread(o0).subchain() { diagProbe() }",
            "search synth\nread(o0).subchain() {}",
        ]
        for source in cases:
            for coords in [{}, {"line": 1}, {"line": 0, "col": 1}, {"line": 1, "col": float("nan")}]:
                tokens = [
                    {k: v for k, v in t.items() if k not in ("line", "col", "column")} | coords
                    for t in lex(source)
                ]
                with self.assertRaises(SyntaxError) as cm:
                    parse(tokens)
                err = cm.exception
                self.assertEqual(
                    err.diagnostic,
                    {
                        "code": "P006",
                        "stage": "parser",
                        "severity": "error",
                        "message": str(err),
                        "location": None,
                        "span": None,
                    },
                )

    def test_parser_subchain_syntax_preserves_shared_expectation_precedence(self):
        cases = [
            ("search synth\nread(o0).subchain(1) {}", "P002", "Expect ')' after subchain arguments at line 2 col 19"),
            ("search synth\nread(o0).subchain() { . }", "P001", "Expected identifier at line 2 col 25"),
        ]
        for source, code, message in cases:
            with self.assertRaises(SyntaxError) as cm:
                parse(lex(source))
            err = cm.exception
            self.assertEqual(str(err), message)
            self.assertEqual(err.diagnostic["code"], code)

    def test_valid_subchains_parse_and_compile(self):
        cases = [
            ("", None, None),
            ('"positional"', "positional", None),
            ('name: "named", id: "s"', "named", "s"),
            ('foo: "x" name: "a" name: "b" id: "s"', "b", "s"),
        ]
        for args, expected_name, expected_id in cases:
            with self.subTest(args=args):
                source = f"search synth, filter\nread(o0).subchain({args}) {{ .invert() }}.write(o1)"
                ast = parse(lex(source))
                subchain_node = ast["plans"][0]["chain"][1]
                self.assertEqual(subchain_node["type"], "Subchain")
                self.assertEqual(subchain_node["name"], expected_name)
                self.assertEqual(subchain_node["id"], expected_id)
                self.assertEqual(subchain_node["loc"], {"line": 2, "col": 10})
                self.assertEqual(len(subchain_node["body"]), 1)
                self.assertEqual(subchain_node["body"][0]["name"], "invert")

                result = compile(source)
                if args == 'foo: "x" name: "a" name: "b" id: "s"':
                    codes = [d["code"] for d in result.get("diagnostics", [])]
                    self.assertEqual(codes, ["P008", "P010", "P010", "P009", "P010"])
                else:
                    self.assertEqual(result.get("diagnostics", []), [])
                chain = result["plans"][0]["chain"]
                self.assertEqual(chain[0]["op"], "_read")
                self.assertEqual(chain[1]["op"], "_subchain_begin")
                self.assertEqual(chain[1]["args"], {"name": expected_name, "id": expected_id})
                self.assertEqual(chain[3]["op"], "_subchain_end")
                self.assertEqual(chain[3]["args"], {"name": expected_name, "id": expected_id})
                self.assertEqual(chain[4]["op"], "_write")

        # Also verify end-to-end full program compile_graph
        full_source = 'search synth, filter\nnoise().write(o0)\nread(o0).subchain(name: "sub") { .invert() }.write(o1)\nrender(o1)'
        compiled = compile_graph(full_source)
        self.assertIn("passes", compiled)
        self.assertEqual(compiled["renderSurface"], "o1")

    def test_parser_call_form_diagnostics_attach_metadata(self):
        cases = [
            ("from named arguments", "search synth\nlet x = from(a: 1, b: 2)", "'from' does not support named arguments at line 2 col 9", 2, 9),
            ("from missing second argument", "search synth\nlet x = from(synth)", "'from' requires exactly two arguments (namespace, call) at line 2 col 9", 2, 9),
            ("from namespace not an identifier", "search synth\nlet x = from(1, probe())", "'from' namespace argument must be an identifier at line 2 col 9", 2, 9),
            ("from second argument not a call", "search synth\nlet x = from(synth, 1)", "'from' second argument must be a call expression at line 2 col 9", 2, 9),
            ("inline namespace", "search synth\nnd.noise()", "Inline namespace syntax 'nd.noise()' is not allowed. Use 'search nd' at the start of the program instead, at line 2 col 1", 2, 1),
            ("positional then keyword", "search synth\nnoise().use(o0, o1)", "use() takes one part, and its other arguments by name, at line 2 col 9", 2, 9),
            ("keyword then positional", "search synth\nlet x = from(synth, probe(), 2)", "'from' requires exactly two arguments (namespace, call) at line 2 col 9", 2, 9),
            ("CRLF tab and UTF-16", "// 😀\r\nsearch synth\r\n\tnoise().use(o0, 1)", "use() takes one part, and its other arguments by name, at line 3 col 10", 3, 10),
            ("UTF-16 inline namespace column", 'search synth\nlet x = "😀"; nd.noise()', "Inline namespace syntax 'nd.noise()' is not allowed. Use 'search nd' at the start of the program instead, at line 2 col 15", 2, 15),
        ]
        for name, source, message, expected_line, expected_col in cases:
            with self.subTest(name=name):
                for entry_point in (lambda s: parse(lex(s)), compile):
                    with self.assertRaises(SyntaxError) as cm:
                        entry_point(source)
                    err = cm.exception
                    self.assertEqual(str(err), message)
                    self.assertEqual(
                        err.diagnostic,
                        {
                            "code": "P007",
                            "stage": "parser",
                            "severity": "error",
                            "message": message,
                            "location": {"line": expected_line, "column": expected_col},
                            "span": source_position(source, expected_line, expected_col),
                        },
                    )

    def test_parser_call_form_diagnostics_preserve_unavailable_caller_token_coordinates(self):
        cases = [
            "search synth\nlet x = from(a: 1, b: 2)",
            "search synth\nlet x = from(synth)",
            "search synth\nlet x = from(1, probe())",
            "search synth\nlet x = from(synth, 1)",
            "search synth\nnd.noise()",
            "search synth\nnoise().use(o0, o1)",
        ]
        for source in cases:
            for coords in [{}, {"line": 1}, {"line": 0, "col": 1}, {"line": 1, "col": float("nan")}]:
                tokens = [
                    {k: v for k, v in t.items() if k not in ("line", "col", "column")} | coords
                    for t in lex(source)
                ]
                with self.assertRaises(SyntaxError) as cm:
                    parse(tokens)
                err = cm.exception
                self.assertEqual(
                    err.diagnostic,
                    {
                        "code": "P007",
                        "stage": "parser",
                        "severity": "error",
                        "message": str(err),
                        "location": None,
                        "span": None,
                    },
                )

    def test_parser_remaining_expectation_diagnostics(self):
        cases = [
            ("expected expression in assignment", "search synth\nlet x = ;", "Expected expression after '=' at line 2 col 9", 2, 9),
            ("expected expression in keyword argument", "search synth\ndiagProbe(a: )", "Expected expression after '=' at line 2 col 14", 2, 14),
            ("expected closing bracket", "search synth\nlet x = [1 2]", "Expected ']' at line 2 col 12", 2, 12),
            ("expected identifier after dot", "search synth\nlet x = foo.+", "Expected identifier after '.' at line 2 col 13", 2, 13),
            ("unexpected primary token", "search synth\ndiagProbe(; 1)", "Unexpected token SEMICOLON at line 2 col 11", 2, 11),
            ("UTF-16 column", 'search synth\nlet x = "😀"; let y = [1 2]', "Expected ']' at line 2 col 26", 2, 26),
        ]
        for name, source, message, expected_line, expected_col in cases:
            with self.subTest(name=name):
                for entry_point in (lambda s: parse(lex(s)), compile):
                    with self.assertRaises(SyntaxError) as cm:
                        entry_point(source)
                    err = cm.exception
                    self.assertEqual(str(err), message)
                    self.assertEqual(
                        err.diagnostic,
                        {
                            "code": "P001",
                            "stage": "parser",
                            "severity": "error",
                            "message": message,
                            "location": {"line": expected_line, "column": expected_col},
                            "span": source_position(source, expected_line, expected_col),
                        },
                    )

    def test_parser_remaining_expectation_diagnostics_preserve_unavailable_caller_token_coordinates(self):
        cases = [
            "search synth\nlet x = ;",
            "search synth\ndiagProbe(a: )",
            "search synth\nlet x = [1 2]",
            "search synth\nlet x = foo.+",
            "search synth\ndiagProbe(; 1)",
        ]
        for source in cases:
            for coords in [{}, {"line": 1}, {"line": 0, "col": 1}, {"line": 1, "col": float("nan")}]:
                tokens = [
                    {k: v for k, v in t.items() if k not in ("line", "col", "column")} | coords
                    for t in lex(source)
                ]
                with self.assertRaises(SyntaxError) as cm:
                    parse(tokens)
                err = cm.exception
                self.assertEqual(
                    err.diagnostic,
                    {
                        "code": "P001",
                        "stage": "parser",
                        "severity": "error",
                        "message": str(err),
                        "location": None,
                        "span": None,
                    },
                )

    def test_number_coercion_diagnostics_report_call_locations_and_mark_unavailable_locations(self):
        for source, location in [
            ("search synth\nlet x = 1 + o0", None),
            ("search synth\nlet x = diagProbe() + 1", {"line": 2, "column": 9}),
        ]:
            for entry_point in (lambda s: parse(lex(s)), compile):
                with self.assertRaises(SyntaxError) as cm:
                    entry_point(source)
                err = cm.exception
                self.assertEqual(str(err), "Expected number")
                self.assertEqual(
                    err.diagnostic,
                    {
                        "code": "P001",
                        "stage": "parser",
                        "severity": "error",
                        "message": "Expected number",
                        "location": location,
                        "span": None,
                    },
                )

    def test_number_coercion_diagnostics_preserve_available_locations(self):
        source = "search synth\nlet x = 1 + [1, 2]"
        for entry_point in (lambda s: parse(lex(s)), compile):
            with self.assertRaises(SyntaxError) as cm:
                entry_point(source)
            err = cm.exception
            self.assertEqual(str(err), "Expected number")
            self.assertEqual(
                err.diagnostic,
                {
                    "code": "P001",
                    "stage": "parser",
                    "severity": "error",
                    "message": "Expected number",
                    "location": {"line": 2, "column": 13},
                    "span": source_position(source, 2, 13),
                },
            )

    def test_subchain_argument_validation_and_strict_mode(self):
        # Subchain argument validation: P008 unknown key (discarded)
        p008_src = 'search synth, filter\nread(o0).subchain(nme: "typo", name: "ok") { .invert() }.write(o1)'
        res = compile(p008_src)
        p008_diags = [d for d in res.get("diagnostics", []) if d.get("code") == "P008"]
        self.assertEqual(len(p008_diags), 1)
        self.assertIn("nme", p008_diags[0]["message"])
        self.assertEqual(p008_diags[0]["severity"], "warning")
        self.assertEqual(p008_diags[0]["location"], {"line": 2, "column": 19})
        chain = res["plans"][0]["chain"]
        begin_step = next(s for s in chain if s.get("op") == "_subchain_begin")
        self.assertEqual(begin_step["args"]["name"], "ok")
        self.assertIsNone(begin_step["args"]["id"])

        # P009 duplicate key (last value wins)
        p009_src = 'search synth, filter\nread(o0).subchain(name: "first", name: "second") { .invert() }.write(o1)'
        res = compile(p009_src)
        p009_diags = [d for d in res.get("diagnostics", []) if d.get("code") == "P009"]
        self.assertEqual(len(p009_diags), 1)
        self.assertIn("name", p009_diags[0]["message"])
        chain = res["plans"][0]["chain"]
        begin_step = next(s for s in chain if s.get("op") == "_subchain_begin")
        self.assertEqual(begin_step["args"]["name"], "second")

        # P010 missing comma separator
        p010_src = 'search synth, filter\nread(o0).subchain(name: "a" id: "b") { .invert() }.write(o1)'
        res = compile(p010_src)
        p010_diags = [d for d in res.get("diagnostics", []) if d.get("code") == "P010"]
        self.assertEqual(len(p010_diags), 1)
        self.assertEqual(p010_diags[0]["location"], {"line": 2, "column": 29})

        # Strict mode rejection with SyntaxError
        with self.assertRaises(SyntaxError) as cm:
            compile(p008_src, options={"subchainArguments": "strict"})
        err = cm.exception
        self.assertEqual(err.diagnostic["code"], "P008")
        self.assertEqual(err.diagnostic["severity"], "error")
        self.assertEqual(err.diagnostic["location"], {"line": 2, "column": 19})
        self.assertEqual(err.diagnostic["span"], source_position(p008_src, 2, 19))

        with self.assertRaises(SyntaxError) as cm:
            parse(lex(p009_src), options={"subchainArguments": "strict"})
        err = cm.exception
        self.assertEqual(err.diagnostic["code"], "P009")
        self.assertEqual(err.diagnostic["severity"], "error")

        with self.assertRaises(SyntaxError) as cm:
            parse(lex(p010_src), options={"subchainArguments": "strict"})
        err = cm.exception
        self.assertEqual(err.diagnostic["code"], "P010")
        self.assertEqual(err.diagnostic["severity"], "error")

        # Repeated unknown keys: P008 once per occurrence, never P009
        repeated_src = 'search synth, filter\nread(o0).subchain(nme: "a", nme: "b", name: "ok") { .invert() }.write(o1)'
        res = compile(repeated_src)
        p008_diags = [d for d in res.get("diagnostics", []) if d.get("code") == "P008"]
        p009_diags = [d for d in res.get("diagnostics", []) if d.get("code") == "P009"]
        self.assertEqual(len(p008_diags), 2)
        self.assertEqual(len(p009_diags), 0)

        # Fallback to token line/col when position attribute is missing
        tokens_no_pos = [
            {"type": tok["type"], "lexeme": tok["lexeme"], "line": tok["line"], "col": tok["col"]}
            for tok in lex(p008_src)
        ]
        res_no_pos = validate(parse(tokens_no_pos))
        report_no_pos = next(d for d in res_no_pos.get("diagnostics", []) if d.get("code") == "P008")
        self.assertEqual(report_no_pos["code"], "P008")
        self.assertEqual(report_no_pos["location"], {"line": 2, "column": 19})
        self.assertNotIn("span", report_no_pos)

        # Carry no location when tokens lack all position data
        tokens_bare = [
            {"type": tok["type"], "lexeme": tok["lexeme"]}
            for tok in lex(p008_src)
        ]
        res_bare = validate(parse(tokens_bare))
        report_bare = next(d for d in res_bare.get("diagnostics", []) if d.get("code") == "P008")
        self.assertEqual(report_bare["code"], "P008")
        self.assertNotIn("location", report_bare)
        self.assertNotIn("span", report_bare)

    def test_parser_diagnostic_source_coordinates_survive_legacy_scanner_drift(self):
        cases = [
            (
                "multiline function token drift",
                "search synth\nlet x = () => (1\n + 2); render o0",
                "P001",
                "Expect '(' at line 2 col 32",
                {"line": 3, "column": 15},
                {"start": 44, "end": 46},
            ),
            (
                "escaped LF string drift",
                'search synth\nlet x = "a\\\nb"; render o0',
                "P001",
                "Expect '(' at line 2 col 24",
                {"line": 3, "column": 12},
                {"start": 36, "end": 38},
            ),
        ]
        for name, source, code, message, location, span in cases:
            with self.subTest(name=name):
                for entry_point in (lambda s: parse(lex(s)), compile):
                    with self.assertRaises(SyntaxError) as cm:
                        entry_point(source)
                    err = cm.exception
                    self.assertEqual(str(err), message)
                    self.assertEqual(
                        err.diagnostic,
                        {
                            "code": code,
                            "stage": "parser",
                            "severity": "error",
                            "message": message,
                            "location": location,
                            "span": span,
                        },
                    )

    def test_valid_call_forms_retain_from_override_namespaces_and_mixed_automation_arguments(self):
        ast = parse(lex("search synth\nlet x = from(synth, probe())"))
        self.assertEqual(
            ast["vars"][0]["expr"],
            {
                "type": "Call",
                "name": "probe",
                "args": [],
                "loc": {"line": 2, "col": 21},
                "namespace": {
                    "name": "synth",
                    "path": ["synth"],
                    "explicit": True,
                    "source": "from",
                    "resolved": "synth",
                    "searchOrder": ["synth"],
                    "fromOverride": True,
                },
            },
        )
        mixed = parse(lex("search synth\nlet a = midi(1, channel: 2)"))
        self.assertEqual(mixed["vars"][0]["expr"]["channel"]["value"], 2)

    def test_comments_in_effect_calls_and_arrays_and_extra_positional_error(self):
        ast = parse(lex("search synth\nlet values = [1, /* second */ 2, /* end */ ]"))
        self.assertEqual([node["value"] for node in ast["vars"][0]["expr"]["elements"]], [1, 2])
        line = "solid(/* color */ #ff0000, 1, 42).write(o0)"
        with self.assertRaises(CompilationError) as ctx:
            compile_graph(f"search synth\n{line}\nrender(o0)")
        self.assertEqual(ctx.exception.code, "ERR_COMPILATION_FAILED")
        self.assertEqual(ctx.exception.diagnostics, [{
            "code": "S009", "severity": "error",
            "message": "Too many positional arguments for solid(): 'solid' takes 2",
            "location": {"line": 2, "column": line.index("42") + 1},
            "identifier": "42",
        }])

    def test_extra_positional_error_keeps_location_through_a_let_binding(self):
        source = "search synth\nlet recipe = solid(#f00, 1, probe())\nrecipe().write(o0)\nrender(o0)"
        with self.assertRaises(CompilationError) as ctx:
            compile_graph(source)
        self.assertEqual(ctx.exception.diagnostics, [{
            "code": "S009", "severity": "error",
            "message": "Too many positional arguments for solid(): 'solid' takes 2",
            "location": {"line": 2, "column": 29},
            "identifier": "probe",
        }])

    def test_extra_positional_error_refuses_other_effects_and_keeps_valid_calls(self):
        cases = (
            ("solid(#ff0000, 0.5, 7)", "solid", 2, 21, "7"),
            ("noise().invert(1, 2)", "invert", 1, 19, "2"),
        )
        for call, name, arity, column, identifier in cases:
            with self.subTest(call=call):
                with self.assertRaises(CompilationError) as ctx:
                    compile_graph(f"search synth, filter\n{call}.write(o0)\nrender(o0)")
                self.assertEqual(ctx.exception.diagnostics, [{
                    "code": "S009", "severity": "error",
                    "message": f"Too many positional arguments for {name}(): '{name}' takes {arity}",
                    "location": {"line": 2, "column": column},
                    "identifier": identifier,
                }])
        valid = compile_graph("search synth\nsolid(#ff0000, 0.5).write(o0)\nrender(o0)")
        self.assertEqual(
            [p.get("effectKey") for p in valid["passes"]],
            ["synth.solid", None],
        )

    def test_effect_passes_resolve_packaged_shaders(self):
        from noisemaker_blender.compiler import registry

        shaders = Path(registry.EFFECTS_DIR).parent / "shaders" / "effects"

        def programs(value):
            if isinstance(value, list):
                for child in value:
                    yield from programs(child)
            elif isinstance(value, dict):
                if "program" in value:
                    yield value["program"]
                for child in value.values():
                    yield from programs(child)

        referenced = set()
        for effect in registry.all_effects():
            directory = shaders / effect["namespace"] / effect["func"]
            for program in programs(effect["passes"]):
                base = directory / program
                referenced.add(base)
                with self.subTest(program=base.relative_to(shaders)):
                    self.assertGreater(base.with_suffix(".frag").stat().st_size, 0)
                    info = json.loads(base.with_suffix(".createinfo.json").read_text())
                    if info.get("vertex"):
                        self.assertGreater(base.with_suffix(".vert").stat().st_size, 0)
        self.assertEqual(len(referenced), 402)
        shared = shaders / "filter" / "_shared" / "overlayBlend"
        packaged = {p.with_suffix("") for p in shaders.rglob("*.frag")}
        self.assertEqual(packaged, referenced | {shared})

    def test_registered_effect_definitions_satisfy_specification(self):
        from noisemaker_blender.compiler import registry

        registry.load()
        effects = registry.all_effects()
        self.assertEqual(len(effects), 303)
        for defn in effects:
            eff_name = f"{defn.get('namespace', '?')}.{defn.get('func', '?')}"
            self.assertTrue(
                isinstance(defn.get("name"), str) and defn["name"],
                msg=f"Effect {eff_name} has invalid 'name'",
            )
            self.assertTrue(
                isinstance(defn.get("namespace"), str) and defn["namespace"],
                msg=f"Effect {eff_name} has invalid 'namespace'",
            )
            self.assertTrue(
                isinstance(defn.get("func"), str) and defn["func"],
                msg=f"Effect {eff_name} has invalid 'func'",
            )
            self.assertTrue(
                isinstance(defn.get("passes"), list) and len(defn["passes"]) > 0,
                msg=f"Effect {eff_name} has invalid 'passes'",
            )
            for p in defn["passes"]:
                self.assertTrue(
                    isinstance(p.get("program"), str) and p["program"],
                    msg=f"Effect {eff_name} has invalid pass 'program'",
                )
            globals_dict = defn.get("globals", {})
            if "globals" in defn:
                self.assertIsInstance(globals_dict, dict, msg=f"Effect {eff_name} 'globals' not a dict")
                for k, v in globals_dict.items():
                    self.assertIsInstance(v, dict, msg=f"Effect {eff_name} global '{k}' not a dict")
                    self.assertTrue(
                        isinstance(v.get("type"), str) and v["type"],
                        msg=f"Effect {eff_name} global '{k}' missing valid 'type'",
                    )
            # Upstream 27a2b58f restores parameter aliases: built-in effects
            # may carry ``paramAliases`` again (point behaviors: fieldTex ->
            # heightTex). It must map names to canonical names.
            pa = defn.get("paramAliases")
            if pa is not None:
                self.assertIsInstance(
                    pa, dict,
                    msg=f"Effect {eff_name} 'paramAliases' not a dict",
                )
                for k, v in pa.items():
                    self.assertIsInstance(k, str, msg=f"Effect {eff_name} alias key '{k}' not a string")
                    self.assertIsInstance(v, str, msg=f"Effect {eff_name} alias '{k}' not a string")

    def test_gap005_pass_field_propagation_and_viewport_resolution(self):
        from noisemaker_blender.runtime.pipeline import resolve_dimension, resolve_pass_viewport

        # 1. Plain pass carries no viewport by default
        dsl_plain = "search synth\nnoise().write(o0)\nrender(o0)"
        graph_plain = compile_graph(dsl_plain)
        self.assertNotIn("viewport", graph_plain["passes"][0])
        self.assertNotIn("viewportResolved", graph_plain["passes"][0])
        self.assertNotIn("samplerTypes", graph_plain["passes"][0])

        # 2. 3D effects preserve authored pass viewport during expansion
        dsl_3d = "search synth3d\nnoise3d().write(o0)\nrender(o0)"
        graph_3d = compile_graph(dsl_3d)
        p0 = graph_3d["passes"][0]
        self.assertIn("viewport", p0)
        self.assertEqual(
            p0["viewport"],
            {
                "width": {"param": "volumeSize", "default": 64},
                "height": {"param": "volumeSize", "power": 2, "default": 4096},
            },
        )

        # 3. Numeric viewport resolves directly
        numeric_pass = {"viewport": {"x": 2, "y": 3, "w": 8, "h": 8}, "uniforms": {}}
        resolved = resolve_pass_viewport(numeric_pass, 256, 256)
        self.assertEqual(resolved, {"x": 2, "y": 3, "w": 8, "h": 8})
        self.assertEqual(numeric_pass["viewportResolved"], {"x": 2, "y": 3, "w": 8, "h": 8})

        # 4. Dimension expression viewport resolves against pass uniforms
        dim_pass = {
            "viewport": {"x": 2, "y": 4, "width": {"param": "vol", "default": 16}, "height": 64},
            "uniforms": {"vol": 32},
        }
        resolved_dim = resolve_pass_viewport(dim_pass, 256, 256)
        self.assertEqual(resolved_dim, {"x": 2, "y": 4, "w": 32, "h": 64})
        self.assertEqual(dim_pass["viewportResolved"], {"x": 2, "y": 4, "w": 32, "h": 64})

    def test_expander_pass_field_propagation_all_gap005_fields(self):
        from noisemaker_blender.compiler.expander import expand
        from noisemaker_blender.compiler.registry import _register

        test_def = {
            "name": "GAP005 Probe",
            "namespace": "test",
            "func": "probe",
            "passes": [
                {
                    "program": "test_probe",
                    "name": "customProbePass",
                    "type": "compute",
                    "clear": True,
                    "viewport": {"x": 10, "y": 20, "w": 30, "h": 40},
                    "samplerTypes": {"src": "nearest"},
                }
            ],
            "globals": {},
        }
        _register(test_def)

        plan = {
            "plans": [
                {
                    "chain": [
                        {
                            "op": "test.probe",
                            "temp": 0,
                            "args": {},
                        }
                    ]
                }
            ]
        }
        expanded = expand(plan)
        self.assertEqual(len(expanded["passes"]), 1)
        p = expanded["passes"][0]
        self.assertEqual(p["name"], "customProbePass")
        self.assertEqual(p["type"], "compute")
        self.assertEqual(p["clear"], True)
        self.assertEqual(p["viewport"], {"x": 10, "y": 20, "w": 30, "h": 40})
        self.assertEqual(p["samplerTypes"], {"src": "nearest"})

    def test_resolve_dimension_all_branches(self):
        from noisemaker_blender.runtime.pipeline import resolve_dimension

        # Number
        self.assertEqual(resolve_dimension(128, 256), 128)
        self.assertEqual(resolve_dimension(64.8, 256), 64)

        # String
        self.assertEqual(resolve_dimension("screen", 256), 256)
        self.assertEqual(resolve_dimension("auto", 256), 256)
        self.assertEqual(resolve_dimension("input", 256), 256)
        self.assertEqual(resolve_dimension("resolution", 256), 256)
        self.assertEqual(resolve_dimension("50%", 256), 128)
        self.assertEqual(resolve_dimension("25%", 256), 64)

        # Every string form, recognized or unknown, resolves to the same
        # floored int a fractional screen size implies (what GPUOffScreen
        # receives); the unknown form only adds the fallback diagnostic.
        for spec in ("screen", "auto", "input", "resolution", "zoom", "banana"):
            with self.subTest(spec=spec):
                resolved = resolve_dimension(spec, 256.7)
                self.assertIsInstance(resolved, int)
                self.assertEqual(resolved, 256)

        # Dict with param
        self.assertEqual(resolve_dimension({"param": "foo", "default": 32}, 256, {}), 32)
        self.assertEqual(resolve_dimension({"param": "foo", "default": 32}, 256, {"foo": 48}), 48)
        self.assertEqual(resolve_dimension({"param": "foo", "multiply": 2}, 256, {"foo": 16}), 32)
        self.assertEqual(resolve_dimension({"param": "foo", "power": 2}, 256, {"foo": 8}), 64)

        # Dict with screenDivide
        self.assertEqual(resolve_dimension({"screenDivide": "div", "default": 2}, 256, {}), 128)
        self.assertEqual(resolve_dimension({"screenDivide": "div", "default": 2}, 256, {"div": 4}), 64)

        # Dict with scale
        self.assertEqual(resolve_dimension({"scale": 0.5}, 256), 128)

        # Boundary: the unknown string/object fallback inherits the same
        # minimum clamp and degenerate-screen guard as 'screen', and a huge
        # fractional screen floors instead of overflowing int().
        for spec in ("zoom", {"wat": 1}, "screen"):
            with self.subTest(spec=spec):
                self.assertEqual(resolve_dimension(spec, 4, minimum=16), 16)
                self.assertEqual(resolve_dimension(spec, 0), 1)
                self.assertEqual(resolve_dimension(spec, -3), 1)
                self.assertEqual(resolve_dimension(spec, float("inf")), 1)
        # A huge fractional screen floors to the float's exact integer value
        # instead of raising OverflowError out of int(math.floor(...)).
        self.assertEqual(resolve_dimension("zoom", 1e300), math.floor(1e300))


class NonFiniteNumericTests(unittest.TestCase):
    """Check non-finite defaults, signed zero, and diagnostic identifiers."""

    def _step_arg(self, result, op, name):
        for plan in result["plans"]:
            for step in plan["chain"]:
                if step["op"] == op and name in step["args"]:
                    return step["args"][name]
        self.fail(f"missing {op}.{name}")

    def _diag_tuples(self, result):
        return [
            (d["code"], d["severity"], d["message"], d.get("identifier"))
            for d in result["diagnostics"]
        ]

    def test_direct_non_finite_scalars_format_js_names_and_identifiers(self):
        cases = [
            ("1 / 0", 75, "Infinity", "requires a finite number", "Infinity"),
            ("-1 / 0", 75, "-Infinity", "requires a finite number", "-Infinity"),
            ("0 / 0", 75, "NaN", "requires a finite number", "[Number]"),
            ("-0", 1, "0", "clamped to 1", "[Number]"),
        ]
        for expr, expected_val, got_str, reason, ident in cases:
            with self.subTest(expr=expr):
                res = compile(f"search synth\nnoise(scaleX: {expr}).write(o0)\nrender(o0)")
                val = self._step_arg(res, "synth.noise", "scaleX")
                self.assertEqual(val, expected_val)
                self.assertEqual(
                    self._diag_tuples(res),
                    [
                        (
                            "S002",
                            "warning",
                            f"Argument out of range for 'scaleX' in noise() (got {got_str}, {reason})",
                            ident,
                        )
                    ],
                )

    def test_direct_neg_zero_and_unbounded_non_finite(self):
        # Float parameter (adjust.rotation: [-180, 180]) preserves -0.0;
        # discrete int parameter (noise.speed: [-100, 100]) normalizes -0 to int 0.
        neg_zero_float = compile("search synth, filter\nnoise().adjust(rotation: -0).write(o0)\nrender(o0)")
        rotation = self._step_arg(neg_zero_float, "filter.adjust", "rotation")
        self.assertEqual(rotation, 0.0)
        self.assertLess(math.copysign(1.0, rotation), 0)
        self.assertEqual(neg_zero_float["diagnostics"], [])

        neg_zero_int = compile("search synth\nnoise(speed: -0).write(o0)\nrender(o0)")
        speed = self._step_arg(neg_zero_int, "synth.noise", "speed")
        self.assertEqual(speed, 0)
        self.assertIsInstance(speed, int)
        self.assertEqual(neg_zero_int["diagnostics"], [])

        unbounded_inf = compile("search synth\nnoise(loopOffset: 1 / 0).write(o0)\nrender(o0)")
        self.assertEqual([d["code"] for d in unbounded_inf["diagnostics"]], ["S016"])

        unbounded_nan = compile("search synth\nnoise(loopOffset: 0 / 0).write(o0)\nrender(o0)")
        self.assertEqual([d["code"] for d in unbounded_nan["diagnostics"]], ["S016"])

    def test_let_non_finite_scalars_json_clone_to_null_before_defaulting(self):
        for expr in ("1 / 0", "-1 / 0", "0 / 0"):
            with self.subTest(expr=expr):
                pos = compile(f"search synth\nlet x = {expr}\nnoise(scaleX: x).write(o0)\nrender(o0)")
                self.assertEqual(self._step_arg(pos, "synth.noise", "scaleX"), {"_varRef": "x", "value": 75})
                self.assertEqual(
                    self._diag_tuples(pos),
                    [
                        (
                            "S002",
                            "warning",
                            "Argument out of range for 'scaleX' in noise() (got null, requires a finite number)",
                            "[Number]",
                        )
                    ],
                )

                neg = compile(f"search synth, filter\nlet x = {expr}\nnoise().adjust(rotation: x).write(o0)\nrender(o0)")
                self.assertEqual(self._step_arg(neg, "filter.adjust", "rotation"), {"_varRef": "x", "value": 0})
                self.assertEqual([d["code"] for d in neg["diagnostics"]], ["S002"])

                # Negative min discrete int (noise.speed: [-100, 100]): non-finite emits S016
                neg_int = compile(f"search synth\nlet x = {expr}\nnoise(speed: x).write(o0)\nrender(o0)")
                self.assertEqual([d["code"] for d in neg_int["diagnostics"]], ["S016"])

                zero = compile(f"search synth, filter\nlet x = {expr}\nnoise().adjust(brightness: x).write(o0)\nrender(o0)")
                self.assertEqual(self._step_arg(zero, "filter.adjust", "brightness"), {"_varRef": "x", "value": 1})
                self.assertEqual([d["code"] for d in zero["diagnostics"]], ["S002"])

                # Discrete int parameter (loopOffset): non-finite values emit S016 on 2.x
                unbounded = compile(f"search synth\nlet x = {expr}\nnoise(loopOffset: x).write(o0)\nrender(o0)")
                self.assertEqual(
                    [d["code"] for d in unbounded["diagnostics"]],
                    ["S016"],
                )

    def test_let_chained_neg_zero_array_and_vec_json_cloning(self):
        chained = compile("search synth\nlet a = 1 / 0\nlet b = a\nnoise(scaleX: b).write(o0)\nrender(o0)")
        self.assertEqual(self._step_arg(chained, "synth.noise", "scaleX"), {"_varRef": "b", "value": 75})
        self.assertEqual(
            chained["diagnostics"][0]["message"],
            "Argument out of range for 'scaleX' in noise() (got null, requires a finite number)",
        )
        self.assertEqual(chained["diagnostics"][0]["identifier"], "[Number]")

        neg_zero_let = compile("search synth\nlet z = -0\nnoise(speed: z).write(o0)\nrender(o0)")
        val = self._step_arg(neg_zero_let, "synth.noise", "speed")
        self.assertEqual(val, {"_varRef": "z", "value": 0})
        self.assertGreater(math.copysign(1.0, val["value"]), 0)
        self.assertEqual(neg_zero_let["diagnostics"], [])

        arr_let = compile("search synth\nlet a = [1 / 0, -0]\nnoise(scaleX: a).write(o0)\nrender(o0)")
        arr = self._step_arg(arr_let, "synth.noise", "scaleX")
        self.assertEqual(arr, 75)
        self.assertEqual([d["code"] for d in arr_let["diagnostics"]], ["S002"])

        arr_let = compile("search synth\nlet a = [0, -0]\nnoise(scaleX: a).write(o0)\nrender(o0)")
        arr = self._step_arg(arr_let, "synth.noise", "scaleX")
        self.assertEqual(arr, [0, 0])
        # An eager copy keeps the negative zero its source held.
        self.assertLess(math.copysign(1.0, arr[1]), 0)
        self.assertEqual(arr_let["diagnostics"], [])

        vec_let = compile("search synth\nlet v = vec2(1 / 0, -0)\nmedia(imageSize: v).write(o0)\nrender(o0)")
        vec = self._step_arg(vec_let, "synth.media", "imageSize")
        self.assertEqual(vec, [1024, 1024])
        self.assertEqual([d["code"] for d in vec_let["diagnostics"]], ["S002"])

        vec_let = compile("search synth\nlet v = vec2(0, -0)\nmedia(imageSize: v).write(o0)\nrender(o0)")
        vec = self._step_arg(vec_let, "synth.media", "imageSize")
        self.assertEqual(vec, [0, 0])
        # The vector's copied component likewise keeps the signed zero.
        self.assertLess(math.copysign(1.0, vec[1]), 0)
        self.assertEqual(vec_let["diagnostics"], [])

        # Control: let-bound non-finite on boolean (null !== 0 -> True) and color (S002 [Number])
        bool_let = compile("search synth\nlet x = 1 / 0\nnoise(ridges: x).write(o0)\nrender(o0)")
        self.assertIs(self._step_arg(bool_let, "synth.noise", "ridges"), True)
        self.assertEqual(bool_let["diagnostics"], [])

        color_let = compile("search synth\nlet x = 1 / 0\nsolid(color: x).write(o0)\nrender(o0)")
        self.assertEqual(color_let["diagnostics"][0]["code"], "S002")
        self.assertEqual(color_let["diagnostics"][0]["identifier"], "[Number]")

    def test_let_bound_negative_zero_keeps_its_sign(self):
        """The eager copy preserves a negative zero the source AST held."""
        result = compile("search synth\nlet z = -0\nnoise(hueRange: z).write(o0)\nrender(o0)")
        val = self._step_arg(result, "synth.noise", "hueRange")
        self.assertEqual(val["_varRef"], "z")
        self.assertLess(math.copysign(1.0, val["value"]), 0)
        self.assertEqual(result["diagnostics"], [])

    def test_let_non_finite_define_promotion_rejects_int_with_s016(self):
        from noisemaker_blender.compiler import CompilationError, compile_graph

        huge = "1" + "0" * 400
        cases = (
            ("noise", "loopOffset", "LOOP_OFFSET"),
            ("noise", "type", "NOISE_TYPE"),
            ("shape", "loopAOffset", "LOOP_A_OFFSET"),
        )
        for effect, param, define_name in cases:
            for expr in ("1 / 0", "-1 / 0", "0 / 0", huge, f"{huge} - {huge}"):
                with self.subTest(effect=effect, param=param, expr=expr):
                    with self.assertRaises(CompilationError) as ctx:
                        compile_graph(
                            f"search synth\nlet v = {expr}\n{effect}({param}: v).write(o0)\nrender(o0)\n"
                        )
                    self.assertTrue(
                        any(d.get("code") == "S016" for d in ctx.exception.diagnostics),
                        ctx.exception.diagnostics,
                    )

            with self.subTest(effect=effect, param=param, expr="42"):
                graph = compile_graph(
                    f"search synth\nlet v = 42\n{effect}({param}: v).write(o0)\nrender(o0)\n"
                )
                render_pass = graph["passes"][0]
                self.assertEqual(render_pass["defines"][define_name], 42)
                self.assertNotIn(param, render_pass["uniforms"])
                self.assertIn(f"__{define_name}_42", render_pass["program"])


if __name__ == "__main__":
    unittest.main()
