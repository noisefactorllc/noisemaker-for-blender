"""ops.py -- op/enum/alias registry derived from the effect-definition registry.

The reference validator consumes several module-level registries that are
populated at effect-registration time in ``shaders/src/renderer/canvas.js``
(``registerEffectWithRuntime`` + ``registerStarterOpForEffect``):

  * ``ops``           -- ``{ 'ns.func': { name, args: [...] } }`` where each arg
                         is derived from the effect's ``globals`` entry.
  * ``STARTER_OPS``   -- set of starter op names (bare ``func`` and ``ns.func``),
                         where "starter" == ``isStarterEffect`` (no passes, or no
                         pass input references a pipeline input).
  * ``enums``         -- nested choice tree merged from every effect's
                         ``globals[*].choices`` under ``ns.func.key``.
  * ``param_aliases`` -- ``{ 'ns.func': { oldName: newName } }``
  * ``effect_aliases``-- ``{ 'ns.func': replacementName }`` (only when an effect
                         is ``hidden`` and has ``deprecatedBy``).

This module ports that registration logic verbatim and drives it from
``registry.py`` (the normalized effect-definition loader). It is the bridge
between the port's effect-def JSON and the reference validator's runtime state.

Determinism: effects are processed in the same sorted ``(namespace, func)`` order
``registry.load()`` uses, so bare-name collisions (``noise``, ``noise3d``) resolve
identically run-to-run. The validator resolves ops via the search order using
fully-qualified ``ns.func`` keys, so bare-name collision order never affects
validated output for namespaced lookups.

stdlib-only and self-contained: imports only sibling compiler modules + stdlib.
"""

from __future__ import annotations

import math
from contextlib import contextmanager
import threading

from . import registry
from .lang_data import STD_ENUMS

PORTABLE_FORMAT = "noisemaker-portable-effect"
PORTABLE_VERSION = 2
LOOP_LEVELS = frozenset(["noise", "exact"])
DEFAULT_LOOP_LEVEL = "noise"
TILING_MODES = frozenset(["exact", "overlap", "none"])
UNSET_BEHAVIORS = frozenset(["chain", "black", "own", "named"])
INPUT_TEXTURE_TYPES = frozenset(["surface", "volume", "geometry"])
COOPERATING_GROUP_ROLES = frozenset(["owner", "writer", "reader", "reader-writer", "host-filled"])
COOPERATING_RESOURCE_ROLES = frozenset(["read", "write", "read-write", "host-filled"])


def effective_loop_level(definition) -> str:
    """Resolve a definition's loop level, defaulting to 'noise' when omitted."""
    if isinstance(definition, dict):
        level = definition.get("loopLevel")
        if level in LOOP_LEVELS:
            return level
    return DEFAULT_LOOP_LEVEL


def is_seed_param(param_name: str, spec=None) -> bool:
    """Return True if a parameter inherits the program seed (named 'seed' or inheritsSeed: true)."""
    if param_name == "seed":
        return True
    return isinstance(spec, dict) and spec.get("inheritsSeed") is True

# Pipeline-input surface names; a pass referencing any of these (in pass.inputs)
# means the effect needs an input -> NOT a starter.
#
# This is the EXACT set used by the golden-generating oracle
# (tools/dump-compile.mjs bootstrapReference): ['inputTex','inputTex3d','src',
# 'o0','o1']. canvas.js's isStarterEffect uses a slightly different set
# (inputTex/inputTex3d/o0..o7); the two agree on every effect in the catalog
# (verified: zero divergence across all 184 defs, since no pass.inputs value is
# 'src' or 'o2'..'o7'), but we match the oracle that produced the goldens.
_PIPELINE_INPUTS = frozenset(["inputTex", "inputTex3d", "src", "o0", "o1"])

_OPS: dict[str, dict] = {}
_STARTER_OPS: set[str] = set()
_ENUMS: dict[str, dict] = {}
_PARAM_ALIASES: dict[str, dict] = {}
_EFFECT_ALIASES: dict[str, str] = {}

_BUILT = False
_LOCK = threading.Lock()
_ACTIVE_EDITION = threading.local()


def _active_tables():
    return getattr(_ACTIVE_EDITION, "tables", None)


def build_edition_tables(definitions: list[dict]) -> dict:
    """Build isolated ops/starters/enums/alias tables from ``definitions`` without mutating globals."""
    ops_map: dict[str, dict] = {}
    starter_ops: set[str] = set()
    enums_tree: dict[str, dict] = {}
    _merge_choice_tree(enums_tree, _deepcopy_tree(STD_ENUMS))
    param_aliases: dict[str, dict] = {}
    for definition in definitions:
        _register_effect_into(definition, ops_map, starter_ops, enums_tree, param_aliases)
    return {
        "ops": ops_map,
        "starter_ops": starter_ops,
        "enums": enums_tree,
        "param_aliases": param_aliases,
        "effect_aliases": {},
    }


