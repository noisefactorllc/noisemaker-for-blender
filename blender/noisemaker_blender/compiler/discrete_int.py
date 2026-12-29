"""Exact IEEE-754 single-precision discrete integer contract helpers.

Every integer parameter carries exact values in ``(-2^24, 2^24)`` so GPU
``float``/``int`` uniform transport never loses precision. Authored numeric
inputs are checked before clamping. Evaluated frame values are checked after
rounding and clamping because only the result is uploaded. Both paths round
with JavaScript ``Math.round`` (half toward +infinity: ``-2.5 -> -2``,
``2.5 -> 3``), clamp into ``[min, max]``, and canonicalize ``-0.0`` to ``0``.
"""

from __future__ import annotations

import math

DISCRETE_INT_LIMIT = 16777216  # 2**24


def is_valid_discrete_int_bound(value) -> bool:
    """True iff ``value`` is a finite integer strictly inside ``(-2^24, 2^24)``."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    if isinstance(value, int):
        # Python ints are unbounded, so ``math.isfinite`` (and ``float``) raise
        # OverflowError past ~1.8e308. Compare exactly instead; any int that
        # large is outside the range either way.
        return abs(value) < DISCRETE_INT_LIMIT
    if not math.isfinite(value):
        return False
    if not value.is_integer():
        return False
    return abs(value) < DISCRETE_INT_LIMIT


def round_discrete_canonical(value: float) -> int:
    """Round ``value`` using exact JS binary64 ``Math.round`` (half toward +infinity) and return ``int``."""
    if isinstance(value, bool):
        return 1 if value else 0
    if isinstance(value, int):
        return value
    if value == 0.0:
        return 0
    floored = math.floor(value)
    rounded = floored + 1 if (value - floored) >= 0.5 else floored
    return 0 if rounded == 0 else int(rounded)


def _usable_bound(bound):
    """A bound the reference ``clamp`` would apply, else None.

    reference/02-validator.md §2.1: ``min``/``max`` "are only applied when they
    are numbers" — a string, list, dict, or bool authored where a bound
    belongs is a no-op, not an exception. Comparing an int against such a
    value raises ``TypeError`` in Python and would escape the coercion (and the
    pipeline's frame-function path) instead of leaving the value unclamped.
    """
    if isinstance(bound, bool) or not isinstance(bound, (int, float)):
        return None
    return bound


def _round_bound(bound) -> int | float:
    """Distinguish "bound outside the binary64 range" from "bound that is a
    usable clamp target".

    ``float(bound)`` raises OverflowError for an unbounded Python int past
    ~1.8e308, and ``int(inf)`` raises OverflowError for an infinite bound.
    Neither can be a clamp target the exact-range check at the end of
    ``coerce_discrete_int`` could accept, so such a bound is returned
    unchanged (as a non-integer float or an out-of-range int); the caller's
    ``abs(...) >= DISCRETE_INT_LIMIT`` guard then rejects the result instead
    of the conversion raising through it.
    """
    if isinstance(bound, int) and not isinstance(bound, bool):
        return bound
    try:
        num = float(bound)
    except (OverflowError, TypeError, ValueError):
        return bound
    if not math.isfinite(num):
        return num
    return int(num) if num.is_integer() else round_discrete_canonical(num)


def coerce_discrete_int(
    raw,
    minimum=None,
    maximum=None,
    validate_clamped_result: bool = False,
) -> tuple[bool, int | None, bool]:
    """Validate, round, and clamp a discrete integer value.

    Returns ``(ok, value, clamped)``:
      * ``ok=False, value=None`` when ``raw`` is non-finite, or when the
        transported value reaches ``2^24``. An authored input is checked
        before and after rounding; an evaluated frame value
        (``validate_clamped_result``) is checked only after clamping, because
        only the clamped result is uploaded.
      * Otherwise ``ok=True``, ``value`` is the rounded+clamped ``int``, and
        ``clamped`` is True iff clamping altered the rounded value.
    """
    if isinstance(raw, bool):
        raw_num = 1.0 if raw else 0.0
    elif isinstance(raw, (int, float)):
        try:
            raw_num = float(raw)
        except OverflowError:
            # A Python int past the binary64 range has no finite Number value
            # (JS ``Number`` yields Infinity here), so it is out of contract.
            return (False, None, False)
    else:
        return (False, None, False)
    if not math.isfinite(raw_num):
        return (False, None, False)
    rounded = round_discrete_canonical(raw_num)
    if (not validate_clamped_result
            and (abs(raw_num) >= DISCRETE_INT_LIMIT or abs(rounded) >= DISCRETE_INT_LIMIT)):
        return (False, None, False)
    clamped_val = rounded
    minimum = _usable_bound(minimum)
    maximum = _usable_bound(maximum)
    # Reference clamp (02-validator.md §2.1) is an early return: a firing
    # ``min`` wins outright and ``max`` is never consulted, so an inverted
    # authored pair resolves to ``min`` rather than falling through to ``max``.
    if minimum is not None and clamped_val < minimum:
        clamped_val = _round_bound(minimum)
    elif maximum is not None and clamped_val > maximum:
        clamped_val = _round_bound(maximum)
    if abs(clamped_val) >= DISCRETE_INT_LIMIT:
        return (False, None, False)
    return (True, 0 if clamped_val == 0 else int(clamped_val), clamped_val != rounded)
