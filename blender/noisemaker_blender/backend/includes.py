"""Shared GLSL #include preprocessing, declaration validation, and cache digest.

Mirrors the Portable v2 include contract:
  * Only allowlisted relative paths under ``shared/`` (currently
    ``shared/hash.glsl`` and ``shared/hash.wgsl``).
  * No path traversal, no leading slashes, no duplicate declarations, no
    nested ``#include`` directives inside included files, and no active
    ``#version`` directives inside included files.
  * Stage cache digest uses ``nm-include-v1\\0`` with ``u64be`` length-prefixed
    framing over stage bytes and resolved include ``(path, bytes)`` pairs.
"""

from __future__ import annotations

import hashlib
import os
import re
import struct

ALLOWED_INCLUDES = frozenset(["shared/hash.glsl", "shared/hash.wgsl"])

_BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
_PACKAGE_DIR = os.path.dirname(_BACKEND_DIR)
DEFAULT_SHARED_DIR = os.path.join(_PACKAGE_DIR, "shaders", "shared")

_INCLUDE_DIRECTIVE_RE = re.compile(r"^[ \t]*#include\b(.*)$")
_QUOTED_INCLUDE_RE = re.compile(r'^[ \t]*"([^"\r\n]+)"[ \t]*(?://.*)?$')
_VERSION_DIRECTIVE_RE = re.compile(r"^[ \t]*#version(?:\b|$)")


class IncludeError(ValueError):
    """Raised when a shader include declaration or directive is invalid."""


def validate_declared_includes(includes) -> list[str]:
    """Validate a definition's ``includes`` list, failing closed on any bad entry."""
    if not isinstance(includes, list):
        raise IncludeError("includes must be a list of strings")
    seen: set[str] = set()
    result: list[str] = []
    prev_bytes: bytes | None = None
    for entry in includes:
        if not isinstance(entry, str) or not entry:
            raise IncludeError("includes entries must be non-empty strings")
        if entry.startswith("/") or "\\" in entry or ".." in entry.split("/"):
            raise IncludeError(f"invalid shader include path '{entry}'")
        if entry not in ALLOWED_INCLUDES:
            raise IncludeError(f"unknown shader include '{entry}'")
        if entry in seen:
            raise IncludeError(f"duplicate shader include '{entry}'")
        entry_bytes = entry.encode("utf-8")
        if prev_bytes is not None and entry_bytes < prev_bytes:
            raise IncludeError(f"shader includes must be sorted in UTF-8 order: '{entry}'")
        prev_bytes = entry_bytes
        seen.add(entry)
        result.append(entry)
    return result


def _strip_comments_for_directive_scan(line: str, in_block_comment: bool) -> tuple[str, bool]:
    """Strip C-style comments from a line while tracking multi-line block comments."""
    out: list[str] = []
    i = 0
    n = len(line)
    while i < n:
        if in_block_comment:
            end = line.find("*/", i)
            if end == -1:
                return "".join(out), True
            i = end + 2
            in_block_comment = False
            continue
        if line.startswith("//", i):
            break
        if line.startswith("/*", i):
            in_block_comment = True
            i += 2
            continue
        out.append(line[i])
        i += 1
    return "".join(out), in_block_comment


def _load_shared_include(include_path: str, shared_dir: str) -> str:
    if include_path.startswith("/") or "\\" in include_path or ".." in include_path.split("/"):
        raise IncludeError(f"invalid include path '{include_path}'")
    if include_path != "shared/hash.glsl":
        raise IncludeError(f"unknown GLSL include '{include_path}'")
    rel = include_path[len("shared/"):]
    full_path = os.path.join(shared_dir, rel)
    if not os.path.isfile(full_path):
        raise IncludeError(f"missing shared include file '{include_path}'")
    with open(full_path, "r", encoding="utf-8") as fh:
        content = fh.read()
    in_block = False
    for line_no, raw_line in enumerate(content.splitlines(), start=1):
        code, in_block = _strip_comments_for_directive_scan(raw_line, in_block)
        if _INCLUDE_DIRECTIVE_RE.match(code):
            raise IncludeError(
                f"{include_path}:{line_no}: nested #include directives are not allowed"
            )
        if _VERSION_DIRECTIVE_RE.match(code):
            raise IncludeError(
                f"{include_path}:{line_no}: included GLSL files may not contain an active #version directive"
            )
    return content


def expand_glsl_includes(
    source: str,
    *,
    shared_dir: str = DEFAULT_SHARED_DIR,
    stage_path: str = "<stage>",
) -> tuple[str, list[tuple[str, str]]]:
    """Expand ``#include "shared/..."`` directives in GLSL source.

    Returns ``(expanded_source, resolved_includes)`` where ``resolved_includes``
    is a deduplicated ordered list of ``(include_path, included_source)`` pairs.
    """
    if "#include" not in source:
        return source, []
    out_lines: list[str] = []
    resolved: dict[str, str] = {}
    in_block = False
    for line_no, raw_line in enumerate(source.splitlines(), start=1):
        code, in_block = _strip_comments_for_directive_scan(raw_line, in_block)
        m = _INCLUDE_DIRECTIVE_RE.match(code)
        if not m:
            out_lines.append(raw_line)
            continue
        rest = m.group(1)
        qm = _QUOTED_INCLUDE_RE.match(rest)
        if not qm:
            raise IncludeError(
                f'{stage_path}:{line_no}: invalid #include syntax (expected #include "shared/...")'
            )
        include_path = qm.group(1)
        if include_path in resolved:
            raise IncludeError(
                f"{stage_path}:{line_no}: duplicate shader include '{include_path}'"
            )
        resolved[include_path] = _load_shared_include(include_path, shared_dir)
        out_lines.append(resolved[include_path].rstrip("\r\n"))
    suffix = "\n" if source.endswith("\n") else ""
    return "\n".join(out_lines) + suffix, list(resolved.items())


def compute_stage_include_digest(
    stage_source: str | bytes,
    resolved_includes: list[tuple[str, str | bytes]],
    *,
    stage_path: str = "<stage>",
) -> str:
    """Compute SHA-256 hex digest with ``nm-include-v1\\0`` u64be framing.

    Frames ``stage_path``, ``stage_source``, then each dependency sorted by
    UTF-8 byte order as ``frame(path) || frame(bytes)``.
    """
    h = hashlib.sha256()
    h.update(b"nm-include-v1\x00")
    stage_path_bytes = stage_path.encode("utf-8")
    stage_bytes = stage_source.encode("utf-8") if isinstance(stage_source, str) else stage_source
    h.update(struct.pack(">Q", len(stage_path_bytes)))
    h.update(stage_path_bytes)
    h.update(struct.pack(">Q", len(stage_bytes)))
    h.update(stage_bytes)
    deduped: dict[bytes, bytes] = {}
    for path, body in resolved_includes:
        p_bytes = path.encode("utf-8")
        b_bytes = body.encode("utf-8") if isinstance(body, str) else body
        deduped[p_bytes] = b_bytes
    for p_bytes in sorted(deduped):
        b_bytes = deduped[p_bytes]
        h.update(struct.pack(">Q", len(p_bytes)))
        h.update(p_bytes)
        h.update(struct.pack(">Q", len(b_bytes)))
        h.update(b_bytes)
    return h.hexdigest()