@contextmanager
def with_edition_tables(tables: dict):
    """Bind isolated op/enum/alias tables on this thread without mutating globals."""
    prev = getattr(_ACTIVE_EDITION, "tables", None)
    _ACTIVE_EDITION.tables = tables
    try:
        yield
    finally:
        if prev is None:
            if hasattr(_ACTIVE_EDITION, "tables"):
                delattr(_ACTIVE_EDITION, "tables")
        else:
            _ACTIVE_EDITION.tables = prev


# --- isValidIdentifier / sanitizeEnumName (canvas.js) -------------------------
def _is_valid_identifier(name) -> bool:
    """Port of ``isValidIdentifier``: ``/^[a-zA-Z_$][a-zA-Z0-9_$]*$/``."""
    if not isinstance(name, str) or not name:
        return False
    first = name[0]
    if not (first.isalpha() or first in "_$"):
        return False
    for ch in name[1:]:
        if not (ch.isalnum() or ch in "_$"):
            return False
    # JS ``isalpha``/``isalnum`` here are ASCII; Python str.isalpha accepts
    # unicode letters, so restrict to ASCII to match the regex exactly.
    return all(ord(ch) < 128 for ch in name)


def _sanitize_enum_name(name: str):
    """Port of ``sanitizeEnumName`` (canvas.js).

    "Cell Scale" -> "CellScale"; strips invalid chars; returns None if the
    result is not a valid identifier.
    """
    # result = name.replace(/\s+(.)/g, (_, c) => c.toUpperCase()).replace(/\s+/g, '')
    result_chars = []
    i = 0
    n = len(name)
    while i < n:
        ch = name[i]
        if ch.isspace():
            # consume the whole run of whitespace
            j = i
            while j < n and name[j].isspace():
                j += 1
            if j < n:
                # uppercase the char following the whitespace run
                result_chars.append(name[j].upper())
                i = j + 1
            else:
                # trailing whitespace run -> dropped
                i = j
        else:
            result_chars.append(ch)
            i += 1
    result = "".join(result_chars)
    # result = result.replace(/[^a-zA-Z0-9_]/g, '')
    result = "".join(ch for ch in result if (ch.isascii() and (ch.isalnum() or ch == "_")))
    if not _is_valid_identifier(result):
        return None
    return result


def _is_starter_effect(definition: dict) -> bool:
    """Port of ``isStarterEffect`` driven by an effect definition dict."""
    passes = definition.get("passes") or []
    if len(passes) == 0:
        return True
    for pass_ in passes:
        inputs = pass_.get("inputs")
        if inputs and any(v in _PIPELINE_INPUTS for v in inputs.values()):
            return False
    return True


def _merge_choice_tree(target: dict, source: dict) -> None:
    """Port of enums.deepMerge for the choice-tree shape we register.

    The reference ``mergeIntoEnums`` deep-merges nested plain objects but assigns
    (does not recurse into) an enum-entry leaf carrying both ``type`` and ``value``.
    Our source tree is ``{ns: {func: {key: {choiceName: {type:'Number', value}}}}}``
    so the namespace/func/key levels are merged and the leaf enum entries are
    assigned -- which is exactly what deepMerge does. Checking only for a
    ``type`` key is insufficient because an effect may itself have a choice
    parameter named ``type``; that container must still merge with sibling
    parameter trees such as ``volumeSize``.
    """
    for key, source_val in source.items():
        target_val = target.get(key)
        if (
            isinstance(source_val, dict)
            and isinstance(target_val, dict)
            and not ("type" in source_val and "value" in source_val)
        ):
            _merge_choice_tree(target_val, source_val)
        else:
            target[key] = source_val


