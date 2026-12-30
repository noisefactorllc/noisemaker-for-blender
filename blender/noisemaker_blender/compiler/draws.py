"""Deterministic compile-time draws keyed by the authored element and expression path."""

import math


_MASK = 0xffffffff
_SIGNATURES = {"rand": ("min", "max"), "randInt": ("min", "max"),
               "chance": ("p",), "randColor": ("h", "s", "v")}


def _mix(value):
    z = (value + 0x9e3779b9) & _MASK
    z = ((z ^ (z >> 16)) * 0x21f0aaad) & _MASK
    z = ((z ^ (z >> 15)) * 0x735a2d97) & _MASK
    return z ^ (z >> 15)


def _hash(text):
    value = 0x811c9dc5
    for byte in text.encode("utf-8"):
        value = ((value ^ byte) * 0x01000193) & _MASK
    return value


def draw(seed, key):
    return _mix(_mix(seed) ^ _hash(key))


def seed_value(node):
    value = node.get("value")
    if (node.get("type") == "Number" and type(value) in (int, float)
            and 0 <= value <= _MASK and int(value) == value):
        return int(value)
    return None


def integer(u, low, high):
    low, high = sorted((low, high))
    return low + u % (high - low + 1)


def _fraction(u):
    return (u >> 8) / 16777216


class DrawError(ValueError):
    def __init__(self, node, message, code="S012", *, non_finite=False):
        super().__init__(message)
        self.node = node
        self.code = code
        self.non_finite = non_finite


def _number(node, name):
    if node.get("type") != "Number":
        raise DrawError(node, f"{name} requires a numeric argument")
    value = node["value"]
    # A non-finite value captured through a let reaches here as a Number whose
    # value is None (JSON clone cannot carry NaN/Infinity -- reference H4, and
    # validate's f32 guard stores None). Report it instead of returning None,
    # which would crash the arithmetic below with a TypeError.
    if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
        raise DrawError(node, f"{name} requires a finite number", non_finite=True)
    return value


def _color(u, values, node):
    h, s, v = (values.get(name, _fraction(_mix(u ^ _hash(name)))) for name in "hsv")
    for name, value in (("s", s), ("v", v)):
        if not 0 <= value <= 1:
            raise DrawError(node, f"randColor(): {name} must be between 0 and 1")
    if not math.isfinite(h):
        raise DrawError(node, "randColor(): h must be a number")

    def channel(n):
        k = (n + 6 * (h - math.floor(h))) % 6
        c = v - (v * s) * max(0, min(k, 4 - k, 1))
        return min(255, max(0, math.floor(255 * c + 0.5))) / 255

    return [channel(5), channel(3), channel(1), 1]


def contains_random(node):
    if isinstance(node, list):
        return any(contains_random(child) for child in node)
    if not isinstance(node, dict):
        return False
    if node.get("type") == "Random":
        return True
    if node.get("type") == "Binary":
        return contains_random(node.get("left")) or contains_random(node.get("right"))
    if node.get("type") == "Unary":
        return contains_random(node.get("arg"))
    if node.get("type") == "Call":
        return node.get("name") in ("vec2", "vec3", "vec4") and (
            contains_random(node.get("args"))
            or any(contains_random(v) for v in (node.get("kwargs") or {}).values())
        )
    if node.get("type") == "ArrayLiteral":
        return contains_random(node.get("elements"))
    # Effects and control flow draw in their own scope.
    return node.get("type") in ("Oscillator", "Midi", "Audio") and any(
        contains_random(child) for child in node.values()
    )


