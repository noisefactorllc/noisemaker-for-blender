"""registry.py -- effect-definition registry for the in-Blender DSL->graph compiler.

Loads the NORMALIZED effect-definition JSON files emitted by
``tools/convert-defs-blender.mjs`` into ``effects/<namespace>/<func>.json`` and
registers each under the same lookup-key forms the reference engine uses, so the
ported validator (stage 3) and expander (stage 4) can resolve an op by any of:

  * ``func``          -- bare function name (e.g. ``noise``)
  * ``namespace.func``-- dotted, fully-qualified (e.g. ``synth.noise``)
  * ``namespace/func``-- slash form (e.g. ``synth/noise``)

This mirrors the registration performed in ``tools/export-graph.mjs``
``bootstrapReference`` (which registers ``func``, ``ns.func``, ``ns/name`` and
``ns.name``). Every reference effect has ``dirname == func``, so ``ns/name`` and
``ns.name`` collapse to ``ns/func`` and ``ns.func`` -- the three distinct forms
above.

The reference's bare-``func`` registry is last-writer-wins (a ``Map.set``). Two
funcs collide across namespaces (``noise`` in classicNoisedeck + synth;
``noise3d`` in classicNoisedeck + synth3d). We register effects in sorted
(namespace, func) order so the winner is deterministic; consumers that care about
the namespace MUST resolve via the dotted/slash form (which is what the expander
does -- it calls ``get_effect`` with the fully-qualified op name).

stdlib-only and self-contained: locates ``effects/`` relative to THIS file (the
addon package), not via any ``..``/external path or environment variable.
"""

from __future__ import annotations

from contextlib import contextmanager
import json
import os
import threading

# effects/ lives as a sibling of this package's ``compiler/`` dir:
#   blender/noisemaker_blender/compiler/registry.py  (this file)
#   blender/noisemaker_blender/effects/<ns>/<func>.json
_COMPILER_DIR = os.path.dirname(os.path.abspath(__file__))
_PACKAGE_DIR = os.path.dirname(_COMPILER_DIR)            # noisemaker_blender/
EFFECTS_DIR = os.path.join(_PACKAGE_DIR, "effects")

# Module-level registry. Keyed by every lookup form -> the same definition dict.
_REGISTRY: dict[str, dict] = {}
# Canonical list of definitions in deterministic (namespace, func) order. Each
# entry appears exactly once here (unlike _REGISTRY, which has multiple keys per
# effect). This is the authoritative set for iteration/counting.
_DEFINITIONS: list[dict] = []
_LOADED = False
_LOCK = threading.Lock()
_ACTIVE_EDITION = threading.local()


def _active_store():
    return getattr(_ACTIVE_EDITION, "store", None)


def has_active_edition() -> bool:
    """True while an isolated legacy edition store is bound on this thread."""
    return _active_store() is not None


def load_from_dir(effects_dir: str) -> tuple[dict[str, dict], list[dict]]:
    """Load normalized effect definitions from ``effects_dir`` without mutating globals."""
    if not os.path.isdir(effects_dir):
        raise FileNotFoundError("effects directory not found: %s" % effects_dir)
    reg_map: dict[str, dict] = {}
    defs_list: list[dict] = []
    for namespace in sorted(os.listdir(effects_dir)):
        ns_dir = os.path.join(effects_dir, namespace)
        if not os.path.isdir(ns_dir):
            continue
        for filename in sorted(os.listdir(ns_dir)):
            if not filename.endswith(".json"):
                continue
            path = os.path.join(ns_dir, filename)
            with open(path, "r", encoding="utf-8-sig") as fh:
                definition = json.load(fh)
            definition.setdefault("namespace", namespace)
            definition.setdefault("func", filename[: -len(".json")])
            validate_definition_version(definition, label=definition.get("func") or "definition")
            defs_list.append(definition)
            ns = definition.get("namespace")
            fn = definition.get("func")
            if ns and fn:
                for key in _key_forms(ns, fn):
                    reg_map[key] = definition
    return reg_map, defs_list


@contextmanager
def with_edition_store(reg_map: dict[str, dict], defs_list: list[dict]):
    """Bind an isolated effect-definition store on this thread without mutating globals."""
    prev = getattr(_ACTIVE_EDITION, "store", None)
    _ACTIVE_EDITION.store = (reg_map, defs_list)
    try:
        yield
    finally:
        if prev is None:
            if hasattr(_ACTIVE_EDITION, "store"):
                delattr(_ACTIVE_EDITION, "store")
        else:
            _ACTIVE_EDITION.store = prev


def _key_forms(namespace: str, func: str) -> tuple[str, str, str]:
    """The three lookup keys an effect is registered under."""
    return (func, "%s.%s" % (namespace, func), "%s/%s" % (namespace, func))


MAX_FORMAT_VERSION = 2
PORTABLE_FORMAT = "noisemaker-portable-effect"


