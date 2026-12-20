#!/usr/bin/env python3
"""Compiler parity tests for DSL compilation and graph generation."""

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
    """vec2(x, y) on a vec2 parameter and vec3(...)/vec4(...) on a color
    parameter give the written components (upstream bf66e1b8; 688794ac). Any
    other form, including a wrong component count or keyword arguments, gives
    S002 and the default."""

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

    def test_vec4_on_a_color_parameter_sets_the_components(self):
        # Color constructors preserve the supplied components independently of
        # the parameter's default length (upstream 688794ac).
        result = compile("search synth\nremap(bgColor: vec4(0.2, 0.4, 0.6, 1.0)).write(o0)\nrender(o0)")
        self.assertEqual(result.get("diagnostics"), [])
        args = result["plans"][0]["chain"][0]["args"]
        self.assertEqual(args["bgColor"], [0.2, 0.4, 0.6, 1.0])

    def test_vec3_on_a_color_parameter_sets_the_components(self):
        result = compile("search synth\nsolid(color: vec3(0.3, 0.2, 0.25)).write(o0)\nrender(o0)")
        self.assertEqual(result.get("diagnostics"), [])
        args = result["plans"][0]["chain"][0]["args"]
        self.assertEqual(args["color"], [0.3, 0.2, 0.25])

    def test_a_color_array_literal_and_its_constructor_agree(self):
        for color in ("[0.3, 0.2, 0.25]", "vec3(0.3, 0.2, 0.25)"):
            result = compile("search synth\nsolid(color: %s).write(o0)\nrender(o0)" % color)
            self.assertEqual(result.get("diagnostics"), [], color)
            self.assertEqual(
                result["plans"][0]["chain"][0]["args"]["color"], [0.3, 0.2, 0.25], color)

    def test_vec4_on_a_color_parameter_keeps_four_components(self):
        result = compile("search synth\nsolid(color: vec4(0.3, 0.2, 0.25, 0.4)).write(o0)\nrender(o0)")
        self.assertEqual(result.get("diagnostics"), [])
        self.assertEqual(result["plans"][0]["chain"][0]["args"]["color"], [0.3, 0.2, 0.25, 0.4])

    def test_malformed_color_constructors_take_the_default_branch(self):
        for color in ("vec2(0.3, 0.2)", "vec3(0.3, 0.2)", "vec3(0.3, 0.2, 0.25, 0.4)",
                      "vec4(0.3, 0.2, 0.25)", "vec4(0.3, 0.2, 0.25, 0.4, 1)"):
            result = compile("search synth\nsolid(color: %s).write(o0)\nrender(o0)" % color)
            self.assertEqual([d["code"] for d in result.get("diagnostics") or []], ["S002"], color)
            self.assertEqual(
                result["plans"][0]["chain"][0]["args"]["color"], [0.5, 0.5, 0.5], color)

    def test_malformed_color_constructors_fall_back_to_the_effect_default(self):
        result = compile(
            "search synth, filter\nsolid().tint(color: vec4(0.3, 0.2, 0.25)).write(o0)\nrender(o0)")
        self.assertEqual([d["code"] for d in result.get("diagnostics") or []], ["S002"])
        self.assertEqual(result["plans"][0]["chain"][1]["args"]["color"], [1, 1, 1])

    def test_kwargs_on_a_correctly_sized_color_constructor_fall_back(self):
        for size, components in ((3, "0.3, 0.2, 0.25"), (4, "0.3, 0.2, 0.25, 0.4")):
            with self.subTest(size=size):
                result = compile(
                    "search synth\n"
                    "let c = vec%d(pad: 1)\n"
                    "solid(color: c(%s)).write(o0)\n"
                    "render(o0)" % (size, components))
                self.assertEqual(
                    [d["code"] for d in result.get("diagnostics") or []], ["S002"])
                self.assertEqual(
                    result["plans"][0]["chain"][0]["args"]["color"], [0.5, 0.5, 0.5])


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

        self.assertEqual(graph["passes"][0]["defines"], {"LOOP_OFFSET": 300, "NOISE_TYPE": 10})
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
                "message": "Unexpected character '@' at line 1 col 17",
                "location": {"line": 2, "column": 8},
                "span": {"start": 16, "end": 17},
            },
            {
                "name": "source coordinates after an escaped LF in a string",
                "source": '"a\\\nb" @',
                "code": "L001",
                "message": "Unexpected character '@' at line 1 col 8",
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
            "heightmap3d(heightTex: read(o1), tex: read(o2))\n"
            "  .renderLandscape3d(filtering: isosurface).write(o0)\n"
            "render(o0)\n"
        )
        graph_iso = compile_graph(dsl_iso)
        pass_iso = next(p for p in graph_iso["passes"] if "landscape" in p.get("program", ""))
        self.assertEqual(pass_iso["defines"].get("FILTERING"), 0)

        dsl_vox = (
            "search synth, synth3d, render\n"
            "noise(colorMode: mono).write(o1)\n"
            "gradient().write(o2)\n"
            "heightmap3d(heightTex: read(o1), tex: read(o2))\n"
            "  .renderLandscape3d(filtering: voxel).write(o0)\n"
            "render(o0)\n"
        )
        graph_vox = compile_graph(dsl_vox)
        pass_vox = next(p for p in graph_vox["passes"] if "landscape" in p.get("program", ""))
        self.assertEqual(pass_vox["defines"].get("FILTERING"), 1)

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
            ("invalid namespace", "search bogus", "Invalid namespace 'bogus' at line 1 col 8. Valid namespaces: io, classicNoisedeck, synth, mixer, filter, render, points, synth3d, filter3d, user", 1, 8),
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
            ("positional then keyword", "search synth\ndiagProbe(1, x: 2)", "Cannot mix positional and keyword arguments at line 2 col 14", 2, 14),
            ("keyword then positional", "search synth\ndiagProbe(x: 1, 2)", "Cannot mix positional and keyword arguments at line 2 col 17", 2, 17),
            ("CRLF tab and UTF-16", "// 😀\r\nsearch synth\r\n\tdiagProbe(1, x: 2)", "Cannot mix positional and keyword arguments at line 3 col 15", 3, 15),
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
            "search synth\ndiagProbe(1, x: 2)",
            "search synth\ndiagProbe(x: 1, 2)",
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

    def test_comments_in_effect_calls_and_arrays_and_extra_positional_warning(self):
        ast = parse(lex("search synth\nlet values = [1, /* second */ 2, /* end */ ]"))
        self.assertEqual([node["value"] for node in ast["vars"][0]["expr"]["elements"]], [1, 2])
        line = "solid(/* color */ #ff0000, 1, 42).write(o0)"
        compiled = compile(f"search synth\n{line}\nrender(o0)")
        self.assertEqual(compiled["diagnostics"], [{
            "code": "S009", "severity": "warning",
            "message": "Too many positional arguments for solid(): 'solid' takes 2",
            "location": {"line": 2, "column": line.index("42") + 1},
            "identifier": "42",
        }])
        self.assertEqual(compiled["render"], "o0")

    def test_extra_positional_warning_keeps_location_through_a_let_binding(self):
        source = "search synth\nlet recipe = solid(#f00, 1, probe())\nrecipe().write(o0)\nrender(o0)"
        compiled = compile(source)
        self.assertEqual(compiled["diagnostics"], [{
            "code": "S009", "severity": "warning",
            "message": "Too many positional arguments for solid(): 'solid' takes 2",
            "location": {"line": 2, "column": 29},
            "identifier": "probe",
        }])

    def test_registered_effect_definitions_satisfy_specification(self):
        from noisemaker_blender.compiler import registry

        registry.load()
        effects = registry.all_effects()
        self.assertEqual(len(effects), 210)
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

    def test_resolve_pass_viewport_omitted_and_zero_origins_resolve_to_0(self):
        from noisemaker_blender.runtime.pipeline import resolve_pass_viewport

        cases = [
            ({"width": 32, "height": 32}, {}, {"x": 0, "y": 0, "w": 32, "h": 32}),
            ({"x": 0, "y": 0, "width": 32, "height": 32}, {}, {"x": 0, "y": 0, "w": 32, "h": 32}),
            ({"w": 24, "h": 20}, {}, {"x": 0, "y": 0, "w": 24, "h": 20}),
            ({"x": "0%", "y": "25%", "width": "50%", "height": "50%"}, {}, {"x": 0, "y": 16, "w": 32, "h": 32}),
            ({"x": -4, "y": -2, "width": 16, "height": 16}, {}, {"x": 0, "y": 0, "w": 16, "h": 16}),
            ({"width": {"param": "volumeSize", "default": 32},
              "height": {"param": "volumeSize", "power": 2, "default": 1024}},
             {"volumeSize": 32}, {"x": 0, "y": 0, "w": 32, "h": 1024}),
            ({"x": {"param": "ox", "paramDefault": 0}, "y": {"param": "oy", "paramDefault": 0},
              "width": 16, "height": 12}, {"ox": 0, "oy": 0}, {"x": 0, "y": 0, "w": 16, "h": 12}),
        ]
        for viewport, uniforms, expected in cases:
            with self.subTest(viewport=viewport):
                pass_obj = {"viewport": viewport, "uniforms": uniforms}
                resolved = resolve_pass_viewport(pass_obj, 64, 64)
                self.assertEqual(pass_obj["viewportResolved"], expected)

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
        self.assertEqual(resolve_dimension("50%", 256), 128)
        self.assertEqual(resolve_dimension("25%", 256), 64)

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


