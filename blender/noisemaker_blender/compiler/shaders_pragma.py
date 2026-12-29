"""Parser and classifier for the 1.x ``shaders`` edition pragma.

Accepts ``shaders 1``, ``shaders 1.0``, and ``shaders 1.0.353`` (exact authored
precision preserved) and maps each to its versioned bundle path segment
(``/1/``, ``/1.0/``, ``/1.0.353/``). Programs without a ``shaders`` pragma run
under 2.x semantics.
"""

from __future__ import annotations

from contextlib import contextmanager
import json
import os
import re
import threading

from . import ops as _ops_mod
from . import registry as _registry_mod

_SHADERS_VERSION_RE = re.compile(r"^1(?:\.(?:0|[1-9][0-9]*)){0,2}\Z")
_COMPILER_DIR = os.path.dirname(os.path.abspath(__file__))
_PACKAGE_DIR = os.path.dirname(_COMPILER_DIR)
DEFAULT_LEGACY_BUNDLES_DIR = os.path.join(_PACKAGE_DIR, "legacy_shaders")

_EDITION_CACHE: dict[tuple[str, str], tuple[dict[str, dict], list[dict], dict]] = {}
_CACHE_LOCK = threading.Lock()


class LegacyEditionError(RuntimeError):
    """Raised when a requested 1.x shader edition is unavailable or invalid."""

    def __init__(self, version: str, message: str):
        self.code = "ERR_LEGACY_EDITION_UNAVAILABLE"
        self.version = version
        super().__init__(message)


def is_valid_shaders_pragma(version) -> bool:
    """True iff ``version`` matches ``^1(?:\\.(?:0|[1-9][0-9]*)){0,2}`` to the end of the
    string. Anchored with backslash-Z rather than a dollar sign, which would also accept a
    trailing newline."""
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


def _validate_shaders_root(version: str, shaders_root) -> str:
    """Require an existing shader root directory containing an ``effects/`` subtree."""
    if not isinstance(shaders_root, str) or not shaders_root:
        raise LegacyEditionError(
            version,
            "Legacy 1.x edition '%s' is missing a matching shadersRoot directory" % version,
        )
    effects_shaders = os.path.join(shaders_root, "effects")
    if not os.path.isdir(shaders_root) or not os.path.isdir(effects_shaders):
        raise LegacyEditionError(
            version,
            "Legacy 1.x edition '%s' shadersRoot lacks effects/: %s" % (version, shaders_root),
        )
    return os.path.abspath(shaders_root)


def _normalize_provider_result(version: str, parsed: dict, result) -> dict:
    """Normalize a host-supplied legacy provider result into an edition descriptor.

    A provider must supply BOTH matching legacy definitions (``effectsDir`` or
    ``definitions``) AND a matching ``shadersRoot`` containing ``effects/``.
    Never falls back to the rolling built-in shader or effect directories.
    """
    if isinstance(result, str):
        root = result
        effects_dir = os.path.join(root, "effects")
        shaders_root = os.path.join(root, "shaders")
        if not os.path.isdir(effects_dir):
            raise LegacyEditionError(
                version,
                "Legacy 1.x edition '%s' directory lacks effects/: %s" % (version, root),
            )
        shaders_root = _validate_shaders_root(version, shaders_root)
        return {
            "version": version,
            "resolvedVersion": version,
            "noisemakerRevision": None,
            "precision": parsed["precision"],
            "versionPath": parsed["versionPath"],
            "effectsDir": os.path.abspath(effects_dir),
            "shadersRoot": shaders_root,
        }
    if isinstance(result, dict):
        effects_dir = result.get("effectsDir") or result.get("effects_dir")
        shaders_root = result.get("shadersRoot") or result.get("shaders_root")
        root = result.get("root") or result.get("bundleDir") or result.get("bundle_dir")
        definitions = result.get("definitions")
        if root:
            effects_dir = effects_dir or os.path.join(root, "effects")
            shaders_root = shaders_root or os.path.join(root, "shaders")
        if definitions is None and (not isinstance(effects_dir, str) or not os.path.isdir(effects_dir)):
            raise LegacyEditionError(
                version,
                "Legacy 1.x edition '%s' provider did not supply a valid effectsDir or definitions" % version,
            )
        shaders_root = _validate_shaders_root(version, shaders_root)
        return {
            "version": version,
            "resolvedVersion": result.get("resolvedVersion") or version,
            "noisemakerRevision": result.get("noisemakerRevision"),
            "precision": parsed["precision"],
            "versionPath": parsed["versionPath"],
            "effectsDir": os.path.abspath(effects_dir) if isinstance(effects_dir, str) else None,
            "shadersRoot": shaders_root,
            "definitions": definitions,
        }
    raise LegacyEditionError(
        version,
        "Legacy 1.x edition '%s' provider returned unsupported descriptor: %r" % (version, type(result).__name__),
    )


