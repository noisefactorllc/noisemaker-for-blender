#!/usr/bin/env python3
"""W26 D25.4 real scalar division and nested iterate()/replicate() binders.

Checked against the 2.x compiler in ``blender/noisemaker_blender/compiler``:

* ``reference/01-dsl-frontend.md`` §4.4 folds ``+ - * / %`` at parse time in
  IEEE-754 binary64: division is float division (``1 / 4`` is ``0.25``, never
  integer ``0``), the fold is left-to-right, and parenthesised number
  expressions and ``Math.PI`` are the other foldable primaries.
* ``1 / 0`` must not raise ``ZeroDivisionError``. The parser keeps the node as
  ``{"type": "Binary", "op": "/"}`` (``parser._js_binary_number`` computes the
  JS double, but a zero divisor / non-finite result is deferred so the value
  never reaches the AST); the deferred node raises ``draws.DrawError`` with
  ``non_finite=True`` only at draw time. ``compile()`` therefore reports one
  ``S002`` warning and keeps the parameter default.
* §4.2 keeps keyword arguments as AST value nodes and ``parse_call`` marks a
  call that mixes positionals with kwargs as ``_mixedArgs``; ``iterate(i: 4,
  ...)`` / ``replicate(copies: 3, ...)`` arrive as ``Call`` nodes with a
  ``kwargs`` dict, and binder field access (``i.index``, ``i.pos``,
  ``i.count``) is a ``Member`` node whose dotted ``path`` survives nesting.
  Arithmetic over a runtime binder member is deferred by
  ``parser.is_runtime_member`` (a deliberate W26 Phase 1 divergence from §4.4,
  documented in ``test_dsl_scene_composition_2x``), so ``i.index * 2`` parses.
* ``time`` is a state value, not a binder: a bare ``time`` resolves to a state
  descriptor, while the same ident wrapped in a non-registered ``replicate()``
  falls back to the parameter default with an ``S002`` warning. ``time`` is a
  plain ``Ident``, so ``time / 2`` alone is still a ``P001`` while
  ``i.count + time`` (Member + Ident) parses because one operand defers.
* ``_make_number`` normalises an integral float to ``int`` (``4 / 2`` -> ``2``)
  but keeps ``-0.0`` as a float; ``_to_js_number`` absorbs ``OverflowError``,
  so an overflowing fold yields ``Infinity`` and folds into the same ``S002``.

Stdlib ``unittest`` only; no Blender, no GL, no reference harness, no
``NM_REFERENCE_ROOT``.
"""

import math
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "blender"))

from noisemaker_blender.compiler import draws                      # noqa: E402
from noisemaker_blender.compiler.compile import compile as dsl_compile  # noqa: E402
from noisemaker_blender.compiler.lexer import lex                  # noqa: E402
from noisemaker_blender.compiler.parser import parse               # noqa: E402


def program(expr):
    """A minimal synth program whose first kwarg is ``expr``."""
    return "search synth\nnoise(scaleX: %s).write(o0)\nrender(o0)\n" % expr


def kwarg(expr):
    """Parse ``expr`` and return the unvalidated AST node for ``scaleX``."""
    ast = parse(lex(program(expr)))
    return ast["plans"][0]["chain"][0]["kwargs"]["scaleX"]


def raw_value(expr):
    """Folded ``Number.value`` for ``expr`` (fails loudly if it did not fold)."""
    return kwarg(expr)["value"]


def compiled(expr):
    """Compile and return ``(args, diagnostics)`` for the first chain step."""
    result = dsl_compile(program(expr))
    step = result["plans"][0]["chain"][0]
    return step["args"], result["diagnostics"]


def member_paths(node, found):
    """Collect every dotted ``Member`` path inside ``node`` (depth-first)."""
    if isinstance(node, dict):
        if node.get("type") == "Member" and isinstance(node.get("path"), list):
            found.append(list(node["path"]))
        for value in node.values():
            member_paths(value, found)
    elif isinstance(node, list):
        for value in node:
            member_paths(value, found)
    return found


