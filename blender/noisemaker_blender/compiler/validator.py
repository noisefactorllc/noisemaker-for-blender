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
            return node.get("name")
        if _js_truthy(node.get("value")):
            return _js_string(node.get("value"))
        return "[%s]" % (node.get("type") or "unknown")

    def push_diag(code, node, message=_UNDEF):
        # Identifier nodes that already have their S003 for a read before the
        # let get no other diagnostic (upstream's readsBeforeLet WeakSet).
        if isinstance(node, dict) and id(node) in reads_before_let:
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
    draws_values = "seed" in ast
    inherit_seed = draws_values
    scope = []
    use_path = []
    part_stack = []
    parts = {}
    for declaration in ast.get("parts", []):
        name = declaration["name"]
        if name in parts:
            push_diag("S012", declaration, f"part '{name}' is declared twice")
        else:
            parts[name] = declaration

    def scoped(key):
        return "/".join([*scope, key])

    occurrence_counts = {}
    let_counts = {}
    id_records = {}
    let_id_uses = set()
    claimed = set()
    given = set()

    def literal_id(node):
        if (node and node.get("type") == "String" and "_varRef" not in node
                and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9_]*", node.get("value") or "")):
            return node["value"]
        return None

    def register_id(step, node):
        if node is None:
            return
        identifier = literal_id(node)
        if not identifier:
            push_diag("S001", node, "_id: takes a string literal of letters, digits and '_' that starts with a letter")
            return
        step["args"]["_id"] = identifier
        scope = "/".join(use_path)
        if scope:
            step["idScope"] = scope
        id_records.setdefault((scope, identifier), []).append((step, node))

    def authored_ids(value):
        if isinstance(value, dict):
            identifier = literal_id(value.get("_id") or (value.get("kwargs") or {}).get("_id"))
            if identifier:
                yield identifier
            for item in value.values():
                yield from authored_ids(item)
        elif isinstance(value, list):
            for item in value:
                yield from authored_ids(item)

    reserved = set(authored_ids(ast.get("plans")))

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

    def let_key(name, kind):
        k = (name, kind)
        count = let_counts[k] = let_counts.get(k, 0) + 1
        return f"let:{name}" + (f"#{count}" if count > 1 else "")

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

    def resolve_draw(value, key, seed):
        nonlocal draws_values
        draws_values = True
        try:
            return draws.resolve(value, seed, key, symbols, choices, _AUTOMATION_FIELDS)
        except draws.DrawError as error:
            push_diag(error.code, error.node, str(error))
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
                if "_letKey" in val:
                    merged["_letKey"] = val["_letKey"]
                    merged["_letOccurrence"] = val["_letOccurrence"]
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

    reported_automation_cycles = set()
    reads_before_let = set()

    def substitute(node, resolving=None):
        if resolving is None:
            resolving = []
        if not node:
            return node
        if not isinstance(node, dict):
            return node
        t = node.get("type")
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
        if t in _AUTOMATION_FIELDS:
            mapped = dict(node)
            for field in _AUTOMATION_FIELDS[t]:
                if field in node:
                    mapped[field] = substitute(node[field], resolving)
            return mapped
        if t == "Chain":
            mapped = []
            for c in node["chain"]:
                mapped_args = [substitute(a, resolving) for a in (c.get("args") or [])]
                mapped_call = {"type": "Call", "name": c.get("name"), "args": mapped_args}
                if c.get("loc") is not None:
                    mapped_call["loc"] = c["loc"]
                if c.get("kwargs"):
                    kw = {}
                    for k, v in c["kwargs"].items():
                        kw[k] = substitute(v, resolving)
                    mapped_call["kwargs"] = kw
                mapped.append(resolve_call(mapped_call))
            return {"type": "Chain", "chain": mapped}
        if t == "Call":
            mapped_args = [substitute(a, resolving) for a in (node.get("args") or [])]
            mapped_call = {"type": "Call", "name": node.get("name"), "args": mapped_args}
            if node.get("loc") is not None:
                mapped_call["loc"] = node["loc"]
            if node.get("kwargs"):
                kw = {}
                for k, v in node["kwargs"].items():
                    kw[k] = substitute(v, resolving)
                mapped_call["kwargs"] = kw
            return resolve_call(mapped_call)
        return node

    # --- variable declarations ------------------------------------------------
    # Top-level lets are declared in statement order (see the plan loop).
    # `pending_lets` holds the names of the lets that come after the current
    # statement (upstream 9cc041d0).
    top_level_vars = ast.get("vars") if isinstance(ast.get("vars"), list) else []
    next_var = [0]
    pending_lets = [set()]

    def declare_var(v):
        expr = substitute(clone(v.get("expr")), [v["name"]])
        if draws.contains_random(expr):
            expr = resolve_draw(expr, scoped(let_key(v["name"], "value")), program_seed)
            if expr is None:
                return
        if expr and expr.get("type") in ("Call", "Chain"):
            key = let_key(v["name"], "effect")
            for element in expr.get("chain", [expr]):
                if element.get("type") == "Call" and "_letKey" not in element:
                    element["_letKey"] = key
                    element["_letOccurrence"] = occurrence(element["name"])
        if expr and is_starter_chain(expr):
            head = first_chain_call(expr)
            if head:
                push_diag("S006", head)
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
        nonlocal occurrence_counts, let_counts, claimed, given, reserved, scope, program_seed, inherit_seed
        kwargs = use.get("kwargs", {})
        label = literal_id(kwargs.get("_id"))
        if "_id" in kwargs and label is None:
            push_diag("S001", kwargs["_id"], "_id: takes a string literal of letters, digits and '_' that starts with a letter")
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
            target = resolve_draw(target, scoped(key + "/part"), program_seed)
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
            own = draws.seed_value(kwargs["_seed"])
            if draws.contains_random(kwargs["_seed"]):
                push_diag("S013", use, "A random call cannot set _seed: it must be a literal")
            elif own is None:
                push_diag("S012", use, "_seed must be a whole number from 0 to 4294967295")
        for arg, value in list(overrides.items()):
            value = substitute(clone(value))
            if draws.contains_random(value):
                value = resolve_draw(value, scoped(key + "/arg:" + arg), program_seed)
            overrides[arg] = value

        saved = occurrence_counts, let_counts, claimed, given, reserved, scope, program_seed, inherit_seed
        previous = symbols.copy()
        occurrence_counts, let_counts, claimed, given = {}, {}, set(), set()
        reserved = set(authored_ids(decl["body"]))
        if own is not None:
            scope, program_seed, inherit_seed = ["part:" + part_name], own, True
        else:
            scope = [*scope, key]
        use_path.append(name)
        part_stack.append(part_name)
        try:
            for item in decl["body"]:
                if item.get("type") == "VarAssign":
                    override = overrides.get(item["name"])
                    declare_var(item if override is None else {**item, "expr": override})
                else:
                    visit(item, part_name)
        finally:
            symbols.clear()
            symbols.update(previous)
            part_stack.pop()
            use_path.pop()
            occurrence_counts, let_counts, claimed, given, reserved, scope, program_seed, inherit_seed = saved

    @contextmanager
    def maybe_scope(node):
        nonlocal draws_values, id_records
        key = occurrence("maybe")
        value = substitute(clone(node["probability"]))
        if draws.contains_random(value):
            value = resolve_draw(value, scoped(key + "/p"), program_seed)
        taken = False
        if value is not None:
            if value.get("type") != "Number" or not 0 <= value["value"] <= 1:
                push_diag("S012", node, "maybe(p): the probability must be a number between 0 and 1")
            else:
                draws_values = True
                taken = draws.draw(program_seed, scoped(key + "/decide")) < math.floor(value["value"] * 4294967296)
        scope.append(key)
        saved = temp_index[0], id_records
        if not taken:
            id_records = {}
        try:
            yield taken
        finally:
            if not taken:
                temp_index[0], id_records = saved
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
            split_parents = {}
            options = options or {}
            allow_starterless = options.get("allowStarterless") is True
            current = input_
            for original in calls:
                ot = original.get("type") if isinstance(original, dict) else None

                if ot == "MaybeTail":
                    with maybe_scope(original) as taken:
                        start, state_start = len(chain), len(states)
                        value = process_chain(original["body"], current, options)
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
                            current = process_chain(item["chain"], current, options)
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
                    surface = _to_surface(original.get("surface"))
                    if not surface:
                        push_diag("S001", original, "read() requires a valid surface reference")
                        continue
                    idx = temp_index[0]
                    temp_index[0] += 1
                    step_args = {"tex": surface}
                    if original.get("_skip") is True:
                        step_args["_skip"] = True
                    step = {"op": "_read", "args": step_args, "from": None, "temp": idx, "builtin": True}
                    register_id(step, original.get("_id"))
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
                    step = {"op": "_read3d", "args": step_args, "from": None, "temp": idx, "builtin": True}
                    register_id(step, original.get("_id"))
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
                    step = {"op": "_write", "args": {"tex": surface}, "from": current, "temp": idx, "builtin": True}
                    register_id(step, original.get("_id"))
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
                    step = {"op": "_write3d", "args": {"tex3d": tex3d, "geo": geo}, "from": current, "temp": idx, "builtin": True}
                    register_id(step, original.get("_id"))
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

                    current = process_chain(original.get("body") or [], current)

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
                    push_diag("S001", original, "Unknown effect: '%s'" % call.get("name"))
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
                kwargs = kw or {}
                identifier = literal_id(kwargs.get("_id"))
                origin = None
                split = []
                if "_drawOp" in kwargs:
                    seen.add("_drawOp")
                    node = kwargs["_drawOp"]
                    if node.get("type") != "String" or "_varRef" in node:
                        push_diag("S001", node, "_drawOp: takes a literal string")
                    else:
                        candidate = decode_json_string_literal_content(node["value"])
                        merged = migration.merge_or_rename_origin(candidate, op_name)
                        split = [] if merged else migration.split_origins(candidate, op_name)
                        if merged or split:
                            origin = candidate
                            args["_drawOp"] = origin
                        else:
                            push_diag("S001", node, f"_drawOp '{candidate}' is not a recorded migration origin for '{op_name}'")
                first = migration.draw_key_effect_name(origin or op_name)
                own_seed = None
                if "_seed" in kwargs:
                    seen.add("_seed")
                    own_seed = draws.seed_value(kwargs["_seed"])
                    if draws.contains_random(kwargs["_seed"]):
                        push_diag("S013", original, "A random call cannot set _seed: it must be a literal")
                    elif own_seed is None:
                        push_diag("S012", kwargs["_seed"], "_seed must be a whole number from 0 to 4294967295")
                    else:
                        args["_seed"] = own_seed
                parent = split_parents.get(origin) if split else None
                held = call.get("_letKey")
                if parent:
                    numbered, key, draw_path, call_seed, inherit = parent
                else:
                    numbered = call.get("_letOccurrence") or occurrence(first.rsplit(".", 1)[-1])
                    key = (identifier or numbered) if held else key_name(numbered, identifier, original)
                    draw_path = first if own_seed is not None else f"{first}@{key}"
                    if held and own_seed is None:
                        draw_path = held + "/" + draw_path
                    call_seed = program_seed if own_seed is None else own_seed
                    if own_seed is None:
                        draw_path = scoped(draw_path)
                    inherit = inherit_seed or own_seed is not None
                    if origin and not split:
                        split_parents[origin] = numbered, key, draw_path, call_seed, inherit
                if not held:
                    meta.update(occurrence=numbered, keyName=key)
                    if use_path:
                        meta["usePath"] = list(use_path)

                def parameter_key(name):
                    old = next((e["fromParam"] for e in split if e.get("toParam") == name), name)
                    return draw_path + "/" + migration.draw_key_param_name(origin or op_name, old)

                def bind_draw(value, definition):
                    if not draws.contains_random(value):
                        return value
                    name = definition["name"]
                    resolved = resolve_draw(value, parameter_key(name), call_seed)
                    if resolved is not None:
                        meta.setdefault("randomSources", {})[name] = value
                    return resolved

                _resolve_args(
                    spec, spec_args, kw, call, original, op_name, args, arg_sources, seen,
                    process_chain, push_diag, resolve_enum, substitute, get_starter_info,
                    symbols, authored_inputs, call_seed=call_seed, legacy_1x=is_legacy_1x, bind_draw=bind_draw,
                )
                if inherit:
                    for index, parameter in enumerate(spec_args):
                        name = parameter["name"]
                        if not _ops_mod.is_seed_param(name, parameter):
                            continue
                        if name in kwargs or index < len(call.get("args") or []):
                            meta.setdefault("authoredSeeds", []).append(name)
                            continue
                        low, high = parameter.get("min"), parameter.get("max")
                        if not all(_is_number(x) and math.isfinite(x) for x in (low, high)):
                            continue
                        u = draws.draw(call_seed, parameter_key(name) + "/inherit")
                        args[name] = draws.integer(u, math.ceil(low), math.floor(high))
                        meta.setdefault("inheritedSeeds", {})[name] = True
                        draws_values = True
                if "_id" in kwargs:
                    seen.add("_id")

                if kw and "_skip" in kw:
                    skip_node = kw["_skip"]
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
                if len(positionals) > len(spec_args):
                    name = call["name"]
                    push_diag("S009", positionals[len(spec_args)] or call,
                              f"Too many positional arguments for {name}(): '{name}' takes {len(spec_args)}")

                # No validator hooks are registered in the reference compile()
                # path (registerValidatorHook is unused by the catalog), so the
                # hook branch is intentionally omitted.

                idx = temp_index[0]
                temp_index[0] += 1
                namespace_snapshot = build_namespace_snapshot(call.get("namespace"))
                step = {"op": op_name, "args": args, "from": from_input, "temp": idx, **meta}
                if identifier and held and (held, identifier) in let_id_uses:
                    args["_id"] = identifier
                    push_diag("S011", kwargs["_id"], f'_id: "{identifier}" is in a \'let\' value used more than once, so its uses would share one id')
                else:
                    if identifier and held:
                        let_id_uses.add((held, identifier))
                    register_id(step, kwargs.get("_id"))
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
            report_reads_before_let(stmt["condition"])
            cond = eval_condition(stmt["condition"])
            then_branch = compile_block(stmt.get("then"))
            elif_ = []
            for e in stmt.get("elif") or []:
                report_reads_before_let(e["condition"])
                elif_.append({"cond": eval_condition(e["condition"]), "then": compile_block(e.get("then"))})
            else_branch = compile_block(stmt.get("else"))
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
    for (_, identifier), records in id_records.items():
        for step, node in sorted(records, key=lambda item: item[0]["temp"])[1:]:
            step["idDuplicate"] = True
            push_diag("S010", node, f'Duplicate _id: "{identifier}": another element, compiled before this one, keeps it')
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
    return str(value)


