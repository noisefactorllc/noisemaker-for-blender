"""validator.py -- Stage-1 semantic validator (port of shaders/src/lang/validator.js).

``validate(ast)`` consumes the parser AST and produces the validated/transformed
program that ``compile()`` returns and the expander consumes:

    { plans, diagnostics, render, vars, searchNamespaces, trailingComments? }

It flattens each chain statement into a list of steps with temporary surface
indices, resolves params against each effect's arg spec (enum/choice/member
resolution, surface refs, color/vec/boolean coercion, default injection),
expands subchains into begin/end markers, injects
built-in ``_read``/``_write``/``_read3d``/``_write3d``/``prev`` steps, and emits
diagnostics (S001/S002/S003/S004/S005/S006/S007/S008). Upstream 27a2b58f
restores parameter aliases (paramAliases.js, S007) for the built-in catalog's
runtime registration; the compile() contract keeps them unregistered.

This is a faithful, behavior-preserving translation of the reference. The only
branches that cannot be reproduced 1:1 are the ones that build a live runtime
closure from a ``Func`` node (``new Function(...)``) or a state-value reference
(``{fn: state => ...}``): JS cannot be evaluated here. Those produce the same
*serialized* value the reference does under ``JSON.stringify`` (the function is
dropped, leaving only the JSON-able fields) -- which is what the parity gate
compares. None of these appear in the corpus.

stdlib-only and self-contained: imports only sibling compiler modules + stdlib.
"""

from __future__ import annotations

from contextlib import contextmanager
import math
import re

from . import draws, migration
from . import ops as _ops_mod
from .discrete_int import DISCRETE_INT_LIMIT, coerce_discrete_int, round_discrete_canonical
from .shaders_pragma import is_legacy_1x_edition
from .lang_data import (
    DIAGNOSTICS,
    STD_ENUMS,
    apply_enum_prefix,
    normalize_member_path,
    path_starts_with,
)
from .string_literals import decode_json_string_literal_content

# A sentinel distinguishing "argument absent" (JS ``undefined``) from an explicit
# ``None`` value. Mirrors JS where ``call.args[i]`` past the end is ``undefined``.
_UNDEF = object()

_STATE_SURFACES = frozenset(["time", "frame", "mouse", "resolution", "seed", "a"])
_STATE_VALUES = frozenset(
    [
        "time", "frame", "mouse", "resolution", "seed", "a",
        "u1", "u2", "u3", "u4", "s1", "s2", "b1", "b2", "a1", "a2", "deltaTime",
    ]
)
_SURFACE_PASSTHROUGH_CALLS = frozenset(["read"])

_AUTOMATION_FIELDS = {
    "Oscillator": ("oscType", "min", "max", "speed", "offset", "seed"),
    "Midi": ("channel", "mode", "min", "max", "sensitivity", "name", "id", "cc", "nrpn", "zone", "members"),
    "Audio": ("band", "min", "max", "channel", "name", "id"),
}
_MAX_AUTOMATION_DEPTH = 8

_ALLOWED_STRING_PARAMS = frozenset(
    [
        "text.text",
        "text.font",
        "text.justify",
        "text.style",
        "midi.name",
        "midi.id",
        "audio.name",
        "audio.id",
    ]
)

_VOL_RE = re.compile(r"^vol[0-7]$")
_GEO_RE = re.compile(r"^geo[0-7]$")
_ELEMENT_ID_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
_VEC_CONSTRUCTORS = frozenset(["vec2", "vec3", "vec4"])
_LET_MARKS = (
    "_letKey",
    "_letBinding",
    "_letScope",
    "_letBody",
    "_letOccurrence",
    "_letName",
    "_letCounted",
)


def _join_key(*segments):
    """Port of ``draws.joinKey``: join non-empty segments with ``/``."""
    return "/".join(s for s in segments if s is not None and s != "")


def _source_position(loc):
    if not isinstance(loc, dict):
        return None
    line = loc.get("line")
    col = loc.get("col")
    if col is None:
        col = loc.get("column")
    if line is None or col is None:
        return None
    return f"{line}:{col}"


_FREEZE_DEPTH = 12


def _freeze(node, depth=0, live=None):
    """Hashable, order-stable signature of an AST fragment.

    Validator marks (``_`` keys) are ignored.  The walk is depth-capped and
    cycle-guarded because argument trees can share nodes.
    """
    if depth > _FREEZE_DEPTH:
        return "<deep>"
    if isinstance(node, dict):
        if live is None:
            live = set()
        if id(node) in live:
            return "<cycle>"
        live.add(id(node))
        try:
            items = [
                (k, _freeze(v, depth + 1, live))
                for k, v in node.items()
                if not str(k).startswith("_")
            ]
        finally:
            live.discard(id(node))
        return ("dict", tuple(sorted(items, key=lambda item: item[0])))
    if isinstance(node, list):
        return ("list", tuple(_freeze(item, depth + 1, live) for item in node))
    if isinstance(node, (str, int, float, bool)) or node is None:
        return node
    return repr(node)


def _zero_divisor_number(node):
    """Folded ``Number`` for a literal ``x / 0`` Binary, else ``None``.

    The parser keeps a zero divisor as a deferred ``Binary`` so draw-time
    evaluation can report it; ``substitute`` turns the literal form into the
    Infinity/-Infinity/NaN Number it evaluates to.
    """
    if not isinstance(node, dict) or node.get("type") != "Binary" or node.get("op") != "/":
        return None
    left, right = node.get("left"), node.get("right")
    if not isinstance(left, dict) or left.get("type") != "Number":
        return None
    if not isinstance(right, dict) or right.get("type") != "Number":
        return None
    lvalue, rvalue = left.get("value"), right.get("value")
    if type(lvalue) not in (int, float) or type(rvalue) not in (int, float):
        return None
    lvalue, rvalue = float(lvalue), float(rvalue)
    if rvalue != 0:
        return None
    if lvalue == 0 or math.isnan(lvalue):
        result = math.nan
    elif math.copysign(1, lvalue) == math.copysign(1, rvalue):
        result = math.inf
    else:
        result = -math.inf
    folded = {"type": "Number", "value": result}
    if "loc" in node:
        folded["loc"] = node["loc"]
    return folded


def _copy_let_marks(src, dst):
    for mark in _LET_MARKS:
        if mark in src and src[mark] is not None:
            dst[mark] = src[mark]


def _drop_marks(node):
    """Strip validator-internal marks before returning validated plans."""
    if not node or not isinstance(node, (dict, list)):
        return
    if isinstance(node, list):
        for item in node:
            _drop_marks(item)
        return
    if node.get("type") == "Call":
        node.pop("positionalsByIndex", None)
        node.pop("letApplied", None)
        for mark in _LET_MARKS:
            node.pop(mark, None)
    node.pop("_letIdOrigin", None)
    node.pop("heldByLet", None)
    node.pop("letCallName", None)
    for value in node.values():
        _drop_marks(value)


def _call_to_surface(node):
    if not node or not isinstance(node, dict):
        return None
    if node.get("type") == "Chain" and isinstance(node.get("chain"), list) and len(node["chain"]) == 1:
        return _call_to_surface(node["chain"][0])
    if node.get("type") != "Call" or node.get("name") not in _SURFACE_PASSTHROUGH_CALLS:
        return None
    target = None
    if isinstance(node.get("args"), list) and len(node["args"]):
        target = node["args"][0]
    if not target and isinstance(node.get("kwargs"), dict):
        target = node["kwargs"].get("tex")
    if not target:
        return None
    return _to_surface(target)


