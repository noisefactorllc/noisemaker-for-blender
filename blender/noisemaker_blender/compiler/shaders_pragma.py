"""Parser and classifier for the 1.x ``shaders`` edition pragma.

Accepts ``shaders 1``, ``shaders 1.0``, and ``shaders 1.0.353`` (exact authored
precision preserved) and maps each to its versioned bundle path segment
(``/1/``, ``/1.0/``, ``/1.0.353/``). Programs without a ``shaders`` pragma run
under 2.x semantics.
"""

from __future__ import annotations

import re

_SHADERS_VERSION_RE = re.compile(r"^1(?:\.(?:0|[1-9][0-9]*)){0,2}$")


def is_valid_shaders_pragma(version) -> bool:
    """True iff ``version`` matches ``^1(?:\\.(?:0|[1-9][0-9]*)){0,2}$``."""
    return isinstance(version, str) and bool(_SHADERS_VERSION_RE.match(version))


def parse_shaders_pragma(version: str) -> dict | None:
    """Return ``{value, precision, versionPath}`` for a valid 1.x pin, else None."""
    if not is_valid_shaders_pragma(version):
        return None
    dots = version.count(".")
    precision = ("major", "minor", "patch")[dots]
    return {
        "value": version,
        "precision": precision,
        "versionPath": "/%s/" % version,
    }


def is_legacy_1x_edition(compilation_or_version) -> bool:
    """True when the given version string or AST/compilation dict declares a 1.x pragma."""
    if isinstance(compilation_or_version, str):
        return is_valid_shaders_pragma(compilation_or_version)
    if isinstance(compilation_or_version, dict):
        shaders = compilation_or_version.get("shaders")
        if isinstance(shaders, dict):
            return is_valid_shaders_pragma(shaders.get("value"))
        return is_valid_shaders_pragma(shaders)
    return False