def validate_definition_version(definition: dict, label: str = "definition") -> None:
    """Fail closed on unsupported Portable/definition formatVersion or version > 2."""
    if not isinstance(definition, dict):
        raise ValueError("%s: expected a JSON object" % label)
    if "formatVersion" in definition:
        fv = definition["formatVersion"]
        if isinstance(fv, bool) or not isinstance(fv, int) or fv < 1 or fv > MAX_FORMAT_VERSION:
            raise ValueError("%s: unsupported formatVersion %r (supported: 1..%d)" % (
                label, fv, MAX_FORMAT_VERSION))
    if "format" in definition:
        if definition["format"] != PORTABLE_FORMAT:
            raise ValueError("%s: unsupported format %r" % (label, definition["format"]))
        ver = definition.get("version")
        if isinstance(ver, bool) or not isinstance(ver, int) or ver != MAX_FORMAT_VERSION:
            raise ValueError("%s: unsupported Portable version %r (expected %d)" % (
                label, ver, MAX_FORMAT_VERSION))


def _register(definition: dict) -> None:
    """Register one definition under all of its lookup-key forms.

    Bare-``func`` is last-writer-wins (matches the reference Map). The dotted and
    slash forms are unique per effect, so they never clobber another effect.
    """
    validate_definition_version(definition, label=definition.get("func") or "definition")
    namespace = definition.get("namespace")
    func = definition.get("func")
    if not namespace or not func:
        return
    for key in _key_forms(namespace, func):
        _REGISTRY[key] = definition


def load(force: bool = False) -> int:
    """Load and register every effects/<ns>/<func>.json. Idempotent.

    Returns the number of distinct effect definitions registered.
    """
    global _LOADED
    with _LOCK:
        if _LOADED and not force:
            return len(_DEFINITIONS)

        _REGISTRY.clear()
        _DEFINITIONS.clear()

        if not os.path.isdir(EFFECTS_DIR):
            raise FileNotFoundError(
                "effects directory not found: %s (run tools/convert-defs-blender.mjs "
                "to generate the normalized effect definitions)" % EFFECTS_DIR
            )

        # Walk in sorted (namespace, func) order for deterministic collision
        # resolution and stable iteration.
        for namespace in sorted(os.listdir(EFFECTS_DIR)):
            ns_dir = os.path.join(EFFECTS_DIR, namespace)
            if not os.path.isdir(ns_dir):
                continue
            for filename in sorted(os.listdir(ns_dir)):
                if not filename.endswith(".json"):
                    continue
                path = os.path.join(ns_dir, filename)
                with open(path, "r", encoding="utf-8-sig") as fh:
                    definition = json.load(fh)
                # Trust the JSON's own namespace/func; fall back to the path.
                definition.setdefault("namespace", namespace)
                definition.setdefault("func", filename[: -len(".json")])
                _DEFINITIONS.append(definition)
                _register(definition)

        _LOADED = True
        return len(_DEFINITIONS)


def _ensure_loaded() -> None:
    if not _LOADED:
        load()


def register_portable(definition: dict) -> None:
    """Register a validated Portable (``user.*``) definition.

    Mirrors ``registerPortableEffect``'s registry writes: the definition lands
    under ``user.<func>`` and ``user/<func>`` only -- a built-in's bare-name
    lookup is preserved (upstream restores the previous bare entry), and an
    absent bare name stays absent. The definition joins ``_DEFINITIONS`` so a
    forced rebuild re-registers it identically.
    """
    namespace = definition.get("namespace")
    func = definition.get("func")
    if namespace != "user" or not func:
        raise ValueError("register_portable: definition must be a user effect with a func")
    with _LOCK:
        for key in ("user.%s" % func, "user/%s" % func):
            if key in _REGISTRY:
                raise ValueError("register_portable: %s is already registered" % key)
            _REGISTRY[key] = definition
        _DEFINITIONS.append(definition)


def get_effect(key: str):
    """Look up an effect definition by any registered key form.

    Accepts the bare ``func``, ``namespace.func``, or ``namespace/func``. Returns
    the normalized definition dict, or ``None`` if no effect is registered under
    ``key`` (matching the reference ``getEffect`` Map semantics).
    """
    active = _active_store()
    if active is not None:
        return active[0].get(key)
    _ensure_loaded()
    return _REGISTRY.get(key)


def has_effect(key: str) -> bool:
    """True if any effect is registered under ``key``."""
    active = _active_store()
    if active is not None:
        return key in active[0]
    _ensure_loaded()
    return key in _REGISTRY


def all_effects() -> list[dict]:
    """All distinct effect definitions, in deterministic (namespace, func) order."""
    active = _active_store()
    if active is not None:
        return list(active[1])
    _ensure_loaded()
    return list(_DEFINITIONS)


def registered_keys() -> list[str]:
    """Every lookup key currently registered (sorted). Mostly for diagnostics."""
    active = _active_store()
    if active is not None:
        return sorted(active[0])
    _ensure_loaded()
    return sorted(_REGISTRY)


def effect_count() -> int:
    """Number of distinct effect definitions registered."""
    active = _active_store()
    if active is not None:
        return len(active[1])
    _ensure_loaded()
    return len(_DEFINITIONS)