def _to_boolean(value):
    """Port of ``toBoolean``: numbers -> ``!= 0``; else JS truthiness."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    return _js_truthy(value)


def _js_truthy(value):
    """Approximate JS truthiness for the node/value shapes we encounter."""
    if value is None or value is _UNDEF:
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0 and not math.isnan(value)
    if isinstance(value, str):
        return len(value) > 0
    # objects/arrays are always truthy in JS
    return True


def clamp(value, vmin, vmax):
    """Port of ``clamp``."""
    comparable = 0 if value is None else value
    if not _is_number(comparable):
        return value
    if _is_number(vmin) and comparable < vmin:
        return vmin
    if _is_number(vmax) and comparable > vmax:
        return vmax
    return value


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _plan_index(v):
    """JS ``v.planIndex ?? 0``: the number of plans written before this let
    (set by the parser, non-enumerable)."""
    plan_index = getattr(v, "planIndex", None)
    if plan_index is None:
        return 0
    return plan_index


def _to_surface(arg):
    """Port of ``toSurface``."""
    if not arg or not isinstance(arg, dict):
        return None
    t = arg.get("type")
    if t == "OutputRef":
        return {"kind": "output", "name": arg.get("name")}
    if t == "SourceRef":
        return {"kind": "source", "name": arg.get("name")}
    if t == "XyzRef":
        return {"kind": "xyz", "name": arg.get("name")}
    if t == "VelRef":
        return {"kind": "vel", "name": arg.get("name")}
    if t == "RgbaRef":
        return {"kind": "rgba", "name": arg.get("name")}
    if t == "MeshRef":
        return {"kind": "mesh", "name": arg.get("name")}
    if t == "Ident" and arg.get("name") == "none":
        return {"kind": "output", "name": "none"}
    if t == "Ident" and arg.get("name") in _STATE_SURFACES:
        return {"kind": "state", "name": arg.get("name")}
    return None


def validate(ast):
    """Port of ``validate(ast)`` -> validated program dict."""
    is_legacy_1x = is_legacy_1x_edition(ast)
    ops = _ops_mod.ops()
    enums = _ops_mod.enums()

    diagnostics_list = []
    reported_automation_cycles = set()
    reads_before_let = set()
    # Positions that already carry an S005: nested reuse of a saved call can
    # reach the same nested call along more than one path.
    seen_s005 = set()

    def extract_identifier_name(node):
        if not node:
            return None
        if not isinstance(node, dict):
            return None
        t = node.get("type")
        if t == "Ident":
            return node.get("name")
        if t == "Member" and isinstance(node.get("path"), list):
            return ".".join(node["path"])
        if t == "Call":
            return node.get("name")
        if t == "Func" and node.get("src"):
            src = node["src"]
            return "{%s%s}" % (src[:30], "..." if len(src) > 30 else "")
        if node.get("name"):
            name = node.get("name")
            # Only a literal name is a usable identifier; on descriptor nodes the
            # field holds a nested node, which must not reach the message.
            return name if isinstance(name, str) else None
        if t == "Boolean" and isinstance(node.get("value"), bool):
            # JS `node.name || String(node.value)`: a Boolean literal stringifies
            # to "true"/"false", which is non-empty for BOTH spellings, so a
            # false literal names itself instead of falling back to [Boolean].
            return _js_string(node.get("value"))
        if _js_truthy(node.get("value")):
            value = node.get("value")
            if isinstance(value, list):
                return ",".join(_js_string(component) for component in value)
            # A structured value (nested node) stringifies like JS String(value);
            # returning it raw would put a dict into the diagnostic message.
            return _js_string(value)
        return "[%s]" % (node.get("type") or "unknown")

    def push_diag(code, node, message=_UNDEF, *, source=None):
        # Identifier nodes that already have their S003 for a read before the
        # let get no other diagnostic (upstream's readsBeforeLet WeakSet).
        # A positioned copy reports through ``source``, the node it came from.
        if isinstance(node, dict) and (
            id(node) in reads_before_let
            or (source is not None and id(source) in reads_before_let)
        ):
            return
        if message is _UNDEF:
            message = DIAGNOSTICS[code]["message"]
        enriched_message = message
        ident_name = extract_identifier_name(node)
        if ident_name and ident_name not in message and "'" not in message:
            enriched_message = "%s: '%s'" % (message, ident_name)
        location = None
        loc = node.get("loc") if isinstance(node, dict) else None
        if loc:
            location = {"line": loc.get("line")}
            col = loc.get("column") if loc.get("column") is not None else loc.get("col")
            if col is not None:
                location["column"] = col
        if code == "S005" and location is not None:
            # Resolving a saved call through several nested reuses reaches the
            # same nested call more than once; report it once per position.
            position = (location.get("line"), location.get("column"))
            if position != (None, None):
                if position in seen_s005:
                    return
                seen_s005.add(position)
        diag = {
            "code": code,
            "message": enriched_message,
            "severity": DIAGNOSTICS[code]["severity"],
        }
        node_id = node.get("id") if isinstance(node, dict) else None
        if node_id is not None:
            diag["nodeId"] = node_id
        if location is not None:
            diag["location"] = location
        if ident_name is not None:
            diag["identifier"] = ident_name
        diagnostics_list.append(diag)

    plans = []
    render = ast["render"]["name"] if ast.get("render") else None
    temp_index = [0]  # boxed so nested closures can mutate

    program_search_order = None
    namespace_decl = ast.get("namespace")
    if isinstance(namespace_decl, dict):
        program_search_order = namespace_decl.get("searchOrder")
    if not program_search_order or len(program_search_order) == 0:
        raise ValueError(
            "Missing required 'search' directive. Every program must start with "
            "'search <namespace>, ...' to specify namespace search order."
        )

    symbols = {}

    program_seed = ast.get("seed", {}).get("value", 0)
    has_seed_directive = "seed" in ast
    draws_values = has_seed_directive
    scope = []
    use_path = []
    part_scopes = []
    value_keys = []
    value_absolute = []
    seed_scopes = []
    seed_scope_own = []
    if_count = [0]
    part_stack = []
    parts = {}
    for declaration in ast.get("parts", []):
        name = declaration["name"]
        if name in parts:
            push_diag("S012", declaration, f"part '{name}' is declared twice")
        else:
            parts[name] = declaration
        for item in declaration.get("body") or []:
            if item.get("type") == "VarAssign" and item["name"].startswith("_"):
                push_diag("S012", declaration, f"part '{name}': a let name may not start with '_': '{item['name']}'")

    def part_scope():
        return part_scopes[-1] if part_scopes else ""

    def scope_seed():
        return seed_scopes[-1] if seed_scopes else program_seed

    def in_own_seed():
        return bool(seed_scope_own and seed_scope_own[-1])

    def id_scope():
        return "/".join(u["name"] for u in use_path)

    def scoped(key):
        return _join_key(*scope, key)

    occurrence_counts = {}
    let_declarations = {}
    let_names = {}
    let_keys = {}
    reported_let_names = set()
    let_call_positions = set()
    element_id_records = {}
    let_id_uses = set()
    let_id_origins = [0]
    claimed = set()
    given = set()

    def literal_id(node):
        if (
            isinstance(node, dict)
            and node.get("type") == "String"
            and "_varRef" not in node
            and _ELEMENT_ID_RE.fullmatch(node.get("value") or "")
        ):
            return node["value"]
        return None

    def register_id(id_node, element, step_args):
        if id_node is None:
            return
        at = id_node if (isinstance(id_node, dict) and id_node.get("loc")) else element
        identifier = literal_id(id_node)
        if not identifier:
            push_diag("S001", at, "_id: takes a string literal of letters, digits and '_' that starts with a letter")
            return
        step_args["_id"] = identifier
        origin = id_node.get("_letIdOrigin")
        if origin is not None:
            if origin in let_id_uses:
                push_diag(
                    "S011",
                    at,
                    f'_id: "{identifier}" is in a \'let\' value used more than once, so its uses would share one id',
                )
                return
            let_id_uses.add(origin)
        # Retain step_args so Python GC cannot reuse id(step_args) when an
        # untaken maybe() drops its steps.
        element_id_records[id(step_args)] = {
            "id": identifier,
            "at": at,
            "scope": id_scope(),
            "args": step_args,
        }

    def settle_element_ids(compiled_plans):
        steps = []

        def visit(node):
            if not node or not isinstance(node, (dict, list)):
                return
            if isinstance(node, list):
                for item in node:
                    visit(item)
                return
            if isinstance(node.get("chain"), list):
                for step in node["chain"]:
                    if (
                        isinstance(step, dict)
                        and isinstance(step.get("args"), dict)
                        and id(step["args"]) in element_id_records
                    ):
                        steps.append(step)
            for key in ("then", "elif", "else", "body"):
                if key in node:
                    visit(node[key])

        visit(compiled_plans)
        by_id = {}
        for step in steps:
            record = dict(element_id_records[id(step["args"])])
            record["step"] = step
            if record["scope"]:
                step["idScope"] = record["scope"]
            by_id.setdefault((record["scope"], record["id"]), []).append(record)
        for records in by_id.values():
            identifier = records[0]["id"]
            records.sort(key=lambda r: r["step"]["temp"])
            for record in records[1:]:
                record["step"]["idDuplicate"] = True
                push_diag(
                    "S010",
                    record["at"],
                    f'Duplicate _id: "{identifier}": another element, compiled before this one, keeps it',
                )

    def mark_let_ids(node):
        if not node or not isinstance(node, (dict, list)):
            return
        if isinstance(node, list):
            for item in node:
                mark_let_ids(item)
            return
        for holder in (node, node.get("kwargs")):
            if isinstance(holder, dict):
                id_node = holder.get("_id")
                if isinstance(id_node, dict) and "_letIdOrigin" not in id_node:
                    let_id_origins[0] += 1
                    id_node["_letIdOrigin"] = let_id_origins[0]
        for value in node.values():
            mark_let_ids(value)

    def authored_ids(value):
        if isinstance(value, dict):
            if value.get("type") == "PartDecl":
                return
            for id_node in (value.get("_id"), (value.get("kwargs") or {}).get("_id")):
                identifier = literal_id(id_node)
                if identifier:
                    yield identifier
            for item in value.values():
                yield from authored_ids(item)
        elif isinstance(value, list):
            for item in value:
                yield from authored_ids(item)

    reserved = set(authored_ids([ast.get("plans") or [], ast.get("vars") or []]))

    def occurrence(name):
        occurrence_counts[name] = occurrence_counts.get(name, 0) + 1
        return f"{name}_{occurrence_counts[name]}"

    def key_name(numbered, identifier, node):
        if identifier and identifier not in claimed:
            claimed.add(identifier)
            return identifier
        key = numbered
        while key in reserved or key in given:
            key += "'"
        given.add(key)
        if key != numbered:
            push_diag("S014", node, f"'{numbered}' is another element's _id:, so this element draws as '{key}'")
        return key

    def report_let_name(at, name, message):
        loc = at.get("loc") if isinstance(at, dict) else None
        if loc:
            pos = _source_position(loc)
            if pos is not None:
                report = f"{pos}|{name}"
                if report in reported_let_names:
                    return
                reported_let_names.add(report)
        push_diag("S014", at, message)

    def let_key_name(call, id_node, at):
        own = call.get("_letName")
        identifier = literal_id(id_node)
        if not identifier or id_node.get("_letIdOrigin") is not None:
            return own
        if identifier in claimed:
            return own
        claimed.add(identifier)
        names = let_names.get(_join_key(call.get("_letScope"), call.get("_letKey")), set())
        name = identifier
        while name in names:
            name += "'"
        if name != identifier:
            report_let_name(
                at,
                name,
                f"'{identifier}' is the let's own name for an element, so this element draws as '{name}'",
            )
        return name

    def record_let_calls(node):
        if not node or not isinstance(node, (dict, list)):
            return
        if isinstance(node, list):
            for item in node:
                record_let_calls(item)
            return
        if node.get("type") == "Call" and node.get("loc"):
            pos = _source_position(node["loc"])
            if pos is not None:
                let_call_positions.add(pos)
        for value in node.values():
            record_let_calls(value)

    def let_key(name, kind):
        scope_key = f"{'/'.join(scope)}|{name}|{kind}"
        count = let_declarations.get(scope_key, 0) + 1
        let_declarations[scope_key] = count
        return f"let:{name}" if count == 1 else f"let:{name}#{count}"

    def choices(node):
        arguments = node.get("args", [])
        if "choices" in symbols:
            raise draws.DrawError(node, "'choices' is a variable here and cannot be called")
        if len(arguments) != 2 or node.get("kwargs"):
            raise draws.DrawError(node, "choices(effect, parameter) requires an effect and a parameter")
        effect, param = arguments
        if effect.get("type") == "Member" and len(effect["path"]) == 2:
            name = ".".join(effect["path"])
            candidates = [name]
        elif effect.get("type") == "Ident":
            name = effect["name"]
            candidates = [f"{ns}.{name}" for ns in program_search_order if f"{ns}.{name}" in ops]
        else:
            raise draws.DrawError(effect, "choices() requires an effect name")
        if len(candidates) > 1:
            raise draws.DrawError(effect, f"choices(): effect name '{name}' is ambiguous: {', '.join(candidates)}")
        if not candidates or candidates[0] not in ops:
            raise draws.DrawError(effect, f"choices(): unknown effect '{name}'")
        if param.get("type") != "Ident":
            raise draws.DrawError(param, "choices() requires a parameter name")
        args = ops[candidates[0]]["args"]
        spec = next((a for a in args if a["name"] == param["name"]), None)
        if not spec:
            raise draws.DrawError(param, f"choices(): effect '{name}' has no parameter named '{param['name']}'")
        items = [{"type": "Ident", "name": entry, "loc": node["loc"]}
                 for entry in (spec.get("choices") or {}) if not entry.endswith(":")]
        if not items:
            raise draws.DrawError(param, f"choices(): parameter '{param['name']}' of '{name}' has no choices")
        return items

    def resolve_draw(value, key, seed, *, integer=False):
        nonlocal draws_values
        draws_values = True
        try:
            return draws.resolve(value, seed, key, symbols, choices, _AUTOMATION_FIELDS, _js_string)
        except draws.DrawError as error:
            code = "S016" if integer and error.non_finite else error.code
            push_diag(code, error.node, str(error))
            return None

    def resolve_enum(path):
        if not isinstance(path, list) or len(path) == 0:
            return _UNDEF
        head = path[0]
        rest = path[1:]
        if head in symbols:
            cur = symbols[head]
            if isinstance(cur, dict) and cur.get("type") in ("Number", "Boolean"):
                cur = cur.get("value")
        elif head in enums:
            cur = enums[head]
        elif head in STD_ENUMS:
            cur = STD_ENUMS[head]
        else:
            return _UNDEF
        for part in rest:
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                return _UNDEF
        if isinstance(cur, dict) and cur.get("type") in ("Number", "Boolean"):
            return cur.get("value")
        return cur

    def clone(node):
        if isinstance(node, bool) or node is None:
            return node
        if isinstance(node, float):
            if math.isnan(node) or math.isinf(node):
                return None
            # A negative zero keeps its sign, as the source AST held it.
            return node
        if isinstance(node, list):
            return [None if item is _UNDEF else clone(item) for item in node]
        if isinstance(node, dict):
            return {k: clone(v) for k, v in node.items() if v is not _UNDEF}
        return node

    def can_resolve_op_name(name):
        for ns in program_search_order:
            if ("%s.%s" % (ns, name)) in ops:
                return True
        return False

    def resolve_call(call):
        name = call.get("name")
        if name in symbols:
            val = symbols[name]
            if isinstance(val, dict) and val.get("type") == "Ident":
                merged = dict(call)
                merged["name"] = val.get("name")
                if call.get("heldByLet"):
                    merged["heldByLet"] = True
                return merged
            if isinstance(val, dict) and val.get("type") == "Call":
                merged_args = list(val.get("args") or [])
                call_args = call.get("args") or []
                for a in call_args:
                    merged_args.append(a)
                merged_kw = dict(val["kwargs"]) if val.get("kwargs") else None
                if call.get("kwargs"):
                    merged_kw = merged_kw or {}
                    for k, v in call["kwargs"].items():
                        merged_kw[k] = v
                merged = {"type": "Call", "name": val.get("name"), "args": merged_args}
                _copy_let_marks(val, merged)
                if val.get("_mixedArgs") or call.get("_mixedArgs"):
                    merged["_mixedArgs"] = True
                merged["letCallName"] = name
                merged["heldByLet"] = True
                location = call.get("loc")
                if location is None:
                    location = val.get("loc")
                if location is not None:
                    merged["loc"] = location
                if merged_kw is not None:
                    merged["kwargs"] = merged_kw
                if call.get("namespace"):
                    merged["namespace"] = dict(call["namespace"])
                elif val.get("namespace"):
                    merged["namespace"] = dict(val["namespace"])
                return merged
        return call

    def first_chain_call(node):
        if not isinstance(node, dict):
            return None
        if node.get("type") == "Call":
            return node
        if node.get("type") == "Chain":
            chain = node.get("chain")
            head = chain[0] if chain else None
            return head if (head and head.get("type") == "Call") else None
        return None

    def get_starter_info(node):
        if not isinstance(node, dict):
            return None
        if node.get("type") == "Call":
            name = node.get("name")
            ns = node.get("namespace")
            if ns and ns.get("resolved"):
                name = "%s.%s" % (ns["resolved"], node.get("name"))
            return {"call": node, "index": 0} if _ops_mod.is_starter_op(name) else None
        if node.get("type") == "Chain" and isinstance(node.get("chain"), list):
            chain = node["chain"]
            for i, entry in enumerate(chain):
                if entry and entry.get("type") == "Call":
                    name = entry.get("name")
                    ns = entry.get("namespace")
                    if ns and ns.get("resolved"):
                        name = "%s.%s" % (ns["resolved"], entry.get("name"))
                    if _ops_mod.is_starter_op(name):
                        return {"call": entry, "index": i}
        return None

    def is_starter_chain(node):
        if not isinstance(node, dict) or node.get("type") != "Chain":
            return False
        starter = get_starter_info(node)
        return bool(starter and starter["index"] == 0)

    def substitute(node, resolving=None, protected=None):
        if resolving is None:
            resolving = []
        if not node:
            return node
        if not isinstance(node, dict):
            return node
        t = node.get("type")
        # A name this parameter defines itself (an inline choice) is that
        # value, not a let of the same name: the effect's own choice stays
        # ahead of a same-named binding.
        if t == "Ident" and protected and node.get("name") in protected:
            return node

        if t == "Ident" and node.get("name") in resolving:
            cycle_start = resolving.index(node["name"])
            cycle = resolving[cycle_start:] + [node["name"]]
            cycle_key = " -> ".join(cycle)
            if cycle_key not in reported_automation_cycles:
                reported_automation_cycles.add(cycle_key)
                push_diag("S001", node, "Automation cycle detected: %s" % cycle_key)
            return {"type": "Number", "value": 0, "_automationInvalid": True}
        if t == "Ident" and node.get("name") in symbols:
            result = substitute(
                clone(symbols[node["name"]]), resolving + [node["name"]]
            )
            if isinstance(result, dict):
                result["_varRef"] = node["name"]
            return result
        if t == "Random":
            mapped = dict(node)
            mapped["args"] = [substitute(a, resolving) for a in (node.get("args") or [])]
            if node.get("kwargs"):
                mapped["kwargs"] = {k: substitute(v, resolving) for k, v in node["kwargs"].items()}
            return mapped
        if t == "Binary":
            mapped = dict(node)
            mapped["left"] = substitute(node.get("left"), resolving)
            mapped["right"] = substitute(node.get("right"), resolving)
            folded = _zero_divisor_number(mapped)
            if folded is not None:
                # A literal zero divisor evaluates to Infinity/-Infinity/NaN, but
                # only once substitution has made both sides literal Numbers.
                # ``op`` goes with the operands so the result is a plain Number;
                # ``loc`` and any let marks on the original Binary are kept.
                mapped.pop("left")
                mapped.pop("right")
                mapped.pop("op")
                mapped["type"] = "Number"
                mapped["value"] = folded["value"]
                _copy_let_marks(node, mapped)
                return mapped
            return mapped
        if t == "ArrayLiteral":
            # Elements are plain values that can hold a deferred literal
            # division, so they go through substitution too.
            mapped = dict(node)
            mapped["elements"] = [substitute(el, resolving) for el in (node.get("elements") or [])]
            return mapped
        if t == "Unary":
            mapped = dict(node)
            mapped["arg"] = substitute(node.get("arg"), resolving)
            return mapped
        if t in _AUTOMATION_FIELDS:
            mapped = dict(node)
            for field in _AUTOMATION_FIELDS[t]:
                if field in node:
                    mapped[field] = substitute(node[field], resolving)
            return mapped
        if t == "Chain":
            mapped = []
            for c in node["chain"]:
                if not isinstance(c, dict) or c.get("type") != "Call":
                    mapped.append(substitute(c, resolving))
                    continue
                all_specs = call_spec_args(c)
                spec_args = positional_specs(c, all_specs)
                mapped_args = [
                    substitute(a, resolving, argument_choices(spec_args, None, i, a))
                    for i, a in enumerate(c.get("args") or [])
                ]
                mapped_call = {"type": "Call", "name": c.get("name"), "args": mapped_args}
                if c.get("loc") is not None:
                    mapped_call["loc"] = c["loc"]
                if c.get("namespace"):
                    mapped_call["namespace"] = c["namespace"]
                _copy_let_marks(c, mapped_call)
                if c.get("_mixedArgs"):
                    mapped_call["_mixedArgs"] = True
                if len(resolving) > 0 or c.get("heldByLet"):
                    mapped_call["heldByLet"] = True
                if c.get("kwargs"):
                    kw = {}
                    for k, v in c["kwargs"].items():
                        kw[k] = substitute(v, resolving, argument_choices(all_specs, k, None, v))
                    mapped_call["kwargs"] = kw
                mapped.append(resolve_call(mapped_call))
            return {"type": "Chain", "chain": mapped}
        if t == "Call":
            all_specs = call_spec_args(node)
            spec_args = positional_specs(node, all_specs)
            mapped_args = [
                substitute(a, resolving, argument_choices(spec_args, None, i, a))
                for i, a in enumerate(node.get("args") or [])
            ]
            mapped_call = {"type": "Call", "name": node.get("name"), "args": mapped_args}
            if node.get("loc") is not None:
                mapped_call["loc"] = node["loc"]
            if node.get("namespace"):
                mapped_call["namespace"] = node["namespace"]
            _copy_let_marks(node, mapped_call)
            if node.get("_mixedArgs"):
                mapped_call["_mixedArgs"] = True
            if len(resolving) > 0 or node.get("heldByLet"):
                mapped_call["heldByLet"] = True
            if node.get("kwargs"):
                kw = {}
                for k, v in node["kwargs"].items():
                    kw[k] = substitute(v, resolving, argument_choices(all_specs, k, None, v))
                mapped_call["kwargs"] = kw
            return resolve_call(mapped_call)
        return node

    def op_name_of(call):
        candidates = []
        ns = call.get("namespace")
        if isinstance(ns, dict) and ns.get("resolved"):
            candidates.append(f"{ns['resolved']}.{call.get('name')}")
        effective_ns = ns if isinstance(ns, dict) else {"searchOrder": program_search_order}
        search_order = effective_ns.get("searchOrder")
        if isinstance(search_order, list):
            for entry in search_order:
                candidates.append(f"{entry}.{call.get('name')}")
        for candidate in candidates:
            if candidate in ops:
                return candidate
        return None

    def call_spec_args(call):
        """The effect argument specs for ``call``, or ``()`` when unresolvable."""
        op = op_name_of(call)
        if not op or op not in ops:
            return ()
        specs = ops[op].get("args")
        return tuple(specs) if isinstance(specs, list) else ()

    def positional_specs(call, spec_args):
        """The specs positionals line up against for ``call``.

        A plain call fills spec slots by index, so every spec applies. A mixed
        call (``noise(simplex, octaves: 3, 45)``) skips the parameters its
        keywords already claim, so a positional's slot is the next free spec.
        """
        in_kwargs = set(call.get("kwargs") or {})
        if not call.get("_mixedArgs"):
            return spec_args
        return tuple(d for d in spec_args if d.get("name") not in in_kwargs)

    def argument_choices(spec_args, kw_name, position, node):
        """Choice names the bound parameter defines itself, or ``None``.

        Only a bare ``Ident`` argument is a candidate: the effect's own choice
        (``scroll(wrap: repeat)``) must stay ahead of a same-named ``let``,
        while names inside a larger expression still resolve as variables.
        """
        if not spec_args or not isinstance(node, dict) or node.get("type") != "Ident":
            return None
        if kw_name is not None:
            spec = next((d for d in spec_args if d.get("name") == kw_name), None)
        elif 0 <= position < len(spec_args):
            spec = spec_args[position]
        else:
            spec = None
        return _choice_names_for(spec) or None

    def valid_draw_origin(call, op):
        node = (call.get("kwargs") or {}).get("_drawOp")
        if (
            not isinstance(node, dict)
            or node.get("type") != "String"
            or "_varRef" in node
            or not isinstance(node.get("value"), str)
        ):
            return None
        origin = decode_json_string_literal_content(node["value"])
        if migration.merge_or_rename_origin(origin, op) or migration.split_origins(origin, op):
            return origin
        return None

    def occurrence_of(call):
        op = op_name_of(call)
        origin = valid_draw_origin(call, op) if op else None
        first = (
            migration.draw_key_effect_name(origin)
            if origin
            else (migration.draw_key_effect_name(op) if op else None)
        )
        if first and first != op:
            return first.rsplit(".", 1)[-1]
        return call.get("name")

    def is_effect_value(value):
        if not isinstance(value, dict) or value.get("type") not in ("Chain", "Call"):
            return False
        if _call_to_surface(value):
            return False
        head = value["chain"][0] if value.get("type") == "Chain" and value.get("chain") else value
        return bool(isinstance(head, dict) and head.get("type") == "Call" and head.get("name"))

    def written_in_let(value):
        head = value["chain"][0] if (isinstance(value, dict) and value.get("type") == "Chain" and value.get("chain")) else value
        if not isinstance(head, dict):
            return False
        return bool(head.get("heldByLet") or _source_position(head.get("loc")) in let_call_positions)

    def effect_values_of(call):
        op_name = op_name_of(call)
        spec_args = ops[op_name].get("args") or [] if op_name else []
        kw = dict(call["kwargs"]) if call.get("kwargs") else None
        if kw and op_name:
            _ops_mod.resolve_param_aliases(op_name, kw)
        call_args = call.get("args") or []
        values = []
        for idx, def_ in enumerate(spec_args):
            if def_.get("type") != "surface":
                continue
            if kw and kw.get(def_["name"], _UNDEF) is not _UNDEF:
                node = kw[def_["name"]]
            else:
                node = call_args[idx] if idx < len(call_args) else _UNDEF
            if node is not _UNDEF and is_effect_value(node):
                values.append(node)
        return values

    def chain_calls(node):
        items = node.get("chain") or [] if node.get("type") == "Chain" else [node]
        return [c for c in items if isinstance(c, dict) and c.get("type") == "Call" and c.get("name")]

    def is_split_continuation_of(c, split_origins_set):
        op = op_name_of(c)
        if not op:
            return False
        origin = valid_draw_origin(c, op)
        return (
            origin is not None
            and not migration.merge_or_rename_origin(origin, op)
            and bool(migration.split_origins(origin, op))
            and origin in split_origins_set
        )

    def record_merge_origin(c, split_origins_set):
        op = op_name_of(c)
        if not op:
            return
        origin = valid_draw_origin(c, op)
        if origin is not None and migration.merge_or_rename_origin(origin, op):
            split_origins_set.add(origin)

    def name_let_elements(own, marks):
        names = set()
        for c in own:
            id_node = (c.get("kwargs") or {}).get("_id")
            identifier = literal_id(id_node)
            if identifier and identifier not in names:
                c["_letName"] = identifier
                names.add(identifier)
        for c in own:
            if "_letName" in c and c["_letName"] is not None:
                continue
            occ = c["_letOccurrence"]
            name = occ
            while name in names:
                name += "'"
            if name != occ:
                report_let_name(
                    c,
                    name,
                    f"'{occ}' is another element's _id: in this let, so this element draws as '{name}'",
                )
            c["_letName"] = name
            names.add(name)
        let_names[_join_key(marks["_letScope"], marks["_letKey"])] = names

    def mark_let_value(node):
        let_split_origins = set()
        for c in chain_calls(node):
            if not c.get("_letCounted") and "_letKey" not in c:
                c["_letCounted"] = True
                if not is_split_continuation_of(c, let_split_origins):
                    occurrence(occurrence_of(c))
                    record_merge_origin(c, let_split_origins)
            for value in effect_values_of(c):
                mark_let_value(value)

    def mark_let_elements(node, marks):
        own = []
        let_split_origins = set()
        for c in chain_calls(node):
            if "_letKey" not in c:
                if is_split_continuation_of(c, let_split_origins):
                    c.update(marks)
                else:
                    c.update(marks)
                    c["_letOccurrence"] = occurrence(occurrence_of(c))
                    own.append(c)
                    record_merge_origin(c, let_split_origins)
            elif c.get("letCallName"):
                c.update(marks)
                c.pop("_letName", None)
                own.append(c)
                record_merge_origin(c, let_split_origins)
            for value in effect_values_of(c):
                mark_let_value(value)
        name_let_elements(own, marks)

    def calls_have_random(node):
        if not isinstance(node, dict):
            return False
        t = node.get("type")
        if t == "Chain":
            return any(calls_have_random(c) for c in (node.get("chain") or []))
        if t == "Call":
            items = list(node.get("args") or []) + list((node.get("kwargs") or {}).values())
            return any(draws.contains_random(arg) or calls_have_random(arg) for arg in items)
        return False

    # --- variable declarations ------------------------------------------------
    # Top-level lets are declared in statement order (see the plan loop).
    # `pending_lets` holds the names of the lets that come after the current
    # statement (upstream 9cc041d0).
    top_level_vars = ast.get("vars") if isinstance(ast.get("vars"), list) else []
    next_var = [0]
    pending_lets = [set()]

    random_lets = set()
    # Keys of saved (let-held) calls whose arguments are being resolved right
    # now: the saved declaration plus the overrides it is being expanded with,
    # so a re-entry that overrides an argument is a different expansion, not
    # the same one.  Re-entering an identical key is a cycle: it is reported
    # and never expanded again.
    active_let_bindings = set()

    def let_expansion_key(call, use):
        """Identity of one expansion of a saved call.

        The saved declaration alone is not enough: a reuse that overrides an
        argument is a *different* expansion that may terminate, so the key
        also carries the keyword arguments authored at *this* use site.  The
        definition's own arguments are excluded via ``use``, the call node
        before the let was merged in, so repeated rounds of the same saved
        call map to the same key.
        """
        binding = call.get("_letBinding")
        if binding is None:
            return None
        authored = use.get("kwargs") if isinstance(use, dict) else None
        return (binding, _freeze(authored) if authored else ())
    # One identity per saved declaration, copied onto every element of it,
    # so a re-entered copy is recognisable by binding.
    binding_serial = [0]

    def is_random_let(node):
        return isinstance(node, dict) and node.get("type") == "Ident" and node.get("name") in random_lets

    def reads_random_let(node):
        if isinstance(node, list):
            return any(reads_random_let(child) for child in node)
        if not isinstance(node, dict):
            return False
        return is_random_let(node) or any(reads_random_let(v) for k, v in node.items() if k != "loc")

    def declare_var(v):
        let_keys.pop(id(v), None)
        record_let_calls(v.get("expr"))
        drawn = is_random_let(v.get("expr"))
        # A redeclaration shadows a binding that already exists, so a read of
        # the name inside its own right-hand side resolves to that prior
        # binding (GAP-437).  Only a name with no binding in scope yet is a
        # first-declaration self-reference, and only that one starts out
        # marked as already resolving in its own expression.
        expr = substitute(
            clone(v.get("expr")), [] if v["name"] in symbols else [v["name"]]
        )
        if (
            isinstance(expr, dict)
            and expr.get("type") in ("Call", "Chain")
            and not (expr.get("type") == "Call" and expr.get("name") in _VEC_CONSTRUCTORS)
        ):
            if calls_have_random(expr):
                push_diag("S013", v, f"Random calls in an effect held by a let are not supported yet: '{v['name']}'")
            binding_serial[0] += 1
            marks = {
                "_letBinding": binding_serial[0],
                "_letKey": let_key(v["name"], "effect"),
                "_letScope": "/".join(scope),
                "_letBody": part_scope(),
            }
            let_keys[id(v)] = marks
            mark_let_elements(expr, marks)
        elif draws.contains_random(expr):
            drawn = True
            expr = resolve_draw(expr, scoped(let_key(v["name"], "value")), scope_seed())
            if expr is None:
                return
        mark_let_ids(expr)
        if expr is None or (
            isinstance(expr, dict)
            and expr.get("type") == "Ident"
            and expr.get("name") in ("null", "undefined")
        ):
            push_diag("S004", v)
            return
        if (
            isinstance(expr, dict)
            and expr.get("type") == "Ident"
            and expr.get("name") not in symbols
            and expr.get("name") not in _STATE_VALUES
            and expr.get("name") not in ops
            and not can_resolve_op_name(expr.get("name"))
        ):
            push_diag("S003", expr)
            return
        if isinstance(expr, dict) and expr.get("type") == "Chain" and len(expr["chain"]) == 1:
            symbols[v["name"]] = expr["chain"][0]
        elif isinstance(expr, dict) and expr.get("type") == "Member":
            resolved = resolve_enum(expr["path"])
            if _is_number(resolved):
                symbols[v["name"]] = {"type": "Number", "value": resolved}
            elif resolved is not _UNDEF:
                symbols[v["name"]] = resolved
            else:
                symbols[v["name"]] = expr
        else:
            symbols[v["name"]] = expr

        if drawn:
            random_lets.add(v["name"])
        else:
            random_lets.discard(v["name"])

    def declare_vars_before(plan_index):
        while (
            next_var[0] < len(top_level_vars)
            and _plan_index(top_level_vars[next_var[0]]) <= plan_index
        ):
            declare_var(top_level_vars[next_var[0]])
            next_var[0] += 1
        pending_lets[0] = {v["name"] for v in top_level_vars[next_var[0]:]}

    # A statement that reads a variable before any let assigns it gets
    # S003 "Variable used before assignment" at the identifier. Other
    # diagnostics for that identifier node are not added.
    def report_reads_before_let(node):
        if not pending_lets[0] or not isinstance(node, (dict, list)):
            return
        if isinstance(node, list):
            for item in node:
                report_reads_before_let(item)
            return
        if (
            node.get("type") == "Ident"
            and node.get("name") in pending_lets[0]
            and node.get("name") not in symbols
        ):
            if id(node) not in reads_before_let:
                position = getattr(node, "position", None)
                if position:
                    push_diag(
                        "S003",
                        {
                            "type": "Ident",
                            "name": node["name"],
                            "loc": {"line": position["line"], "column": position["column"]},
                        },
                    )
                else:
                    push_diag("S003", {"type": "Ident", "name": node["name"]})
                reads_before_let.add(id(node))
            return
        for value in node.values():
            report_reads_before_let(value)

    def eval_expr(node):
        expr = substitute(clone(node))
        if expr and is_starter_chain(expr):
            head = first_chain_call(expr)
            if head:
                push_diag("S006", head)
        if isinstance(expr, dict) and expr.get("type") == "Member":
            resolved = resolve_enum(expr["path"])
            if _is_number(resolved):
                return {"type": "Number", "value": resolved}
            if resolved is not _UNDEF:
                return resolved
        return expr

    def eval_condition(node):
        expr = eval_expr(node)
        if not expr:
            return False
        if not isinstance(expr, dict):
            return False
        t = expr.get("type")
        if t == "Number":
            return _to_boolean(expr.get("value"))
        if t == "Boolean":
            return bool(expr.get("value"))
        if t == "Func":
            # JS builds a live predicate via ``new Function``; not reproducible
            # here. Represent it structurally (no closure). Not exercised by the
            # corpus.
            return {"fn": {"_func_src": expr.get("src")}}
        if t == "Ident":
            name = expr.get("name")
            if name in symbols:
                return eval_condition(symbols[name])
            if name in _STATE_VALUES:
                return {"fn": {"_state": name}}
            push_diag("S003", expr)
            return False
        if t == "Member":
            cur = resolve_enum(expr["path"])
            if _is_number(cur):
                return _to_boolean(cur)
            if cur is not _UNDEF:
                return _to_boolean(cur)
            push_diag(
                "S001",
                expr,
                "Unknown enum path: '%s'"
                % (".".join(expr["path"]) if expr.get("path") else "unknown"),
            )
            return False
        return False

    def build_namespace_snapshot(call_namespace):
        if not call_namespace or not isinstance(call_namespace, dict):
            return None
        cn = call_namespace
        call_obj = {
            "name": cn.get("name") if isinstance(cn.get("name"), str) else None,
            "resolved": cn.get("resolved") if isinstance(cn.get("resolved"), str) else None,
            "explicit": bool(cn.get("explicit")),
            "source": cn.get("source") if isinstance(cn.get("source"), str) else None,
        }
        if isinstance(cn.get("searchOrder"), list):
            call_obj["searchOrder"] = list(cn["searchOrder"])
        if cn.get("fromOverride"):
            call_obj["fromOverride"] = True
        snapshot = {"call": call_obj}
        if cn.get("resolved"):
            snapshot["resolved"] = cn["resolved"]
        return snapshot

    def expand_part(use, visit):
        nonlocal occurrence_counts, let_declarations, claimed, given, reserved, scope
        kwargs = use.get("kwargs", {})
        id_node = kwargs.get("_id")
        label = literal_id(id_node)
        if "_id" in kwargs and label is None:
            at = id_node if (isinstance(id_node, dict) and id_node.get("loc")) else use
            push_diag("S001", at, "_id: takes a string literal of letters, digits and '_' that starts with a letter")
        name = key_name(occurrence("use"), label, use)
        key = "use@" + name
        overrides = {k: v for k, v in kwargs.items() if not k.startswith("_")}

        def lookup(target):
            part_name = target["name"]
            decl = parts.get(part_name)
            if not decl:
                push_diag("S012", use, f"No part named '{part_name}'. Parts: {', '.join(parts) or 'none'}")
                return None
            if _plan_index(decl) > index:
                push_diag("S012", use, f"part '{part_name}' is used before it is declared")
                return None
            names = {item["name"] for item in decl["body"] if item.get("type") == "VarAssign"}
            for arg in overrides.keys() - names:
                push_diag("S012", use, f"part '{part_name}' has no let '{arg}'")
            return decl

        target = use["target"]
        if target.get("type") == "Random" and target["fn"] == "pick":
            for item in target["args"]:
                if item.get("type") != "Ident":
                    push_diag("S012", use, "use(pick(...)) takes part names")
                    return
                lookup(item)
            target = resolve_draw(target, scoped(key + "/part"), scope_seed())
            if target is None:
                return
        if target.get("type") != "Ident":
            push_diag("S012", use, "use() takes a part name, or pick() of part names")
            return
        decl = lookup(target)
        if not decl:
            return
        part_name = decl["name"]
        if part_name in part_stack:
            push_diag("S012", use, "part nesting is circular: " + " -> ".join(part_stack + [part_name]))
            return
        own = None
        if "_seed" in kwargs:
            # seed_value() rejects non-integers on its own, so a zero-divisor
            # Binary only needs containment checks here (literal -> S012,
            # random -> S013), never a folded substitute.
            seed_node = kwargs["_seed"]
            own = draws.seed_value(seed_node)
            if draws.contains_random(seed_node):
                push_diag("S013", use, "A random call cannot set _seed: it must be a literal")
            elif own is None:
                push_diag("S012", use, "_seed must be a whole number from 0 to 4294967295")
        resolved_overrides = {}
        random_overrides = set()
        for arg, value in overrides.items():
            resolved = substitute(clone(value))
            if draws.contains_random(resolved):
                random_overrides.add(arg)
                resolved = resolve_draw(resolved, scoped(key + "/arg:" + arg), scope_seed())
            elif is_random_let(value):
                random_overrides.add(arg)
            if resolved is not None:
                resolved_overrides[arg] = resolved

        saved = (
            occurrence_counts,
            let_declarations,
            if_count[0],
            claimed,
            given,
            reserved,
            scope,
        )
        previous = symbols.copy()
        previous_random = random_lets.copy()
        occurrence_counts, let_declarations, claimed, given = {}, {}, set(), set()
        if_count[0] = 0
        reserved = set(authored_ids(decl["body"]))
        if own is not None:
            scope = ["part:" + part_name]
            seed_scopes.append(own)
            seed_scope_own.append(True)
        else:
            scope = [*scope, key]
        part_scopes.append("/".join(scope))
        use_path.append({"name": name, "has_id": "_id" in kwargs})
        part_stack.append(part_name)
        try:
            for item in decl["body"]:
                if item.get("type") == "VarAssign":
                    declare_var(item)
                    if item["name"] in resolved_overrides:
                        record_let_calls(kwargs[item["name"]])
                        value = clone(resolved_overrides[item["name"]])
                        if (
                            id(item) not in let_keys
                            and isinstance(value, dict)
                            and value.get("type") in ("Chain", "Call")
                        ):
                            let_keys[id(item)] = {
                                "_letKey": let_key(item["name"], "effect"),
                                "_letScope": "/".join(scope),
                                "_letBody": part_scope(),
                            }
                        if (
                            id(item) in let_keys
                            and isinstance(value, dict)
                            and value.get("type") in ("Chain", "Call")
                        ):
                            counts = {}
                            own_calls = []
                            for c in chain_calls(value):
                                if "_letKey" in c:
                                    continue
                                counts[c["name"]] = counts.get(c["name"], 0) + 1
                                c.update(let_keys[id(item)])
                                c["_letOccurrence"] = f"{c['name']}_{counts[c['name']]}"
                                id_val = (c.get("kwargs") or {}).get("_id")
                                if isinstance(id_val, dict) and "_letIdOrigin" not in id_val:
                                    let_id_origins[0] += 1
                                    id_val["_letIdOrigin"] = let_id_origins[0]
                                own_calls.append(c)
                            name_let_elements(own_calls, let_keys[id(item)])
                        symbols[item["name"]] = value
                        if item["name"] in random_overrides:
                            random_lets.add(item["name"])
                        else:
                            random_lets.discard(item["name"])
                else:
                    visit(item, part_name)
        finally:
            symbols.clear()
            symbols.update(previous)
            random_lets.clear()
            random_lets.update(previous_random)
            part_stack.pop()
            use_path.pop()
            part_scopes.pop()
            if own is not None:
                seed_scopes.pop()
                seed_scope_own.pop()
            (
                occurrence_counts,
                let_declarations,
                if_count[0],
                claimed,
                given,
                reserved,
                scope,
            ) = saved

    @contextmanager
    def maybe_scope(node):
        nonlocal draws_values
        key = occurrence("maybe")
        value = substitute(clone(node["probability"]))
        if draws.contains_random(value):
            value = resolve_draw(value, scoped(key + "/p"), scope_seed())
        taken = False
        if value is not None:
            # A non-finite probability captured through a let arrives as a Number
            # whose value is None (see the f32 finite guard in clone()), so test
            # the raw value before comparing it against the 0..1 window.
            probability = value.get("value") if value.get("type") == "Number" else None
            if not _is_number(probability) or not math.isfinite(probability) or not 0 <= probability <= 1:
                push_diag("S012", node, "maybe(p): the probability must be a number between 0 and 1")
            else:
                draws_values = True
                taken = draws.draw(scope_seed(), scoped(key + "/decide")) < math.floor(probability * 4294967296)
        scope.append(key)
        saved_temp = temp_index[0]
        try:
            yield taken
        finally:
            if not taken:
                temp_index[0] = saved_temp
            scope.pop()

    def compile_chain_statement(stmt):
        chain = []
        report_reads_before_let(stmt["chain"])
        chain_node = {"type": "Chain", "chain": stmt["chain"]}
        has_write = bool(stmt.get("write") or stmt.get("write3d"))
        if not has_write and is_starter_chain(chain_node):
            push_diag("S006", stmt["chain"][0])

        if not has_write:
            push_diag("S001", stmt["chain"][0], "Chain must have explicit write() or write3d() target")
            return None

        write_name = stmt["write"]["name"] if stmt.get("write") else None
        write3d_target = None
        if stmt.get("write3d"):
            w3 = stmt["write3d"]
            tex3d = w3.get("tex3d")
            geo = w3.get("geo")
            write3d_target = {
                "tex3d": {
                    "kind": "vol",
                    "name": (tex3d.get("name") if isinstance(tex3d, dict) else tex3d),
                },
                "geo": {
                    "kind": "geo",
                    "name": (geo.get("name") if isinstance(geo, dict) else geo),
                },
            }
        states = []

        def process_chain(calls, input_, options=None):
            nonlocal draws_values
            options = options or {}
            allow_starterless = options.get("allowStarterless") is True
            chain_split_origins = options.get("chainSplitOrigins")
            if chain_split_origins is None:
                chain_split_origins = {}
            sub_options = {**options, "chainSplitOrigins": chain_split_origins}
            current = input_
            for original in calls:
                ot = original.get("type") if isinstance(original, dict) else None

                if ot == "MaybeTail":
                    with maybe_scope(original) as taken:
                        start, state_start = len(chain), len(states)
                        value = process_chain(original["body"], current, sub_options)
                        if taken:
                            current = value
                        else:
                            del chain[start:]
                            del states[state_start:]
                    continue
                if ot == "Use":
                    def visit(item, name):
                        nonlocal current
                        if "chain" in item and not item.get("write") and not item.get("write3d"):
                            current = process_chain(item["chain"], current, sub_options)
                        else:
                            push_diag("S005", original, f"part '{name}' holds whole chains; use it as a statement, not in a chain")
                    expand_part(original, visit)
                    continue
                if ot == "Read":
                    if current is not None:
                        push_diag(
                            "S001",
                            original,
                            "read() is a starter node and cannot be chained inline. "
                            "Use standalone read() to start a new chain.",
                        )
                        continue
                    if draws.contains_random(original.get("surface")):
                        push_diag("S013", original, "A random call cannot choose a surface")
                        continue
                    surface = _to_surface(original.get("surface"))
                    if not surface:
                        push_diag("S001", original, "read() requires a valid surface reference")
                        continue
                    idx = temp_index[0]
                    temp_index[0] += 1
                    step_args = {"tex": surface}
                    if original.get("_skip") is True:
                        step_args["_skip"] = True
                    register_id(original.get("_id"), original, step_args)
                    step = {"op": "_read", "args": step_args, "from": None, "temp": idx, "builtin": True}
                    if original.get("leadingComments"):
                        step["leadingComments"] = original["leadingComments"]
                    chain.append(step)
                    current = idx
                    continue

                if ot == "Read3D" and original.get("geo"):
                    if current is not None:
                        push_diag(
                            "S001",
                            original,
                            "read3d() is a starter node and cannot be chained inline. "
                            "Use standalone read3d() to start a new chain.",
                        )
                        continue
                    tex3d_node = original.get("tex3d")
                    tex3d = None
                    if tex3d_node and tex3d_node.get("name"):
                        tex3d = {
                            "kind": "vol" if tex3d_node.get("type") == "VolRef" else "tex3d",
                            "name": tex3d_node.get("name"),
                        }
                    geo_node = original.get("geo")
                    geo = None
                    if geo_node and geo_node.get("name"):
                        geo = {"kind": "geo", "name": geo_node.get("name")}
                    if not tex3d or not geo:
                        push_diag("S001", original, "read3d() as starter requires tex3d and geo references")
                        continue
                    idx = temp_index[0]
                    temp_index[0] += 1
                    step_args = {"tex3d": tex3d, "geo": geo}
                    if original.get("_skip") is True:
                        step_args["_skip"] = True
                    register_id(original.get("_id"), original, step_args)
                    step = {"op": "_read3d", "args": step_args, "from": None, "temp": idx, "builtin": True}
                    if original.get("leadingComments"):
                        step["leadingComments"] = original["leadingComments"]
                    chain.append(step)
                    current = idx
                    continue

                if ot == "Write":
                    surface = _to_surface(original.get("surface"))
                    if not surface:
                        push_diag("S001", original, "write() requires a valid surface reference")
                        continue
                    if current is None:
                        push_diag("S005", original, "write() requires an input - cannot be first in chain")
                        continue
                    idx = temp_index[0]
                    temp_index[0] += 1
                    write_args = {"tex": surface}
                    register_id(original.get("_id"), original, write_args)
                    step = {"op": "_write", "args": write_args, "from": current, "temp": idx, "builtin": True}
                    if original.get("leadingComments"):
                        step["leadingComments"] = original["leadingComments"]
                    chain.append(step)
                    current = idx
                    continue

                if ot == "Write3D":
                    tex3d_node = original.get("tex3d")
                    tex3d = None
                    if tex3d_node and tex3d_node.get("name"):
                        tex3d = {
                            "kind": "vol" if tex3d_node.get("type") == "VolRef" else "tex3d",
                            "name": tex3d_node.get("name"),
                        }
                    geo_node = original.get("geo")
                    geo = None
                    if geo_node and geo_node.get("name"):
                        geo = {"kind": "geo", "name": geo_node.get("name")}
                    if not tex3d or not geo:
                        push_diag("S001", original, "write3d() requires tex3d and geo references")
                        continue
                    if current is None:
                        push_diag("S005", original, "write3d() requires an input - cannot be first in chain")
                        continue
                    idx = temp_index[0]
                    temp_index[0] += 1
                    write3d_args = {"tex3d": tex3d, "geo": geo}
                    register_id(original.get("_id"), original, write3d_args)
                    step = {"op": "_write3d", "args": write3d_args, "from": current, "temp": idx, "builtin": True}
                    if original.get("leadingComments"):
                        step["leadingComments"] = original["leadingComments"]
                    chain.append(step)
                    current = idx
                    continue

                if ot == "Subchain":
                    # Surface parser-attached subchain-argument reports
                    # once per subchain node, in source order.
                    arg_diagnostics = getattr(original, "subchainArgumentDiagnostics", None) or (
                        original.get("subchainArgumentDiagnostics") if isinstance(original, dict) else None
                    )
                    if isinstance(arg_diagnostics, list):
                        for report in arg_diagnostics:
                            entry = {
                                "code": report["code"],
                                "message": report["message"],
                                "severity": report["severity"],
                                "nodeId": original.get("id"),
                            }
                            if report.get("location"):
                                entry["location"] = report["location"]
                            diagnostics_list.append(entry)
                    if current is None:
                        push_diag("S005", original, "subchain() requires an input - cannot be first in chain")
                        continue
                    begin_idx = temp_index[0]
                    temp_index[0] += 1
                    begin_step = {
                        "op": "_subchain_begin",
                        "args": {"name": original.get("name") or None, "id": original.get("id") or None},
                        "from": current,
                        "temp": begin_idx,
                        "builtin": True,
                    }
                    if original.get("leadingComments"):
                        begin_step["leadingComments"] = original["leadingComments"]
                    chain.append(begin_step)
                    current = begin_idx

                    current = process_chain(original.get("body") or [], current, {"chainSplitOrigins": chain_split_origins})

                    end_idx = temp_index[0]
                    temp_index[0] += 1
                    end_step = {
                        "op": "_subchain_end",
                        "args": {"name": original.get("name") or None, "id": original.get("id") or None},
                        "from": current,
                        "temp": end_idx,
                        "builtin": True,
                    }
                    chain.append(end_step)
                    current = end_idx
                    continue

                call = resolve_call(dict(original))
                effective_namespace = (
                    call.get("namespace") if call.get("namespace") else {"searchOrder": program_search_order}
                )
                op_name = None
                spec = None

                candidate_names = []
                if call.get("namespace") and call["namespace"].get("resolved"):
                    candidate_names.append("%s.%s" % (call["namespace"]["resolved"], call.get("name")))
                search_order = effective_namespace.get("searchOrder")
                if isinstance(search_order, list):
                    for ns in search_order:
                        candidate_names.append("%s.%s" % (ns, call.get("name")))
                for candidate in candidate_names:
                    if candidate and candidate in ops:
                        op_name = candidate
                        spec = ops[candidate]
                        break
                if not spec:
                    push_diag("S001", original, "Unknown effect: '%s'" % call.get("name", "undefined"))
                    continue

                effect_alias_warning = _ops_mod.check_effect_alias(op_name)
                if effect_alias_warning:
                    push_diag("S008", original, effect_alias_warning)

                if op_name == "prev":
                    idx = temp_index[0]
                    temp_index[0] += 1
                    args = {"tex": {"kind": "output", "name": write_name}}
                    namespace_snapshot = build_namespace_snapshot(call.get("namespace"))
                    step = {"op": op_name, "args": args, "from": current, "temp": idx}
                    if namespace_snapshot:
                        step["namespace"] = namespace_snapshot
                    if original.get("leadingComments"):
                        step["leadingComments"] = original["leadingComments"]
                    chain.append(step)
                    current = idx
                    continue

                held_by_let = bool(
                    original.get("heldByLet")
                    or call.get("heldByLet")
                    or _source_position(original.get("loc")) in let_call_positions
                )
                outer_let = "_letKey" in call and call.get("_letBody") != part_scope()
                if "_letKey" not in call:
                    let_key_path = None
                elif outer_let:
                    let_key_path = _join_key(part_scope(), "outer", call.get("_letScope"), call["_letKey"])
                else:
                    let_key_path = _join_key(call.get("_letScope"), call["_letKey"])

                origin_op = valid_draw_origin(call, op_name)
                is_merge_origin = origin_op is not None and migration.merge_or_rename_origin(origin_op, op_name)
                split = [] if (origin_op is None or is_merge_origin) else migration.split_origins(origin_op, op_name)
                is_split_step = origin_op is not None and not is_merge_origin and bool(split)
                split_parent = chain_split_origins.get(origin_op) if is_split_step else None
                key_op = migration.draw_key_effect_name(origin_op or op_name)
                param_key_op = origin_op or op_name

                def param_key(name):
                    if is_split_step:
                        entry = next(
                            (e for e in split if e.get("kind") == "splitParam" and e.get("toParam") == name),
                            None,
                        )
                        return migration.draw_key_param_name(origin_op, entry["fromParam"] if entry else name)
                    return migration.draw_key_param_name(param_key_op, name)

                kwargs = call.get("kwargs") or {}
                element_seed = None
                if split_parent:
                    numbered = split_parent["occurrence"]
                    key_nm = split_parent["keyName"]
                    call_seed = split_parent["callSeed"]
                    restarts_keys = split_parent["restartsKeys"]
                    absolute_key = split_parent["absoluteKey"]
                    absolute_kind = split_parent["absoluteKind"]
                    element_key = split_parent["elementKey"]
                    element_key_here = split_parent["elementKeyHere"]
                    inherits = False
                else:
                    numbered = (call.get("_letOccurrence") or occurrence_of(call)) if held_by_let else occurrence(occurrence_of(call))
                    if not held_by_let:
                        key_nm = key_name(numbered, literal_id(kwargs.get("_id")), original)
                    elif let_key_path is not None:
                        key_nm = let_key_name(call, kwargs.get("_id"), original)
                    else:
                        key_nm = numbered
                    if "_id" in kwargs and any(not u["has_id"] for u in use_path):
                        push_diag("S001", original, "an _id: inside a part needs an _id: on every use of that part")
                    if "_seed" in kwargs:
                        own_seed_node = kwargs["_seed"]
                        if draws.contains_random(own_seed_node):
                            push_diag("S013", original, "A random call cannot set _seed: it must be a literal")
                        else:
                            # The raw kwarg is checked: a literal zero divisor stays
                            # a deferred Binary, so it is reported as S012 at the
                            # node (identifier ``[Binary]``) rather than folded.
                            parsed_seed = draws.seed_value(own_seed_node)
                            if parsed_seed is None:
                                at = own_seed_node if (isinstance(own_seed_node, dict) and own_seed_node.get("loc")) else original
                                push_diag("S012", at, "_seed must be a whole number from 0 to 4294967295")
                            else:
                                element_seed = parsed_seed
                    call_seed = element_seed if element_seed is not None else scope_seed()
                    restarts_keys = element_seed is not None
                    parent_absolute = value_absolute[-1] if value_keys else False
                    absolute_key = (not restarts_keys) and (
                        let_key_path is not None
                        or parent_absolute == "seed"
                        or (held_by_let and parent_absolute == "let")
                    )
                    if restarts_keys or parent_absolute == "seed":
                        absolute_kind = "seed"
                    elif absolute_key:
                        absolute_kind = "let"
                    else:
                        absolute_kind = False
                    if restarts_keys:
                        element_key = key_op
                    elif let_key_path is not None:
                        element_key = _join_key(let_key_path, f"{key_op}@{key_nm}")
                    elif value_keys:
                        element_key = f"{value_keys[-1]}/e:{key_op}"
                    else:
                        element_key = f"{key_op}@{key_nm}"
                    if let_key_path is None:
                        element_key_here = element_key
                    else:
                        local_let = _join_key("outer", call.get("_letScope"), call["_letKey"]) if outer_let else call["_letKey"]
                        element_key_here = _join_key(local_let, f"{key_op}@{key_nm}")
                    inherits = has_seed_directive or restarts_keys or in_own_seed()
                    if is_merge_origin:
                        chain_split_origins[origin_op] = {
                            "occurrence": numbered,
                            "keyName": key_nm,
                            "elementKey": element_key,
                            "elementKeyHere": element_key_here,
                            "callSeed": call_seed,
                            "restartsKeys": restarts_keys,
                            "absoluteKey": absolute_key,
                            "absoluteKind": absolute_kind,
                        }

                is_starter = _ops_mod.is_starter_op(op_name)
                starterless_root = current is None
                allow_passthrough_root = allow_starterless and op_name in _SURFACE_PASSTHROUGH_CALLS
                if starterless_root and not is_starter and not allow_passthrough_root:
                    push_diag("S005", original)
                    continue
                starter_has_input = bool(is_starter and current is not None)
                if starter_has_input and is_legacy_1x:
                    push_diag("S005", original)
                from_input = None if (starter_has_input and is_legacy_1x) else current
                authored_inputs = [] if (starter_has_input and not is_legacy_1x) else None

                args = {}
                arg_sources = [None]  # boxed: lazily-created dict
                kw = call.get("kwargs")
                # Upstream 27a2b58f restores paramAliases.js: deprecated names
                # are rewritten in place with an S007 warning before arg
                # resolution. The built-in catalog never populates the alias
                # registry (see ops.py), so this is a no-op there; registered
                # aliases (runtime-only paths) do rename.
                if kw:
                    alias_warnings = _ops_mod.resolve_param_aliases(op_name, kw)
                    for w in alias_warnings:
                        push_diag("S007", call, w)
                seen = set()
                spec_args = spec.get("args") or []
                meta = {}
                if not held_by_let:
                    meta.update(occurrence=numbered, keyName=key_nm)
                    if use_path:
                        meta["usePath"] = [u["name"] for u in use_path]

                def parameter_key(name):
                    rel = _join_key(element_key, param_key(name))
                    return rel if (restarts_keys or absolute_key) else _join_key(*scope, rel)

                def bind_draw(value, definition, raw):
                    name = definition["name"]
                    if draws.contains_random(value):
                        resolved = resolve_draw(value, parameter_key(name), call_seed,
                                                integer=definition.get("type") == "int")
                        if resolved is not None:
                            meta.setdefault("randomSources", {})[name] = value
                        return resolved
                    # Composite arguments lose the let reference when resolved.
                    if random_lets and (
                        definition.get("type") in ("color", "boolean", "vec2", "vec3", "vec4")
                        or value.get("type") in _AUTOMATION_FIELDS
                    ) and reads_random_let(raw):
                        meta.setdefault("randomSources", {})[name] = raw
                    return value

                def compile_surface_value(arg_key, node):
                    in_let = written_in_let(node)
                    base = element_key if in_let else element_key_here
                    value_keys.append(_join_key(base, param_key(arg_key)))
                    if absolute_kind == "seed":
                        value_absolute.append("seed")
                    else:
                        value_absolute.append(absolute_kind if in_let else False)
                    seed_scopes.append(call_seed)
                    seed_scope_own.append(restarts_keys or in_own_seed())
                    try:
                        if node.get("type") == "Chain":
                            return process_chain(node["chain"], None, {"allowStarterless": True})
                        return process_chain([node], None, {"allowStarterless": True})
                    finally:
                        value_keys.pop()
                        value_absolute.pop()
                        seed_scopes.pop()
                        seed_scope_own.pop()

                # Reentry of an active saved expansion: this call is one of
                # the elements of a let whose arguments are still being
                # resolved further up the stack, with the same override state,
                # so expanding it would never terminate.  A reuse with a
                # different (or absent) override set is a separate expansion.
                binding_key = let_expansion_key(call, original)
                if binding_key is not None and binding_key in active_let_bindings:
                    push_diag("S005", original)
                    continue
                if binding_key is not None:
                    active_let_bindings.add(binding_key)
                try:
                    _resolve_args(
                        spec, spec_args, kw, call, original, op_name, args, arg_sources, seen,
                        process_chain, push_diag, resolve_enum, substitute, get_starter_info,
                        symbols, authored_inputs, call_seed=call_seed, legacy_1x=is_legacy_1x,
                        bind_draw=bind_draw, compile_surface_value=compile_surface_value,
                    )
                finally:
                    if binding_key is not None:
                        active_let_bindings.discard(binding_key)
                if kw and "_seed" in kw:
                    if element_seed is not None:
                        args["_seed"] = element_seed
                    seen.add("_seed")

                if inherits:
                    # A seed is authored when its name is passed by keyword, or
                    # when it is one of the slots the positionals fill. A mixed
                    # call skips the keyword names; a plain call keeps index i.
                    if call.get("_mixedArgs"):
                        authored_slots = set(kwargs or {})
                        free_params = [
                            p for p in spec_args if p["name"] not in authored_slots
                        ]
                        authored_slots.update(
                            p["name"] for p in free_params[: len(call.get("args") or [])]
                        )
                    else:
                        authored_slots = set(kwargs or {})
                        authored_slots.update(
                            parameter["name"]
                            for index, parameter in enumerate(spec_args)
                            if index < len(call.get("args") or [])
                        )
                    for parameter in spec_args:
                        name = parameter["name"]
                        if not _ops_mod.is_seed_param(name, parameter):
                            continue
                        if name in authored_slots:
                            meta.setdefault("authoredSeeds", []).append(name)
                            continue
                        low, high = parameter.get("min"), parameter.get("max")
                        if not all(_is_number(x) and math.isfinite(x) for x in (low, high)):
                            continue
                        u = draws.draw(call_seed, parameter_key(name) + "/inherit")
                        args[name] = draws.integer(u, math.ceil(low), math.floor(high))
                        meta.setdefault("inheritedSeeds", {})[name] = True
                        draws_values = True

                if kw and "_id" in kw:
                    register_id(kw["_id"], call, args)
                    seen.add("_id")

                if kw and "_drawOp" in kw:
                    origin_node = kw["_drawOp"]
                    if draws.contains_random(origin_node):
                        push_diag("S013", original, "A random call cannot set _drawOp: it must be a literal string")
                    elif (
                        not isinstance(origin_node, dict)
                        or origin_node.get("type") != "String"
                        or "_varRef" in origin_node
                        or not isinstance(origin_node.get("value"), str)
                    ):
                        at = origin_node if (isinstance(origin_node, dict) and origin_node.get("loc")) else original
                        push_diag("S001", at, "_drawOp must be a literal string naming a migrated effect op")
                    else:
                        candidate = decode_json_string_literal_content(origin_node["value"])
                        if not (migration.merge_or_rename_origin(candidate, op_name) or migration.split_origins(candidate, op_name)):
                            at = origin_node if origin_node.get("loc") else original
                            push_diag("S001", at, f"_drawOp '{candidate}' is not a recorded migration origin for '{op_name}'")
                        else:
                            args["_drawOp"] = candidate
                    seen.add("_drawOp")

                if kw and "_skip" in kw:
                    skip_node = kw["_skip"]
                    if draws.contains_random(skip_node):
                        push_diag("S013", original, "A random call cannot set _skip")
                    if skip_node and skip_node.get("type") == "Boolean":
                        args["_skip"] = skip_node.get("value")
                    else:
                        args["_skip"] = False
                    seen.add("_skip")

                if kw:
                    for key in list(kw.keys()):
                        if key not in seen:
                            push_diag("S001", kw[key], "Unknown argument '%s' for %s()" % (key, call.get("name")))

                positionals = call.get("args") or []
                if call.get("_mixedArgs"):
                    # A keyword claims its own parameter, so only the free slots
                    # take positionals; the first leftover sits right after them.
                    bound = len({k for k in (kw or {}) if k in {p["name"] for p in spec_args}})
                    excess_at = len(spec_args) - bound
                else:
                    excess_at = len(spec_args)
                if len(positionals) > excess_at:
                    name = call["name"]
                    push_diag("S009", positionals[excess_at] or call,
                              f"Too many positional arguments for {name}(): '{name}' takes {len(spec_args)}")

                # No validator hooks are registered in the reference compile()
                # path (registerValidatorHook is unused by the catalog), so the
                # hook branch is intentionally omitted.

                idx = temp_index[0]
                temp_index[0] += 1
                namespace_snapshot = build_namespace_snapshot(call.get("namespace"))
                step = {"op": op_name, "args": args, "from": from_input, "temp": idx, **meta}
                if namespace_snapshot:
                    step["namespace"] = namespace_snapshot
                if original.get("leadingComments"):
                    step["leadingComments"] = original["leadingComments"]
                if original.get("kwargs") and len(original["kwargs"]) > 0:
                    step["rawKwargs"] = original["kwargs"]
                if arg_sources[0]:
                    step["argSources"] = arg_sources[0]
                if starter_has_input and not is_legacy_1x:
                    step["inlineStarter"] = True
                    if authored_inputs:
                        step["authoredInputs"] = authored_inputs
                chain.append(step)
                current = idx
            return current

        final_index = process_chain(stmt["chain"], None)
        write_surf = None
        if stmt.get("write"):
            write_surf = {"kind": "output", "name": stmt["write"]["name"]}
        plan = {
            "chain": chain,
            "write": write_surf,
            "write3d": write3d_target,
            "final": final_index,
            "states": states,
        }
        if stmt.get("leadingComments"):
            plan["leadingComments"] = stmt["leadingComments"]
        return plan

    def compile_block(body):
        result = []
        # A `let` inside a block applies to the rest of that block only, so a
        # block cannot change how statements outside it compile.
        shadowed = {}
        previous_random = random_lets.copy()
        for s in body or []:
            if s.get("type") == "VarAssign":
                if s["name"] not in shadowed:
                    shadowed[s["name"]] = (
                        {"value": symbols[s["name"]]} if s["name"] in symbols else None
                    )
                declare_var(s)
                # Kept as the parser node, like the top-level `vars` entries
                result.append(s)
                continue
            compiled = compile_stmt(s)
            if compiled:
                result.append(compiled)
        for name, previous in shadowed.items():
            if previous:
                symbols[name] = previous["value"]
            else:
                symbols.pop(name, None)
        random_lets.clear()
        random_lets.update(previous_random)
        return result

    def compile_stmt(stmt):
        t = stmt.get("type")
        if t == "MaybeStmt":
            with maybe_scope(stmt) as taken:
                body = compile_block(stmt["body"])
            return {"type": "Branch", "cond": taken, "then": body if taken else [], "elif": [], "else": []}
        if (len(stmt.get("chain", [])) == 1 and stmt["chain"][0]["type"] == "Use"
                and not stmt.get("write") and not stmt.get("write3d")):
            use = stmt["chain"][0]
            body = []

            def visit(item, name):
                if item.get("type") in ("MaybeStmt", "IfStmt") or item.get("write") or item.get("write3d"):
                    compiled = compile_stmt(item)
                    if compiled:
                        body.append(compiled)
                else:
                    push_diag("S005", use, f"part '{name}' continues a chain; use it in a chain")

            expand_part(use, visit)
            return {"type": "Branch", "cond": True, "then": body, "elif": [], "else": []}
        if t == "IfStmt":
            if_count[0] += 1
            if_key = f"if_{if_count[0]}"

            def resolve_condition(condition, k):
                if not draws.contains_random(condition):
                    return condition
                resolved = resolve_draw(
                    substitute(clone(condition)),
                    scoped(_join_key(if_key, f"cond{k}")),
                    scope_seed(),
                )
                return resolved if resolved is not None else {"type": "Boolean", "value": False}

            def in_branch(k, body):
                scope.append(f"{if_key}/b{k}")
                try:
                    return compile_block(body)
                finally:
                    scope.pop()

            report_reads_before_let(stmt["condition"])
            cond = eval_condition(resolve_condition(stmt["condition"], 0))
            then_branch = in_branch(0, stmt.get("then"))
            elif_ = []
            branch = 0
            for e in stmt.get("elif") or []:
                branch += 1
                report_reads_before_let(e["condition"])
                elif_.append({
                    "cond": eval_condition(resolve_condition(e["condition"], branch)),
                    "then": in_branch(branch, e.get("then")),
                })
            else_branch = in_branch(branch + 1, stmt.get("else"))
            return {"type": "Branch", "cond": cond, "then": then_branch, "elif": elif_, "else": else_branch}
        if t == "Break":
            return {"type": "Break"}
        if t == "Continue":
            return {"type": "Continue"}
        if t == "Return":
            node = {"type": "Return"}
            if stmt.get("value"):
                report_reads_before_let(stmt["value"])
                node["value"] = eval_expr(stmt["value"])
            return node
        return compile_chain_statement(stmt)

    # Statements compile in order. Each one sees the lets written before it,
    # and the latest assignment of a name wins. Lets that come after the
    # last statement are still declared, so their own checks run.
    statements = ast.get("plans") or []
    for index in range(len(statements)):
        declare_vars_before(index)
        compiled = compile_stmt(statements[index])
        if compiled:
            plans.append(compiled)
    declare_vars_before(float("inf"))
    settle_element_ids(plans)
    _drop_marks(plans)

    vars_ = ast.get("vars") or []
    search_namespaces = program_search_order or []

    result = {
        "plans": plans,
        "diagnostics": diagnostics_list,
        "render": render,
        "vars": vars_,
        "searchNamespaces": search_namespaces,
    }
    for name in ("seed", "gamut", "migration"):
        if name in ast:
            result[name] = ast[name]["value"]
    if ast.get("shaders"):
        result["shaders"] = ast["shaders"]["value"]
    if ast.get("parts"):
        result["parts"] = ast["parts"]
    if draws_values:
        result["draws"] = True
    if ast.get("trailingComments"):
        result["trailingComments"] = ast["trailingComments"]
    return result


def _js_string(value):
    """JS ``String(x)`` for the scalar shapes ``extract_identifier_name`` sees."""
    if value is None:
        return "null"
    if value is _UNDEF:
        return "undefined"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, float):
        if math.isnan(value):
            return "NaN"
        if math.isinf(value):
            return "-Infinity" if value < 0 else "Infinity"
        if value.is_integer():
            return str(int(value))
    if isinstance(value, (dict, list)):
        # JS String({...}) / String([...]) are not element-wise; a nested node
        # stringifies to the opaque object tag rather than its serialisation.
        return "[object Object]" if isinstance(value, dict) else ",".join(
            _js_string(v) for v in value
        )
    return str(value)


# The per-argument resolution loop is large; kept as a module-level helper that
# closes over the validator's helpers via explicit parameters so the main
# validate() body stays readable. It is a 1:1 translation of the reference
# ``for (let i = 0; i < specArgs.length; i++)`` block.


def _choice_values_for(def_):
    """Registered choice names for a parameter, in spec order.

    Read straight from the effect's own spec (registry JSON), so no choice
    list is hardcoded here.
    """
    choices = def_.get("choices") if isinstance(def_, dict) else None
    if not isinstance(choices, dict):
        return []
    # Category headers (``'Shapes:'``) are labels, not choices; ``choices()``
    # skips them the same way.
    return [
        name for name in choices
        if isinstance(name, str) and name and not name.endswith(":") and name.isidentifier()
    ]


def _choice_names_for(def_):
    """The registered choice names as a set, for same-name lookups."""
    return frozenset(_choice_values_for(def_))


def bind_arguments(node, def_, substitute):
    """Substitute a raw argument node, keeping same-named choices ahead of lets.

    A bare identifier that this parameter names as a choice is that choice,
    even when a ``let`` of the same name is in scope: the effect's own choice
    wins (``scroll(wrap: repeat)`` is the wrap choice, not a let). Only the
    argument's own node is protected -- names inside a larger expression
    (``repeat + 1``) still resolve as ordinary variables.
    """
    if node is _UNDEF:
        return _UNDEF
    protected = _choice_names_for(def_)
    if not protected:
        return substitute(node)
    return substitute(node, None, protected)


def _resolve_args(
    spec, spec_args, kw, call, original, op_name, args, arg_sources, seen,
    process_chain, push_diag, resolve_enum, substitute, get_starter_info, symbols,
    authored_inputs=None, *, call_seed, legacy_1x=False, bind_draw=None,
    compile_surface_value=None,
):
    i = 0
    n = len(spec_args)
    # Positional arguments fill the next slot that no keyword has claimed, but
    # only for a mixed call: a plain call keeps the reference index rule.
    positional_args = call.get("args") or []
    mixed = bool(call.get("_mixedArgs"))
    pos_cursor = 0
    while i < n:
        def_ = spec_args[i]
        if kw and kw.get(def_["name"], _UNDEF) is not _UNDEF:
            raw_node = kw[def_["name"]]
        else:
            if mixed:
                raw_node = positional_args[pos_cursor] if pos_cursor < len(positional_args) else _UNDEF
                if raw_node is not _UNDEF:
                    pos_cursor += 1
            else:
                raw_node = positional_args[i] if i < len(positional_args) else _UNDEF
        if (
            authored_inputs is not None
            and raw_node is not _UNDEF
            and def_.get("type") in ("surface", "volume", "geometry")
        ):
            authored_inputs.append(def_["name"])
        node = bind_arguments(raw_node, def_, substitute) if raw_node is not _UNDEF else _UNDEF
        if node is _UNDEF:
            node = None
        arg_key = def_["name"]
        if kw and kw.get(def_["name"], _UNDEF) is not _UNDEF:
            seen.add(def_["name"])
        if (
            isinstance(node, dict)
            and node.get("type") == "Chain"
            and any(
                not isinstance(entry, dict) or entry.get("type") != "Call"
                for entry in (node.get("chain") or [])
            )
        ):
            head = node["chain"][0] if node.get("chain") else call
            push_diag(
                "S001",
                head,
                "Chain for argument '%s' in %s() may contain only effect calls"
                % (def_["name"], call.get("name")),
            )
            args[arg_key] = None
            i += 1
            continue
        if bind_draw and node is not None:
            node = bind_draw(node, def_, raw_node)

        def_type = def_.get("type")
        if node and node.get("type") in ("Read", "Read3D") and "_id" in node:
            push_diag("S001", node["_id"], "_id: names a chain element, and a 'read()' or 'read3d()' passed as a value is not one")
        default = def_.get("default")

        # Positional Color spread into r/g/b (only when no kwargs).
        if (
            not kw
            and node
            and node.get("type") == "Color"
            and def_type != "color"
            and def_["name"] == "r"
            and i + 1 < n and spec_args[i + 1].get("name") == "g"
            and i + 2 < n and spec_args[i + 2].get("name") == "b"
        ):
            r, g, b = node["value"][0], node["value"][1], node["value"][2]
            args[arg_key] = r
            args[spec_args[i + 1]["name"]] = g
            args[spec_args[i + 2]["name"]] = b
            i += 3
            continue

        # Array literal -> numeric array (additive input form).
        if node and node.get("type") == "ArrayLiteral":
            value = _numeric_components(node["elements"], def_, call, push_diag, array=True)
            if value is None:
                if isinstance(default, list):
                    args[arg_key] = list(default)
                elif def_type in ("vec3", "vec4"):
                    args[arg_key] = [0, 0, 0] if def_type == "vec3" else [0, 0, 0, 1]
                else:
                    args[arg_key] = default
                i += 1
                continue
            args[arg_key] = value
            if arg_sources[0] is None:
                arg_sources[0] = {}
            arg_sources[0][arg_key] = "array"
            i += 1
            continue

        if def_type == "surface":
            _resolve_surface(
                def_, node, args, arg_key, call, original, push_diag, process_chain,
                get_starter_info, symbols, _call_to_surface, compile_surface_value,
            )
        elif def_type == "color":
            _resolve_color(def_, node, args, arg_key, call, push_diag)
        elif def_type == "vec2":
            _resolve_vec2(def_, node, args, arg_key, call, push_diag)
        elif def_type == "vec3":
            _resolve_vec3(def_, node, args, arg_key, call, push_diag, resolve_enum)
        elif def_type == "vec4":
            _resolve_vec4(def_, node, args, arg_key, call, push_diag)
        elif def_type == "boolean":
            _resolve_boolean(def_, node, args, arg_key, call, push_diag)
        elif def_type == "member":
            _resolve_member(def_, node, args, arg_key, call, push_diag, resolve_enum)
        elif def_type == "volume":
            _resolve_volume(def_, node, args, arg_key, push_diag)
        elif def_type == "geometry":
            _resolve_geometry(def_, node, args, arg_key, push_diag)
        elif def_type == "string":
            _resolve_string(def_, node, args, arg_key, op_name, original, push_diag)
        else:
            _resolve_numeric(spec, def_, node, args, arg_key, call, push_diag, resolve_enum,
                             call_seed=call_seed, legacy_1x=legacy_1x)
        i += 1


# --- per-type argument resolvers (translations of validator.js branches) ------

def _resolve_surface(
    def_, node, args, arg_key, call, original, push_diag, process_chain,
    get_starter_info, symbols, call_to_surface, compile_surface_value=None,
):
    default = def_.get("default")
    if node and node.get("type") == "String":
        push_diag("S001", node, "String literal not allowed for surface parameter '%s'" % def_["name"])
        args[arg_key] = _to_surface({"type": "Ident", "name": default}) if default else None
        return
    surf = None
    invalid_starter_chain = False
    starter = get_starter_info(node) if node else None
    if node and node.get("type") == "Read" and node.get("surface"):
        surf = _to_surface(node["surface"])
    inline_surface = surf or call_to_surface(node)
    if inline_surface:
        surf = inline_surface
    elif node and node.get("type") == "Chain":
        idx = (
            compile_surface_value(arg_key, node)
            if compile_surface_value is not None
            else process_chain(node["chain"], None, {"allowStarterless": True})
        )
        if idx is not None:
            surf = {"kind": "temp", "index": idx}
    elif node and node.get("type") == "Call":
        idx = (
            compile_surface_value(arg_key, node)
            if compile_surface_value is not None
            else process_chain([node], None, {"allowStarterless": True})
        )
        if idx is not None:
            surf = {"kind": "temp", "index": idx}
    elif starter:
        push_diag("S005", starter["call"])
        invalid_starter_chain = True
    else:
        surf = _to_surface(node)
    if not surf:
        if invalid_starter_chain:
            args[arg_key] = surf
            return
        if not default:
            if not node:
                push_diag("S001", call, "Missing required surface argument '%s' for %s()" % (def_["name"], call.get("name")))
            elif node.get("type") == "Ident" and node.get("name") not in symbols:
                push_diag("S003", node, "Undefined variable '%s' for '%s' in %s()" % (node.get("name"), def_["name"], call.get("name")))
            else:
                node_name = node.get("name") or (".".join(node["path"]) if node.get("path") else None) or node.get("value") or node.get("type") or "invalid"
                push_diag("S001", node, "Invalid surface reference '%s' for '%s' in %s()" % (node_name, def_["name"], call.get("name")))
        if default:
            surf = _to_surface({"type": "Ident", "name": default}) or {"kind": "pipeline", "name": default}
    args[arg_key] = surf


def _resolve_color(def_, node, args, arg_key, call, push_diag):
    default = def_.get("default")
    if node and node.get("type") == "String":
        push_diag("S001", node, "String literal not allowed for color parameter '%s'" % def_["name"])
        args[arg_key] = default
        return
    if (
        node and node.get("type") == "Call" and not node.get("kwargs")
        and (node.get("name"), len(node.get("args") or [])) in (("vec3", 3), ("vec4", 4))
    ):
        value = _numeric_components(node["args"], def_, call, push_diag)
        if value is None:
            value = list(default) if isinstance(default, list) else default
    elif node and node.get("type") == "Color":
        value = node.get("hex") if node.get("hex") else node.get("value")
    else:
        if node and node.get("type") == "Ident" and node.get("name") not in _STATE_VALUES:
            push_diag("S003", node)
        elif node and node.get("type"):
            push_diag("S002", node, "Argument out of range for '%s' in %s()" % (def_["name"], call.get("name")))
        value = default
    args[arg_key] = value


def _numeric_components(elements, def_, call, push_diag, *, array=False):
    """Non-numeric components become zero. A non-finite number invalidates the value."""
    value = []
    context = "'%s' in %s()" % (def_["name"], call.get("name"))
    for arg in elements:
        if arg.get("type") == "Number":
            raw = arg["value"]
            if _is_number(raw) and math.isfinite(raw):
                value.append(raw)
            else:
                push_diag("S002", arg, f"Argument out of range for {context} "
                          f"(got {_js_string(raw)}, requires a finite number)")
        else:
            reason = "Array element must be a number" if array else "Argument out of range"
            push_diag("S002", arg, f"{reason} for {context}")
            value.append(0)
    return value if len(value) == len(elements) else None


def _resolve_vec2(def_, node, args, arg_key, call, push_diag):
    default = def_.get("default")
    if node and node.get("type") == "String":
        push_diag("S001", node, "String literal not allowed for vec2 parameter '%s'" % def_["name"])
        args[arg_key] = list(default) if default else [0, 0]
        return
    if node and node.get("type") == "Call" and node.get("name") == "vec2" and node.get("args") and len(node["args"]) == 2:
        value = _numeric_components(node["args"], def_, call, push_diag)
        args[arg_key] = value if value is not None else (list(default) if default else [0, 0])
    else:
        if node and node.get("type") == "Ident" and node.get("name") not in _STATE_VALUES:
            push_diag("S003", node)
        elif node and node.get("type"):
            push_diag("S002", node, "Argument out of range for '%s' in %s()" % (def_["name"], call.get("name")))
        args[arg_key] = list(default) if default else [0, 0]


def _resolve_vec3(def_, node, args, arg_key, call, push_diag, resolve_enum):
    default = def_.get("default")
    if node and node.get("type") == "String":
        push_diag("S001", node, "String literal not allowed for vec3 parameter '%s'" % def_["name"])
        args[arg_key] = list(default) if default else [0, 0, 0]
        return
    if node and node.get("type") == "Call" and node.get("name") == "vec3" and node.get("args") and len(node["args"]) == 3:
        value = []
        for arg in node["args"]:
            if arg.get("type") == "Number":
                raw = arg["value"]
                # A nonfinite component captured through a let reaches here as a
                # Number whose value is None (see the f32 finite guard in
                # validate's clone()). Treat it as an invalid numeric component:
                # report S002 and leave it out so the value falls back to the
                # parameter default, exactly as the pinned reference does.
                if _is_number(raw) and math.isfinite(raw):
                    value.append(raw)
                else:
                    push_diag("S002", arg, "Argument out of range for '%s' in %s() (got %s, requires a finite number)"
                              % (def_["name"], call.get("name"), _js_string(raw)))
            elif arg.get("type") in _AUTOMATION_FIELDS:
                value.append(_compile_automation_descriptor(arg, resolve_enum, push_diag))
            else:
                push_diag("S002", arg, "Argument out of range for '%s' in %s()" % (def_["name"], call.get("name")))
                value.append(0)
        if len(value) != 3:
            value = list(default) if default else [0, 0, 0]
    elif node and node.get("type") == "Color":
        value = node["value"][0:3]
    else:
        if node and node.get("type") and node.get("type") != "Ident":
            push_diag("S002", node, "Argument out of range for '%s' in %s()" % (def_["name"], call.get("name")))
        value = list(default) if default else [0, 0, 0]
    args[arg_key] = value


def _resolve_vec4(def_, node, args, arg_key, call, push_diag):
    default = def_.get("default")
    if node and node.get("type") == "String":
        push_diag("S001", node, "String literal not allowed for vec4 parameter '%s'" % def_["name"])
        args[arg_key] = list(default) if default else [0, 0, 0, 1]
        return
    if node and node.get("type") == "Call" and node.get("name") == "vec4" and node.get("args") and len(node["args"]) == 4:
        value = []
        for arg in node["args"]:
            if arg.get("type") == "Number":
                value.append(arg["value"])
            else:
                push_diag("S002", arg, "Argument out of range for '%s' in %s()" % (def_["name"], call.get("name")))
                value.append(0)
    elif node and node.get("type") == "Color":
        value = list(node["value"])
    else:
        if node and node.get("type") and node.get("type") != "Ident":
            push_diag("S002", node, "Argument out of range for '%s' in %s()" % (def_["name"], call.get("name")))
        value = list(default) if default else [0, 0, 0, 1]
    args[arg_key] = value


def _resolve_boolean(def_, node, args, arg_key, call, push_diag):
    default = def_.get("default")
    if node and node.get("type") == "String":
        push_diag("S001", node, "String literal not allowed for boolean parameter '%s'" % def_["name"])
        args[arg_key] = bool(default) if default is not None else False
        return
    if node and node.get("type") == "Boolean":
        value = bool(node.get("value"))
    elif node and node.get("type") == "Number":
        value = node["value"] != 0
    elif node and node.get("type") == "Func":
        value = {"fn": {"_func_src": node.get("src")}}
    elif node and node.get("type") == "Ident" and node.get("name") in _STATE_VALUES:
        value = {"fn": {"_state": node["name"]}}
    else:
        if node and node.get("type") == "Ident" and node.get("name") not in _STATE_VALUES:
            push_diag("S003", node)
        elif node and node.get("type") and node.get("type") != "Ident":
            push_diag("S002", node, "Argument out of range for '%s' in %s()" % (def_["name"], call.get("name")))
        value = bool(default) if default is not None else False
    args[arg_key] = value


def _resolve_member(def_, node, args, arg_key, call, push_diag, resolve_enum):
    default = def_.get("default")
    if node and node.get("type") == "String":
        push_diag("S001", node, "String literal not allowed for member/enum parameter '%s'" % def_["name"])
        args[arg_key] = default
        return
    prefix = normalize_member_path(def_.get("enumPath") or def_.get("enum"))
    path = None
    if node and node.get("type") == "Member":
        path = normalize_member_path(node.get("path"))
    elif node and node.get("type") in ("Number", "Boolean"):
        args[arg_key] = (1 if node["value"] else 0) if node.get("type") == "Boolean" else node["value"]
        return
    elif (node and node.get("type") == "Ident" and node.get("name") in _STATE_VALUES
            and not _is_own_choice(def_, node["name"], resolve_enum)):
        args[arg_key] = {"fn": {"_state": node["name"]}}
        return
    elif node and node.get("type") == "Ident":
        path = [node["name"]]
    if not path:
        path = normalize_member_path(default)
    resolved = resolve_enum(path) if path else _UNDEF
    resolved = _coerce_enum_scalar(resolved)
    if not _is_number(resolved):
        path = apply_enum_prefix(path or [], prefix)
        if prefix and path and not path_starts_with(path, prefix):
            push_diag("S001", node or call, "Invalid enum value for '%s': expected path starting with '%s'" % (def_["name"], ".".join(prefix)))
            path = list(prefix)
        resolved = resolve_enum(path) if path else _UNDEF
        resolved = _coerce_enum_scalar(resolved)
    if not _is_number(resolved):
        fallback = normalize_member_path(default)
        fallback_value = resolve_enum(fallback) if fallback else _UNDEF
        fallback_value = _coerce_enum_scalar(fallback_value)
        if _is_number(fallback_value):
            resolved = fallback_value
        else:
            resolved = 0
    args[arg_key] = resolved
    if node and node.get("type") == "Member" and path:
        node["path"] = list(path)


def _is_own_choice(def_, name, resolve_enum):
    """A bare name the parameter defines itself, as an inline choice or a
    member of its enum, means that value even where it shadows a state value
    such as ``seed`` or ``a`` (upstream 29e76468). The unparser writes choices
    by bare name, so ``geometry: seed`` and ``channel: a`` must read back as
    written."""
    choices = def_.get("choices")
    if isinstance(choices, dict) and _is_number(choices.get(name)):
        return True
    enum_path = def_.get("enumPath") or def_.get("enum")
    if not enum_path:
        return False
    resolved = resolve_enum(apply_enum_prefix([name], normalize_member_path(enum_path)))
    return _is_number(resolved)


def _coerce_enum_scalar(resolved):
    if isinstance(resolved, dict) and resolved.get("type") == "Number":
        return resolved.get("value")
    if isinstance(resolved, dict) and resolved.get("type") == "Boolean":
        return 1 if resolved.get("value") else 0
    return resolved


def _resolve_volume(def_, node, args, arg_key, push_diag):
    default = def_.get("default")
    if node and node.get("type") == "String":
        push_diag("S001", node, "String literal not allowed for volume parameter '%s'" % def_["name"])
        args[arg_key] = {"kind": "vol", "name": default} if default else None
        return
    value = None
    if node and node.get("type") == "Read3D" and node.get("tex3d") and not node.get("geo"):
        vol_name = node["tex3d"]["name"]
        if _VOL_RE.match(vol_name):
            value = {"kind": "vol", "name": vol_name}
        else:
            push_diag("S001", node, "Invalid volume reference '%s' in read3d() for '%s' - expected vol0-vol7" % (vol_name, def_["name"]))
            value = {"kind": "vol", "name": default} if default else None
    elif node and node.get("type") == "VolRef":
        value = {"kind": "vol", "name": node["name"]}
    elif node and node.get("type") == "Ident":
        if node["name"] == "none":
            value = {"kind": "vol", "name": "none"}
        elif _VOL_RE.match(node["name"]):
            value = {"kind": "vol", "name": node["name"]}
        else:
            push_diag("S001", node, "Invalid volume reference '%s' for '%s' - expected vol0-vol7 or none" % (node["name"], def_["name"]))
            value = {"kind": "vol", "name": default} if default else None
    elif not node and default:
        value = {"kind": "vol", "name": default}
    args[arg_key] = value


def _resolve_geometry(def_, node, args, arg_key, push_diag):
    default = def_.get("default")
    if node and node.get("type") == "String":
        push_diag("S001", node, "String literal not allowed for geometry parameter '%s'" % def_["name"])
        args[arg_key] = {"kind": "geo", "name": default} if default else None
        return
    value = None
    if node and node.get("type") == "Read3D" and node.get("tex3d") and not node.get("geo"):
        geo_name = node["tex3d"]["name"]
        if _GEO_RE.match(geo_name):
            value = {"kind": "geo", "name": geo_name}
        else:
            push_diag("S001", node, "Invalid geometry reference '%s' in read3d() for '%s' - expected geo0-geo7" % (geo_name, def_["name"]))
            value = {"kind": "geo", "name": default} if default else None
    elif node and node.get("type") == "GeoRef":
        value = {"kind": "geo", "name": node["name"]}
    elif node and node.get("type") == "Ident":
        if node["name"] == "none":
            value = {"kind": "geo", "name": "none"}
        elif _GEO_RE.match(node["name"]):
            value = {"kind": "geo", "name": node["name"]}
        else:
            push_diag("S001", node, "Invalid geometry reference '%s' for '%s' - expected geo0-geo7 or none" % (node["name"], def_["name"]))
            value = {"kind": "geo", "name": default} if default else None
    elif not node and default:
        value = {"kind": "geo", "name": default}
    args[arg_key] = value


def _resolve_string(def_, node, args, arg_key, op_name, original, push_diag):
    default = def_.get("default")
    func_name = op_name.split(".")[-1] if "." in op_name else op_name
    allowlist_key = "%s.%s" % (func_name, def_["name"])
    if allowlist_key not in _ALLOWED_STRING_PARAMS:
        push_diag(
            "S001",
            node or original,
            "String parameter '%s' on effect '%s' is NOT in the allowed string params list. "
            "String params are strictly controlled - use enums or choices instead." % (def_["name"], func_name),
        )
        args[arg_key] = default
        return
    if node and node.get("type") == "String":
        value = node["value"]
    elif node and node.get("type") == "Ident" and def_.get("choices"):
        choices = def_["choices"]
        if node["name"] in choices:
            value = choices[node["name"]]
        else:
            push_diag("S001", node, "Invalid choice '%s' for string parameter '%s'" % (node["name"], def_["name"]))
            value = default
    elif node:
        push_diag("S001", node, "String parameter '%s' requires a quoted string literal, got %s" % (def_["name"], node.get("type")))
        value = default
    else:
        value = default
    args[arg_key] = value


def _positioned(node):
    """A copy of an identifier node carrying the public ``loc`` its private
    position holds.

    The parser keeps identifier coordinates out of the AST, so a diagnostic
    about the name itself has to materialize them, as the read-before-let
    S003 does. The copy keeps the caller's node -- and the raw kwargs the plan
    records verbatim -- free of position data; callers pass the original as
    ``source`` to ``push_diag`` so its read-before-let identity check holds.
    """
    if not isinstance(node, dict) or node.get("loc"):
        return node
    position = getattr(node, "position", None)
    if not position:
        return node
    positioned = dict(node)
    positioned["loc"] = {"line": position["line"], "column": position["column"]}
    return positioned


def _resolve_numeric(spec, def_, node, args, arg_key, call, push_diag, resolve_enum, *,
                     call_seed, legacy_1x=False):
    default = def_.get("default")
    if node and node.get("type") == "String":
        push_diag("S001", node, "String literal not allowed for numeric parameter '%s' - strings are only valid for type: \"string\" parameters" % def_["name"])
        args[arg_key] = default
        return
    value = _UNDEF
    if node and node.get("type") in ("Number", "Boolean"):
        raw = (1 if node["value"] else 0) if node.get("type") == "Boolean" else node["value"]
        if not legacy_1x and def_.get("type") == "int":
            ok, coerced, was_clamped = coerce_discrete_int(raw, def_.get("min"), def_.get("max"))
            if not ok:
                detail = (
                    f"must round to an exact integer within |value| < {DISCRETE_INT_LIMIT}"
                    if _is_number(raw) and math.isfinite(raw) else "requires a finite number"
                )
                push_diag("S016", node, f"Integer parameter '{def_['name']}' in {call.get('name')}() "
                          f"{detail} (got {_js_string(raw)})")
                args[arg_key] = default
                return
            else:
                if was_clamped:
                    rounded = round_discrete_canonical(raw)
                    push_diag(
                        "S002",
                        node,
                        "Argument out of range for '%s' in %s() (got %s, clamped to %s)"
                        % (def_["name"], call.get("name"), _js_string(rounded), _js_string(coerced)),
                    )
                value = coerced
        elif not legacy_1x and (not _is_number(raw) or not math.isfinite(raw)):
            push_diag("S002", node, "Argument out of range for '%s' in %s() (got %s, requires a finite number)"
                      % (def_["name"], call.get("name"), _js_string(raw)))
            value = default
        else:
            clamped = clamp(raw, def_.get("min"), def_.get("max"))
            if clamped != raw:
                push_diag("S002", node, "Argument out of range for '%s' in %s() (got %s, clamped to %s)" % (def_["name"], call.get("name"), _js_string(raw), _js_string(clamped)))
            value = clamped
        if node.get("_varRef"):
            value = {"_varRef": node["_varRef"], "value": value}
    elif node and node.get("type") == "Func":
        value = {"fn": {"_func_src": node.get("src")}, "min": def_.get("min"), "max": def_.get("max")}
        if not legacy_1x and def_.get("type") == "int":
            value["fn"]["_call_seed"] = call_seed
    elif node and node.get("type") in _AUTOMATION_FIELDS:
        value = _compile_automation_descriptor(node, resolve_enum, push_diag)
    elif node and node.get("type") == "Member":
        cur = resolve_enum(node["path"])
        if _is_number(cur):
            value = clamp(cur, def_.get("min"), def_.get("max"))
            if value != cur:
                push_diag("S002", node, "Argument out of range for '%s' in %s() (got %s, clamped to %s)" % (def_["name"], call.get("name"), _js_string(cur), _js_string(value)))
        elif isinstance(cur, bool):
            num = 1 if cur else 0
            value = clamp(num, def_.get("min"), def_.get("max"))
            if value != num:
                push_diag("S002", node, "Argument out of range for '%s' in %s() (got %s, clamped to %s)" % (def_["name"], call.get("name"), _js_string(num), _js_string(value)))
        else:
            push_diag("S001", node, "Cannot resolve enum value for '%s': '%s'" % (def_["name"], (".".join(node["path"]) if node.get("path") else (node.get("name") or "unknown"))))
            value = default
    elif (node and node.get("type") == "Ident" and node.get("name") in _STATE_VALUES
            and not _is_own_choice(def_, node["name"], resolve_enum)):
        value = {"fn": {"_state": node["name"]}, "min": def_.get("min"), "max": def_.get("max")}
        if not legacy_1x and def_.get("type") == "int" and node["name"] == "seed":
            value["fn"]["_call_seed"] = call_seed
    elif node and node.get("type") == "Ident" and def_.get("enum"):
        prefix = normalize_member_path(def_["enum"])
        path = (list(prefix) + [node["name"]]) if prefix else [node["name"]]
        resolved = resolve_enum(path)
        if _is_number(resolved):
            value = clamp(resolved, def_.get("min"), def_.get("max"))
        elif isinstance(resolved, dict) and resolved.get("type") == "Number":
            value = clamp(resolved["value"], def_.get("min"), def_.get("max"))
        elif isinstance(def_.get("choices"), dict) and def_["choices"]:
            # An unbound name is still S003, but the pinned pre.27 message
            # names the value, the parameter and its registered choices.
            # Checked before the plain S003 so the bare diagnostic below is
            # only used for enum-valued parameters with no choice list.
            push_diag(
                "S003",
                _positioned(node),
                "Unknown value '%s' for '%s'. Valid values: %s"
                % (node["name"], def_["name"], ", ".join(_choice_values_for(def_))),
                source=node,
            )
            value = default
        else:
            push_diag("S003", node)
            value = default
    elif node and node.get("type") == "Ident" and def_.get("choices"):
        choices = def_["choices"]
        choice_val = choices.get(node["name"])
        if _is_number(choice_val):
            value = clamp(choice_val, def_.get("min"), def_.get("max"))
        else:
            # An unknown choice name keeps S003 and names the value, the
            # parameter and the registered choices (engine pre.27 message).
            push_diag(
                "S003",
                _positioned(node),
                "Unknown value '%s' for '%s'. Valid values: %s"
                % (node["name"], def_["name"], ", ".join(_choice_values_for(def_))),
                source=node,
            )
            value = default
    else:
        if node and node.get("type") == "Ident" and node.get("name") not in _STATE_VALUES:
            push_diag("S003", node)
        elif node and node.get("type") and node.get("type") != "Ident":
            push_diag("S002", node, "Argument out of range for '%s' in %s()" % (def_["name"], call.get("name")))
        if def_.get("defaultFrom"):
            ref = next((d for d in (spec.get("args") or []) if d.get("name") == def_["defaultFrom"]), None)
            ref_key = ref["name"] if ref else def_["defaultFrom"]
            if ref_key in args:
                value = args[ref_key]
            else:
                value = default
        else:
            value = default
    args[arg_key] = None if value is _UNDEF else value


def _clamp01(v):
    if isinstance(v, float) and math.isnan(v):
        return v
    return max(0, min(1, v))


def _resolve_automation_enum(
    node, enum_name, fallback, valid_values, descriptor_name, field_name,
    resolve_enum, push_diag,
):
    resolved = _UNDEF
    if node and node.get("type") == "Member":
        resolved = resolve_enum(node.get("path"))
    elif node and node.get("type") == "Ident":
        resolved = resolve_enum([enum_name, node.get("name")])
    elif node and node.get("type") in ("Number", "Boolean"):
        # A Boolean has no enum meaning, but it is still the offending value;
        # carry it through so the diagnostic spells it (`got false`, not
        # `got undefined`) instead of claiming it was unresolved.
        resolved = node.get("value")
    if isinstance(resolved, dict) and resolved.get("type") == "Number":
        resolved = resolved.get("value")
    if (
        _is_number(resolved)
        and math.isfinite(resolved)
        and float(resolved).is_integer()
        and resolved in valid_values
    ):
        # Canonicalise to the enum's integer: `-0` selects a band in JS (and
        # JSON.stringify(-0) is "0"), so keeping -0.0 would serialise as "-0.0"
        # and break plan parity with the reference.
        return int(resolved)

    if node and node.get("type") == "String":
        push_diag(
            "S001", node,
            "String literal not allowed for %s() %s" % (descriptor_name, field_name),
        )
    else:
        if descriptor_name == "audio" and field_name == "band":
            message = "audio() band must resolve to an integer from 0 to 4 (got %s)" % (
                _js_string(resolved)
            )
        else:
            message = "%s() %s must resolve to a supported enum value" % (
                descriptor_name, field_name
            )
        push_diag("S002", node, message)
    return fallback


def _resolve_automation_string(
    node, descriptor_name, field_name, push_diag,
):
    if node is None:
        return _UNDEF
    allowlist_key = "%s.%s" % (descriptor_name, field_name)
    if allowlist_key not in _ALLOWED_STRING_PARAMS:
        push_diag(
            "S001", node,
            "String parameter '%s' is not allowlisted" % allowlist_key,
        )
        return _UNDEF
    if node.get("type") != "String":
        push_diag(
            "S001", node,
            "%s() %s requires a quoted string" % (descriptor_name, field_name),
        )
        return _UNDEF
    if len(node.get("value", "")) == 0:
        push_diag(
            "S001", node,
            "%s() %s must not be empty" % (descriptor_name, field_name),
        )
        return _UNDEF
    return decode_json_string_literal_content(node["value"])


def _resolve_automation_number(
    node, descriptor_name, field_name, fallback, resolve_enum, push_diag,
    *, allow_boolean=False, allow_automation=False, allow_member=True,
    clamp01=False, integer=False, minimum=None, maximum=None, depth=0,
    invalid_flag=None,
):
    def reject(code, message):
        if invalid_flag is not None:
            invalid_flag[0] = True
        push_diag(code, node, message)
        return fallback

    if node is None:
        return fallback
    node_type = node.get("type")
    if node_type == "Number":
        value = node.get("value")
    elif allow_boolean and node_type == "Boolean":
        value = 1 if node.get("value") else 0
    elif allow_member and node_type == "Member":
        value = resolve_enum(node.get("path"))
        if isinstance(value, dict) and value.get("type") == "Number":
            value = value.get("value")
    elif allow_automation and node_type in _AUTOMATION_FIELDS:
        value = _compile_automation_descriptor(
            node, resolve_enum, push_diag, depth=depth + 1
        )
        if isinstance(value, dict) and value.get("_invalid") and invalid_flag is not None:
            invalid_flag[0] = True
        return value
    elif node_type == "String":
        return reject(
            "S001",
            "String literal not allowed for %s() %s" % (descriptor_name, field_name),
        )
    elif node_type == "Ident":
        return reject(
            "S003",
            "Undefined automation source '%s' for %s() %s"
            % (node.get("name"), descriptor_name, field_name),
        )
    else:
        suffix = " or automation source" if allow_automation else ""
        return reject(
            "S002",
            "%s() %s must be a number%s" % (descriptor_name, field_name, suffix),
        )

    if not _is_number(value) or not math.isfinite(value):
        return reject(
            "S002",
            "%s() %s must resolve to a finite number" % (descriptor_name, field_name),
        )
    if integer and not float(value).is_integer():
        return reject(
            "S002", "%s() %s must be an integer" % (descriptor_name, field_name)
        )
    if minimum is not None and value < minimum:
        return reject(
            "S002",
            "%s() %s must be at least %s (got %s)"
            % (descriptor_name, field_name, minimum, value),
        )
    if maximum is not None and value > maximum:
        return reject(
            "S002",
            "%s() %s must be at most %s (got %s)"
            % (descriptor_name, field_name, maximum, value),
        )
    return _clamp01(value) if clamp01 else value


def _compile_automation_descriptor(node, resolve_enum, push_diag, depth=0):
    if depth > _MAX_AUTOMATION_DEPTH:
        push_diag(
            "S001", node,
            "Automation nesting exceeds the maximum depth of %d"
            % _MAX_AUTOMATION_DEPTH,
        )
        return 0

    node_type = node.get("type")
    if node_type == "Oscillator":
        value = {
            "type": "Oscillator",
            "oscType": _resolve_automation_enum(
                node.get("oscType"), "oscKind", 0, set(range(7)), "osc", "type",
                resolve_enum, push_diag,
            ),
            # osc() bounds are clamped to [0,1] exactly like the engine does.
            "min": _resolve_automation_number(
                node.get("min"), "osc", "min", 0, resolve_enum, push_diag,
                allow_boolean=True, allow_automation=True, clamp01=True, depth=depth,
            ),
            "max": _resolve_automation_number(
                node.get("max"), "osc", "max", 1, resolve_enum, push_diag,
                allow_boolean=True, allow_automation=True, clamp01=True, depth=depth,
            ),
            "speed": _resolve_automation_number(
                node.get("speed"), "osc", "speed", 1, resolve_enum, push_diag,
                allow_boolean=True, allow_automation=True, depth=depth,
            ),
            "offset": _resolve_automation_number(
                node.get("offset"), "osc", "offset", 0, resolve_enum, push_diag,
                allow_boolean=True, allow_automation=True, depth=depth,
            ),
            "seed": _resolve_automation_number(
                node.get("seed"), "osc", "seed", 1, resolve_enum, push_diag,
                allow_boolean=True, allow_automation=True, depth=depth,
            ),
            "_ast": node,
        }
    elif node_type == "Midi":
        mode = _resolve_automation_enum(
            node.get("mode"), "midiMode", 4, set(range(11)), "midi", "mode",
            resolve_enum, push_diag,
        )
        has_zone = node.get("zone") is not None
        zone = _resolve_automation_enum(
            node.get("zone"), "midiZone", _UNDEF, {0, 1}, "midi", "zone",
            resolve_enum, push_diag,
        ) if has_zone else _UNDEF
        selection_invalid = [has_zone and zone is _UNDEF]
        members = _UNDEF
        if node.get("members") is not None:
            members = _resolve_automation_number(
                node["members"], "midi", "members", _UNDEF, resolve_enum, push_diag,
                integer=True, minimum=1, maximum=15, allow_member=False,
                invalid_flag=selection_invalid, depth=depth,
            )
            if not has_zone:
                selection_invalid[0] = True
        if has_zone and node.get("channel") is not None:
            selection_invalid[0] = True
        channel_invalid = [False]
        channel = _UNDEF if has_zone else _resolve_automation_number(
            node.get("channel"), "midi", "channel", 1, resolve_enum, push_diag,
            integer=True, minimum=1, maximum=16, allow_member=False,
            invalid_flag=channel_invalid, depth=depth,
        )
        cc_invalid = [False]
        cc = _UNDEF
        if node.get("cc") is not None or mode in (5, 6):
            cc = _resolve_automation_number(
                node.get("cc"), "midi", "cc", 1, resolve_enum, push_diag,
                integer=True, minimum=0, maximum=31 if mode == 6 else 127,
                allow_member=False, invalid_flag=cc_invalid, depth=depth,
            )
        nrpn = _UNDEF
        if node.get("nrpn") is not None or mode == 7:
            if node.get("nrpn") is None:
                push_diag("S002", node, "midi() nrpn mode requires a parameter number")
                selection_invalid[0] = True
            nrpn = _resolve_automation_number(
                node.get("nrpn"), "midi", "nrpn", _UNDEF, resolve_enum, push_diag,
                integer=True, minimum=0, maximum=16382, allow_member=False,
                invalid_flag=selection_invalid, depth=depth,
            )
        value = {
            "type": "Midi",
            "mode": mode,
            "min": _resolve_automation_number(
                node.get("min"), "midi", "min", 0, resolve_enum, push_diag,
                allow_boolean=True, allow_automation=True, clamp01=True, depth=depth,
            ),
            "max": _resolve_automation_number(
                node.get("max"), "midi", "max", 1, resolve_enum, push_diag,
                allow_boolean=True, allow_automation=True, clamp01=True, depth=depth,
            ),
            "sensitivity": _resolve_automation_number(
                node.get("sensitivity"), "midi", "sensitivity", 1,
                resolve_enum, push_diag, allow_boolean=True, allow_automation=True,
                depth=depth,
            ),
            "_ast": node,
        }
        for field_name, field_value in (("channel", channel), ("cc", cc),
                                        ("nrpn", nrpn), ("zone", zone),
                                        ("members", members)):
            if field_value is not _UNDEF:
                value[field_name] = field_value
        if selection_invalid[0] or channel_invalid[0] or cc_invalid[0]:
            value["_invalid"] = True
        for field_name in ("name", "id"):
            string_value = _resolve_automation_string(
                node.get(field_name), "midi", field_name, push_diag
            )
            if string_value is not _UNDEF:
                value[field_name] = string_value
    elif node_type == "Audio":
        min_invalid = [False]
        max_invalid = [False]
        channel_invalid = [False]
        band = _resolve_automation_enum(
            node.get("band"), "audioBand", _UNDEF, set(range(5)), "audio", "band",
            resolve_enum, push_diag,
        )
        minimum_value = _resolve_automation_number(
            node.get("min"), "audio", "min", 0, resolve_enum, push_diag,
            allow_automation=True, allow_member=False, clamp01=True, depth=depth,
            invalid_flag=min_invalid,
        )
        maximum_value = _resolve_automation_number(
            node.get("max"), "audio", "max", 1, resolve_enum, push_diag,
            allow_automation=True, allow_member=False, clamp01=True, depth=depth,
            invalid_flag=max_invalid,
        )
        channel = _UNDEF
        channel_node = node.get("channel")
        if channel_node is not None:
            channel_value = channel_node.get("value")
            if (
                channel_node.get("type") == "Number"
                and _is_number(channel_value)
                and math.isfinite(channel_value)
                and float(channel_value).is_integer()
                and channel_value >= 1
                and channel_value <= 32
            ):
                channel = channel_value
            else:
                channel_invalid[0] = True
                if channel_node.get("type") == "String":
                    push_diag(
                        "S001", channel_node,
                        "String literal not allowed for audio() channel",
                    )
                else:
                    got = channel_node.get(
                        "value", channel_node.get("name", channel_node.get("type"))
                    )
                    push_diag(
                        "S002", channel_node,
                        "audio() channel must be a positive integer from 1 to 32 (got %s)" % _js_string(got),
                    )
        name = _resolve_automation_string(node.get("name"), "audio", "name", push_diag)
        identity = _resolve_automation_string(node.get("id"), "audio", "id", push_diag)
        valid_name = node.get("name") is None or name is not _UNDEF
        valid_id = node.get("id") is None or identity is not _UNDEF
        value = {
            "type": "Audio",
            "min": minimum_value,
            "max": maximum_value,
            "_invalid": (
                band is _UNDEF or min_invalid[0] or max_invalid[0]
                or channel_invalid[0] or not valid_name or not valid_id
            ),
            "_ast": node,
        }
        if band is not _UNDEF:
            value["band"] = band
        if channel is not _UNDEF:
            value["channel"] = channel
        if name is not _UNDEF:
            value["name"] = name
        if identity is not _UNDEF:
            value["id"] = identity
    else:
        return 0

    if node.get("_varRef"):
        value["_varRef"] = node["_varRef"]
    return value