def _register_effect_into(
    definition: dict,
    ops_map: dict[str, dict],
    starter_ops: set[str],
    enums_tree: dict[str, dict],
    param_aliases: dict[str, dict] | None = None,
) -> None:
    """Port of ``registerEffectWithRuntime`` + ``registerStarterOpForEffect`` into target tables."""
    namespace = definition.get("namespace")
    func = definition.get("func")
    if not namespace or not func:
        return

    op_key = "%s.%s" % (namespace, func)

    # --- build args from globals (preserve insertion order) -------------------
    args = []
    globals_ = definition.get("globals") or {}
    for key, spec in globals_.items():
        enum_path = spec.get("enum") or spec.get("enumPath")
        choices = spec.get("choices")
        if choices and not enum_path:
            enum_path = "%s.%s.%s" % (namespace, func, key)
            key_tree = {}
            for name, val in choices.items():
                if name.endswith(":"):
                    continue
                key_tree[name] = {"type": "Number", "value": val}
                sanitized = _sanitize_enum_name(name)
                if sanitized and sanitized != name:
                    key_tree[sanitized] = {"type": "Number", "value": val}
            # Merge into the running enum tree exactly like mergeIntoEnums would.
            _merge_choice_tree(enums_tree, {namespace: {func: {key: key_tree}}})

        spec_type = spec.get("type")
        arg = {
            "name": key,
            "type": "color" if spec_type == "vec4" else spec_type,
            "default": spec.get("default"),
            "enum": enum_path,
            "enumPath": enum_path,
            "min": spec.get("min"),
            "max": spec.get("max"),
            "uniform": spec.get("uniform"),
            "choices": choices,
        }
        if spec.get("inheritsSeed") is True:
            arg["inheritsSeed"] = True
        args.append(arg)

    ops_map[op_key] = {"name": func, "args": args}

    # --- starter ops ----------------------------------------------------------
    starter = definition.get("starter")
    if not isinstance(starter, bool):
        starter = _is_starter_effect(definition)
    if starter:
        starter_ops.add(op_key)
        if namespace != "user":
            starter_ops.add(func)

    # --- parameter aliases ----------------------------------------------------
    if param_aliases is not None:
        aliases = definition.get("paramAliases")
        if isinstance(aliases, dict) and aliases:
            param_aliases[op_key] = dict(aliases)


def _register_effect(definition: dict) -> None:
    """Port of ``registerEffectWithRuntime`` + ``registerStarterOpForEffect``."""
    _register_effect_into(definition, _OPS, _STARTER_OPS, _ENUMS, _PARAM_ALIASES)


def _build(force: bool = False) -> None:
    global _BUILT
    with _LOCK:
        if _BUILT and not force:
            return
        _OPS.clear()
        _STARTER_OPS.clear()
        _ENUMS.clear()
        _PARAM_ALIASES.clear()
        _EFFECT_ALIASES.clear()
        # Seed the enum tree with the standard enums (mergeIntoEnums(stdEnums)).
        _merge_choice_tree(_ENUMS, _deepcopy_tree(STD_ENUMS))
        for definition in registry.all_effects():
            _register_effect(definition)
        _BUILT = True