def _resolve_from_manifest(version: str, parsed: dict, root: str) -> dict | None:
    """Resolve ``version`` through ``<root>/manifest.json`` (releases + lines)."""
    manifest_path = os.path.join(root, "manifest.json")
    if not os.path.isfile(manifest_path):
        return None
    with open(manifest_path, "r", encoding="utf-8-sig") as fh:
        manifest = json.load(fh)
    releases = manifest.get("releases") if isinstance(manifest, dict) else None
    lines = manifest.get("lines") if isinstance(manifest, dict) else None
    if not isinstance(releases, dict):
        return None

    target_version = None
    if version in releases:
        target_version = version
    elif isinstance(lines, dict) and version in lines:
        target_version = lines[version]

    if not target_version or target_version not in releases:
        return None

    entry = releases[target_version]
    if not isinstance(entry, dict) or not isinstance(entry.get("path"), str):
        raise LegacyEditionError(
            version,
            "Bundled 1.x manifest entry for '%s' (%s) is invalid" % (version, target_version),
        )
    release_dir = os.path.abspath(os.path.join(root, entry["path"]))
    effects_dir = os.path.join(release_dir, "effects")
    if not os.path.isdir(effects_dir):
        raise LegacyEditionError(
            version,
            "Bundled 1.x release '%s' at %s is missing effects/" % (target_version, release_dir),
        )
    shaders_root = _validate_shaders_root(version, os.path.join(release_dir, "shaders"))
    return {
        "version": version,
        "resolvedVersion": entry.get("version") or target_version,
        "noisemakerRevision": entry.get("noisemakerRevision"),
        "precision": parsed["precision"],
        "versionPath": parsed["versionPath"],
        "effectsDir": os.path.abspath(effects_dir),
        "shadersRoot": shaders_root,
    }


def resolve_shaders_pragma_source(
    version: str,
    *,
    legacy_providers=None,
    bundled_root: str | None = None,
) -> dict:
    """Resolve an authored 1.x edition pin to a pinned definition + shader bundle.

    Exact authored precision (``1``, ``1.0``, ``1.0.351``, ``1.5``, ``1.5.0``)
    is preserved: an unavailable exact release fails closed with
    :class:`LegacyEditionError` instead of falling back to another release or
    relabeling the rolling built-in catalog.
    """
    parsed = parse_shaders_pragma(version)
    if parsed is None:
        raise LegacyEditionError(str(version), "Invalid shaders edition pragma: %r" % (version,))

    # 1. Host-supplied providers (callable or exact-precision mapping).
    if legacy_providers is not None:
        if callable(legacy_providers):
            supplied = legacy_providers(version, dict(parsed))
            if supplied is not None:
                return _normalize_provider_result(version, parsed, supplied)
        elif isinstance(legacy_providers, dict):
            entry = None
            if version in legacy_providers:
                entry = legacy_providers[version]
            elif parsed["versionPath"] in legacy_providers:
                entry = legacy_providers[parsed["versionPath"]]
            elif "*" in legacy_providers:
                entry = legacy_providers["*"]
            if callable(entry):
                entry = entry(version, dict(parsed))
            if entry is not None:
                return _normalize_provider_result(version, parsed, entry)
        raise LegacyEditionError(
            version,
            "Legacy 1.x shader edition '%s' (%s) was not supplied by legacyProviders"
            % (version, parsed["versionPath"]),
        )

    # 2. Bundled pinned releases (<root>/manifest.json, or <root>/<exact-version>/).
    root = bundled_root if bundled_root is not None else DEFAULT_LEGACY_BUNDLES_DIR
    resolved = _resolve_from_manifest(version, parsed, root)
    if resolved is not None:
        return resolved

    candidate = os.path.join(root, version)
    if os.path.isdir(candidate):
        effects_dir = os.path.join(candidate, "effects")
        if not os.path.isdir(effects_dir):
            raise LegacyEditionError(
                version,
                "Bundled 1.x edition '%s' at %s is missing effects/" % (version, candidate),
            )
        shaders_root = _validate_shaders_root(version, os.path.join(candidate, "shaders"))
        return {
            "version": version,
            "resolvedVersion": version,
            "noisemakerRevision": None,
            "precision": parsed["precision"],
            "versionPath": parsed["versionPath"],
            "effectsDir": os.path.abspath(effects_dir),
            "shadersRoot": shaders_root,
        }

    raise LegacyEditionError(
        version,
        "Legacy 1.x shader edition '%s' (%s) is not bundled or supplied"
        % (version, parsed["versionPath"]),
    )