class RealScalarDivisionTests(unittest.TestCase):
    """§4.4 folds ``/`` as binary64 float division."""

    def test_quarter_is_point_two_five(self):
        value = raw_value("1 / 4")
        self.assertEqual(value, 0.25)
        self.assertIsInstance(value, float)

    def test_negative_operand_keeps_fraction(self):
        self.assertEqual(raw_value("-3 / 2"), -1.5)
        self.assertEqual(raw_value("3 / -2"), -1.5)
        self.assertEqual(raw_value("-3 / -2"), 1.5)

    def test_no_integer_truncation(self):
        # A Python ``//`` or int() port would give 0 and 1 for these two.
        self.assertNotEqual(raw_value("1 / 4"), 0)
        self.assertNotEqual(raw_value("3 / 2"), 1)
        self.assertEqual(raw_value("7 / 2"), 3.5)
        self.assertEqual(raw_value("1 / 3"), 1.0 / 3.0)

    def test_integral_result_normalised_to_int(self):
        value = raw_value("4 / 2")
        self.assertEqual(value, 2)
        self.assertIsInstance(value, int)

    def test_fold_is_left_to_right(self):
        # 3 / 4 * 2 == (3 / 4) * 2 == 1.5
        self.assertEqual(raw_value("3 / 4 * 2"), 1.5)
        self.assertEqual(raw_value("1 / 4 + 1 / 4"), 0.5)
        self.assertEqual(raw_value("(1 / 4) * 4"), 1)
        self.assertEqual(raw_value("1 / 4 * 4 / 2"), 0.5)

    def test_grouping_and_math_pi_fold(self):
        self.assertEqual(raw_value("((((1 / 4))))"), 0.25)
        self.assertEqual(raw_value("Math.PI / 4"), math.pi / 4)

    def test_division_folds_before_validation_clamps(self):
        # 0.25 is below noise()'s scaleX floor of 1, so the fold reaches the
        # validator intact and is clamped with an S002 that names the 0.25.
        args, diags = compiled("1 / 4")
        self.assertEqual(args["scaleX"], 1)
        self.assertEqual([d["code"] for d in diags], ["S002"])
        self.assertIn("got 0.25", diags[0]["message"])

    def test_integral_division_reaches_args_unclamped(self):
        args, diags = compiled("8 / 4")
        self.assertEqual(args["scaleX"], 2)
        self.assertEqual(diags, [])

    def test_zero_dividend_and_negative_zero_sign(self):
        # _make_number normalises 0.0 to int 0 but must keep -0.0 as a float:
        # the sign survives folding even though JS prints both as "0".
        value = raw_value("0 / 4")
        self.assertEqual(value, 0)
        self.assertIsInstance(value, int)
        negative = raw_value("-0 / 4")
        self.assertEqual(negative, 0)
        self.assertIsInstance(negative, float)
        self.assertEqual(math.copysign(1, negative), -1.0)

    def test_fractional_divisor_and_chained_products(self):
        self.assertEqual(raw_value("7 / 0.5"), 14)
        # 5 / 2 * 2 == (5 / 2) * 2 == 5.0, an int after _make_number.
        self.assertEqual(raw_value("5 / 2 * 2"), 5)
        self.assertEqual(raw_value("3 / 1.5"), 2)

    def test_partial_fold_keeps_the_folded_left_operand(self):
        # ``1 / 4 / 0`` must fold the leading pair to 0.25 and defer only the
        # final division, so the left child is a Number, not the literal 1.
        node = kwarg("1 / 4 / 0")
        self.assertEqual((node["type"], node["op"]), ("Binary", "/"))
        self.assertEqual((node["left"]["type"], node["left"]["value"]), ("Number", 0.25))
        self.assertEqual(node["right"]["value"], 0)

    def test_huge_literal_products_overflow_to_infinity_not_traceback(self):
        # _to_js_number catches OverflowError, so an overflowing fold matches
        # JS Infinity and lands in the same S002 clamp as 1 / 0.
        args, diags = compiled("1" + "0" * 400 + " * " + "1" + "0" * 400)
        self.assertEqual(args["scaleX"], 75)
        self.assertEqual([d["code"] for d in diags], ["S002"])
        self.assertIn("got Infinity", diags[0]["message"])


