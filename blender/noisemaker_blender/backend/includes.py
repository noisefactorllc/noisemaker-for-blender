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
from collections import Counter

ALLOWED_INCLUDES = frozenset(["shared/hash.glsl", "shared/hash.wgsl"])

_BACKEND_DIR = os.path.dirname(os.path.abspath(__file__))
_PACKAGE_DIR = os.path.dirname(_BACKEND_DIR)
DEFAULT_SHARED_DIR = os.path.join(_PACKAGE_DIR, "shaders", "shared")

# Horizontal whitespace is legal between ``#`` and the directive name (C
# preprocessor grammar, and GLSL's own horizontal-space set includes the
# vertical tab and form feed), so the fail-closed scans must tolerate all of
# it: otherwise ``# include "shared/hash.glsl"`` or ``#\x0cinclude ...`` slips
# through as inert text while a real GLSL compiler still processes it.
_WS = r"[ \t\v\f]"
_INCLUDE_DIRECTIVE_RE = re.compile(r"^" + _WS + r"*#" + _WS + r"*include\b(.*)$")
_QUOTED_INCLUDE_RE = re.compile(r'^' + _WS + r'*"([^"\r\n]+)"' + _WS + r'*(?://.*)?$')
_VERSION_DIRECTIVE_RE = re.compile(r"^" + _WS + r"*#" + _WS + r"*version(?:\b|$)")


_LINE_TERMINATOR_RE = re.compile(r"\r\n|\r|\n")

# C/GLSL line splicing: a backslash immediately before a line terminator joins
# the two lines *before* the preprocessor looks for directives, so
# ``#inc\<LF>lude "shared/hash.glsl"`` is a real include to a compiler while a
# line-oriented scan sees plain text. The scans below compare the directives
# found before and after splicing and fail closed on any difference.
_SPLICE_RE = re.compile(r"\\\r\n|\\\n|\\\r")


def _split_lines(text: str) -> list[str]:
    """Split on GLSL line terminators only (CR, LF, CRLF).

    ``str.splitlines`` also breaks on vertical tab, form feed, MS-DOS EOF,
    U+0085, U+2028 and U+2029. GLSL treats those as horizontal whitespace, so
    splitting on them would tear ``#\\x0cinclude "shared/hash.glsl"`` into a
    bare ``#`` and an ``include`` fragment: the directive would then be passed
    through unresolved while a real compiler still honours it.
    """
    lines = _LINE_TERMINATOR_RE.split(text)
    if lines and lines[-1] == "":
        lines.pop()
    return lines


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


def _directive_lines(text: str) -> list[tuple[int, str]]:
    """Return ``(line_no, code)`` for lines that look like include/version directives."""
    found: list[tuple[int, str]] = []
    in_block = False
    for line_no, raw_line in enumerate(_split_lines(text), start=1):
        code, in_block = _strip_comments_for_directive_scan(raw_line, in_block)
        if _INCLUDE_DIRECTIVE_RE.match(code) or _VERSION_DIRECTIVE_RE.match(code):
            found.append((line_no, code))
    return found


def _splicing_hides_a_directive(text: str) -> bool:
    """True when line splicing would turn inert text into an active directive.

    Line-oriented scanning cannot see a directive split by a backslash-newline.
    Rather than reason about splice seam positions, re-scan the spliced text and
    compare counts: any directive that only appears after splicing is a bypass.
    The comparison is one-directional on purpose: splicing that *removes* a
    directive is not a bypass in itself, it is a comment continued onto the
    next line. Callers must still scan the spliced text (see ``_spliced``), or
    they will *expand* a directive a compiler only ever sees as comment text.
    """
    if "\\" not in text:
        return False
    plain = Counter(code for _, code in _directive_lines(text))
    spliced = Counter(code for _, code in _directive_lines(_SPLICE_RE.sub("", text)))
    return bool(spliced - plain)


def _spliced(text: str) -> str:
    """Apply C/GLSL phase-2 line splicing.

    A real preprocessor splices backslash-newline *before* it strips comments,
    so ``// note \\<LF>#include "..."`` is one comment line and the directive is
    inert. Scanning the physical lines instead would see the include as active
    and inject the allowlisted body into text the driver still reads as a
    comment. Splicing first keeps the scan aligned with the compiler.
    """
    if "\\" not in text:
        return text
    return _SPLICE_RE.sub("", text)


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
    if _splicing_hides_a_directive(content):
        raise IncludeError(
            f"{include_path}: line splicing would expose a nested #include or #version directive"
        )
    in_block = False
    for line_no, raw_line in enumerate(_split_lines(_spliced(content)), start=1):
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
    if "#" not in source:
        return source, []
    if _splicing_hides_a_directive(source):
        raise IncludeError(
            f"{stage_path}: line splicing would expose an #include or #version directive"
        )
    out_lines: list[str] = []
    resolved: dict[str, str] = {}
    in_block = False
    for line_no, raw_line in enumerate(_split_lines(_spliced(source)), start=1):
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
