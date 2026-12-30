#!/usr/bin/env python3
"""Regression tests for enforceable Blender batch parity classifications."""

import json
import math
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

from PIL import Image


SCRIPT = Path(__file__).with_name("batch-compare.py")
THREED_EXPECTED = Path(__file__).with_name("3d-expected.txt")
THREED_POLICY = Path(__file__).with_name("3d-near-policy.json")


class BatchCompareTests(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory(prefix="nm-blender-compare-")
        self.root = Path(self.tempdir.name)
        self.gold = self.root / "gold"
        self.cand = self.root / "cand"
        self.gold.mkdir()
        self.cand.mkdir()
        self.report = self.root / "report.json"

    def tearDown(self):
        self.tempdir.cleanup()

    def _write_near_pair(self, name="near"):
        golden = Image.new("RGBA", (64, 64), (128, 128, 128, 255))
        candidate = golden.copy()
        candidate.putpixel((0, 0), (128, 128, 128, 0))
        golden.save(self.gold / f"{name}.golden.png")
        candidate.save(self.cand / f"{name}.png")

    def _write_exact_pair(self, name):
        image = Image.new("RGBA", (2, 2), (0, 0, 0, 255))
        image.save(self.gold / f"{name}.golden.png")
        image.save(self.cand / f"{name}.png")

    def _run(self, *extra):
        return subprocess.run(
            [
                sys.executable,
                str(SCRIPT),
                str(self.gold),
                str(self.cand),
                "--out",
                str(self.report),
                *extra,
            ],
            capture_output=True,
            text=True,
        )

    def test_missing_candidate_returns_nonzero(self):
        Image.new("RGBA", (2, 2), (0, 0, 0, 255)).save(
            self.gold / "missing.golden.png"
        )
        result = self._run()
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_empty_input_directories_return_nonzero(self):
        result = self._run()
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(self.report.read_text())["results"], [])

    def test_expected_manifest_rejects_a_missing_golden(self):
        expected = self.root / "expected.txt"
        expected.write_text("required_fixture\n")

        result = self._run("--expected", str(expected))

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        record = json.loads(self.report.read_text())["results"][0]
        self.assertEqual(record["name"], "required_fixture")
        self.assertEqual(record["cls"], "MISSING_GOLD")

    def test_expected_manifest_rejects_duplicate_fixture_names(self):
        self._write_exact_pair("required_fixture")
        expected = self.root / "expected.txt"
        expected.write_text("required_fixture\nrequired_fixture\n")

        result = self._run("--expected", str(expected))

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("duplicate expected fixture", result.stderr)

    def test_expected_manifest_rejects_an_extra_golden(self):
        self._write_exact_pair("required_fixture")
        Image.new("RGBA", (2, 2), (0, 0, 0, 255)).save(
            self.gold / "extra.golden.png"
        )
        expected = self.root / "expected.txt"
        expected.write_text("required_fixture\n")

        result = self._run("--expected", str(expected))

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("unexpected golden fixture", result.stderr)

    def test_expected_manifest_rejects_an_extra_candidate(self):
        self._write_exact_pair("required_fixture")
        Image.new("RGBA", (2, 2), (0, 0, 0, 255)).save(
            self.cand / "extra.png"
        )
        expected = self.root / "expected.txt"
        expected.write_text("required_fixture\n")

        result = self._run("--expected", str(expected))

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("unexpected candidate fixture", result.stderr)

    def test_expected_manifest_rejects_a_paired_extra_fixture(self):
        self._write_exact_pair("required_fixture")
        self._write_exact_pair("extra")
        expected = self.root / "expected.txt"
        expected.write_text("required_fixture\n")

        result = self._run("--expected", str(expected))

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("unexpected golden fixture", result.stderr)
        self.assertIn("unexpected candidate fixture", result.stderr)

    def test_unapproved_high_error_case_is_fail(self):
        self._write_near_pair()
        result = self._run()
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        record = json.loads(self.report.read_text())["results"][0]
        self.assertEqual(record["cls"], "FAIL")

    def test_exact_two_code_value_difference_is_strict_pass(self):
        golden = Image.new("RGBA", (2, 2), (0, 0, 0, 255))
        candidate = golden.copy()
        candidate.putpixel((0, 0), (2, 0, 0, 255))
        golden.save(self.gold / "boundary.golden.png")
        candidate.save(self.cand / "boundary.png")

        result = self._run()

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        record = json.loads(self.report.read_text())["results"][0]
        self.assertEqual(record["cls"], "PASS")

    def test_three_code_value_difference_is_beyond_strict_bound(self):
        # One code value past the documented <=2 contract must fail, so the
        # strict gate is a bound rather than an open tolerance.
        golden = Image.new("RGBA", (2, 2), (0, 0, 0, 255))
        candidate = golden.copy()
        candidate.putpixel((0, 0), (3, 0, 0, 255))
        golden.save(self.gold / "over.golden.png")
        candidate.save(self.cand / "over.png")

        result = self._run()

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        record = json.loads(self.report.read_text())["results"][0]
        self.assertEqual(record["cls"], "FAIL")
        self.assertEqual(record["max_abs_diff"], 3.0)

    def test_unreadable_candidate_is_classified_and_keeps_other_results(self):
        # An unreadable fixture (a Git LFS pointer or a truncated capture) must
        # be a per-fixture FAIL: the other comparisons still get reported and
        # the run stays nonzero, instead of a traceback with no report.
        self._write_exact_pair("exact")
        Image.new("RGBA", (2, 2), (0, 0, 0, 255)).save(self.gold / "lfs.golden.png")
        (self.cand / "lfs.png").write_text(
            "version https://git-lfs.github.com/spec/v1\n"
            "oid sha256:0000000000000000000000000000000000000000000000000000000000000000\n"
            "size 42\n"
        )

        result = self._run()

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        report = json.loads(self.report.read_text())
        rows = {row["name"]: row for row in report["results"]}
        self.assertEqual(rows["lfs"]["cls"], "FAIL")
        self.assertIn("unreadable image", rows["lfs"]["reason"])
        self.assertIsNone(rows["lfs"]["max_abs_diff"])
        self.assertEqual(rows["exact"]["cls"], "PASS")

    def test_decompression_bomb_fixture_is_classified_and_keeps_other_results(self):
        # Pillow rejects a declared size above MAX_IMAGE_PIXELS with
        # DecompressionBombError, which derives from Exception rather than
        # OSError. Such a capture is unreadable like an LFS pointer: classified
        # per fixture with the sweep still reporting the other results.
        self._write_exact_pair("exact")
        # Build a PNG whose real pixel count is plausible but whose declared
        # header size exceeds MAX_IMAGE_PIXELS, so Pillow raises before any
        # decode. Only IHDR/IEND are present; no pixels are allocated.
        def bomb(path):
            side = int(math.isqrt(Image.MAX_IMAGE_PIXELS)) + 1

            def chunk(kind, data):
                crc = zlib.crc32(kind + data) & 0xFFFFFFFF
                return (struct.pack(">I", len(data)) + kind + data
                        + struct.pack(">I", crc))

            path.write_bytes(
                b"\x89PNG\r\n\x1a\n"
                + chunk(b"IHDR", struct.pack(">IIBBBBB", side, side, 8, 6, 0, 0, 0))
                + chunk(b"IEND", b"")
            )

        bomb(self.gold / "bomb.golden.png")
        bomb(self.cand / "bomb.png")

        result = self._run()

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("DecompressionBombError", result.stderr)
        report = json.loads(self.report.read_text())
        rows = {row["name"]: row for row in report["results"]}
        self.assertEqual(rows["bomb"]["cls"], "FAIL")
        self.assertIn("unreadable image", rows["bomb"]["reason"])
        self.assertIsNone(rows["bomb"]["max_abs_diff"])
        self.assertEqual(rows["exact"]["cls"], "PASS")

    def test_size_mismatch_is_reported_and_fails(self):
        Image.new("RGBA", (2, 2), (0, 0, 0, 255)).save(
            self.gold / "shape.golden.png"
        )
        Image.new("RGBA", (4, 4), (0, 0, 0, 255)).save(self.cand / "shape.png")

        result = self._run()

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        record = json.loads(self.report.read_text())["results"][0]
        self.assertEqual(record["cls"], "SIZE_MISMATCH")
        self.assertEqual(record["gshape"], [2, 2, 4])
        self.assertEqual(record["cshape"], [4, 4, 4])
        self.assertIsNone(record["max_abs_diff"])
        self.assertIsNone(record["ssim"])

    def test_expected_manifest_ignores_comment_and_blank_lines(self):
        self._write_exact_pair("exact")
        expected = self.root / "expected.txt"
        expected.write_text("# reviewed fixtures\n\nexact\n\n")

        result = self._run("--expected", str(expected))

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        record = json.loads(self.report.read_text())["results"][0]
        self.assertEqual(record["name"], "exact")
        self.assertEqual(record["cls"], "PASS")

    def test_undecodable_expected_manifest_is_rejected(self):
        # A manifest that is not UTF-8 is operator error: the sweep must report
        # it instead of raising UnicodeDecodeError from the read.
        self._write_exact_pair("exact")
        expected = self.root / "expected.txt"
        expected.write_bytes(b"\xff\xfe exact\n")

        result = self._run("--expected", str(expected))

        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("invalid expected-name manifest", result.stderr)

    def test_explicit_policy_accepts_near_and_records_mechanism(self):
        self._write_near_pair()
        policy = self.root / "policy.json"
        policy.write_text(
            json.dumps(
                {
                    "version": 1,
                    "cases": {
                        "near": {
                            "max_abs_diff": 255.001,
                            "mean_abs_diff": 0.1,
                            "ssim_min": 0.99,
                            "mechanism": "single-pixel threshold discontinuity",
                        }
                    },
                }
            )
        )
        result = self._run("--policy", str(policy))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        record = json.loads(self.report.read_text())["results"][0]
        self.assertEqual(record["cls"], "NEAR")
        self.assertEqual(
            record["policy"]["mechanism"],
            "single-pixel threshold discontinuity",
        )

    def test_policy_fails_when_any_bound_is_exceeded(self):
        self._write_near_pair()
        policy = self.root / "policy.json"
        policy.write_text(
            json.dumps(
                {
                    "version": 1,
                    "cases": {
                        "near": {
                            "max_abs_diff": 255,
                            "mean_abs_diff": 0,
                            "ssim_min": 0,
                            "mechanism": "deliberately too-tight mean bound",
                        }
                    },
                }
            )
        )
        result = self._run("--policy", str(policy))
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(self.report.exists(), result.stdout + result.stderr)
        record = json.loads(self.report.read_text())["results"][0]
        self.assertEqual(record["cls"], "FAIL")

    def test_expected_sweep_rejects_a_policy_that_no_fixture_uses(self):
        golden = Image.new("RGBA", (2, 2), (0, 0, 0, 255))
        golden.save(self.gold / "exact.golden.png")
        golden.save(self.cand / "exact.png")
        expected = self.root / "expected.txt"
        expected.write_text("exact\n")
        policy = self.root / "policy.json"
        policy.write_text(
            json.dumps(
                {
                    "version": 1,
                    "cases": {
                        "exact": {
                            "max_abs_diff": 10,
                            "mean_abs_diff": 1,
                            "ssim_min": 0.9,
                            "mechanism": "dormant allowance must not mask future drift",
                        }
                    },
                }
            )
        )

        result = self._run("--policy", str(policy), "--expected", str(expected))

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(self.report.read_text())["unused_policies"], ["exact"])

    def test_expected_sweep_rejects_policy_outside_manifest(self):
        self._write_near_pair()
        expected = self.root / "expected.txt"
        expected.write_text("near\n")
        policy = self.root / "policy.json"
        policy.write_text(
            json.dumps(
                {
                    "version": 1,
                    "cases": {
                        "near": {
                            "max_abs_diff": 255.001,
                            "mean_abs_diff": 0.1,
                            "ssim_min": 0.99,
                            "mechanism": "single-pixel threshold discontinuity",
                        },
                        "unused_typo": {
                            "max_abs_diff": 255.001,
                            "mean_abs_diff": 1,
                            "ssim_min": 0.98,
                            "mechanism": "must not be silently ignored",
                        },
                    },
                }
            )
        )

        result = self._run("--policy", str(policy), "--expected", str(expected))

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("policy fixture not present in expected manifest", result.stderr)

    def test_expected_sweep_rejects_equals_form_policy_outside_manifest(self):
        self._write_exact_pair("exact")
        expected = self.root / "expected.txt"
        expected.write_text("exact\n")
        policy = self.root / "policy.json"
        policy.write_text(
            json.dumps(
                {
                    "version": 1,
                    "cases": {
                        "unused_typo": {
                            "max_abs_diff": 255.001,
                            "mean_abs_diff": 1,
                            "ssim_min": 0.98,
                            "mechanism": "must not be silently ignored",
                        }
                    },
                }
            )
        )

        result = self._run(f"--policy={policy}", "--expected", str(expected))

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("policy fixture not present in expected manifest", result.stderr)

    def test_policy_needs_a_mechanism_to_accept_near(self):
        # Bounds that pass are not enough: an empty mechanism cannot document a
        # tolerated divergence, so the case stays FAIL.
        self._write_near_pair()
        policy = self.root / "policy.json"
        policy.write_text(
            json.dumps(
                {
                    "version": 1,
                    "cases": {
                        "near": {
                            "max_abs_diff": 255,
                            "mean_abs_diff": 1,
                            "ssim_min": 0.9,
                            "mechanism": "",
                        }
                    },
                }
            )
        )

        result = self._run("--policy", str(policy))

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        record = json.loads(self.report.read_text())["results"][0]
        self.assertEqual(record["cls"], "FAIL")
        self.assertNotIn("policy", record)

    def test_partial_policy_bounds_do_not_grant_near(self):
        # A case missing one bound (here ssim_min) must not be treated as an
        # allowance; absent bounds stay a FAIL rather than matching everything.
        self._write_near_pair()
        policy = self.root / "policy.json"
        policy.write_text(
            json.dumps(
                {
                    "version": 1,
                    "cases": {
                        "near": {
                            "max_abs_diff": 255,
                            "mean_abs_diff": 1,
                            "mechanism": "half-declared allowance",
                        }
                    },
                }
            )
        )

        result = self._run("--policy", str(policy))

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        record = json.loads(self.report.read_text())["results"][0]
        self.assertEqual(record["cls"], "FAIL")

    def test_policy_case_with_only_protocol_overrides_stays_fail(self):
        self._write_near_pair()
        policy = self.root / "policy.json"
        policy.write_text(
            json.dumps(
                {
                    "version": 1,
                    "cases": {
                        "near": {
                            "mechanism": "captured only under a protocol override",
                            "protocol_overrides": [
                                {
                                    "protocol": {"size": 64, "time": 0.25, "frames": 8, "timestep": 0},
                                    "max_abs_diff": 255,
                                    "mean_abs_diff": 1,
                                    "ssim_min": 0.9,
                                }
                            ],
                        }
                    },
                }
            )
        )

        result = self._run("--policy", str(policy))

        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertTrue(self.report.exists(), result.stdout + result.stderr)
        record = json.loads(self.report.read_text())["results"][0]
        self.assertEqual(record["cls"], "FAIL")

    def test_policy_document_that_is_not_an_object_is_rejected(self):
        self._write_exact_pair("exact")
        policy = self.root / "policy.json"
        policy.write_text("[1, 2]")

        result = self._run("--policy", str(policy))

        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("invalid policy", result.stderr)

    def test_policy_case_that_is_not_an_object_is_rejected(self):
        self._write_exact_pair("exact")
        policy = self.root / "policy.json"
        policy.write_text(json.dumps({"version": 1, "cases": {"exact": 5}}))

        result = self._run("--policy", str(policy))

        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("invalid policy", result.stderr)

    def test_policy_non_numeric_bound_is_rejected(self):
        self._write_exact_pair("exact")
        policy = self.root / "policy.json"
        policy.write_text(
            json.dumps(
                {
                    "version": 1,
                    "cases": {
                        "exact": {
                            "max_abs_diff": "200",
                            "mean_abs_diff": 1,
                            "ssim_min": 0.9,
                            "mechanism": "quoted bound must not be coerced silently",
                        }
                    },
                }
            )
        )

        result = self._run("--policy", str(policy))

        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("needs a numeric max_abs_diff", result.stderr)

    def test_policy_non_finite_bound_is_rejected(self):
        # Python's json accepts Infinity/NaN unless told otherwise, so a policy
        # could otherwise grant a bound that no measurement can exceed.
        self._write_exact_pair("exact")
        for bound in ("max_abs_diff", "mean_abs_diff", "ssim_min"):
            with self.subTest(bound=bound):
                case = {
                    "max_abs_diff": 10,
                    "mean_abs_diff": 1,
                    "ssim_min": 0.9,
                    "mechanism": "non-finite allowance must not accept anything",
                }
                case[bound] = float("inf")
                policy = self.root / "policy.json"
                policy.write_text(json.dumps({"version": 1, "cases": {"exact": case}}))

                result = self._run("--policy", str(policy))

                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertIn(f"needs a finite {bound}", result.stderr)

    def test_policy_negative_infinity_ssim_min_does_not_accept_inverted_pair(self):
        # A fully inverted pair (mad=255, ssim~0) must never classify as NEAR,
        # even when every declared bound is present.
        golden = Image.new("RGBA", (64, 64), (0, 0, 0, 255))
        candidate = Image.new("RGBA", (64, 64), (255, 255, 255, 255))
        golden.save(self.gold / "inverted.golden.png")
        candidate.save(self.cand / "inverted.png")
        policy = self.root / "policy.json"
        policy.write_text(
            '{"version": 1, "cases": {"inverted": '
            '{"max_abs_diff": Infinity, "mean_abs_diff": Infinity, '
            '"ssim_min": -Infinity, "mechanism": "unbounded allowance"}}}'
        )

        result = self._run("--policy", str(policy))

        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("needs a finite", result.stderr)

    def test_policy_oversized_integer_bound_is_rejected(self):
        # An integer too large for a float is finite in JSON but not usable as
        # a bound: it must be a policy error, not an OverflowError traceback.
        self._write_exact_pair("exact")
        for bound in ("max_abs_diff", "mean_abs_diff", "ssim_min"):
            with self.subTest(bound=bound):
                case = {
                    "max_abs_diff": 10,
                    "mean_abs_diff": 1,
                    "ssim_min": 0.9,
                    "mechanism": "unrepresentable allowance must not accept anything",
                }
                case[bound] = 10 ** 400
                policy = self.root / "policy.json"
                policy.write_text(json.dumps({"version": 1, "cases": {"exact": case}}))

                result = self._run("--policy", str(policy))

                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertNotIn("OverflowError", result.stderr)
                self.assertIn(f"needs a finite {bound}", result.stderr)
                self.assertFalse(self.report.exists(), "no report should be written")

    def test_policy_negative_bound_is_rejected(self):
        # A negative ssim_min (or a negative mad bound) inverts or voids the
        # gate, so a fully inverted pair would land in NEAR.
        for bound in ("max_abs_diff", "mean_abs_diff", "ssim_min"):
            with self.subTest(bound=bound):
                self._write_exact_pair("exact")
                case = {
                    "max_abs_diff": 255,
                    "mean_abs_diff": 255,
                    "ssim_min": -1,
                    "mechanism": "an inverted allowance must not grant NEAR",
                }
                case[bound] = -1
                policy = self.root / "policy.json"
                policy.write_text(json.dumps({"version": 1, "cases": {"exact": case}}))

                result = self._run("--policy", str(policy))

                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertIn(f"needs a non-negative {bound}", result.stderr)

    def test_policy_override_with_oversized_bound_is_rejected(self):
        # Overrides are documented allowances too, so they carry the same
        # validation instead of being stored and trusted verbatim.
        self._write_exact_pair("exact")
        policy = self.root / "policy.json"
        policy.write_text(
            json.dumps(
                {
                    "version": 1,
                    "cases": {
                        "exact": {
                            "mechanism": "override-only allowance",
                            "protocol_overrides": [
                                {
                                    "protocol": {"size": 64},
                                    "max_abs_diff": 10 ** 400,
                                }
                            ],
                        }
                    },
                }
            )
        )

        result = self._run("--policy", str(policy))

        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("override needs a finite max_abs_diff", result.stderr)

    def test_policy_override_that_is_not_an_object_is_rejected(self):
        self._write_exact_pair("exact")
        policy = self.root / "policy.json"
        policy.write_text(
            json.dumps(
                {
                    "version": 1,
                    "cases": {"exact": {"mechanism": "malformed override", "protocol_overrides": [7]}},
                }
            )
        )

        result = self._run("--policy", str(policy))

        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("has an override that is not an object", result.stderr)

    def test_cli_ssim_min_below_zero_is_rejected(self):
        # The strict gate is operator-supplied; a negative value would accept
        # an inverted pair as PASS without any policy at all.
        golden = Image.new("RGBA", (64, 64), (0, 0, 0, 255))
        candidate = Image.new("RGBA", (64, 64), (255, 255, 255, 255))
        golden.save(self.gold / "inverted.golden.png")
        candidate.save(self.cand / "inverted.png")

        result = self._run("--ssim-min", "-1", "--tolerance", "300")

        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertIn("--ssim-min must be a finite number in [0, 1]", result.stderr)
        self.assertFalse(self.report.exists(), "no report should be written")

    def test_cli_tolerance_above_one_is_rejected(self):
        self._write_exact_pair("exact")

        for value in ("inf", "-1", "nan"):
            with self.subTest(tolerance=value):
                result = self._run("--tolerance", value)

                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                self.assertIn("--tolerance must be a finite non-negative number", result.stderr)

    def test_exporter_resets_every_texture_orientation_and_frame_clock(self):
        source = Path(__file__).with_name("export-and-render.mjs").read_text()
        batch = Path(__file__).with_name("batch-golden.mjs").read_text()

        for harness in (source, batch):
            self.assertIn("p.graph.id !== base && p.isCompiling === false", harness)
            self.assertIn("}, baselineId, { timeout: STATUS_TIMEOUT })", harness)
            self.assertIn("for (const texId of backend.textures.keys())", harness)
            self.assertIn("backend.clearTexture(texId)", harness)
            self.assertIn("surface.read = readId", harness)
            self.assertIn("surface.write = writeId", harness)
            self.assertIn("p.frameIndex = 0", harness)
            self.assertIn("p.lastTime = 0", harness)
            self.assertLess(
                harness.index("if (window.__noisemakerSetPausedTime)"),
                harness.index("p.lastTime = 0"),
            )

    def test_3d_gate_requires_fractal_strict_and_binds_remaining_near_cases(self):
        self.assertTrue(THREED_EXPECTED.exists(), f"missing expected manifest: {THREED_EXPECTED}")
        self.assertTrue(THREED_POLICY.exists(), f"missing 3D policy: {THREED_POLICY}")
        names = [line.strip() for line in THREED_EXPECTED.read_text().splitlines() if line.strip()]
        for name in names:
            golden = Image.new("RGBA", (256, 256), (64, 64, 64, 255))
            candidate = golden.copy()
            if name == "flythrough3d":
                candidate.putpixel((0, 0), (151, 64, 64, 255))
            elif name == "fractal3d":
                candidate.putpixel((0, 0), (66, 64, 64, 255))
            elif name == "heightmap3d_landscape":
                golden = Image.new("RGBA", (256, 256), (13, 13, 13, 255))
                candidate = golden.copy()
                candidate.putpixel((0, 0), (255, 13, 13, 255))  # 242 > strict 2, <= policy 260
            elif name == "heightmap3d_landscape_isosurface":
                golden = Image.new("RGBA", (256, 256), (11, 11, 11, 255))
                candidate = golden.copy()
                candidate.putpixel((0, 0), (255, 11, 11, 255))  # 244 > strict 2, <= policy 260
            golden.save(self.gold / f"{name}.golden.png")
            candidate.save(self.cand / f"{name}.png")

        result = self._run(
            "--expected",
            str(THREED_EXPECTED),
            "--policy",
            str(THREED_POLICY),
        )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        report = json.loads(self.report.read_text())
        self.assertEqual({"PASS": 11, "NEAR": 3}, report["counts"])
        self.assertEqual([], report["unused_policies"])
        flythrough = next(row for row in report["results"] if row["name"] == "flythrough3d")
        self.assertEqual("NEAR", flythrough["cls"])
        self.assertIn("raymarch surface-boundary", flythrough["policy"]["mechanism"])
        fractal = next(row for row in report["results"] if row["name"] == "fractal3d")
        self.assertEqual("PASS", fractal["cls"])
        self.assertNotIn("policy", fractal)
        landscape = next(row for row in report["results"] if row["name"] == "heightmap3d_landscape")
        self.assertEqual("NEAR", landscape["cls"])
        self.assertIn("voxel-presence", landscape["policy"]["mechanism"])
        iso = next(
            row for row in report["results"]
            if row["name"] == "heightmap3d_landscape_isosurface"
        )
        self.assertEqual("NEAR", iso["cls"])
        self.assertIn("voxel-presence", iso["policy"]["mechanism"])


if __name__ == "__main__":
    unittest.main()