# The per-argument resolution loop is large; kept as a module-level helper that
# closes over the validator's helpers via explicit parameters so the main
# validate() body stays readable. It is a 1:1 translation of the reference
# ``for (let i = 0; i < specArgs.length; i++)`` block.
def _resolve_args(
    spec, spec_args, kw, call, original, op_name, args, arg_sources, seen,
    process_chain, push_diag, resolve_enum, substitute, get_starter_info, symbols,
    authored_inputs=None, *, call_seed, legacy_1x=False, bind_draw=None,
):
    def call_to_surface(node):
        if not node or not isinstance(node, dict):
            return None
        if node.get("type") == "Chain" and isinstance(node.get("chain"), list) and len(node["chain"]) == 1:
            return call_to_surface(node["chain"][0])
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

    i = 0
    n = len(spec_args)
    while i < n:
        def_ = spec_args[i]
        if kw and kw.get(def_["name"], _UNDEF) is not _UNDEF:
            raw_node = kw[def_["name"]]
        else:
            call_args = call.get("args") or []
            raw_node = call_args[i] if i < len(call_args) else _UNDEF
        if (
            authored_inputs is not None
            and raw_node is not _UNDEF
            and def_.get("type") in ("surface", "volume", "geometry")
        ):
            authored_inputs.append(def_["name"])
        node = substitute(raw_node) if raw_node is not _UNDEF else _UNDEF
        if node is _UNDEF:
            node = None
        if bind_draw and node is not None:
            node = bind_draw(node, def_)
        arg_key = def_["name"]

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

        if kw and kw.get(def_["name"], _UNDEF) is not _UNDEF:
            seen.add(def_["name"])

        # Array literal -> numeric array (additive input form).
        if node and node.get("type") == "ArrayLiteral":
            value = []
            for el in node["elements"]:
                if el.get("type") == "Number":
                    value.append(el["value"])
                else:
                    push_diag("S002", el, "Array element must be a number for '%s' in %s()" % (def_["name"], call.get("name")))
                    value.append(0)
            args[arg_key] = value
            if arg_sources[0] is None:
                arg_sources[0] = {}
            arg_sources[0][arg_key] = "array"
            i += 1
            continue

        if def_type == "surface":
            _resolve_surface(def_, node, args, arg_key, call, original, push_diag, process_chain, get_starter_info, symbols, call_to_surface)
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

