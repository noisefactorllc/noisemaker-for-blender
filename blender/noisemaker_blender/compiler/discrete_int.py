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
    if not math.isfinite(value):
        return False
    if isinstance(value, float) and not value.is_integer():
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
        raw_num = float(raw)
    else:
        return (False, None, False)
    if not math.isfinite(raw_num):
        return (False, None, False)
    rounded = round_discrete_canonical(raw_num)
    if (not validate_clamped_result
            and (abs(raw_num) >= DISCRETE_INT_LIMIT or abs(rounded) >= DISCRETE_INT_LIMIT)):
        return (False, None, False)
    clamped_val = rounded
    if minimum is not None and clamped_val < minimum:
        clamped_val = int(minimum) if float(minimum).is_integer() else round_discrete_canonical(float(minimum))
    if maximum is not None and clamped_val > maximum:
        clamped_val = int(maximum) if float(maximum).is_integer() else round_discrete_canonical(float(maximum))
    if abs(clamped_val) >= DISCRETE_INT_LIMIT:
        return (False, None, False)
    return (True, 0 if clamped_val == 0 else int(clamped_val), clamped_val != rounded)
