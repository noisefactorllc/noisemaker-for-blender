"""The 2.x branch's workflow contract.

The test jobs run on every push to ``2.x``, and every release, notice or
dispatch job runs only for ``main``. A job runs only for ``main`` when its
condition names ``refs/heads/main`` or a ``workflow_run`` head branch of
``main``, or when every trigger of its workflow is a ``schedule`` (which runs
only from the default branch) or a ``push`` or ``workflow_run`` filtered to
``main`` alone.

The workflows are read as text, by indentation, so the suite needs no YAML
library.
"""

import json
import re
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"

# Workflows whose jobs are test jobs, and must run on every 2.x push.
TEST_WORKFLOWS = ["tests.yml"]
# Workflows whose jobs release, notify or dispatch, and must run only for main.
RELEASE_WORKFLOWS = ["export-kit.yml"]

MAIN_ONLY_CONDITIONS = (
    re.compile(r"github\.ref\s*==\s*'refs/heads/main'"),
    re.compile(r"github\.event\.workflow_run\.head_branch\s*==\s*'main'"),
)


def _lines(path):
    lines = []
    for raw in Path(path).read_text(encoding="utf-8").splitlines():
        raw = re.sub(r"\s+#[^'\"]*$", "", raw)
        if raw.strip() and not raw.lstrip().startswith("#"):
            lines.append((len(raw) - len(raw.lstrip(" ")), raw.strip()))
    return lines


def _children(lines, start, indent):
    """Return (key, value, index) for each key one level below lines[start]."""
    found = []
    child = None
    for index in range(start + 1, len(lines)):
        depth, text = lines[index]
        if depth <= indent:
            break
        if child is None:
            child = depth
        if depth == child and not text.startswith("- "):
            key, _, value = text.partition(":")
            found.append((key.strip().strip("'\""), value.strip(), index))
    return found


def _block(lines, index):
    """The scalar at lines[index]: inline, or a folded or literal block."""
    depth, text = lines[index]
    value = text.partition(":")[2].strip()
    if value[:1] not in (">", "|"):
        return value
    parts = []
    for later in range(index + 1, len(lines)):
        if lines[later][0] <= depth:
            break
        parts.append(lines[later][1])
    return " ".join(parts)


def _sequence(lines, start, indent):
    """The scalar items of a block sequence below lines[start].

    ``on:`` followed by ``- push`` lines is a valid spelling of the same
    events as the mapping form, so the reader must see those items instead of
    reporting a workflow with no triggers at all.
    """
    items = []
    child = None
    for later in range(start + 1, len(lines)):
        depth, text = lines[later]
        if depth <= indent:
            break
        if child is None:
            child = depth
        if depth == child and text.startswith("- "):
            item = text[2:].strip().partition(":")[0].strip().strip("'\"")
            if item:
                items.append(item)
    return items


def _top(lines, key):
    for index, (depth, text) in enumerate(lines):
        if depth == 0 and text.partition(":")[0].strip().strip("'\"") == key:
            return index
    raise AssertionError(f"no top-level {key!r}")


def triggers(path):
    """Map each trigger to its branch filter (None when it has none)."""
    lines = _lines(path)
    start = _top(lines, "on")
    result = {}
    # The sequence form names events without a filter, like `schedule:` does.
    for event in _sequence(lines, start, 0):
        result[event] = None
    for event, value, index in _children(lines, start, 0):
        branches = None
        for key, inline, child in _children(lines, index, lines[index][0]):
            if key != "branches":
                continue
            if inline.startswith("["):
                branches = [b.strip().strip("'\"") for b in inline.strip("[]").split(",") if b.strip()]
            else:
                branches = []
                for later in range(child + 1, len(lines)):
                    depth, text = lines[later]
                    if depth <= lines[child][0] and not text.startswith("- "):
                        break
                    if text.startswith("- "):
                        branches.append(text[2:].strip().strip("'\""))
        result[event] = branches
    return result


def jobs(path):
    """Map each job to its condition ('' when it has none)."""
    lines = _lines(path)
    start = _top(lines, "jobs")
    result = {}
    for job, _, index in _children(lines, start, 0):
        condition = ""
        for key, _, child in _children(lines, index, lines[index][0]):
            if key == "if":
                condition = _block(lines, child)
        result[job] = condition
    return result


def runs_only_for_main(path, condition):
    # A condition with an alternative can hold outside main, so only the
    # triggers can make such a job main-only.
    if "||" not in condition and any(pattern.search(condition) for pattern in MAIN_ONLY_CONDITIONS):
        return True
    found = triggers(path)
    # An empty mapping (`on: {}`) or a `on:` with only comments yields no
    # events. Walking an empty list would vouch for the job by exhaustion, so
    # refuse outright: the workflow triggers were never inspected.
    if not found:
        return False
    for event, branches in found.items():
        if event == "schedule":
            continue
        if event in ("push", "workflow_run") and branches == ["main"]:
            continue
        return False
    return True