def _resolve_surface(def_, node, args, arg_key, call, original, push_diag, process_chain, get_starter_info, symbols, call_to_surface):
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
        idx = process_chain(node["chain"], None, {"allowStarterless": True})
        if idx is not None:
            surf = {"kind": "temp", "index": idx}
    elif node and node.get("type") == "Call":
        idx = process_chain([node], None, {"allowStarterless": True})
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
    # vec4(x, y, z, w) on a color parameter whose default keeps four
    # components (the loader registers vec4 parameters as `color`).
    # Any other form, including a wrong component count, falls through.
    if (
        node and node.get("type") == "Call" and node.get("name") == "vec4"
        and node.get("args") and len(node["args"]) == 4
        and isinstance(default, list) and len(default) == 4
    ):
        args[arg_key] = _vec_call_components(node, def_, call, push_diag)
        return
    if node and node.get("type") == "Color":
        value = node.get("hex") if node.get("hex") else node.get("value")
    else:
        if node and node.get("type") and node.get("type") != "Ident":
            push_diag("S002", node, "Argument out of range for '%s' in %s()" % (def_["name"], call.get("name")))
        value = default
    args[arg_key] = value


def _vec_call_components(node, def_, call, push_diag):
    """Number components of a vec2()/vec4() call; a non-Number gives S002 and 0."""
    value = []
    for arg in node["args"]:
        if arg.get("type") == "Number":
            value.append(arg["value"])
        else:
            push_diag("S002", arg, "Argument out of range for '%s' in %s()" % (def_["name"], call.get("name")))
            value.append(0)
    return value


