#!/usr/bin/env python3
"""batch-compare.py — compare every golden against its candidate and classify.

Usage: python3 batch-compare.py <goldDir> <candDir> [--out report.json] [--expected names.txt]
  goldDir holds <name>.golden.png ; candDir holds <name>.png
  Classifies each: PASS (max-abs-diff <= 2 AND ssim >= 0.98),
                   NEAR (all explicit per-case policy bounds pass),
                   FAIL (strict bounds fail without an approved policy),
                   MISSING (golden or candidate absent).
Returns nonzero for every FAIL/missing/size-mismatch result. Prints measured
numbers per effect and a summary. Never fabricates.
"""
import sys, json, argparse, math
from pathlib import Path
import numpy as np
from PIL import Image


# Pillow refuses a huge declared size before decoding (a decompression bomb).
# That error derives directly from Exception rather than OSError, so a fixture
# that declares an implausible size must be handled like any other unreadable
# capture instead of escaping the per-fixture classification.
UNREADABLE_IMAGE_ERRORS = (
    OSError,
    ValueError,
    Image.DecompressionBombError,
    Image.DecompressionBombWarning,
)


def load_rgba(path):
    with Image.open(path) as image:
        return np.asarray(image.convert("RGBA"), dtype=np.float32) / 255.0


def global_ssim(a, b):
    ya = a[..., :3].mean(axis=2)
    yb = b[..., :3].mean(axis=2)
    mu_a, mu_b = ya.mean(), yb.mean()
    va, vb = ya.var(), yb.var()
    cov = ((ya - mu_a) * (yb - mu_b)).mean()
    c1 = (0.01) ** 2
    c2 = (0.03) ** 2
    return float(((2 * mu_a * mu_b + c1) * (2 * cov + c2)) /
                 ((mu_a ** 2 + mu_b ** 2 + c1) * (va + vb + c2)))


def finite_bound(value):
    """Return ``value`` as a finite float, or None when it is not a usable bound.

    ``float()`` raises OverflowError for an integer too large to represent, so
    a policy that declares such a bound is rejected instead of raising.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (OverflowError, ValueError, TypeError):
        return None


def approved_bounds(policy):
    """Return the top-level numeric bounds of a policy case, or None.

    A case that only lists ``protocol_overrides`` grants no allowance to a
    comparison that carries no protocol, so it stays a FAIL instead of
    crashing the classifier on a required bound.
    """
    if not isinstance(policy, dict):
        return None
    bounds = tuple(finite_bound(policy.get(key))
                   for key in ("max_abs_diff", "mean_abs_diff", "ssim_min"))
    if any(bound is None or bound < 0 for bound in bounds):
        return None
    return bounds


def check_bound(case_name, bound, value):
    """Validate one declared bound, raising the operator-facing message."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{case_name} needs a numeric {bound}")
    number = finite_bound(value)
    if number is None:
        raise ValueError(f"{case_name} needs a finite {bound}")
    if number < 0:
        raise ValueError(f"{case_name} needs a non-negative {bound}")
    if bound == "ssim_min" and number > 1:
        raise ValueError(f"{case_name} needs an {bound} in [0, 1]")


def validate_override(case_name, override):
    """Overrides are declared allowances too, so they get the same checks."""
    if not isinstance(override, dict):
        raise ValueError(f"policy case {case_name!r} has an override that is not an object")
    for bound in ("max_abs_diff", "max_rgb_abs_diff", "max_alpha_abs_diff",
                  "mean_abs_diff", "ssim_min"):
        value = override.get(bound)
        if value is not None:
            check_bound(f"policy case {case_name!r} override", bound, value)