class WorkflowContract(unittest.TestCase):
    def test_the_test_jobs_run_on_every_2x_push(self):
        for name in TEST_WORKFLOWS:
            with self.subTest(workflow=name):
                path = WORKFLOWS / name
                found = triggers(path)
                # A push trigger with no branch filter runs on every branch.
                self.assertTrue(
                    "push" in found and (found["push"] is None or "2.x" in found["push"]),
                    f"{name} does not run on a 2.x push")
                for job, condition in jobs(path).items():
                    self.assertTrue(
                        "refs/heads/main" not in condition or "refs/heads/2.x" in condition,
                        f"{name} job {job} runs only for main: {condition}")

    def test_every_release_notice_or_dispatch_job_runs_only_for_main_or_manual_2x_dispatch(self):
        for name in RELEASE_WORKFLOWS:
            with self.subTest(workflow=name):
                path = WORKFLOWS / name
                found = jobs(path)
                self.assertTrue(found, f"{name} has no jobs")
                wf_triggers = triggers(path)
                self.assertNotIn("schedule", wf_triggers, f"{name} must never dispatch on schedule")
                self.assertNotIn("workflow_run", wf_triggers, f"{name} must never dispatch on workflow_run")
                if "push" in wf_triggers:
                    self.assertEqual(
                        wf_triggers["push"], ["main"],
                        f"{name} push trigger must remain restricted to main",
                    )
                text = path.read_text(encoding="utf-8")
                for job, condition in found.items():
                    if name == "export-kit.yml" and job == "dispatch-2x":
                        self.assertNotIn("||", condition)
                        self.assertEqual(
                            condition,
                            "github.event_name == 'workflow_dispatch' && github.ref == 'refs/heads/2.x'",
                        )
                        self.assertIn("workflows/tests.yml/runs?head_sha=", text)
                        self.assertIn("-f series=2.0", text)
                    else:
                        self.assertTrue(
                            runs_only_for_main(path, condition),
                            f"{name} job {job} can run outside main",
                        )

    def test_export_kit_config_declares_2_0_series_on_2x(self):
        config = json.loads((ROOT / "export-kit" / "kit.config.json").read_text(encoding="utf-8"))
        self.assertEqual(config["id"], "blender")
        self.assertEqual(config["series"], "2.0")
        self.assertEqual(config["engineSource"], "kit")

    def test_the_contract_reader_finds_every_workflow_trigger_and_job(self):
        for name in TEST_WORKFLOWS + RELEASE_WORKFLOWS:
            with self.subTest(workflow=name):
                path = WORKFLOWS / name
                self.assertTrue(triggers(path), f"no triggers read from {name}")
                self.assertTrue(jobs(path), f"no jobs read from {name}")
        self.assertIn("dispatch", jobs(WORKFLOWS / "export-kit.yml"))
        self.assertIn("dispatch-2x", jobs(WORKFLOWS / "export-kit.yml"))
        self.assertIn("push", triggers(WORKFLOWS / "tests.yml"))

    def test_the_contract_reader_reads_the_sequence_form_of_on(self):
        # `on:` as a block sequence is a valid spelling of the mapping form.
        # Reading it as "no triggers" let runs_only_for_main() vouch for any
        # job, since the empty event walk returned True by exhaustion.
        body = (
            "name: X\n\n"
            "on:\n"
            "  - push\n"
            "  - workflow_dispatch\n\n"
            "jobs:\n"
            "  release:\n"
            "    runs-on: ubuntu-latest\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sequence.yml"
            path.write_text(body, encoding="utf-8")
            self.assertEqual(triggers(path), {"push": None, "workflow_dispatch": None})
            # push is unfiltered, so it reaches every branch, 2.x included.
            self.assertFalse(runs_only_for_main(path, ""))

    def test_the_contract_reader_refuses_to_vouch_for_a_workflow_with_no_triggers(self):
        for body in (
            "name: X\n\non:\n\njobs:\n  release:\n    runs-on: ubuntu-latest\n",
            "name: X\n\non:\n  # nothing enabled\n\njobs:\n  release:\n    runs-on: ubuntu-latest\n",
        ):
            with self.subTest(on=body.splitlines()[2]):
                with tempfile.TemporaryDirectory() as tmp:
                    path = Path(tmp) / "empty.yml"
                    path.write_text(body, encoding="utf-8")
                    # No event was read, so the job cannot be called main-only.
                    self.assertEqual(triggers(path), {})
                    self.assertFalse(runs_only_for_main(path, ""))


if __name__ == "__main__":
    unittest.main()
