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

from . import ops as _ops_mod
from . import registry as _registry_mod

_SHADERS_VERSION_RE = re.compile(r"^1(?:\.(?:0|[1-9][0-9]*)){0,2}$")
_COMPILER_DIR = os.path.dirname(os.path.abspath(__file__))
_PACKAGE_DIR = os.path.dirname(_COMPILER_DIR)
DEFAULT_LEGACY_BUNDLES_DIR = os.path.join(_PACKAGE_DIR, "legacy_shaders")
_BUILTIN_SHADERS_DIR = os.path.join(_PACKAGE_DIR, "shaders")
_BUILTIN_IS_1X: bool | None = None


class LegacyEditionError(RuntimeError):
    """Raised when a requested 1.x shader edition is unavailable or invalid."""

    def __init__(self, version: str, message: str):
        self.code = "ERR_LEGACY_EDITION_UNAVAILABLE"
        self.version = version
        super().__init__(message)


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


def _builtin_catalog_is_1x() -> bool:
    """Detect whether the addon's built-in effects catalog is still pre-2.x."""
    global _BUILTIN_IS_1X
    if _BUILTIN_IS_1X is not None:
        return _BUILTIN_IS_1X
    probe = os.path.join(_registry_mod.EFFECTS_DIR, "synth", "noise.json")
    try:
        with open(probe, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        _BUILTIN_IS_1X = isinstance(data, dict) and ("tiling" not in data and "loopLevel" not in data)
    except OSError:
        _BUILTIN_IS_1X = False
    return _BUILTIN_IS_1X


def _normalize_provider_result(version: str, parsed: dict, result) -> dict:
    """Normalize a host-supplied legacy provider result into an edition descriptor."""
    if isinstance(result, str):
        root = result
        effects_dir = os.path.join(root, "effects")
        shaders_root = os.path.join(root, "shaders")
        if not os.path.isdir(effects_dir):
            raise LegacyEditionError(
                version,
                "Legacy 1.x edition '%s' directory lacks effects/: %s" % (version, root),
            )
        if not os.path.isdir(shaders_root):
            shaders_root = root
        return {
            "version": version,
            "precision": parsed["precision"],
            "versionPath": parsed["versionPath"],
            "effectsDir": effects_dir,
            "shadersRoot": shaders_root,
            "builtinFallback": False,
        }
    if isinstance(result, dict):
        effects_dir = result.get("effectsDir") or result.get("effects_dir")
        shaders_root = result.get("shadersRoot") or result.get("shaders_root")
        root = result.get("root") or result.get("bundleDir") or result.get("bundle_dir")
        definitions = result.get("definitions")
        if root:
            effects_dir = effects_dir or os.path.join(root, "effects")
            shaders_root = shaders_root or (
                os.path.join(root, "shaders")
                if os.path.isdir(os.path.join(root, "shaders"))
                else root
            )
        if definitions is None and (not effects_dir or not os.path.isdir(effects_dir)):
            raise LegacyEditionError(
                version,
                "Legacy 1.x edition '%s' provider did not supply a valid effectsDir or definitions" % version,
            )
        return {
            "version": version,
            "precision": parsed["precision"],
            "versionPath": parsed["versionPath"],
            "effectsDir": effects_dir,
            "shadersRoot": shaders_root or _BUILTIN_SHADERS_DIR,
            "definitions": definitions,
            "builtinFallback": False,
        }
    raise LegacyEditionError(
        version,
        "Legacy 1.x edition '%s' provider returned unsupported descriptor: %r" % (version, type(result).__name__),
    )


def resolve_shaders_pragma_source(
    version: str,
    *,
    legacy_providers=None,
    bundled_root: str | None = None,
) -> dict:
    """Resolve an exact-precision 1.x edition source (provider or bundled directory).

    Exact authored precision (``1``, ``1.0``, ``1.0.353``) is preserved: a request
    for ``1.0.353`` never falls back to ``1.0`` or ``1``. Fails closed with
    :class:`LegacyEditionError` when no matching 1.x bundle or provider exists.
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

    # 2. Bundled versioned 1.x directory (<bundled_root>/<exact-version>/).
    root = bundled_root if bundled_root is not None else DEFAULT_LEGACY_BUNDLES_DIR
    candidate = os.path.join(root, version)
    if os.path.isdir(candidate):
        effects_dir = os.path.join(candidate, "effects")
        if not os.path.isdir(effects_dir):
            raise LegacyEditionError(
                version,
                "Bundled 1.x edition '%s' at %s is missing effects/" % (version, candidate),
            )
        shaders_root = os.path.join(candidate, "shaders")
        if not os.path.isdir(shaders_root):
            shaders_root = candidate
        return {
            "version": version,
            "precision": parsed["precision"],
            "versionPath": parsed["versionPath"],
            "effectsDir": effects_dir,
            "shadersRoot": shaders_root,
            "builtinFallback": False,
        }

    # 3. Pre-2.x compatibility: only when no explicit provider/bundle root was
    #    configured AND the built-in catalog is still 1.x. Once the built-in
    #    catalog moves to 2.x, unbundled 1.x editions fail closed.
    if legacy_providers is None and bundled_root is None and _builtin_catalog_is_1x():
        return {
            "version": version,
            "precision": parsed["precision"],
            "versionPath": parsed["versionPath"],
            "effectsDir": _registry_mod.EFFECTS_DIR,
            "shadersRoot": _BUILTIN_SHADERS_DIR,
            "builtinFallback": True,
        }

    raise LegacyEditionError(
        version,
        "Legacy 1.x shader edition '%s' (%s) is not bundled or supplied"
        % (version, parsed["versionPath"]),
    )


def load_legacy_edition(source: dict) -> dict:
    """Load an isolated registry + ops/enum/alias store for a resolved 1.x edition."""
    if source.get("builtinFallback"):
        return dict(source)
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
    else:
        reg_map, defs_list = _registry_mod.load_from_dir(source["effectsDir"])

    tables = _ops_mod.build_edition_tables(defs_list)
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
    """Bind an isolated 1.x edition on the current thread without mutating 2.x globals."""
    if edition.get("builtinFallback"):
        yield
        return
    with _registry_mod.with_edition_store(edition["registry"], edition["definitions"]):
        with _ops_mod.with_edition_tables(edition["opsTables"]):
            yield