def load_legacy_edition(source: dict) -> dict:
    """Load an isolated registry + ops/enum/alias store for a resolved 1.x edition."""
    definitions = source.get("definitions")
    if definitions is not None:
        reg_map: dict[str, dict] = {}
        defs_list: list[dict] = []
        for raw in definitions:
            definition = dict(raw)
            _registry_mod.validate_definition_version(
                definition, label=definition.get("func") or "definition"
            )
            defs_list.append(definition)
            ns = definition.get("namespace")
            fn = definition.get("func")
            if ns and fn:
                for key in (fn, "%s.%s" % (ns, fn), "%s/%s" % (ns, fn)):
                    reg_map[key] = definition
        tables = _ops_mod.build_edition_tables(defs_list)
    else:
        cache_key = (source["effectsDir"], source["shadersRoot"])
        with _CACHE_LOCK:
            cached = _EDITION_CACHE.get(cache_key)
        if cached is None:
            reg_map, defs_list = _registry_mod.load_from_dir(source["effectsDir"])
            tables = _ops_mod.build_edition_tables(defs_list)
            with _CACHE_LOCK:
                _EDITION_CACHE[cache_key] = (reg_map, defs_list, tables)
        else:
            reg_map, defs_list, tables = cached

    edition = dict(source)
    edition["registry"] = reg_map
    edition["definitions"] = defs_list
    edition["opsTables"] = tables
    return edition


def resolve_and_load_legacy_edition(version: str, options: dict | None = None) -> dict:
    """Resolve and load a 1.x edition using compiler ``options``."""
    opts = options if isinstance(options, dict) else {}
    legacy_providers = opts.get("legacyProviders")
    if legacy_providers is None:
        legacy_providers = opts.get("legacy_providers")
    bundled_root = opts.get("legacyBundlesRoot")
    if bundled_root is None:
        bundled_root = opts.get("legacy_bundles_root")
    source = resolve_shaders_pragma_source(
        version,
        legacy_providers=legacy_providers,
        bundled_root=bundled_root,
    )
    return load_legacy_edition(source)


@contextmanager
def with_legacy_edition(edition: dict):
    """Bind an isolated 1.x edition on the current thread without mutating 2.x globals.

    Mirrors upstream ``withLegacyEdition``: exposes any runtime-registered
    ``user.*`` Portable effects inside the isolated store without mutating
    2.x globals or falling back to 2.x catalog effects.
    """
    reg_map = edition["registry"]
    defs_list = edition["definitions"]
    tables = edition["opsTables"]

    user_defs = [d for d in _registry_mod.all_effects() if d.get("namespace") == "user"]
    if user_defs:
        reg_map = dict(reg_map)
        defs_list = list(defs_list)
        added = []
        for udef in user_defs:
            fn = udef.get("func")
            if not fn:
                continue
            full_key = "user.%s" % fn
            if full_key in reg_map:
                continue
            defs_list.append(udef)
            for key in (fn, full_key, "user/%s" % fn):
                reg_map[key] = udef
            added.append(udef)
        if added:
            tables = _ops_mod.build_edition_tables(defs_list)

    with _registry_mod.with_edition_store(reg_map, defs_list):
        with _ops_mod.with_edition_tables(tables):
            yield