class DivisionByZeroTests(unittest.TestCase):
    """``1 / 0`` is deferred to a Binary node, never a Python exception."""

    def test_zero_divisor_is_a_deferred_binary_node(self):
        for expr in ("1 / 0", "-1 / 0", "0 / 0", "1 / -0", "0 / -0", "1 / (1 - 1)"):
            with self.subTest(expr=expr):
                node = kwarg(expr)
                self.assertEqual((node["type"], node["op"]), ("Binary", "/"))
                self.assertEqual(node["left"]["type"], "Number")

    def test_parse_never_raises_zero_division_error(self):
        for expr in ("1 / 0", "-1 / 0", "0 / 0", "1 / -0", "2 / (1 / 0)", "1 / 0 / 0"):
            with self.subTest(expr=expr):
                try:
                    node = kwarg(expr)
                except ZeroDivisionError:  # pragma: no cover - the bug under test
                    self.fail("%s raised ZeroDivisionError while parsing" % expr)
                self.assertEqual(node["type"], "Binary")

    def test_deferred_node_raises_at_draw_time(self):
        for expr in ("1 / 0", "-1 / 0", "0 / 0"):
            with self.subTest(expr=expr):
                with self.assertRaises(draws.DrawError) as ctx:
                    draws.resolve(kwarg(expr), 3, "k", {}, None, {}, None)
                self.assertEqual(str(ctx.exception), "division by zero")
                self.assertTrue(ctx.exception.non_finite)

    def test_modulo_by_zero_is_deferred_too(self):
        node = kwarg("1 % 0")
        self.assertEqual((node["type"], node["op"]), ("Binary", "%"))
        with self.assertRaises(draws.DrawError) as ctx:
            draws.resolve(node, 3, "k", {}, None, {}, None)
        self.assertEqual(str(ctx.exception), "modulo by zero")

    def test_compile_warns_s002_not_traceback(self):
        for expr, spelling in (("1 / 0", "Infinity"),
                               ("-1 / 0", "-Infinity"),
                               ("0 / 0", "NaN")):
            with self.subTest(expr=expr):
                args, diags = compiled(expr)
                self.assertEqual(args["scaleX"], 75)
                self.assertEqual(len(diags), 1)
                self.assertEqual((diags[0]["code"], diags[0]["severity"]),
                                 ("S002", "warning"))
                self.assertIn("got %s" % spelling, diags[0]["message"])

    def test_finite_division_in_a_let_still_folds(self):
        src = ("search synth\nlet d = 1 / 4\n"
               "noise(scaleX: d).write(o0)\nrender(o0)\n")
        ast = parse(lex(src))
        self.assertEqual(ast["vars"][0]["expr"]["value"], 0.25)

    def test_deferred_node_inside_array_and_vec_stays_nested(self):
        # The deferral is not lifted by a container: the ArrayLiteral element and
        # the vec2() argument keep a Binary child, and compile() warns once.
        array = kwarg("[1 / 4, 1 / 0]")
        self.assertEqual(array["type"], "ArrayLiteral")
        self.assertEqual(array["elements"][0]["value"], 0.25)
        self.assertEqual(array["elements"][1]["type"], "Binary")
        self.assertEqual(array["elements"][1]["right"]["value"], 0)
        self.assertEqual(kwarg("vec2(1 / 0, 1)")["args"][0]["type"], "Binary")
        self.assertEqual(kwarg("cos(1 / 0)")["args"][0]["type"], "Binary")
        args, diags = compiled("[1 / 4, 1 / 0]")
        self.assertEqual(args["scaleX"], 75)
        self.assertEqual([d["code"] for d in diags], ["S002"])
        self.assertEqual(diags[0]["identifier"], "Infinity")

    def test_right_nested_division_by_zero_defers(self):
        # ``1 / (1 / 0)``: the right operand is itself deferred, so the outer
        # division cannot fold and no ZeroDivisionError escapes the parse.
        node = kwarg("1 / (1 / 0)")
        self.assertEqual(node["type"], "Binary")
        self.assertEqual(node["right"]["type"], "Binary")
        self.assertEqual(kwarg("1 / 0 / 0")["type"], "Binary")