def _deepcopy_tree(node):
    if isinstance(node, dict):
        return {k: _deepcopy_tree(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_deepcopy_tree(v) for v in node]
    return node


def _ensure_built() -> None:
    if not _BUILT:
        _build()


# --- public accessors (the validator's view of the registries) ----------------
def ops() -> dict:
    active = _active_tables()
    if active is not None:
        return active["ops"]
    _ensure_built()
    return _OPS


def get_op(name: str):
    active = _active_tables()
    if active is not None:
        return active["ops"].get(name)
    _ensure_built()
    return _OPS.get(name)


def has_op(name: str) -> bool:
    active = _active_tables()
    if active is not None:
        return name in active["ops"]
    _ensure_built()
    return name in _OPS


def enums() -> dict:
    active = _active_tables()
    if active is not None:
        return active["enums"]
    _ensure_built()
    return _ENUMS


def is_starter_op(name) -> bool:
    """Port of ``validator.isStarterOp``."""
    active = _active_tables()
    if active is not None:
        starters = active["starter_ops"]
    else:
        _ensure_built()
        starters = _STARTER_OPS
    if not isinstance(name, str):
        return False
    # Force particles to be non-starter (workaround for stale manifest/cache).
    if name == "particles" or name == "render.particles":
        return False
    if name in starters:
        return True
    parts = name.split(".")
    if len(parts) > 1:
        canonical = parts[-1]
        if canonical in starters:
            for op in starters:
                if op.endswith("." + canonical):
                    # A namespaced starter exists but our exact name was not in
                    # the set -> we are not a starter.
                    return False
            return True
    return False


def get_param_aliases(op_name: str) -> dict:
    """Port of ``paramAliases.getParamAliases`` (read-only; no mutation).

    Returns a copy of the alias map registered for ``op_name``
    (``{ oldName: newName }``, empty when none).
    """
    active = _active_tables()
    if active is not None:
        aliases = active["param_aliases"].get(op_name)
    else:
        _ensure_built()
        aliases = _PARAM_ALIASES.get(op_name)
    return dict(aliases) if aliases else {}


def resolve_param_aliases(op_name: str, kwargs: dict):
    """Port of ``paramAliases.resolveParamAliases`` (mutates ``kwargs``)."""
    active = _active_tables()
    if active is not None:
        aliases = active["param_aliases"].get(op_name)
    else:
        _ensure_built()
        aliases = _PARAM_ALIASES.get(op_name)
    if not aliases:
        return []
    warnings = []
    for old_name in aliases:
        if old_name not in kwargs:
            continue
        new_name = aliases[old_name]
        if new_name == old_name:
            # A self-mapping alias has no canonical other name: renaming it
            # would delete the live value instead of preserving it.
            continue
        if new_name not in kwargs:
            kwargs[new_name] = kwargs[old_name]
        del kwargs[old_name]
        from .lang_data import param_alias_warning
        warnings.append(param_alias_warning(old_name, new_name))
    return warnings


def check_effect_alias(op_name: str):
    """Port of ``effectAliases.checkEffectAlias``. Returns a warning or None."""
    from .lang_data import effect_alias_warning

    active = _active_tables()
    if active is not None:
        new_name = active["effect_aliases"].get(op_name)
    else:
        _ensure_built()
        new_name = _EFFECT_ALIASES.get(op_name)
    if not new_name:
        return None
    return effect_alias_warning(op_name, new_name)


def rebuild() -> None:
    """Force a rebuild (mainly for tests / registry reloads)."""
    _build(force=True)


# --- Portable effect registration (upstream cb22a05e, canvas.js
#     registerPortableEffect) ---------------------------------------------------
#
# The reference's renderer accepts user-supplied Portable definitions (raw JSON
# plus loaded shader sources) and registers them into the shared effect/op/enum
# registries as ``user.<func>``. The port's equivalent surface is this module:
# the same validation contract, the same registry keys (``user.func`` /
# ``user/func``, with a built-in bare-name lookup preserved), and the same
# op/arg/enum/starter registration. As upstream documents, this checks
# registration inputs only -- not shader compilation or backend support; the
# Blender backend still needs the referenced programs installed under the
# addon's shaders/ tree to actually draw.

# JS Object.getOwnPropertyNames(Object.prototype) plus the literal 'prototype'
# that upstream adds to the list: JSON keys controlling object prototypes must
# never reach the shared registration paths.
_RESERVED_KEYS = frozenset([
    "__proto__", "constructor", "hasOwnProperty", "isPrototypeOf",
    "propertyIsEnumerable", "toLocaleString", "toString", "valueOf",
    "__defineGetter__", "__defineSetter__", "__lookupGetter__",
    "__lookupSetter__", "prototype",
])

# The wider pipeline-input set registerPortableEffect uses for starter
# inference (canvas.js's isStarterEffect set, not the golden oracle's).
_PORTABLE_PIPELINE_INPUTS = frozenset(
    ["inputTex", "inputTex3d", "inputGeo", "inputXyz", "inputVel", "inputRgba",
     "src", "o0", "o1", "o2", "o3", "o4", "o5", "o6", "o7"]
)


class PortableEffectError(ValueError):
    """A Portable definition failed registration inputs validation."""


def _fail(message: str) -> None:
    raise PortableEffectError("Portable effect: %s" % message)


def _is_record(value) -> bool:
    """Port of ``isRecord``: non-null object, not an array."""
    return isinstance(value, dict)


def _has_source(source) -> bool:
    """Port of ``hasSource``: nonempty string content."""
    return isinstance(source, str) and bool(source.strip())


def _is_finite_number(value) -> bool:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        # An integer literal too large for a float (e.g. from JSON) is not a
        # finite number; fail closed instead of raising out of validation.
        return False


_RADIUS_PX_KEYS = frozenset(["px", "renderScale"])
_RADIUS_PARAM_KEYS = frozenset(["param", "scale", "add", "min", "max", "abs", "renderScale"])
_RADIUS_COMBINE_KEYS = ("max", "sum", "prod")


def _validate_sampling_radius(spec, globals_, base_path: str = "samplingRadius", depth: int = 0) -> None:
    if depth > 8:
        _fail("%s exceeds maximum nesting depth" % base_path)
    if _is_finite_number(spec):
        if spec < 0:
            _fail("%s must be a non-negative finite number" % base_path)
        return
    if not _is_record(spec):
        _fail("%s must be a non-negative number or a radius expression object" % base_path)
    keys = list(spec.keys())
    if not keys:
        _fail("%s must not be empty" % base_path)

    has_px = "px" in spec
    has_param = "param" in spec
    combine_key = None
    if not has_px and not has_param:
        for k in keys:
            if k in _RADIUS_COMBINE_KEYS:
                combine_key = k
                break
    form_count = (1 if has_px else 0) + (1 if has_param else 0) + (1 if combine_key is not None else 0)
    if form_count != 1:
        _fail("%s must specify exactly one of px, param, max, sum, or prod" % base_path)

    if has_px:
        for key in keys:
            if key not in _RADIUS_PX_KEYS:
                _fail("%s.%s is not a recognized pixel-radius field" % (base_path, key))
        if not _is_finite_number(spec["px"]) or spec["px"] < 0:
            _fail("%s.px must be a non-negative finite number" % base_path)
        if "renderScale" in spec and not isinstance(spec["renderScale"], bool):
            _fail("%s.renderScale must be a boolean" % base_path)
        return

    if has_param:
        for key in keys:
            if key not in _RADIUS_PARAM_KEYS:
                _fail("%s.%s is not a recognized parameter-radius field" % (base_path, key))
        param_name = spec["param"]
        if not isinstance(param_name, str) or not param_name:
            _fail("%s.param must be a non-empty parameter name" % base_path)
        if _is_record(globals_) and param_name not in globals_:
            _fail("%s.param names %r, which is not declared in globals" % (base_path, param_name))
        for num_key in ("scale", "add", "min", "max"):
            if num_key in spec and not _is_finite_number(spec[num_key]):
                _fail("%s.%s must be a finite number" % (base_path, num_key))
        if "min" in spec and spec["min"] < 0:
            _fail("%s.min must be non-negative" % base_path)
        if "max" in spec and spec["max"] < 0:
            _fail("%s.max must be non-negative" % base_path)
        if "min" in spec and "max" in spec and spec["min"] > spec["max"]:
            _fail("%s.min (%s) must not exceed max (%s)" % (base_path, spec["min"], spec["max"]))
        for bool_key in ("abs", "renderScale"):
            if bool_key in spec and not isinstance(spec[bool_key], bool):
                _fail("%s.%s must be a boolean" % (base_path, bool_key))
        return

    for key in keys:
        if key != combine_key:
            _fail("%s.%s is not allowed alongside %r" % (base_path, key, combine_key))
    items = spec[combine_key]
    if not isinstance(items, list) or not items:
        _fail("%s.%s must be a non-empty array of radius expressions" % (base_path, combine_key))
    for i, item in enumerate(items):
        _validate_sampling_radius(item, globals_, "%s.%s.%d" % (base_path, combine_key, i), depth + 1)


def _dim_specs_equal(a, b) -> bool:
    if a == b and type(a) is type(b):
        return True
    norm = lambda v: "screen" if v in ("full", "100%") else v
    na, nb = norm(a), norm(b)
    if na == nb and type(na) is type(nb):
        return True
    if not _is_record(a) or not _is_record(b):
        return False
    ka = sorted(k for k, v in a.items() if v is not None)
    kb = sorted(k for k, v in b.items() if v is not None)
    if ka != kb:
        return False
    return all(_dim_specs_equal(a[k], b[k]) for k in ka)


def _viewport_covers_outputs(pass_: dict, textures: dict) -> bool:
    viewport = pass_.get("viewport")
    if not viewport:
        return True
    if isinstance(viewport, str):
        return viewport in ("screen", "full", "100%")
    if not _is_record(viewport):
        return False
    if (viewport.get("x") or 0) != 0 or (viewport.get("y") or 0) != 0:
        return False
    width_spec = viewport.get("width", viewport.get("w"))
    height_spec = viewport.get("height", viewport.get("h"))
    if width_spec is None or height_spec is None:
        return False
    outputs_map = pass_.get("outputs") or pass_.get("storageTextures") or {}
    if not _is_record(outputs_map) or not outputs_map:
        return False
    for out_id in outputs_map.values():
        if not isinstance(out_id, str):
            return False
        spec = textures.get(out_id)
        if not _is_record(spec):
            if not (_dim_specs_equal(width_spec, "screen") and _dim_specs_equal(height_spec, "screen")):
                return False
        else:
            if not (_dim_specs_equal(spec.get("width"), width_spec) and _dim_specs_equal(spec.get("height"), height_spec)):
                return False
    return True


def _infer_effect_tiling_restrictions(definition: dict, passes: list) -> list[str]:
    reasons: list[str] = []
    textures = definition.get("textures") if _is_record(definition.get("textures")) else {}
    textures3d = definition.get("textures3d") if _is_record(definition.get("textures3d")) else {}
    all_textures = {**textures, **textures3d}

    for tex_name, spec in all_textures.items():
        if _is_record(spec) and spec.get("persistent") is True:
            reasons.append("declares persistent texture '%s'" % tex_name)

    ext_mesh = definition.get("externalMesh")
    if isinstance(ext_mesh, str) and ext_mesh:
        reasons.append("reads host-filled mesh geometry ('%s')" % ext_mesh)

    global_refs: set[str] = set()
    for tex_name in all_textures:
        if isinstance(tex_name, str) and tex_name.startswith("global_"):
            global_refs.add(tex_name)
    for pass_ in passes:
        if not _is_record(pass_):
            continue
        for field in ("inputs", "outputs", "storageTextures"):
            mapping = pass_.get(field)
            if _is_record(mapping):
                for ref in mapping.values():
                    if isinstance(ref, str) and ref.startswith("global_"):
                        global_refs.add(ref)
    if global_refs:
        reasons.append("uses shared global state (%s)" % ", ".join(sorted(global_refs)))

    feedback_inputs: set[str] = set()
    scatter_draw_modes: set[str] = set()
    for pass_ in passes:
        if not _is_record(pass_):
            continue
        draw_mode = pass_.get("drawMode")
        if isinstance(draw_mode, str) and draw_mode and draw_mode != "quad":
            scatter_draw_modes.add(draw_mode)
        inputs = pass_.get("inputs")
        if _is_record(inputs):
            for ref in inputs.values():
                if ref in ("feedback", "selfTex"):
                    feedback_inputs.add(ref)
        outputs = pass_.get("outputs")
        if _is_record(outputs):
            for ref in outputs.values():
                if isinstance(ref, str) and ref.startswith("feedback_"):
                    feedback_inputs.add(ref)
    if feedback_inputs:
        reasons.append("reads previous-frame feedback (%s)" % ", ".join(sorted(feedback_inputs)))
    if scatter_draw_modes:
        reasons.append("uses full-frame geometry draw mode (%s)" % ", ".join(sorted(scatter_draw_modes)))

    reads: list[set[str]] = []
    writes: list[list[str]] = []
    definite: list[bool] = []
    for pass_ in passes:
        if not _is_record(pass_):
            reads.append(set())
            writes.append([])
            definite.append(True)
            continue
        pass_outputs: list[str] = []
        seen_out: set[str] = set()
        for field in ("outputs", "storageTextures"):
            mapping = pass_.get(field)
            if _is_record(mapping):
                for ref in mapping.values():
                    if isinstance(ref, str) and ref not in seen_out:
                        seen_out.add(ref)
                        pass_outputs.append(ref)
        pass_inputs: set[str] = set()
        inputs = pass_.get("inputs")
        if _is_record(inputs):
            for ref in inputs.values():
                if isinstance(ref, str):
                    pass_inputs.add(ref)
        partial_viewport = bool(
            pass_.get("viewport")
            and not pass_.get("clear")
            and not _viewport_covers_outputs(pass_, all_textures)
        )
        draw_mode = pass_.get("drawMode")
        partial = bool((draw_mode and draw_mode != "quad") or pass_.get("blend") or partial_viewport)
        if partial:
            for key in pass_outputs:
                pass_inputs.add(key)
        reads.append(pass_inputs)
        writes.append(pass_outputs)
        definite.append(not pass_.get("conditions") and not partial)

    definitely_written: set[str] = set()
    written: set[str] = set()
    read_before_write: set[str] = set()
    for i in range(len(passes)):
        for key in reads[i]:
            if key not in definitely_written:
                read_before_write.add(key)
        for key in writes[i]:
            written.add(key)
            if definite[i]:
                definitely_written.add(key)

    frame_history_keys = sorted(
        key for key in read_before_write
        if key in written and not key.startswith("global_") and key != "outputTex"
    )
    if frame_history_keys:
        reasons.append("reads previous-frame internal state (%s)" % ", ".join(frame_history_keys))
    return reasons


def _validate_tiling_fields(definition: dict, passes: list | None = None) -> None:
    has_tiling = "tiling" in definition
    has_reason = "tilingReason" in definition
    has_radius = "samplingRadius" in definition
    if not has_tiling:
        if has_reason:
            _fail('tilingReason requires tiling: "none"')
        if has_radius:
            _fail("samplingRadius requires a tiling declaration")
        return
    tiling = definition["tiling"]
    if not isinstance(tiling, str) or tiling not in TILING_MODES:
        _fail("tiling must be one of exact, overlap, none")
    if tiling == "exact":
        if has_reason:
            _fail('tilingReason is only allowed when tiling is "none"')
        if has_radius and (not _is_finite_number(definition["samplingRadius"]) or definition["samplingRadius"] != 0):
            _fail('samplingRadius must be 0 or omitted when tiling is "exact"')
    elif tiling == "overlap":
        if has_reason:
            _fail('tilingReason is only allowed when tiling is "none"')
        if not has_radius:
            _fail('samplingRadius is required when tiling is "overlap"')
        globals_ = definition.get("globals")
        _validate_sampling_radius(definition["samplingRadius"], globals_ if _is_record(globals_) else None)
    elif tiling == "none":
        reason = definition.get("tilingReason")
        if not isinstance(reason, str) or not reason.strip():
            _fail('tilingReason must be a non-empty string when tiling is "none"')
        if has_radius:
            _fail('samplingRadius must be omitted when tiling is "none"')
    if tiling in ("exact", "overlap") and passes is not None:
        contradictions = _infer_effect_tiling_restrictions(definition, passes)
        if contradictions:
            _fail('tiling "%s" contradicts effect state/history: %s' % (tiling, "; ".join(contradictions)))


def _validate_cooperating_groups(groups) -> None:
    if not isinstance(groups, list):
        _fail("cooperatingGroups must be an array")
    for idx, entry in enumerate(groups):
        if not _is_record(entry):
            _fail("cooperatingGroups[%d] must be an object" % idx)
        group = entry.get("group")
        if not isinstance(group, str) or not group.strip():
            _fail("cooperatingGroups[%d].group must be a non-empty string" % idx)
        role = entry.get("role")
        if not isinstance(role, str) or role not in COOPERATING_GROUP_ROLES:
            _fail("cooperatingGroups[%d].role must be one of %s" % (idx, ", ".join(sorted(COOPERATING_GROUP_ROLES))))
        resources = entry.get("resources")
        if not _is_record(resources) or not resources:
            _fail("cooperatingGroups[%d].resources must be a nonempty object" % idx)
        for res_name, res_role in resources.items():
            if not isinstance(res_name, str) or not res_name.startswith("global_"):
                _fail("cooperatingGroups[%d].resources key %r must start with global_" % (idx, res_name))
            if not isinstance(res_role, str) or res_role not in COOPERATING_RESOURCE_ROLES:
                _fail("cooperatingGroups[%d].resources[%r] has invalid role" % (idx, res_name))


def _normalize_portable_passes(definition: dict) -> list:
    passes = definition.get("passes")
    if "format" in definition and _is_record(passes):
        if not passes:
            _fail("passes must be a nonempty object or array")
        out = []
        for pass_name, pass_body in passes.items():
            if not _is_valid_identifier(pass_name):
                _fail("pass key %r must be a DSL identifier" % pass_name)
            if not _is_record(pass_body):
                _fail("pass %s must be an object" % pass_name)
            if "name" in pass_body and pass_body["name"] != pass_name:
                _fail("pass %s name must equal its key, or be omitted" % pass_name)
            item = {"name": pass_name}
            for k, v in pass_body.items():
                if k != "name":
                    item[k] = v
            out.append(item)
        return out
    if _is_record(passes):
        _fail('passes is keyed by name (version 2 form) without format: "%s" and version: %d' % (
            PORTABLE_FORMAT, PORTABLE_VERSION))
    if not isinstance(passes, list) or len(passes) == 0:
        _fail("passes must be a nonempty array")
    return passes


def _validate_portable(definition) -> tuple[str, list]:
    """Port of registerPortableEffect's validation, including Portable v2 checks."""
    if not _is_record(definition):
        _fail("expected a definition object")
    if "formatVersion" in definition:
        fv = definition["formatVersion"]
        if isinstance(fv, bool) or not isinstance(fv, int) or fv < 1 or fv > PORTABLE_VERSION:
            _fail("unsupported formatVersion %r (supported: 1..%d)" % (fv, PORTABLE_VERSION))
    if "format" in definition:
        if definition["format"] != PORTABLE_FORMAT:
            _fail('unsupported format %r (expected "%s")' % (definition["format"], PORTABLE_FORMAT))
        ver = definition.get("version")
        if isinstance(ver, bool) or not isinstance(ver, int) or ver != PORTABLE_VERSION:
            _fail("unsupported version %r (expected %d)" % (ver, PORTABLE_VERSION))
    func = definition.get("func")
    if func is None:
        func = definition.get("name")
    if not _is_valid_identifier(func):
        _fail("func must be a DSL identifier")
    if func in _RESERVED_KEYS:
        _fail("reserved func %s" % func)
    # The shared operator/enum registries use object trees. JSON keys that
    # control their prototypes must never reach those registration paths.
    pending = [definition]
    visited = set()
    while pending:
        value = pending.pop()
        if not isinstance(value, (dict, list)) or id(value) in visited:
            continue
        visited.add(id(value))
        if isinstance(value, dict):
            for key, child in value.items():
                if key in _RESERVED_KEYS:
                    _fail("reserved metadata key %s" % key)
                if isinstance(child, (dict, list)):
                    pending.append(child)
        else:
            pending.extend(value)
    # JS distinguishes absent (undefined) from null: an explicit null fails.
    if "namespace" in definition and definition["namespace"] != "user":
        _fail("namespace must be user")
    if "starter" in definition and not isinstance(definition["starter"], bool):
        _fail("starter must be boolean")
    if "loopLevel" in definition:
        if not isinstance(definition["loopLevel"], str) or definition["loopLevel"] not in LOOP_LEVELS:
            _fail("loopLevel must be 'noise' or 'exact'")
    if "cooperatingGroups" in definition:
        _validate_cooperating_groups(definition["cooperatingGroups"])
    if "includes" in definition:
        from ..backend.includes import IncludeError, validate_declared_includes
        try:
            validate_declared_includes(definition["includes"])
        except IncludeError as exc:
            _fail(str(exc))
    passes = _normalize_portable_passes(definition)
    _validate_tiling_fields(definition, passes)
    shaders = definition.get("shaders")
    if not _is_record(shaders):
        _fail("loaded shaders are required")
    for pass_ in passes:
        if not _is_record(pass_) or not isinstance(pass_.get("program"), str) or not pass_["program"]:
            _fail("each pass must name a program")
        for field in ("inputs", "outputs"):
            if field in pass_:
                mapping = pass_[field]
                if not _is_record(mapping) or not all(
                    _has_source(v) for v in mapping.values()
                ):
                    _fail("pass %s must map names to nonempty texture references" % field)
        source = shaders.get(pass_["program"])
        if not _is_record(source) or not (_has_source(source.get("glsl")) or _has_source(source.get("wgsl"))):
            _fail("missing shader source for %s" % pass_["program"])
    for language in ("glsl", "wgsl"):
        if any(_has_source(shaders.get(p["program"], {}).get(language)) for p in passes):
            for p in passes:
                if not _has_source(shaders[p["program"]].get(language)):
                    _fail("missing %s shader source for %s" % (language, p["program"]))
    globals_ = definition.get("globals")
    if "globals" in definition:
        if not _is_record(globals_) or not all(_is_record(spec) for spec in globals_.values()):
            _fail("globals must contain parameter objects")
        for key, spec in globals_.items():
            if "inheritsSeed" in spec and spec["inheritsSeed"] is not True:
                _fail("globals.%s.inheritsSeed must be true when present" % key)
            if "unset" in spec:
                if spec.get("type") not in INPUT_TEXTURE_TYPES:
                    _fail("globals.%s.unset is only valid on surface, volume, or geometry parameters" % key)
                if not isinstance(spec["unset"], str) or spec["unset"] not in UNSET_BEHAVIORS:
                    _fail("globals.%s.unset must be one of chain, black, own, named" % key)
            if "displayOrder" in spec and not _is_finite_number(spec["displayOrder"]):
                _fail("globals.%s.displayOrder must be a finite number" % key)
            choices = spec.get("choices")
            if "choices" in spec:
                if not _is_record(choices) or any(
                    v is not None and (
                        (not isinstance(v, str)) if spec.get("type") == "string"
                        else not _is_finite_number(v)
                    )
                    for v in choices.values()
                ):
                    _fail("choices for %s must map names to %s or null" % (
                        key, "strings" if spec.get("type") == "string" else "numbers"))
    # Upstream 27a2b58f keeps the portable rejection of ``paramAliases``
    # (registerPortableEffect still fails the definition outright); only the
    # built-in catalog re-gained the field (effect-validator accepts it there).
    if "paramAliases" in definition:
        _fail("paramAliases is no longer supported")
    if registry.get_effect("user.%s" % func) or registry.get_effect("user/%s" % func):
        _fail("user.%s is already registered" % func)
    return func, passes


def register_portable_effect(definition) -> dict:
    """Port of ``CanvasRenderer.registerPortableEffect`` (upstream cb22a05e).

    Validates a user-supplied Portable definition (registration inputs only --
    not shader compilation or backend support), registers it into the effect
    registry under ``user.<func>`` and ``user/<func>`` while preserving any
    built-in's bare-name lookup, and registers the op/args/choice-enums/starter
    exactly as ``registerEffectWithRuntime`` would.

    Returns the registered definition dict (namespace normalized to ``user``).
    Raises :class:`PortableEffectError` without registering anything on invalid
    input, leaving the name available.
    """
    func, normalized_passes = _validate_portable(definition)
    registered = dict(definition)
    registered["namespace"] = "user"
    registered["func"] = func
    registered["passes"] = normalized_passes
    if registered.get("starter") is None:
        # Explicit starter wins; otherwise infer from the passes with the
        # wider portable pipeline-input set (upstream registerPortableEffect).
        registered["starter"] = not any(
            v in _PORTABLE_PIPELINE_INPUTS
            for pass_ in registered["passes"]
            for v in (pass_.get("inputs") or {}).values()
        )
    registry.register_portable(registered)
    _ensure_built()
    _register_effect(registered)
    return registered


def merge_enums(tree: dict) -> None:
    """Port of ``mergeIntoEnums`` for caller-supplied enum trees.

    Portable definitions may reference explicit enum paths via
    ``enumPath``/``enum``; the caller registers those trees here before
    compiling (mirroring the reference host merging ``portableExplicit``).
    """
    _ensure_built()
    with _LOCK:
        _merge_choice_tree(_ENUMS, _deepcopy_tree(tree))