def resolve(node, seed, key, symbols, choices, automation, js_string):
    """Resolve a value without changing its source tree or consuming a shared sequence."""
    def child(value, segment):
        return resolve(value, seed, key + "/" + segment, symbols, choices, automation, js_string)

    def result(kind, value):
        out = {"type": kind, "value": value}
        if "loc" in node:
            out["loc"] = node["loc"]
        return out

    if not isinstance(node, dict):
        return node
    kind = node.get("type")
    if kind == "Binary":
        op = node["op"]
        a = _number(child(node["left"], "o0"), repr(op))
        b = _number(child(node["right"], "o1"), repr(op))
        if op == "/" and not b:
            raise DrawError(node, "division by zero", non_finite=True)
        if op == "%" and not b:
            raise DrawError(node, "modulo by zero", non_finite=True)
        if op == "%" and not (math.isfinite(a) and math.isfinite(b)):
            # ``math.fmod`` raises ValueError on an infinite dividend, while JS
            # yields NaN for it; report a non-finite operand instead of
            # crashing. Scoped to ``%`` so ``/`` keeps its existing behaviour.
            raise DrawError(node, "'%' produced a non-finite number", non_finite=True)
        if op == "%":
            # Truncating remainder, like JS/Rust ``%``: the sign follows the dividend.
            value = math.fmod(float(a), float(b))
        else:
            value = {"+": float.__add__, "-": float.__sub__, "*": float.__mul__,
                     "/": float.__truediv__}[op](float(a), float(b))
        if not math.isfinite(value):
            raise DrawError(node, f"'{op}' produced a non-finite number", non_finite=True)
        return result("Number", value)
    if kind == "Unary":
        return result("Number", -_number(child(node["arg"], "o0"), "'-'"))
    if kind == "ArrayLiteral":
        return {**node, "elements": [child(x, f"c{i}") for i, x in enumerate(node["elements"])]}
    if kind in automation:
        out = dict(node)
        for field in automation[kind]:
            if field in node:
                out[field] = child(node[field], "k:" + ("type" if field == "oscType" else field))
        return out
    args = node.get("args") or []
    kwargs = node.get("kwargs") or {}
    if kind == "Call" and node.get("name") in ("vec2", "vec3", "vec4"):
        out = {**node, "args": [child(x, f"c{i}") for i, x in enumerate(args)]}
        if kwargs:
            out["kwargs"] = {k: child(x, "k:" + k) for k, x in kwargs.items()}
        return out
    if kind != "Random":
        return node
    fn = node["fn"]
    if fn in symbols:
        raise DrawError(node, f"'{fn}' is a variable here and cannot be called")
    if "seed" in kwargs:
        pin = seed_value(kwargs["seed"])
        if pin is None:
            raise DrawError(kwargs["seed"], f"{fn}(seed:) must be a whole number from 0 to 4294967295",
                            "S013" if kwargs["seed"].get("type") == "Random" else "S012")
        u = draw(pin, "pin")
    else:
        u = draw(seed, key)
    if fn == "choices":
        choices(node)
        raise DrawError(node, "choices() produced a list where a single value was expected. Wrap it in pick()")
    if fn == "pick":
        for name in kwargs:
            if name != "seed":
                raise DrawError(node, f"pick() has no argument '{name}'")
        items = []
        for i, arg in enumerate(args):
            if arg.get("type") == "Random" and arg["fn"] == "choices":
                items.extend(choices(arg))
            else:
                items.append(child(arg, f"a{i}"))
        if not items:
            raise DrawError(node, "pick() needs at least one value")
        return items[u % len(items)]

    names = _SIGNATURES[fn]
    if len(args) > len(names):
        suffix = "" if len(names) == 1 else "s"
        raise DrawError(node, f"{fn}() takes at most {len(names)} argument{suffix}")
    bound = dict(zip(names, args))
    for name, arg in kwargs.items():
        if name == "seed":
            continue
        if name not in names:
            raise DrawError(node, f"{fn}() has no argument '{name}'")
        if name in bound:
            raise DrawError(node, f"'{name}' is passed twice to {fn}()")
        bound[name] = arg
    label = fn + "(" + ("" if fn == "randColor" else ", ".join(names)) + ")"
    values = {name: _number(child(x, "k:" + name), label) for name, x in bound.items()}
    if fn == "randColor":
        return result("Color", _color(u, values, node))
    if fn == "chance":
        if "p" not in values:
            raise DrawError(node, "chance(p) requires a probability")
        if not 0 <= values["p"] <= 1:
            raise DrawError(node, "chance(p): the probability must be between 0 and 1")
        return result("Boolean", u < math.floor(values["p"] * 4294967296))
    if fn == "randInt":
        if len(values) != 2:
            raise DrawError(node, "randInt(min, max) requires exactly 2 arguments")
        for name, value in values.items():
            if not math.isfinite(value) or int(value) != value:
                raise DrawError(node, f"randInt(min, max) requires whole-number bounds, got {name} {js_string(value)}")
            if not -2147483648 <= value <= 2147483647:
                raise DrawError(node, f"randInt(min, max) bounds must be from -2147483648 to 2147483647, got {name} {js_string(value)}")
        return result("Number", integer(u, int(values["min"]), int(values["max"])))
    if len(values) == 1:
        raise DrawError(node, "rand(min, max) requires both bounds or neither")
    a, b = float(values.get("min", 0)), float(values.get("max", 1))
    if not math.isfinite(a) or not math.isfinite(b):
        raise DrawError(node, "rand(min, max) requires numeric arguments")
    f = _fraction(u)
    return result("Number", a + f * (b - a) if math.isfinite(b - a) else a * (1 - f) + b * f)
