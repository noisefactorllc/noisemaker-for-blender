"""Evaluate a stored DSL function expression against a frame uniform state.

The reference validator builds a closure for a Func argument with
``new Function('state', 'seed', 'with(state){ return <src>; }')``, and the
reference pipeline calls it each frame for an ``int`` parameter
(``isRuntimeIntegerFunction``). The port compiles to JSON, so the expression
survives as source text and is evaluated here instead.

The accepted grammar is the arithmetic and comparison subset that effect
parameter expressions use: ``() =>`` prefix, numeric literals, identifiers
resolved from the state mapping, ``.`` member reads, parentheses, unary ``-``
and ``+``, and the binary operators ``+ - * / % **`` plus ``< <= > >= == ===
!= !==``, ``&&``, ``||`` and ``?:``. Anything else raises
``FuncExpressionError`` so a caller never silently substitutes a value.
"""

import math
import re

_TOKEN = re.compile(
    r"\s*(?:(?P<num>(?:\d+\.\d*|\.\d+|\d+)(?:[eE][-+]?\d+)?)"
    r"|(?P<id>[A-Za-z_$][A-Za-z0-9_$]*)"
    r"|(?P<op>===|!==|==|!=|<=|>=|&&|\|\||\*\*|[-+*/%<>!?:().,]))"
)

_KEYWORDS = {"true": True, "false": False}


def _number(value, operator):
    """A numeric operand as a float, the way JavaScript coerces one."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise FuncExpressionError("operator %r needs numeric operands, got %r" % (operator, value))
    return float(value)


def _js_truthy(value):
    """JavaScript truthiness, for the operand-returning && and ||."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value == value and value != 0
    return bool(value)