def _resolve_vec2(def_, node, args, arg_key, call, push_diag):
    default = def_.get("default")
    if node and node.get("type") == "String":
        push_diag("S001", node, "String literal not allowed for vec2 parameter '%s'" % def_["name"])
        args[arg_key] = list(default) if default else [0, 0]
        return
    if node and node.get("type") == "Call" and node.get("name") == "vec2" and node.get("args") and len(node["args"]) == 2:
        args[arg_key] = _vec_call_components(node, def_, call, push_diag)
    else:
        if node and node.get("type") and node.get("type") != "Ident":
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
                if math.isfinite(arg["value"]):
                    value.append(arg["value"])
                else:
                    push_diag("S002", arg, "Argument out of range for '%s' in %s() (got %s, requires a finite number)"
                              % (def_["name"], call.get("name"), _js_string(arg["value"])))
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
                push_diag(
                    "S016",
                    node,
                    "Integer value %s for '%s' in %s() exceeds exact range (-%d, %d)"
                    % (_js_string(raw), def_["name"], call.get("name"), DISCRETE_INT_LIMIT, DISCRETE_INT_LIMIT),
                )
                value = default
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
        else:
            push_diag("S003", node)
            value = default
    elif node and node.get("type") == "Ident" and def_.get("choices"):
        choice_val = def_["choices"].get(node["name"])
        if _is_number(choice_val):
            value = clamp(choice_val, def_.get("min"), def_.get("max"))
        else:
            push_diag("S003", node)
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
    elif node and node.get("type") == "Number":
        resolved = node.get("value")
    if isinstance(resolved, dict) and resolved.get("type") == "Number":
        resolved = resolved.get("value")
    if (
        _is_number(resolved)
        and math.isfinite(resolved)
        and float(resolved).is_integer()
        and resolved in valid_values
    ):
        return resolved

    if node and node.get("type") == "String":
        push_diag(
            "S001", node,
            "String literal not allowed for %s() %s" % (descriptor_name, field_name),
        )
    else:
        if descriptor_name == "audio" and field_name == "band":
            message = "audio() band must resolve to an integer from 0 to 4 (got %s)" % (
                None if resolved is _UNDEF else resolved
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