class BinderExpressionTests(unittest.TestCase):
    """``iterate``/``replicate`` keep kwargs and dotted binder paths nested."""

    def test_iterate_kwarg_and_member_survive_parse(self):
        call = kwarg("iterate(i: 4, i.index)")
        self.assertEqual((call["type"], call["name"]), ("Call", "iterate"))
        self.assertEqual(call["kwargs"]["i"]["value"], 4)
        self.assertTrue(call["_mixedArgs"])
        self.assertEqual(call["args"], [{"type": "Member", "path": ["i", "index"]}])
        self.assertEqual(member_paths(call, []), [["i", "index"]])

    def test_replicate_kwarg_and_member_survive_parse(self):
        call = kwarg("replicate(copies: 3, i.count)")
        self.assertEqual(call["name"], "replicate")
        self.assertEqual(call["kwargs"]["copies"]["value"], 3)
        self.assertTrue(call["_mixedArgs"])
        self.assertEqual(member_paths(call, []), [["i", "count"]])

    def test_all_binder_fields(self):
        for field in ("index", "pos", "count"):
            with self.subTest(field=field):
                paths = member_paths(kwarg("iterate(i: 4, i.%s)" % field), [])
                self.assertEqual(paths, [["i", field]])

    def test_nested_iterate_replicate_keeps_both_binders(self):
        call = kwarg("iterate(i: 4, replicate(j: 3, j.index))")
        self.assertEqual(call["name"], "iterate")
        self.assertEqual(call["kwargs"]["i"]["value"], 4)
        inner = call["args"][0]
        self.assertEqual((inner["name"], inner["kwargs"]["j"]["value"]),
                         ("replicate", 3))
        self.assertEqual(member_paths(call, []), [["j", "index"]])

    def test_three_deep_nesting(self):
        call = kwarg("iterate(i: 4, replicate(copies: 3, iterate(k: 2, k.count)))")
        self.assertEqual(member_paths(call, []), [["k", "count"]])
        self.assertEqual(call["args"][0]["args"][0]["name"], "iterate")

    def test_member_is_not_flattened_into_its_binder_ident(self):
        # ``i.index`` is a single Member with a 2-segment path; a Member/Binary
        # confusion would leave ``i`` behind as a bare Ident.
        node = kwarg("iterate(i: 4, i.index)")
        self.assertEqual(node["args"][0]["type"], "Member")
        self.assertEqual(node["args"][0]["path"], ["i", "index"])
        self.assertNotIn("name", node["args"][0])

    def test_arithmetic_over_a_binder_is_deferred_not_rejected(self):
        # §4.4 would reject a non-number operand, but is_runtime_member defers
        # the iterate()/replicate() counter so W26 Phase 1 scenes parse.
        for expr in ("iterate(i: 4, i.index * 2)",
                     "iterate(i: 4, i.pos / 2)",
                     "iterate(i: 4, replicate(j: 3, i.index + j.index))",
                     "iterate(i: 4, 1 / i.count)"):
            with self.subTest(expr=expr):
                call = kwarg(expr)
                self.assertEqual(call["type"], "Call")
                self.assertTrue(member_paths(call, []), "binder path lost")

    def test_static_non_number_arithmetic_stays_a_parse_error(self):
        # The deferral is narrow: Math.E and enum leaves keep the hard P001.
        for expr in ("Math.E + 1", "palette.x * 2", "cos(1) * 2"):
            with self.subTest(expr=expr):
                with self.assertRaises(SyntaxError) as ctx:
                    kwarg(expr)
                self.assertEqual(ctx.exception.diagnostic["code"], "P001")
                self.assertEqual(ctx.exception.diagnostic["message"], "Expected number")

    def test_binder_member_falls_back_with_warning(self):
        # A binder member is neither an enum nor a state value, so the numeric
        # resolver warns S002 and keeps the parameter default; no exception.
        for expr in ("iterate(i: 4, i.index)",
                     "iterate(i: 4, i.pos)",
                     "replicate(copies: 3, i.count)"):
            with self.subTest(expr=expr):
                args, diags = compiled(expr)
                self.assertEqual(args["scaleX"], 75)
                self.assertEqual([(d["code"], d["severity"]) for d in diags],
                                 [("S002", "warning")])

    def test_binder_name_is_not_hard_coded(self):
        # is_runtime_member keys on the path head, not on the literal "i": any
        # non-Math, non-enum head defers, so a renamed binder also parses.
        node = kwarg("iterate(idx: 4, idx.count * 2)")
        self.assertEqual(node["args"][0]["type"], "Binary")
        self.assertEqual(member_paths(node, []), [["idx", "count"]])
        self.assertEqual(kwarg("iterate(i: 4, j.index)")["args"][0]["path"], ["j", "index"])

    def test_member_path_keeps_extra_segments(self):
        self.assertEqual(member_paths(kwarg("iterate(i: 4, i.pos.x)"), []),
                         [["i", "pos", "x"]])

    def test_binder_member_is_preserved_verbatim_at_draw_time(self):
        # draws.resolve has no rule for a binder Member, so it returns the node
        # unchanged instead of inventing a value or raising.
        node = kwarg("i.index")
        self.assertEqual(draws.resolve(node, 1, "k", {}, None, {}, None), node)
        self.assertEqual(draws.resolve(kwarg("iterate(i: 4, i.index)"), 1, "k",
                                       {}, None, {}, None)["type"], "Call")

    def test_member_and_ident_operands_inside_a_binder_binary(self):
        # A bare Ident (`time`) IS a valid deferred operand next to a Member,
        # but arithmetic with only static operands stays a P001.
        mixed = kwarg("iterate(i: 4, i.count + time)")["args"][0]
        self.assertEqual((mixed["type"], mixed["op"]), ("Binary", "+"))
        self.assertEqual(mixed["right"], {"type": "Ident", "name": "time"})
        for expr in ("time / 2", "time + 1"):
            with self.subTest(expr=expr):
                with self.assertRaises(SyntaxError) as ctx:
                    kwarg(expr)
                self.assertEqual(ctx.exception.diagnostic["code"], "P001")

    def test_nested_binder_binary_survives_into_raw_kwargs(self):
        # The validator never evaluates an unregistered wrapper, so the whole
        # iterate(replicate(...)) tree -- including the Member/Member division --
        # is still in rawKwargs while args falls back to the default.
        node = kwarg("iterate(i: 4, replicate(copies: 3, i.pos / j.count))")
        inner = node["args"][0]
        self.assertEqual((inner["name"], inner["kwargs"]["copies"]["value"]),
                         ("replicate", 3))
        division = inner["args"][0]
        self.assertEqual((division["type"], division["op"]), ("Binary", "/"))
        self.assertEqual(member_paths(node, []), [["i", "pos"], ["j", "count"]])
        args, diags = compiled("iterate(i: 4, replicate(copies: 3, i.pos / j.count))")
        self.assertEqual(args["scaleX"], 75)
        self.assertEqual([d["code"] for d in diags], ["S002"])