def _truthy(value, operator):
    """A boolean operand; non-boolean operands are rejected, not coerced."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    raise FuncExpressionError("operator %r needs boolean operands, got %r" % (operator, value))


def _divide(left, right):
    left = _number(left, "/")
    right = _number(right, "/")
    if right == 0:
        if left == 0 or left != left:
            return math.nan
        return math.copysign(math.inf, left) * math.copysign(1.0, right)
    return left / right


def _remainder(left, right):
    left = _number(left, "%")
    right = _number(right, "%")
    if right == 0 or left != left:
        return math.nan
    return math.fmod(left, right)


def _power(left, right):
    left = _number(left, "**")
    right = _number(right, "**")
    try:
        return math.pow(left, right)
    except OverflowError:
        return math.inf if left > 0 else -math.inf
    except ValueError:
        return math.nan


class FuncExpressionError(ValueError):
    """The expression uses a construct this evaluator does not support."""


def _tokenize(source):
    tokens = []
    pos = 0
    while pos < len(source):
        if source[pos].isspace():
            pos += 1
            continue
        match = _TOKEN.match(source, pos)
        if not match:
            raise FuncExpressionError("unsupported character at %d in %r" % (pos, source))
        pos = match.end()
        if match.group("num") is not None:
            text = match.group("num")
            value = float(text) if any(c in text for c in ".eE") else int(text)
            tokens.append(("num", value))
        elif match.group("id") is not None:
            tokens.append(("id", match.group("id")))
        else:
            tokens.append(("op", match.group("op")))
    return tokens


class _Parser:
    def __init__(self, tokens, state):
        self.tokens = tokens
        self.state = state
        self.index = 0
        self.suppress = 0

    def _skip(self, parse):
        """Parse an operand that JavaScript never evaluates."""
        self.suppress += 1
        try:
            parse()
        finally:
            self.suppress -= 1
        return 0.0

    def _num(self, value, operator):
        if self.suppress:
            return 0.0
        return _number(value, operator)

    def _op(self, operation, *args):
        if self.suppress:
            return 0.0
        return operation(*args)

    def peek(self):
        return self.tokens[self.index] if self.index < len(self.tokens) else (None, None)

    def take(self):
        token = self.peek()
        self.index += 1
        return token

    def accept(self, value):
        kind, token = self.peek()
        if kind == "op" and token == value:
            self.index += 1
            return True
        return False

    def expect(self, value):
        if not self.accept(value):
            raise FuncExpressionError("expected %r near token %d" % (value, self.index))

    def parse(self):
        value = self.ternary()
        if self.index != len(self.tokens):
            raise FuncExpressionError("trailing tokens at %d" % self.index)
        return value

    def ternary(self):
        test = self.logical_or()
        if self.accept("?"):
            if _js_truthy(test) and not self.suppress:
                yes = self.ternary()
                self.expect(":")
                self._skip(self.ternary)
                return yes
            self._skip(self.ternary)
            self.expect(":")
            no = self.ternary()
            return no if not self.suppress else 0.0
        return test

    def logical_or(self):
        value = self.logical_and()
        while self.accept("||"):
            if _js_truthy(value) or self.suppress:
                self._skip(self.logical_and)
            else:
                value = self.logical_and()
        return value

    def logical_and(self):
        value = self.equality()
        while self.accept("&&"):
            if not _js_truthy(value) or self.suppress:
                self._skip(self.equality)
            else:
                value = self.equality()
        return value

    def equality(self):
        value = self.relational()
        while True:
            kind, token = self.peek()
            if kind == "op" and token in ("==", "===", "!=", "!=="):
                self.index += 1
                right = self.relational()
                equal = self._num(value, token) == self._num(right, token)
                value = (not equal) if token.startswith("!") else equal
            else:
                return value

    def relational(self):
        value = self.additive()
        while True:
            kind, token = self.peek()
            if kind == "op" and token in ("<", "<=", ">", ">="):
                self.index += 1
                right = self.additive()
                left = self._num(value, token)
                other = self._num(right, token)
                if token == "<":
                    value = left < other
                elif token == "<=":
                    value = left <= other
                elif token == ">":
                    value = left > other
                else:
                    value = left >= other
            else:
                return value

    def additive(self):
        value = self.multiplicative()
        while True:
            kind, token = self.peek()
            if kind == "op" and token in ("+", "-"):
                self.index += 1
                right = self.multiplicative()
                value = self._num(value, token) + self._num(right, token) if token == "+" \
                    else self._num(value, token) - self._num(right, token)
            else:
                return value

    def multiplicative(self):
        value = self.unary()
        while True:
            kind, token = self.peek()
            if kind == "op" and token in ("*", "/", "%"):
                self.index += 1
                right = self.unary()
                if token == "*":
                    value = self._num(value, token) * self._num(right, token)
                elif token == "/":
                    value = self._op(_divide, value, right)
                else:
                    value = self._op(_remainder, value, right)
            else:
                return value

    def unary(self):
        if self.accept("-"): return -self.unary()
        if self.accept("+"): return +self.unary()
        if self.accept("!"):
            operand = self.unary()
            return not _truthy(operand, "!") if not self.suppress else 0.0
        return self.power()

    def power(self):
        value = self.primary()
        if self.accept("**"):
            return self._op(_power, value, self.unary())
        return value

    def primary(self):
        kind, token = self.take()
        if kind == "num":
            return token
        if kind == "id":
            if token in _KEYWORDS:
                return _KEYWORDS[token]
            if self.accept("("):
                raise FuncExpressionError("function call %r is not supported" % token)
            name = token
            while self.accept("."):
                kind2, member = self.take()
                if kind2 != "id":
                    raise FuncExpressionError("expected a member name after '.'")
                name = "%s.%s" % (name, member)
            if name not in self.state:
                if self.suppress:
                    return 0.0
                raise FuncExpressionError("expression reads %r, which the frame state does not hold" % name)
            return self.state[name]
        if kind == "op" and token == "(":
            value = self.ternary()
            self.expect(")")
            return value
        raise FuncExpressionError("unexpected token %r" % (token,))


def evaluate(source, state):
    """Return the value of ``source`` with names read from ``state``."""
    if not isinstance(source, str) or not source.strip():
        raise FuncExpressionError("empty function source")
    text = source.strip()
    if text.startswith("()"):
        text = text[2:].lstrip()
        if text.startswith("=>"):
            text = text[2:]
    elif "=>" in text:
        raise FuncExpressionError("function parameters are not supported: %r" % source)
    parser = _Parser(_tokenize(text), state or {})
    return parser.parse()