def main():
    default_policy = Path(__file__).with_name("artistic-near-policy.json")
    policy_was_explicit = any(
        arg == "--policy" or arg.startswith("--policy=") for arg in sys.argv[1:]
    )
    ap = argparse.ArgumentParser()
    ap.add_argument("goldDir", type=Path)
    ap.add_argument("candDir", type=Path)
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--tolerance", type=float, default=2.0)
    ap.add_argument("--ssim-min", type=float, default=0.98)
    ap.add_argument(
        "--expected",
        type=Path,
        default=None,
        help="newline-delimited required fixture names; missing goldens are failures",
    )
    ap.add_argument(
        "--policy",
        type=Path,
        default=default_policy if default_policy.exists() else None,
        help="JSON file containing explicit per-case NEAR bounds and mechanisms",
    )
    args = ap.parse_args()

    # The strict gate is the documented <=2 code-value / >=0.98 SSIM contract.
    # A non-finite or negative threshold would silently widen it to "anything
    # passes", so the operator-supplied thresholds are checked as well.
    if not math.isfinite(args.tolerance) or args.tolerance < 0:
        ap.error(f"--tolerance must be a finite non-negative number, got {args.tolerance}")
    if not math.isfinite(args.ssim_min) or not 0.0 <= args.ssim_min <= 1.0:
        ap.error(f"--ssim-min must be a finite number in [0, 1], got {args.ssim_min}")

    policies = {}
    if args.policy:
        try:
            policy_doc = json.loads(args.policy.read_text())
            if not isinstance(policy_doc, dict):
                raise ValueError("expected {version: 1, cases: {...}}")
            if policy_doc.get("version") != 1 or not isinstance(policy_doc.get("cases"), dict):
                raise ValueError("expected {version: 1, cases: {...}}")
            policies = policy_doc["cases"]
            # Every declared allowance must be numeric: a malformed policy is
            # reported here, not raised as a traceback while classifying.  A
            # case may carry only protocol_overrides, so bounds stay optional.
            for case_name, case in policies.items():
                if not isinstance(case, dict):
                    raise ValueError(f"policy case {case_name!r} must be an object")
                for bound in ("max_abs_diff", "mean_abs_diff", "ssim_min"):
                    value = case.get(bound)
                    if value is not None:
                        check_bound(f"policy case {case_name!r}", bound, value)
                overrides = case.get("protocol_overrides")
                if overrides is not None:
                    if not isinstance(overrides, list):
                        raise ValueError(
                            f"policy case {case_name!r} needs a list of protocol_overrides"
                        )
                    for override in overrides:
                        validate_override(case_name, override)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            ap.error(f"invalid policy {args.policy}: {exc}")

    expected_names = None
    if args.expected:
        try:
            expected_list = [
                line.strip() for line in args.expected.read_text().splitlines()
                if line.strip() and not line.lstrip().startswith("#")
            ]
        except (OSError, ValueError) as exc:
            # An undecodable manifest is operator error too: report it instead
            # of raising UnicodeDecodeError from the read.
            ap.error(f"invalid expected-name manifest {args.expected}: {exc}")
        duplicates = sorted({name for name in expected_list if expected_list.count(name) > 1})
        if duplicates:
            ap.error(f"duplicate expected fixture: {duplicates[0]}")
        expected_names = set(expected_list)
        unexpected_policies = sorted(set(policies) - expected_names)
        if policy_was_explicit and unexpected_policies:
            ap.error(
                "policy fixture not present in expected manifest: "
                f"{unexpected_policies[0]}"
            )

    goldens = sorted(args.goldDir.glob("*.golden.png"))
    cand_names = {p.name[:-4] for p in args.candDir.glob("*.png")}
    gold_names = {g.name[:-len(".golden.png")] for g in goldens}
    if expected_names is not None:
        unexpected_goldens = sorted(gold_names - expected_names)
        unexpected_candidates = sorted(cand_names - expected_names)
        problems = []
        if unexpected_goldens:
            problems.append(f"unexpected golden fixture: {unexpected_goldens[0]}")
        if unexpected_candidates:
            problems.append(f"unexpected candidate fixture: {unexpected_candidates[0]}")
        if problems:
            ap.error("; ".join(problems))

    results = []
    for g in goldens:
        name = g.name[:-len(".golden.png")]
        cand = args.candDir / f"{name}.png"
        rec = {"name": name}
        if not cand.exists():
            rec.update(cls="MISSING_CAND", max_abs_diff=None, ssim=None)
            results.append(rec)
            continue
        # A fixture can exist and still be unreadable: a Git LFS pointer left
        # in place of the PNG, or a truncated capture. Classify that fixture
        # instead of aborting the sweep, so every other result is still
        # reported and the run stays nonzero.
        try:
            a = load_rgba(g)
            b = load_rgba(cand)
        except UNREADABLE_IMAGE_ERRORS as exc:
            rec.update(cls="FAIL", reason=f"unreadable image: {exc}",
                       max_abs_diff=None, ssim=None)
            results.append(rec)
            continue
        if a.shape != b.shape:
            rec.update(cls="SIZE_MISMATCH", gshape=list(a.shape), cshape=list(b.shape),
                       max_abs_diff=None, ssim=None)
            results.append(rec)
            continue
        mad = float(np.max(np.abs(a - b)) * 255.0)
        mean = float(np.mean(np.abs(a - b)) * 255.0)
        ssim = global_ssim(a, b)
        policy = policies.get(name)
        bounds = approved_bounds(policy)
        # RGBA bytes are normalized through float32, so an exact 2/255 delta can
        # round back to 2.00000x. Keep the documented <=2 code-value contract.
        if mad <= args.tolerance + 0.001 and ssim >= args.ssim_min:
            cls = "PASS"
        elif bounds and (
            mad <= float(bounds[0])
            and mean <= float(bounds[1])
            and ssim >= float(bounds[2])
            and bool(policy.get("mechanism"))
        ):
            cls = "NEAR"
        else:
            cls = "FAIL"
        rec.update(cls=cls, max_abs_diff=round(mad, 3), mean_abs_diff=round(mean, 4),
                   ssim=round(ssim, 5))
        if cls == "NEAR":
            rec["policy"] = policy
        results.append(rec)

    # candidates without goldens
    for cn in sorted(cand_names - gold_names):
        results.append({"name": cn, "cls": "MISSING_GOLD", "max_abs_diff": None, "ssim": None})
    if expected_names is not None:
        for name in sorted(expected_names - gold_names - cand_names):
            results.append({"name": name, "cls": "MISSING_GOLD", "max_abs_diff": None, "ssim": None})

    used_policies = {r["name"] for r in results if r["cls"] == "NEAR"}
    if policy_was_explicit:
        unused_policies = sorted(set(policies) - used_policies)
    else:
        unused_policies = sorted((expected_names or set()) & set(policies) - used_policies)

    order = {"FAIL": 0, "SIZE_MISMATCH": 1, "MISSING_CAND": 2, "MISSING_GOLD": 3, "NEAR": 4, "PASS": 5}
    results.sort(key=lambda r: (order.get(r["cls"], 9), r["name"]))

    from collections import Counter
    counts = Counter(r["cls"] for r in results)
    for r in results:
        if r["cls"] in ("PASS",):
            continue
        print(f"[{r['cls']:>13}] {r['name']:<40} mad={r.get('max_abs_diff')} ssim={r.get('ssim')}")
    print("\n=== SUMMARY ===")
    print(f"total compared: {len(results)}")
    for k in ("PASS", "NEAR", "FAIL", "SIZE_MISMATCH", "MISSING_CAND", "MISSING_GOLD"):
        if counts.get(k):
            print(f"  {k}: {counts[k]}")
    if unused_policies:
        print(f"  UNUSED_POLICY: {', '.join(unused_policies)}")
    if args.out:
        args.out.write_text(json.dumps({
            "counts": dict(counts),
            "unused_policies": unused_policies,
            "results": results,
        }, indent=2) + "\n")
        print(f"wrote {args.out}")
    accepted = {"PASS", "NEAR"}
    return 0 if results and not unused_policies and all(r["cls"] in accepted for r in results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
