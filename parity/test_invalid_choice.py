"""S003 for an unknown choice: the message names the value, the parameter and
the registered choices, and keeps the code, type and position. A valid choice
and a normal variable outside a choice are unaffected.
"""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "blender"))

from noisemaker_blender.compiler.compile import compile as compile_source  # noqa: E402
from noisemaker_blender.compiler import ops as ops_mod  # noqa: E402


def s003(result):
    return [d for d in result.get("diagnostics") or [] if d["code"] == "S003"]


def choice_param(effect, name):
    return next(a for a in ops_mod.ops()[effect]["args"] if a["name"] == name)


def choice_values(effect, name):
    # Category headers ('Shapes:') are labels, not choices.
    return [k for k in choice_param(effect, name)["choices"] if not k.endswith(":")]


class InvalidChoiceTest(unittest.TestCase):
    def test_unknown_choice_names_value_parameter_and_choices(self):
        result = compile_source(
            "search synth\nnoise(type: bogusName).write(o0)\n"
        )
        found = s003(result)
        self.assertEqual(len(found), 1, result.get("diagnostics"))
        diag = found[0]
        expected = "Unknown value 'bogusName' for 'type'. Valid values: %s" % (
            ", ".join(choice_values("synth.noise", "type"))
        )
        self.assertEqual(diag["message"], expected)
        self.assertEqual(diag["severity"], "error")
        self.assertEqual(diag["identifier"], "bogusName")
        self.assertEqual(diag["location"], {"line": 2, "column": 13})

    def test_valid_choice_is_not_reported(self):
        result = compile_source(
            "search synth\nnoise(type: simplex).write(o0)\n"
        )
        self.assertIn("simplex", choice_values("synth.noise", "type"),
                      result.get("diagnostics"))
        self.assertEqual(s003(result), [])

    def test_plain_variable_outside_choice_keeps_its_diagnostic(self):
        result = compile_source(
            "search synth\nnoise(scaleX: myKind).write(o0)\n"
        )
        found = s003(result)
        self.assertEqual(len(found), 1, result.get("diagnostics"))
        self.assertEqual(found[0]["message"], "Variable used before assignment: 'myKind'")
        self.assertEqual(found[0]["identifier"], "myKind")
        # A numeric parameter has no choice list, so its handling is untouched:
        # a plain name keeps the bare message and no invented location.
        self.assertNotIn("location", found[0])

    def test_category_labels_are_not_listed_as_values(self):
        raw = list(choice_param("synth.noise", "loopOffset")["choices"])
        self.assertTrue(any(k.endswith(":") for k in raw))
        result = compile_source(
            "search synth\nnoise(loopOffset: bogus).write(o0)\n"
        )
        found = s003(result)
        self.assertEqual(len(found), 1, result.get("diagnostics"))
        self.assertEqual(
            found[0]["message"],
            "Unknown value 'bogus' for 'loopOffset'. Valid values: %s"
            % ", ".join(choice_values("synth.noise", "loopOffset")),
        )
        listed = found[0]["message"].split("Valid values: ", 1)[1]
        self.assertNotIn(":", listed)

    def test_error_path_leaves_raw_kwargs_position_free(self):
        result = compile_source(
            "search synth\nnoise(type: bogusName).write(o0)\n"
        )
        self.assertEqual(len(s003(result)), 1, result.get("diagnostics"))
        step = result["plans"][0]["chain"][0]
        self.assertEqual(step["rawKwargs"]["type"],
                         {"type": "Ident", "name": "bogusName"})

    def test_later_let_still_reports_read_before_assignment_once(self):
        result = compile_source(
            "search synth\n"
            "noise(type: bogusName).write(o0)\n"
            "let bogusName = 1\n"
            "noise(type: bogusName).write(o1)\n"
        )
        found = s003(result)
        self.assertEqual(len(found), 1, result.get("diagnostics"))
        self.assertEqual(found[0]["message"],
                         "Variable used before assignment: 'bogusName'")
        self.assertEqual(found[0]["location"], {"line": 2, "column": 13})


if __name__ == "__main__":
    unittest.main()