class NonFiniteNumericTests(unittest.TestCase):
    """GAP-016: direct and let-bound non-finite numeric arguments match the
    reference compiler (structural clone, finite check, JS number strings in
    S002, default fallback, and falsy NaN identifier extraction)."""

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

    def test_direct_non_finite_scalars_fall_back_to_the_default(self):
        cases = [
            ("1 / 0", "Infinity", "Infinity"),
            ("-1 / 0", "-Infinity", "-Infinity"),
            ("0 / 0", "NaN", "[Number]"),
        ]
        for expr, got_str, ident in cases:
            with self.subTest(expr=expr):
                res = compile(f"search synth\nnoise(scaleX: {expr}).write(o0)\nrender(o0)")
                self.assertEqual(self._step_arg(res, "synth.noise", "scaleX"), 75)
                self.assertEqual(
                    self._diag_tuples(res),
                    [
                        (
                            "S002",
                            "warning",
                            f"Argument out of range for 'scaleX' in noise() (got {got_str}, requires a finite number)",
                            ident,
                        )
                    ],
                )

        neg_zero = compile("search synth\nnoise(scaleX: -0).write(o0)\nrender(o0)")
        self.assertEqual(self._step_arg(neg_zero, "synth.noise", "scaleX"), 1)
        self.assertEqual(
            self._diag_tuples(neg_zero),
            [
                (
                    "S002",
                    "warning",
                    "Argument out of range for 'scaleX' in noise() (got 0, clamped to 1)",
                    "[Number]",
                )
            ],
        )

    def test_unknown_vec2_identifier_reports_s003(self):
        res = compile("search synth\nmedia(imageSize: missingVar).write(o0)\nrender(o0)")
        self.assertEqual([d["code"] for d in res["diagnostics"]], ["S003"])
        self.assertEqual(self._step_arg(res, "synth.media", "imageSize"), [1024, 1024])

    def test_substituted_vec2_call_with_kwargs_reports_s002(self):
        res = compile(
            "search synth\nlet dims = vec2(8, 12)\n"
            "media(imageSize: dims(extra: 1)).write(o0)\nrender(o0)"
        )
        self.assertEqual([d["code"] for d in res["diagnostics"]], ["S002"])
        self.assertEqual(res["plans"][0]["chain"][0]["args"]["imageSize"], [1024, 1024])

    def test_substituted_vec2_call_without_kwargs_is_accepted(self):
        res = compile(
            "search synth\nlet dims = vec2(8, 12)\n"
            "media(imageSize: dims()).write(o0)\nrender(o0)"
        )
        self.assertEqual([d["code"] for d in res["diagnostics"]], [])
        self.assertEqual(res["plans"][0]["chain"][0]["args"]["imageSize"], [8, 12])

    def test_state_value_vec2_argument_reports_s002(self):
        for expr in ("time", "resolution", "mouse", "seed"):
            with self.subTest(expr=expr):
                res = compile("search synth\nmedia(imageSize: %s).write(o0)\nrender(o0)" % expr)
                self.assertEqual([d["code"] for d in res["diagnostics"]], ["S002"])
                self.assertEqual(self._step_arg(res, "synth.media", "imageSize"), [1024, 1024])

    def test_color_constructor_non_finite_takes_the_default(self):
        for expr in ("vec3(1 / 0, 0, 0)", "vec4(1 / 0, 0, 0, 1)", "vec3(0 / 0, 0, 0)"):
            with self.subTest(expr=expr):
                res = compile(
                    f"search synth, filter\nnoise().tint(color: {expr}).write(o0)\nrender(o0)"
                )
                self.assertEqual(self._step_arg(res, "filter.tint", "color"), [1, 1, 1])
                self.assertEqual(len(res["diagnostics"]), 1)
                self.assertEqual(res["diagnostics"][0]["code"], "S002")
                self.assertIn("requires a finite number", res["diagnostics"][0]["message"])

    def test_direct_neg_zero_and_unbounded_non_finite(self):
        neg_zero = compile("search synth\nnoise(speed: -0).write(o0)\nrender(o0)")
        speed = self._step_arg(neg_zero, "synth.noise", "speed")
        self.assertEqual(speed, 0.0)
        self.assertLess(math.copysign(1.0, speed), 0)
        self.assertEqual(neg_zero["diagnostics"], [])

        for expr, got_str, ident in (("1 / 0", "Infinity", "Infinity"), ("0 / 0", "NaN", "[Number]")):
            with self.subTest(expr=expr):
                res = compile(f"search synth\nnoise(loopOffset: {expr}).write(o0)\nrender(o0)")
                self.assertEqual(self._step_arg(res, "synth.noise", "loopOffset"), 300)
                self.assertEqual(
                    self._diag_tuples(res),
                    [
                        (
                            "S002",
                            "warning",
                            f"Argument out of range for 'loopOffset' in noise() (got {got_str}, requires a finite number)",
                            ident,
                        )
                    ],
                )

    def test_let_non_finite_scalars_fall_back_to_defaults(self):
        cases = {
            "1 / 0": {"scaleX": 75, "speed": 25, "brightness": 1, "loopOffset": 300},
            "-1 / 0": {"scaleX": 75, "speed": 25, "brightness": 1, "loopOffset": 300},
            "0 / 0": {"scaleX": 75, "speed": 25, "brightness": 1, "loopOffset": 300},
        }
        got = {"1 / 0": "Infinity", "-1 / 0": "-Infinity", "0 / 0": "NaN"}
        identifiers = {"1 / 0": "Infinity", "-1 / 0": "-Infinity", "0 / 0": "[Number]"}
        for expr, expected in cases.items():
            with self.subTest(expr=expr):
                pos = compile(f"search synth\nlet x = {expr}\nnoise(scaleX: x).write(o0)\nrender(o0)")
                self._assert_let_value(self._step_arg(pos, "synth.noise", "scaleX"), expected["scaleX"])
                self.assertEqual(
                    self._diag_tuples(pos),
                    [
                        (
                            "S002",
                            "warning",
                            "Argument out of range for 'scaleX' in noise() "
                            f"(got {got[expr]}, requires a finite number)",
                            identifiers[expr],
                        )
                    ],
                )

                speed = compile(f"search synth\nlet x = {expr}\nnoise(speed: x).write(o0)\nrender(o0)")
                self._assert_let_value(self._step_arg(speed, "synth.noise", "speed"), expected["speed"])
                self.assertEqual(len(speed["diagnostics"]), 1)

                zero = compile(
                    f"search synth, filter\nlet x = {expr}\nnoise().adjust(brightness: x).write(o0)\nrender(o0)"
                )
                self._assert_let_value(self._step_arg(zero, "filter.adjust", "brightness"), expected["brightness"])
                self.assertEqual(len(zero["diagnostics"]), 1)

                unbounded = compile(f"search synth\nlet x = {expr}\nnoise(loopOffset: x).write(o0)\nrender(o0)")
                self._assert_let_value(self._step_arg(unbounded, "synth.noise", "loopOffset"), expected["loopOffset"])
                self.assertEqual(len(unbounded["diagnostics"]), 1)

    def _assert_let_value(self, actual, expected):
        self.assertEqual(actual["_varRef"], "x")
        if expected == "NaN":
            self.assertTrue(isinstance(actual["value"], float) and math.isnan(actual["value"]))
        else:
            self.assertEqual(actual["value"], expected)

    def test_let_chained_neg_zero_array_and_vec_values_survive(self):
        chained = compile("search synth\nlet a = 1 / 0\nlet b = a\nnoise(scaleX: b).write(o0)\nrender(o0)")
        self.assertEqual(self._step_arg(chained, "synth.noise", "scaleX"), {"_varRef": "b", "value": 75})
        self.assertEqual(
            chained["diagnostics"][0]["message"],
            "Argument out of range for 'scaleX' in noise() (got Infinity, requires a finite number)",
        )
        self.assertEqual(chained["diagnostics"][0]["identifier"], "Infinity")

        neg_zero_let = compile("search synth\nlet z = -0\nnoise(speed: z).write(o0)\nrender(o0)")
        val = self._step_arg(neg_zero_let, "synth.noise", "speed")
        self.assertEqual(val, {"_varRef": "z", "value": 0})
        self.assertLess(math.copysign(1.0, val["value"]), 0)
        self.assertEqual(neg_zero_let["diagnostics"], [])

        arr_let = compile("search synth\nlet a = [1 / 0, -0]\nnoise(scaleX: a).write(o0)\nrender(o0)")
        self.assertEqual(self._step_arg(arr_let, "synth.noise", "scaleX"), 75)
        self.assertEqual(len(arr_let["diagnostics"]), 1)
        self.assertEqual(arr_let["diagnostics"][0]["code"], "S002")

        vec_let = compile("search synth\nlet v = vec2(1 / 0, -0)\nmedia(imageSize: v).write(o0)\nrender(o0)")
        self.assertEqual(self._step_arg(vec_let, "synth.media", "imageSize"), [1024, 1024])
        self.assertEqual(len(vec_let["diagnostics"]), 1)
        self.assertEqual(vec_let["diagnostics"][0]["code"], "S002")

        bool_let = compile("search synth\nlet x = 1 / 0\nnoise(ridges: x).write(o0)\nrender(o0)")
        self.assertIs(self._step_arg(bool_let, "synth.noise", "ridges"), True)
        self.assertEqual(bool_let["diagnostics"], [])

        color_let = compile("search synth\nlet x = 1 / 0\nsolid(color: x).write(o0)\nrender(o0)")
        self.assertEqual(color_let["diagnostics"][0]["code"], "S002")
        self.assertEqual(color_let["diagnostics"][0]["identifier"], "Infinity")

    def test_let_non_finite_define_promotion_uses_the_default(self):
        import json
        from noisemaker_blender.compiler import compile_graph

        huge = "1" + "0" * 400
        exprs = ("1 / 0", "-1 / 0", "0 / 0", huge, f"{huge} - {huge}")
        cases = (
            ("noise", "loopOffset", "LOOP_OFFSET", 300),
            ("noise", "type", "NOISE_TYPE", 10),
            ("shape", "loopAOffset", "LOOP_A_OFFSET", 40),
        )
        for effect, param, define_name, default in cases:
            for expr in exprs:
                with self.subTest(effect=effect, param=param, expr=expr):
                    graph = compile_graph(
                        f"search synth\nlet v = {expr}\n{effect}({param}: v).write(o0)\nrender(o0)\n"
                    )
                    render_pass = graph["passes"][0]
                    self.assertIn(f"__{define_name}_{default}", render_pass["program"])
                    self.assertEqual(render_pass["defines"][define_name], default)
                    self.assertNotIn(param, render_pass["uniforms"])
                    self.assertEqual(json.loads(json.dumps(graph, allow_nan=False)), graph)

            with self.subTest(effect=effect, param=param, expr="42"):
                graph = compile_graph(
                    f"search synth\nlet v = 42\n{effect}({param}: v).write(o0)\nrender(o0)\n"
                )
                render_pass = graph["passes"][0]
                self.assertEqual(render_pass["defines"][define_name], 42)
                self.assertNotIn(param, render_pass["uniforms"])
                self.assertIn(f"__{define_name}_42", render_pass["program"])