class TimeBinderTests(unittest.TestCase):
    """``time`` is a state value, not an ``iterate``/``replicate`` binder."""

    def test_bare_time_resolves_to_a_state_descriptor(self):
        args, diags = compiled("time")
        self.assertEqual(args["scaleX"],
                         {"fn": {"_state": "time"}, "min": 1, "max": 100})
        self.assertEqual(diags, [])

    def test_time_inside_replicate_falls_back_with_warning(self):
        # replicate() is not a registered effect, so the wrapper is not
        # evaluated and `time` is not lifted out of it.
        args, diags = compiled("replicate(copies: 3, time)")
        self.assertEqual(args["scaleX"], 75)
        self.assertEqual([d["code"] for d in diags], ["S002"])
        self.assertEqual(diags[0]["identifier"], "replicate")

    def test_replicate_time_wrapper_is_preserved_in_raw_kwargs(self):
        result = dsl_compile(program("replicate(copies: 3, time)"))
        raw = result["plans"][0]["chain"][0]["rawKwargs"]["scaleX"]
        self.assertEqual(raw["name"], "replicate")
        self.assertEqual(raw["kwargs"]["copies"]["value"], 3)
        self.assertEqual(raw["args"][0], {"type": "Ident", "name": "time"})
        self.assertTrue(raw["_mixedArgs"])

    def test_time_ident_node_is_not_a_member(self):
        call = kwarg("iterate(i: 4, time)")
        self.assertEqual(call["args"][0], {"type": "Ident", "name": "time"})
        self.assertEqual(member_paths(call, []), [])


if __name__ == "__main__":
    unittest.main()
