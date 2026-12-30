"""Recursive-descent parser for the Noisemaker Polymorphic DSL.

Faithful Python port of the reference parser (shaders/src/lang/parser.js). Consumes the
token list produced by the stage-1 lexer (``noisemaker_blender.compiler.lexer.lex``) and
produces an AST whose node shapes are byte-for-byte equivalent to the reference's ``parse()``
output (verified structurally against golden ASTs over the parity corpus).

Pure stdlib, fully self-contained: this runs inside Blender's bundled Python, so there are no
third-party imports and no dependency on the reference repo. The two symbols the reference
parser imports from ``runtime/tags.js`` (``isValidNamespace`` / ``VALID_NAMESPACES``) are
inlined below as the static set of built-in namespace IDs — the parser never registers or
unregisters namespaces at runtime, so a frozen list reproduces its behavior exactly.

Grammar (EBNF), mirroring the reference:

    Program        ::= SearchDirective? Statement* RenderDirective?
    SearchDirective::= 'search' Ident (',' Ident)*
    Statement      ::= VarAssign | ChainStmt | IfStmt | Break | Continue | Return
    RenderDirective::= 'render' '(' OutputRef ')'
    Block          ::= '{' Statement* '}'
    IfStmt         ::= 'if' '(' Expr ')' Block ('elif' '(' Expr ')' Block)* ('else' Block)?
    Break          ::= 'break'
    Continue       ::= 'continue'
    Return         ::= 'return' Expr?
    VarAssign      ::= 'let' Ident '=' Expr
    ChainStmt      ::= Chain
    Chain          ::= ChainElement ('.' ChainElement)*
    ChainElement   ::= Call | WriteNode | Write3DNode
    Expr           ::= Chain | NumberExpr | String | Boolean | Color | Ident | Member
                       | OutputRef | SourceRef | Func | '(' Expr ')'
    Call           ::= Ident '(' ArgList? ')'
    NumberExpr     ::= Number | 'Math.PI' | '(' NumberExpr ')'
                       | NumberExpr ( '+' | '-' | '*' | '/' ) NumberExpr

The AST node contract (what later compiler stages can rely on) is documented inline at each
production. ``parse(tokens)`` is the primary entry point; ``parse_source(src)`` lexes then parses.
"""

import math
import sys

from .lang_data import DIAGNOSTICS, STD_ENUMS
from .shaders_pragma import is_valid_shaders_pragma
from .lexer import lex


class SyntaxError_(SyntaxError):
    """Raised on malformed source (mirrors the reference's thrown ``SyntaxError``).

    Named with a trailing underscore so it does not shadow the builtin ``SyntaxError`` at the
    use sites below, while still subclassing it so ``except SyntaxError`` also catches it.
    """

    diagnostic: dict | None = None


# Built-in namespace IDs accepted by the `search` directive. Mirrors the seed set in
# runtime/tags.js (_builtinDescriptors). The reference's isValidNamespace() also accepts
# namespaces registered at runtime via registerNamespace(), but the parser stage never
# registers any, so this static frozenset reproduces parse-time validation exactly.
VALID_NAMESPACES = (
    "io",
    "classicNoisedeck",
    "synth",
    "mixer",
    "filter",
    "render",
    "points",
    "synth3d",
    "filter3d",
    "tiles",
    "user",
)
_VALID_NAMESPACES_SET = frozenset(VALID_NAMESPACES)

# Maximum expression nesting depth accepted by the parser. Deeper nesting is a
# located ``P001`` syntax error, never an uncaught ``RecursionError``.
MAX_EXPRESSION_DEPTH = 512

# Interpreter frames each nesting level needs through the expression grammar
# (primary -> unary -> multiplicative -> additive -> primary chain). One level
# costs ~9 frames, so this headroom reaches MAX_EXPRESSION_DEPTH with margin.
_FRAMES_PER_NESTING_LEVEL = 16
_MIN_PARSE_RECURSION_LIMIT = 2000


def _is_valid_namespace(namespace_id):
    return namespace_id in _VALID_NAMESPACES_SET


def _make_number(value):
    """Produce a Number node value matching JS numeric semantics.

    JS has a single Number type; ``JSON.stringify`` of an integral float (e.g. ``30.0``)
    emits ``30``. We mirror that by storing integral values as Python ``int`` so the
    serialized/structural form matches the golden, while retaining negative zero and
    non-integral values as ``float`` for subsequent arithmetic.
    """
    if (
        isinstance(value, float)
        and value.is_integer()
        and math.isfinite(value)
        and not (value == 0 and math.copysign(1, value) < 0)
    ):
        return int(value)
    return value


def _parse_js_number(lexeme):
    """Parse a numeric lexeme the way JS ``parseFloat`` would, returning int-or-float."""
    return _make_number(float(lexeme))


def _to_js_number(value):
    """Coerce a Python numeric value back to JavaScript's binary64 Number domain."""
    try:
        return float(value)
    except OverflowError:
        return -math.inf if value < 0 else math.inf


def _js_binary_number(left, right, operator):
    """Evaluate parser arithmetic with JavaScript Number semantics."""
    left = _to_js_number(left)
    right = _to_js_number(right)
    if operator == "PLUS":
        result = left + right
    elif operator == "MINUS":
        result = left - right
    elif operator == "STAR":
        result = left * right
    elif operator == "PERCENT":
        # Truncating remainder (JS ``%`` / Rust ``%`` / C ``fmod``), not Python's
        # floored modulo: the sign of the result follows the dividend.
        # ``math.fmod`` raises ValueError on a zero divisor or an infinite
        # dividend; JS yields NaN there, which the parser defers instead.
        if right == 0 or not math.isfinite(left):
            result = math.nan
        else:
            result = math.fmod(left, right)
    elif right != 0:
        result = left / right
    elif left == 0 or math.isnan(left):
        result = math.nan
    else:
        negative = math.copysign(1, left) != math.copysign(1, right)
        result = -math.inf if negative else math.inf
    return _make_number(result)


class AstNode(dict):
    """AST node dict subclass carrying non-enumerable compiler metadata."""
    position: dict | None = None
    planIndex: int | None = None
    subchainArgumentDiagnostics: list | None = None


def parse(tokens, options=None):
    """Parse a token stream into an AST.

    :param tokens: token list from :func:`noisemaker_blender.compiler.lexer.lex`
    :param options: optional dict of parser options (e.g. {"subchainArguments": "strict"})
    :returns: the Program AST (a nested dict / list structure)
    :raises SyntaxError_: on malformed input (same cases as the reference parser)

    A recursive-descent parser needs several interpreter frames per nesting
    level (measured ~7 for groups, more for nested calls), so the recursion
    limit is raised for the duration of the parse -- enough to reach
    ``MAX_EXPRESSION_DEPTH`` (which rejects deeper input with a located
    ``P001``) and restored in ``finally`` so Blender's process-wide limit is
    never left changed.
    """
    previous_limit = sys.getrecursionlimit()
    needed_limit = max(_MIN_PARSE_RECURSION_LIMIT,
                       _FRAMES_PER_NESTING_LEVEL * MAX_EXPRESSION_DEPTH + previous_limit)
    if needed_limit > previous_limit:
        sys.setrecursionlimit(needed_limit)
    try:
        return _parse_tokens(tokens, options)
    finally:
        if needed_limit > previous_limit:
            sys.setrecursionlimit(previous_limit)


def _parse_tokens(tokens, options=None):
    """Recursive-descent core of :func:`parse`; see there for the contract."""
    state = {"current": 0, "depth": 0}

    # Track the search order for the program (set by search directive - REQUIRED).
    program_search_order = {"value": None}
    program_shaders = {"value": None}

    # Program namespace starts empty - must be set by search directive.
    program_namespace = {"imports": [], "default": None}

    def peek():
        return tokens[state["current"]]

    def advance():
        tok = tokens[state["current"]]
        state["current"] += 1
        return tok

    def tok_at(idx):
        """Bounds-safe token lookup; returns None past the end (mirrors JS ``tokens[i]``)."""
        if 0 <= idx < len(tokens):
            return tokens[idx]
        return None

    def tok_loc(tok):
        line = tok.get("line") if isinstance(tok, dict) else None
        col = tok.get("col") if isinstance(tok, dict) else None
        if col is None and isinstance(tok, dict):
            col = tok.get("column")
        return {"line": line, "col": col}

    def loc_suffix(tok):
        line_str = "undefined" if not isinstance(tok, dict) or tok.get("line") is None else tok["line"]
        col = tok.get("col") if isinstance(tok, dict) else None
        if col is None and isinstance(tok, dict):
            col = tok.get("column")
        col_str = "undefined" if col is None else col
        return f"at line {line_str} col {col_str}"

    def parser_error(code, msg_str, token, severity_override=None):
        error = SyntaxError_(msg_str)
        token_pos = getattr(token, "position", None) or (token.get("position") if isinstance(token, dict) else None)
        has_position = (
            token_pos is not None
            and isinstance(token_pos.get("line"), int) and not isinstance(token_pos.get("line"), bool) and token_pos["line"] > 0
            and isinstance(token_pos.get("column"), int) and not isinstance(token_pos.get("column"), bool) and token_pos["column"] > 0
            and isinstance(token_pos.get("start"), int) and not isinstance(token_pos.get("start"), bool) and token_pos["start"] >= 0
            and isinstance(token_pos.get("end"), int) and not isinstance(token_pos.get("end"), bool) and token_pos["end"] >= token_pos["start"]
        )
        token_line = token.get("line") if isinstance(token, dict) else None
        token_col = token.get("col") if isinstance(token, dict) else None
        if token_col is None and isinstance(token, dict):
            token_col = token.get("column")
        has_location = (
            isinstance(token_line, int)
            and not isinstance(token_line, bool)
            and token_line > 0
            and isinstance(token_col, int)
            and not isinstance(token_col, bool)
            and token_col > 0
        )
        location = (
            {"line": token_pos["line"], "column": token_pos["column"]}
            if has_position
            else ({"line": token_line, "column": token_col} if has_location else None)
        )
        span = {"start": token_pos["start"], "end": token_pos["end"]} if has_position else None
        error.diagnostic = {
            "code": code,
            "stage": DIAGNOSTICS[code]["stage"],
            "severity": severity_override or DIAGNOSTICS[code]["severity"],
            "message": msg_str,
            "location": location,
            "span": span,
        }
        return error

    def descend():
        """Enter one expression nesting level, or reject past the budget."""
        state["depth"] += 1
        if state["depth"] > MAX_EXPRESSION_DEPTH:
            state["depth"] -= 1
            token = peek()
            raise parser_error(
                "P001",
                f"Expression nesting exceeds {MAX_EXPRESSION_DEPTH} levels {loc_suffix(token)}",
                token,
            )

    def ascend():
        state["depth"] -= 1

    def descend_call():
        """Enter one call-argument nesting level, or reject past the budget.

        Calls share the same nesting budget as groups, array literals and unary
        signs: ``f(f(f(1)))`` consumes one level per enclosing call, so a mixed
        expression cannot exceed ``MAX_EXPRESSION_DEPTH`` by alternating calls
        with groups. The level is released by :func:`ascend_call` on unwind.
        """
        descend()

    def ascend_call():
        ascend()

    def expect(type_, msg):
        token = peek()
        if token["type"] == type_:
            return advance()
        msg_str = f"{msg} {loc_suffix(token)}"
        code = "P002" if type_ == "RPAREN" else "P001"
        raise parser_error(code, msg_str, token)

    def collect_comments():
        """Collect and consume any pending COMMENT tokens; return list of lexeme strings."""
        comments = []
        while True:
            t = peek()
            if t is not None and t.get("type") == "COMMENT":
                comments.append(advance()["lexeme"])
            else:
                break
        return comments

    def skip_comments():
        while peek().get("type") == "COMMENT":
            advance()

    def skip_comments_before_rparen():
        """Skip trailing comment trivia only when a real token still follows.

        Used for the last keyword argument value that has no trailing comma. If
        the comments run straight into EOF there is no ``)`` left to find, so
        the first comment is the token the ``)`` was expected at; a real
        following token (``,``, ``)``, ``{``) keeps comments as whitespace.
        """
        idx = state["current"]
        while (tok_at(idx) or {}).get("type") == "COMMENT":
            idx += 1
        if (tok_at(idx) or {}).get("type") == "EOF":
            return
        while state["current"] < idx:
            advance()

    def skip_comments_before(type_):
        """Skip comments only if ``type_`` follows them; return whether it does.

        Used by the ``if`` statement, where a comment is trivia before
        ``elif``/``else`` but must not be eaten when the branch is absent.
        """
        idx = state["current"]
        while (tok_at(idx) or {}).get("type") == "COMMENT":
            idx += 1
        if (tok_at(idx) or {}).get("type") != type_:
            return False
        while state["current"] < idx:
            advance()
        return True

    def peek_kwarg_shape(start=None):
        """``IDENT COLON`` lookahead that, like whitespace, tolerates comments.

        A block comment separates tokens exactly like whitespace, so
        ``f(k/*c*/: v)`` must be recognised as a keyword argument just like
        ``f(k : v)``. Returns ``(key_token, colon_token)`` or None.
        """
        idx = state["current"] if start is None else start
        key = tok_at(idx)
        if key is None or key.get("type") != "IDENT":
            return None
        idx += 1
        while True:
            colon = tok_at(idx)
            if colon is not None and colon.get("type") == "COMMENT":
                idx += 1
                continue
            break
        if colon is not None and colon.get("type") == "COLON":
            return key, colon
        return None

    expr_start_tokens = frozenset([
        "PLUS", "MINUS", "NUMBER", "HEX", "FUNC", "STRING",
        "IDENT", "OUTPUT_REF", "SOURCE_REF", "VOL_REF", "GEO_REF", "MESH_REF",
        "XYZ_REF", "VEL_REF", "RGBA_REF", "LPAREN", "LBRACKET",
        "TRUE", "FALSE",
    ])

    member_token_types = frozenset([
        "IDENT", "SOURCE_REF", "OUTPUT_REF", "VOL_REF", "GEO_REF", "MESH_REF",
        "XYZ_REF", "VEL_REF", "RGBA_REF",
        "LET", "RENDER", "TRUE", "FALSE", "IF", "ELIF", "ELSE",
        "BREAK", "CONTINUE", "RETURN", "WRITE", "WRITE3D", "SUBCHAIN",
    ])

    # ---- osc()/midi()/audio()/from() invocation transforms ------------------------------

    def transform_osc_invocation(call, name_token):
        """Transform an osc() call into an Oscillator AST node.

        osc(type, min?, max?, speed?, offset?, seed?) — all params except 'type' optional,
        positional or kwargs.
        """
        args = call["args"] if isinstance(call.get("args"), list) else []
        kwargs = call.get("kwargs") or {}

        param_order = ["type", "min", "max", "speed", "offset", "seed"]
        valid_params = set(param_order)
        defaults = {
            "type": {"type": "Member", "path": ["oscKind", "sine"]},
            "min": {"type": "Number", "value": 0},
            "max": {"type": "Number", "value": 1},
            "speed": {"type": "Number", "value": 1},
            "offset": {"type": "Number", "value": 0},
            "seed": {"type": "Number", "value": 1},
        }

        for key in kwargs.keys():
            if key not in valid_params:
                raise parser_error(
                    "P003",
                    f"osc() unknown parameter '{key}' {loc_suffix(name_token)}. Valid: {', '.join(param_order)}",
                    name_token,
                )

        resolved = {}
        pos_cursor = 0
        for param_name in param_order:
            if kwargs.get(param_name) is not None:
                resolved[param_name] = kwargs[param_name]
            elif pos_cursor < len(args):
                resolved[param_name] = args[pos_cursor]
                pos_cursor += 1
            elif defaults.get(param_name) is not None:
                resolved[param_name] = defaults[param_name]

        return {
            "type": "Oscillator",
            "oscType": resolved.get("type"),
            "min": resolved.get("min"),
            "max": resolved.get("max"),
            "speed": resolved.get("speed"),
            "offset": resolved.get("offset"),
            "seed": resolved.get("seed"),
            "loc": tok_loc(name_token),
        }

    def transform_midi_invocation(call, name_token):
        """Transform a midi() call into a Midi AST node.

        midi(channel?, mode?, min?, max?, sensitivity?, name:?, id:?, cc:?,
             nrpn:?, zone:?, members:?) — exactly one of channel or zone.
        """
        args = call["args"] if isinstance(call.get("args"), list) else []
        kwargs = call.get("kwargs") or {}

        param_order = ["channel", "mode", "min", "max", "sensitivity"]
        keyword_only_params = ["name", "id", "cc", "nrpn", "zone", "members"]
        valid_params = param_order + keyword_only_params
        if len(args) > len(param_order):
            raise parser_error(
                "P003",
                f"midi() name, id, cc, nrpn, zone and members are keyword-only {loc_suffix(name_token)}",
                name_token,
            )
        for key in kwargs.keys():
            if key not in valid_params:
                raise parser_error(
                    "P003",
                    f"midi() unknown parameter '{key}' {loc_suffix(name_token)}. Valid: {', '.join(valid_params)}",
                    name_token,
                )
        defaults = {
            "mode": {"type": "Member", "path": ["midiMode", "velocity"]},
            "min": {"type": "Number", "value": 0},
            "max": {"type": "Number", "value": 1},
            "sensitivity": {"type": "Number", "value": 1},
        }

        resolved = {}
        pos_cursor = 0
        for param_name in param_order:
            if kwargs.get(param_name) is not None:
                resolved[param_name] = kwargs[param_name]
            elif pos_cursor < len(args):
                resolved[param_name] = args[pos_cursor]
                pos_cursor += 1
            elif defaults.get(param_name) is not None:
                resolved[param_name] = defaults[param_name]

        if pos_cursor < len(args):
            raise parser_error(
                "P003",
                f"midi() has an excess positional argument {loc_suffix(name_token)}",
                name_token,
            )
        if not resolved.get("channel") and kwargs.get("zone") is None:
            raise parser_error(
                "P003",
                f"midi() requires 'channel' or 'zone' argument {loc_suffix(name_token)}",
                name_token,
            )
        if resolved.get("channel") and kwargs.get("zone") is not None:
            raise parser_error(
                "P003",
                f"midi() 'channel' and 'zone' are mutually exclusive {loc_suffix(name_token)}",
                name_token,
            )
        if kwargs.get("members") is not None and kwargs.get("zone") is None:
            raise parser_error(
                "P003",
                f"midi() 'members' requires 'zone' {loc_suffix(name_token)}",
                name_token,
            )
        if kwargs.get("id") is not None and kwargs.get("name") is None:
            raise parser_error(
                "P003",
                f"midi() 'id' requires readable 'name' {loc_suffix(name_token)}",
                name_token,
            )
        for param_name in ("name", "id"):
            value = kwargs.get(param_name)
            if value is None:
                continue
            if value.get("type") != "String":
                raise parser_error(
                    "P003",
                    f"midi() '{param_name}' requires a quoted string {loc_suffix(name_token)}",
                    name_token,
                )
            if len(value.get("value", "")) == 0:
                raise parser_error(
                    "P003",
                    f"midi() '{param_name}' must not be empty {loc_suffix(name_token)}",
                    name_token,
                )

        node = {
            "type": "Midi",
            "mode": resolved.get("mode"),
            "min": resolved.get("min"),
            "max": resolved.get("max"),
            "sensitivity": resolved.get("sensitivity"),
            "loc": tok_loc(name_token),
        }
        if resolved.get("channel") is not None:
            node["channel"] = resolved["channel"]
        for param_name in keyword_only_params:
            if kwargs.get(param_name) is not None:
                node[param_name] = kwargs[param_name]
        return node

    def transform_audio_invocation(call, name_token):
        """Transform an audio() call into an Audio AST node.

        audio(band, min?, max?, channel:?, name:?, id:?) — band required.
        """
        args = call["args"] if isinstance(call.get("args"), list) else []
        kwargs = call.get("kwargs") or {}

        param_order = ["band", "min", "max"]
        keyword_only_params = ["channel", "name", "id"]
        valid_params = param_order + keyword_only_params
        if len(args) > len(param_order):
            raise parser_error(
                "P003",
                f"audio() channel, name and id are keyword-only {loc_suffix(name_token)}",
                name_token,
            )
        for key in kwargs.keys():
            if key not in valid_params:
                raise parser_error(
                    "P003",
                    f"audio() unknown parameter '{key}' {loc_suffix(name_token)}. Valid: {', '.join(valid_params)}",
                    name_token,
                )
        defaults = {
            "min": {"type": "Number", "value": 0},
            "max": {"type": "Number", "value": 1},
        }

        resolved = {}
        pos_cursor = 0
        for param_name in param_order:
            if kwargs.get(param_name) is not None:
                resolved[param_name] = kwargs[param_name]
            elif pos_cursor < len(args):
                resolved[param_name] = args[pos_cursor]
                pos_cursor += 1
            elif defaults.get(param_name) is not None:
                resolved[param_name] = defaults[param_name]

        if pos_cursor < len(args):
            raise parser_error(
                "P003",
                f"audio() has an excess positional argument {loc_suffix(name_token)}",
                name_token,
            )
        if not resolved.get("band"):
            raise parser_error(
                "P003",
                f"audio() requires 'band' argument {loc_suffix(name_token)}",
                name_token,
            )
        if kwargs.get("id") is not None and kwargs.get("name") is None:
            raise parser_error(
                "P003",
                f"audio() 'id' requires readable 'name' {loc_suffix(name_token)}",
                name_token,
            )
        if kwargs.get("name") is not None and kwargs.get("channel") is None:
            raise parser_error(
                "P003",
                f"audio() selected device requires both 'name' and 'channel' {loc_suffix(name_token)}",
                name_token,
            )
        for param_name in ("name", "id"):
            value = kwargs.get(param_name)
            if value is None:
                continue
            if value.get("type") != "String":
                raise parser_error(
                    "P003",
                    f"audio() '{param_name}' requires a quoted string {loc_suffix(name_token)}",
                    name_token,
                )
            if len(value.get("value", "")) == 0:
                raise parser_error(
                    "P003",
                    f"audio() '{param_name}' must not be empty {loc_suffix(name_token)}",
                    name_token,
                )

        node = {
            "type": "Audio",
            "band": resolved.get("band"),
            "min": resolved.get("min"),
            "max": resolved.get("max"),
            "loc": tok_loc(name_token),
        }
        for param_name in keyword_only_params:
            if kwargs.get(param_name) is not None:
                node[param_name] = kwargs[param_name]
        return node

    def transform_from_invocation(call, name_token):
        def fail(message):
            if (
                name_token is not None
                and isinstance(name_token.get("line"), int)
                and isinstance(name_token.get("col"), int)
            ):
                raise parser_error(
                    "P007",
                    "%s at line %d col %d" % (message, name_token["line"], name_token["col"]),
                    name_token,
                )
            raise parser_error("P007", message, name_token)

        if call.get("kwargs") and len(call["kwargs"]):
            fail("'from' does not support named arguments")
        args = call["args"] if isinstance(call.get("args"), list) else []
        if len(args) != 2:
            fail("'from' requires exactly two arguments (namespace, call)")
        namespace_arg, target_arg = args[0], args[1]
        if not namespace_arg or (
            namespace_arg.get("type") != "Ident" and namespace_arg.get("type") != "Member"
        ):
            fail("'from' namespace argument must be an identifier")
        if namespace_arg.get("type") == "Member":
            namespace_name = ".".join(namespace_arg["path"])
        else:
            namespace_name = namespace_arg.get("name")
        if not namespace_name:
            fail("'from' namespace argument must be non-empty")

        target_call = None
        if target_arg and target_arg.get("type") == "Call":
            target_call = target_arg
        elif (
            target_arg
            and target_arg.get("type") == "Chain"
            and isinstance(target_arg.get("chain"), list)
            and len(target_arg["chain"]) == 1
        ):
            head = target_arg["chain"][0]
            if head and head.get("type") == "Call":
                target_call = head
        if not target_call:
            fail("'from' second argument must be a call expression")

        # Shallow-clone the target call, copying its args list (JS: targetCall.args.map(a => a)).
        replacement = dict(target_call)
        if isinstance(target_call.get("args"), list):
            replacement["args"] = list(target_call["args"])
        else:
            replacement["args"] = []
        if target_call.get("kwargs"):
            replacement["kwargs"] = dict(target_call["kwargs"])

        override_namespace = {
            "name": namespace_name,
            "path": [namespace_name],
            "explicit": True,
            "source": "from",
            "resolved": namespace_name,
            "searchOrder": [namespace_name],
            "fromOverride": True,
        }
        replacement["namespace"] = override_namespace
        return replacement

    part_let_start = None

    def part_let_tail(index):
        if part_let_start is None or tokens[index]["type"] != "DOT":
            return False
        depth = 0
        for tok in tokens[part_let_start:index]:
            if tok["type"] in ("LPAREN", "LBRACKET", "LBRACE"):
                depth += 1
            elif tok["type"] in ("RPAREN", "RBRACKET", "RBRACE"):
                depth -= 1
        prev = index - 1
        while prev > part_let_start and tokens[prev]["type"] == "COMMENT":
            prev -= 1
        return depth == 0 and tokens[index].get("line", 0) > tokens[prev].get("line", 0)

    def has_call_after_dot(index):
        i = index + 1
        t = tok_at(i)
        if t is None or t.get("type") != "DOT":
            return False
        while True:
            t = tok_at(i)
            if t is None or t.get("type") != "DOT":
                break
            if part_let_tail(i):
                return False
            seg_token = tok_at(i + 1)
            if seg_token is None or seg_token.get("type") not in member_token_types:
                return False
            i += 2
        t = tok_at(i)
        return t is not None and t.get("type") == "LPAREN"

    def parse_render_directive():
        advance()
        expect("LPAREN", "Expect '('")
        if peek()["type"] != "OUTPUT_REF":
            raise parser_error("P005", "Expected output reference in render()", peek())
        out = {"type": "OutputRef", "name": advance()["lexeme"]}
        expect("RPAREN", "Expect ')'")
        return out

    def parse_program():
        plans = []
        parts = []
        variables = []
        render = {"value": None}
        trailing_comments = []

        def append_statement(stmt):
            if not stmt or not isinstance(stmt, dict):
                return
            if stmt.get("type") == "VarAssign":
                # Statement order: the number of plans written before this let.
                # Non-enumerable in the reference (an AstNode attribute here), so
                # the serialized AST shape is unchanged.
                node = stmt if isinstance(stmt, AstNode) else AstNode(stmt)
                node.planIndex = len(plans)
                variables.append(node)
            else:
                plans.append(stmt)

        def consume_render():
            if render["value"]:
                t = peek()
                raise parser_error(
                    "P005",
                    f"Duplicate render() directive {loc_suffix(t)}",
                    t,
                )
            render["value"] = parse_render_directive()
            while peek()["type"] == "SEMICOLON":
                advance()

        # Token types that can be used as namespace identifiers (keywords like 'render' are
        # valid namespace names in search context).
        namespace_token_types = frozenset([
            "IDENT", "RENDER", "WRITE", "WRITE3D", "TRUE", "FALSE",
            "IF", "ELIF", "ELSE", "BREAK", "CONTINUE", "RETURN",
        ])

        def parse_search_directive():
            if program_search_order["value"] is not None:
                t = peek()
                raise parser_error(
                    "P004",
                    f"Only one search directive is allowed per program {loc_suffix(t)}",
                    t,
                )
            advance()  # consume 'search'
            # A block comment separates tokens exactly like whitespace, and the
            # canonical parser collects comments at this site, so 'search/*c*/synth'
            # is the same program as 'search synth'.
            skip_comments()
            namespaces = []

            def validate_namespace(token):
                ns = token["lexeme"]
                if not _is_valid_namespace(ns):
                    raise parser_error(
                        "P004",
                        f"Invalid namespace '{ns}' {loc_suffix(token)}. Valid namespaces: {', '.join(VALID_NAMESPACES)}",
                        token,
                    )

            first_token = peek()
            if first_token["type"] not in namespace_token_types:
                raise parser_error(
                    "P004",
                    f"Expected namespace identifier after search {loc_suffix(first_token)}",
                    first_token,
                )
            advance()
            validate_namespace(first_token)
            namespaces.append(first_token["lexeme"])
            while True:
                # Comments are trivia: 'search synth/*c*/,/*c*/filter' is the same
                # program as 'search synth, filter'. Restore the cursor when no
                # comma follows so the comments stay available to the next statement.
                saved_pos = state["current"]
                skip_comments()
                if peek()["type"] != "COMMA":
                    state["current"] = saved_pos
                    break
                advance()  # consume ','
                skip_comments()
                ns_token = peek()
                if ns_token["type"] not in namespace_token_types:
                    raise parser_error(
                        "P004",
                        f"Expected namespace identifier after comma {loc_suffix(ns_token)}",
                        ns_token,
                    )
                advance()
                validate_namespace(ns_token)
                namespaces.append(ns_token["lexeme"])
            program_search_order["value"] = namespaces
            program_namespace["imports"] = [
                {"name": name, "source": "search", "explicit": True} for name in namespaces
            ]
            program_namespace["default"] = {
                "name": namespaces[0], "source": "search", "explicit": True
            }
            while peek()["type"] == "SEMICOLON":
                advance()

        directives = {}
        directive_codes = {"seed": "P011", "gamut": "P012", "migration": "P013"}

        def next_significant_tok(idx):
            """First non-COMMENT token at or after ``idx`` (comments are trivia)."""
            tok = tok_at(idx)
            while tok is not None and tok.get("type") == "COMMENT":
                idx += 1
                tok = tok_at(idx)
            return tok

        def parse_header_directive():
            t = peek()
            name = t["lexeme"]
            if t["type"] != "IDENT" or name not in directive_codes:
                return False
            if (next_significant_tok(state["current"] + 1) or {}).get("type") in ("LPAREN", "DOT"):
                return False
            code = directive_codes[name]
            if name in directives:
                raise parser_error(code, f"Only one {name} directive is allowed per program {loc_suffix(t)}", t)
            if plans or variables or parts or render["value"]:
                raise parser_error(code, f"'{name}' directive must appear before other statements {loc_suffix(t)}", t)
            if program_search_order["value"] is None:
                raise parser_error(code, f"'{name}' directive must follow the search directive {loc_suffix(t)}", t)
            advance()
            skip_comments()
            token = peek()
            value = token["lexeme"]
            if name == "gamut":
                if token["type"] != "IDENT" or value != "p3":
                    raise parser_error(code, f"The gamut must be p3 {loc_suffix(token)}", token)
            else:
                low = 1 if name == "migration" else 0
                digits = value.lstrip("0") or "0"
                if (token["type"] != "NUMBER" or not value.isascii() or not value.isdigit()
                        or len(digits) > 10 or not low <= int(digits) <= 4294967295):
                    label = "migration revision" if name == "migration" else "seed"
                    raise parser_error(
                        code, f"The {label} must be a whole number from {low} to 4294967295 {loc_suffix(token)}", token,
                    )
                value = int(digits)
            advance()
            directives[name] = {"value": value, "loc": tok_loc(t)}
            return True

        def is_shaders_directive_start():
            t = peek()
            if t["type"] != "IDENT" or t["lexeme"] != "shaders":
                return False
            nxt_tok = tok_at(state["current"] + 1)
            nxt = nxt_tok["type"] if nxt_tok is not None else None
            return nxt not in ("LPAREN", "DOT")

        def parse_shaders_directive():
            t = advance()  # consume 'shaders'
            if program_shaders["value"] is not None:
                raise parser_error(
                    "P014",
                    f"Only one shaders directive is allowed per program {loc_suffix(t)}",
                    t,
                )
            if plans or variables or parts or render["value"]:
                raise parser_error(
                    "P014",
                    f"'shaders' directive must appear before other statements {loc_suffix(t)}",
                    t,
                )
            if program_search_order["value"] is None:
                raise parser_error(
                    "P014",
                    f"'shaders' directive must follow the search directive {loc_suffix(t)}",
                    t,
                )
            first = peek()
            if first["type"] != "NUMBER" or first["line"] != t["line"]:
                raise parser_error(
                    "P014",
                    f"The shaders version must be a 1.x version (1, 1.0, or 1.0.353) {loc_suffix(first)}",
                    first,
                )
            prev = advance()
            version = prev["lexeme"]
            while (
                peek()["type"] == "NUMBER"
                and peek()["lexeme"].startswith(".")
                and peek()["line"] == prev["line"]
                and peek()["col"] == prev["col"] + len(prev["lexeme"])
            ):
                prev = advance()
                version += prev["lexeme"]
            trailing = peek()
            if (
                trailing["line"] == t["line"]
                and trailing["type"] not in ("EOF", "SEMICOLON", "COMMENT")
            ):
                raise parser_error(
                    "P014",
                    f"Unexpected token '{trailing['lexeme']}' in shaders directive {loc_suffix(trailing)}",
                    trailing,
                )
            if not is_valid_shaders_pragma(version):
                raise parser_error(
                    "P014",
                    f"The shaders version '{version}' must be a 1.x version (1, 1.0, or 1.0.353) {loc_suffix(first)}",
                    first,
                )
            program_shaders["value"] = {"value": version, "loc": {"line": t["line"], "col": t["col"]}}
            while peek()["type"] == "SEMICOLON":
                advance()

        while peek()["type"] != "EOF":
            if peek()["type"] == "SEMICOLON":
                advance()
                continue
            leading_comments = collect_comments()
            if peek()["type"] == "EOF":
                if len(leading_comments) > 0:
                    trailing_comments.extend(leading_comments)
                break
            if peek()["type"] == "SEARCH":
                if plans or variables or parts or render["value"]:
                    t = peek()
                    raise parser_error(
                        "P004",
                        f"'search' directive must appear before other statements {loc_suffix(t)}",
                        t,
                    )
                parse_search_directive()
                continue
            if parse_header_directive():
                continue
            if is_shaders_directive_start():
                parse_shaders_directive()
                continue
            if (peek()["type"] == "IDENT" and peek()["lexeme"] == "part"
                    and (tok_at(state["current"] + 1) or {}).get("type") == "IDENT"
                    and (tok_at(state["current"] + 2) or {}).get("type") == "LBRACE"):
                token = advance()
                name = advance()["lexeme"]
                part = AstNode(type="PartDecl", name=name, body=parse_block(part=True), loc=tok_loc(token))
                part.planIndex = len(plans)
                if leading_comments:
                    part["leadingComments"] = leading_comments
                parts.append(part)
                continue
            if peek()["type"] == "RENDER":
                consume_render()
                if len(leading_comments) > 0 and render["value"]:
                    render["value"]["leadingComments"] = leading_comments
                trailing = collect_comments()
                if len(trailing) > 0:
                    trailing_comments.extend(trailing)
                break
            stmt = parse_statement()
            if len(leading_comments) > 0 and stmt:
                stmt["leadingComments"] = leading_comments
            append_statement(stmt)
            while peek()["type"] == "SEMICOLON":
                advance()

        if is_shaders_directive_start():
            parse_shaders_directive()
        eof = expect("EOF", "Expected end of input")
        if not program_search_order["value"] or len(program_search_order["value"]) == 0:
            raise parser_error(
                "P004",
                "Missing required 'search' directive. Every program must start with "
                "'search <namespace>, ...' to specify namespace search order.",
                eof,
            )

        program = {"type": "Program", "plans": plans, "render": render["value"]}
        program.update(directives)
        if parts:
            program["parts"] = parts
        if program_shaders["value"] is not None:
            program["shaders"] = program_shaders["value"]
        if len(variables):
            program["vars"] = variables
        if len(trailing_comments):
            program["trailingComments"] = trailing_comments

        search_order = list(program_search_order["value"])
        imports_clone = [dict(entry) for entry in program_namespace["imports"]]
        default_clone = (
            dict(program_namespace["default"]) if program_namespace["default"] else None
        )
        program["namespace"] = {
            "imports": imports_clone,
            "default": default_clone,
            "searchOrder": list(search_order),
        }
        return program

    def parse_block(part=False, pre_comments=None):
        expect("LBRACE", "Expect '{'")
        body = []
        # Comments collected before the '{' join the first statement's leading
        # trivia, exactly as a comment just inside the brace would.
        pending = list(pre_comments or ())
        while True:
            # Comments attach to the next statement, as at top level
            leading_comments = collect_comments()
            if len(pending) > 0:
                leading_comments = pending + leading_comments
                pending = []
            if peek()["type"] == "RBRACE":
                # Comments before '}' have no statement. The reference keeps
                # them on the block as a non-enumerable trailingComments list;
                # only the unparser reads it, and this port has no unparser,
                # so they end here.
                break
            if part and (peek()["type"] == "DOT" or maybe_tail()):
                stmt = {"type": "ChainTail", "chain": parse_chain(tail=True)}
            else:
                stmt = parse_statement(part)
            if len(leading_comments) > 0:
                stmt["leadingComments"] = leading_comments
            body.append(stmt)
            while peek()["type"] == "SEMICOLON":
                advance()
        expect("RBRACE", "Expect '}'")
        return body

    def parse_statement(part=False):
        nonlocal part_let_start
        if peek()["type"] == "SEARCH":
            t = peek()
            raise parser_error(
                "P004",
                f"'search' directive is only allowed at the start of the program {loc_suffix(t)}",
                t,
            )
        if peek()["type"] == "LET":
            advance()
            name = expect("IDENT", "Expected identifier")["lexeme"]
            expect("EQUAL", "Expect '='")
            if peek()["type"] not in expr_start_tokens:
                t = peek()
                raise parser_error(
                    "P001",
                    f"Expected expression after '=' {loc_suffix(t)}",
                    t,
                )
            saved_start = part_let_start
            part_let_start = state["current"] if part else None
            try:
                expr = parse_additive()
            finally:
                part_let_start = saved_start
            return {"type": "VarAssign", "name": name, "expr": expr}

        if is_maybe() and not maybe_tail():
            return parse_maybe(False)
        tt = peek()["type"]
        if tt == "IF":
            advance()
            # Canonical skips comments at the branch punctuation: before '(',
            # around the condition, and between a closing '}' and 'elif'/'else'.
            skip_comments()
            expect("LPAREN", "Expect '('")
            skip_comments()
            condition = parse_additive()
            skip_comments()
            expect("RPAREN", "Expect ')'")
            then = parse_block(pre_comments=collect_comments())
            elif_branches = []
            while skip_comments_before("ELIF"):
                advance()
                skip_comments()
                expect("LPAREN", "Expect '('")
                skip_comments()
                ec = parse_additive()
                skip_comments()
                expect("RPAREN", "Expect ')'")
                body = parse_block(pre_comments=collect_comments())
                elif_branches.append({"condition": ec, "then": body})
            else_branch = None
            if skip_comments_before("ELSE"):
                advance()
                else_branch = parse_block(pre_comments=collect_comments())
            return {
                "type": "IfStmt",
                "condition": condition,
                "then": then,
                "elif": elif_branches,
                "else": else_branch,
            }
        if tt == "BREAK":
            advance()
            return {"type": "Break"}
        if tt == "CONTINUE":
            advance()
            return {"type": "Continue"}
        if tt == "RETURN":
            advance()
            if peek()["type"] in expr_start_tokens:
                value = parse_additive()
                return {"type": "Return", "value": value}
            return {"type": "Return"}

        chain = parse_chain()
        # Extract write/write3d only if the chain TERMINATES with a Write/Write3D node.
        write = None
        write3d = None
        if len(chain) > 0:
            last_node = chain[len(chain) - 1]
            if last_node.get("type") == "Write":
                write = last_node["surface"]
            elif last_node.get("type") == "Write3D":
                write3d = {"tex3d": last_node["tex3d"], "geo": last_node["geo"]}

        return {"chain": chain, "write": write, "write3d": write3d}

    def is_maybe():
        return (peek()["type"] == "IDENT" and peek()["lexeme"] == "maybe"
                and (tok_at(state["current"] + 1) or {}).get("type") == "LPAREN")

    def maybe_tail():
        if not is_maybe():
            return False
        i = state["current"] + 1
        depth = 0
        while i < len(tokens):
            depth += (tokens[i]["type"] == "LPAREN") - (tokens[i]["type"] == "RPAREN")
            i += 1
            if not depth:
                break
        if (tok_at(i) or {}).get("type") != "LBRACE":
            return False
        i += 1
        while (tok_at(i) or {}).get("type") == "COMMENT":
            i += 1
        return (tok_at(i) or {}).get("type") == "DOT"

    def parse_maybe(tail):
        token = advance()
        expect("LPAREN", "Expect '('")
        probability = parse_additive()
        expect("RPAREN", "Expect ')'")
        if tail:
            expect("LBRACE", "Expect '{'")
            body = parse_chain(tail=True)
            expect("RBRACE", "Expect '}'")
        else:
            body = parse_block()
        return {"type": "MaybeTail" if tail else "MaybeStmt", "probability": probability,
                "body": body, "loc": tok_loc(token)}

    def chain_call():
        token = peek()
        call = parse_call()
        if call.get("type") != "Call" or call["name"] != "use":
            return call
        if len(call["args"]) != 1:
            raise parser_error("P007", f"use() takes one part, and its other arguments by name, {loc_suffix(token)}", token)
        use = {"type": "Use", "target": call["args"][0], "loc": call["loc"]}
        if call.get("kwargs"):
            use["kwargs"] = call["kwargs"]
        return use

    def parse_chain(context="statement", tail=False):
        calls = [] if tail else [chain_call()]
        while True:
            saved_pos = state["current"]
            leading_comments = collect_comments()
            if context != "expression" and maybe_tail():
                element = parse_maybe(True)
                if leading_comments:
                    element["leadingComments"] = leading_comments
                calls.append(element)
                continue
            if peek()["type"] != "DOT" or (context == "expression" and part_let_tail(state["current"])):
                state["current"] = saved_pos
                break
            advance()  # consume '.'
            post_dot_comments = collect_comments()
            all_comments = list(leading_comments) + list(post_dot_comments)

            next_type = peek()["type"]
            if next_type == "WRITE" or next_type == "WRITE3D":
                if context == "expression":
                    t = peek()
                    raise parser_error(
                        "P005",
                        f"'.write()' is only allowed in statement context {loc_suffix(t)}",
                        t,
                    )
                write_node = parse_write_call()
                if len(all_comments) > 0:
                    write_node["leadingComments"] = all_comments
                calls.append(write_node)
                continue
            if next_type == "SUBCHAIN":
                subchain_node = parse_subchain_call()
                if len(all_comments) > 0:
                    subchain_node["leadingComments"] = all_comments
                calls.append(subchain_node)
                continue
            call = parse_maybe(True) if is_maybe() else chain_call()
            if len(all_comments) > 0:
                call["leadingComments"] = all_comments
            calls.append(call)
        return calls

    def write_id():
        index = state["current"]
        key = tok_at(index + 1) or {}
        kwargs = {}
        if (peek()["type"] == "COMMA" and key.get("type") == "IDENT"
                and key.get("lexeme") == "_id" and (tok_at(index + 2) or {}).get("type") == "COLON"):
            advance()
            parse_kwarg(kwargs)
        return kwargs

    def parse_write_call():
        tok = peek()
        token_type = tok.get("type") if isinstance(tok, dict) else None
        token_line = tok.get("line") if isinstance(tok, dict) else None
        token_col = tok.get("col") if isinstance(tok, dict) else None
        if token_col is None and isinstance(tok, dict):
            token_col = tok.get("column")

        if token_type == "WRITE":
            advance()  # consume 'write'
            expect("LPAREN", "Expect '('")
            surface = None
            p = peek()
            if p["type"] == "OUTPUT_REF":
                surface = {"type": "OutputRef", "name": advance()["lexeme"]}
            elif p["type"] == "XYZ_REF":
                surface = {"type": "XyzRef", "name": advance()["lexeme"]}
            elif p["type"] == "VEL_REF":
                surface = {"type": "VelRef", "name": advance()["lexeme"]}
            elif p["type"] == "RGBA_REF":
                surface = {"type": "RgbaRef", "name": advance()["lexeme"]}
            elif p["type"] == "MESH_REF":
                surface = {"type": "MeshRef", "name": advance()["lexeme"]}
            elif p["type"] == "IDENT" and p["lexeme"] == "none":
                surface = {"type": "OutputRef", "name": advance()["lexeme"]}
            else:
                raise parser_error(
                    "P005",
                    f"write() requires an explicit surface reference (e.g., o0, o1, xyz0, vel0, rgba0, mesh0, none) {loc_suffix(peek())}",
                    peek(),
                )
            identifier = write_id()
            expect("RPAREN", "Expect ')'")
            return {
                "type": "Write",
                **identifier,
                "surface": surface,
                "loc": {"line": token_line, "col": token_col},
            }
        elif token_type == "WRITE3D":
            advance()  # consume 'write3d'
            expect("LPAREN", "Expect '('")
            tex3d = None
            p = peek()
            if p["type"] in ("IDENT", "OUTPUT_REF", "VOL_REF"):
                tok_type = p["type"]
                if tok_type == "OUTPUT_REF":
                    tex3d = {"type": "OutputRef", "name": advance()["lexeme"]}
                elif tok_type == "VOL_REF":
                    tex3d = {"type": "VolRef", "name": advance()["lexeme"]}
                else:
                    tex3d = {"type": "Ident", "name": advance()["lexeme"]}
            else:
                raise parser_error(
                    "P005",
                    f"Expected tex3d reference in write3d() {loc_suffix(peek())}",
                    peek(),
                )
            expect("COMMA", "Expect ',' between tex3d and geo in write3d()")
            geo = None
            p = peek()
            if p["type"] in ("IDENT", "OUTPUT_REF", "GEO_REF"):
                tok_type = p["type"]
                if tok_type == "OUTPUT_REF":
                    geo = {"type": "OutputRef", "name": advance()["lexeme"]}
                elif tok_type == "GEO_REF":
                    geo = {"type": "GeoRef", "name": advance()["lexeme"]}
                else:
                    geo = {"type": "Ident", "name": advance()["lexeme"]}
            else:
                raise parser_error(
                    "P005",
                    f"Expected geo reference in write3d() {loc_suffix(peek())}",
                    peek(),
                )
            identifier = write_id()
            expect("RPAREN", "Expect ')'")
            return {
                "type": "Write3D",
                **identifier,
                "tex3d": tex3d,
                "geo": geo,
                "loc": {"line": token_line, "col": token_col},
            }
        loc_tok = {"line": token_line, "col": token_col}
        raise parser_error(
            "P005",
            f"Expected write or write3d {loc_suffix(loc_tok)}",
            loc_tok,
        )

    def parse_subchain_call():
        tok = peek()

        advance()  # consume 'subchain'
        expect("LPAREN", "Expect '(' after subchain")

        kwargs = {}
        subchain_keys = ("name", "id")
        subchain_argument_diagnostics = []

        def report_arg_issue(code, message, token):
            if options and options.get("subchainArguments") == "strict":
                raise parser_error(code, message, token, severity_override="error")
            err = parser_error(code, message, token)
            subchain_argument_diagnostics.append(err.diagnostic)

        # A comment right after '(' is trivia, like whitespace: the argument
        # list may open with `/* c */ "name"` or `/* c */ name: "name"`.
        skip_comments()
        if peek()["type"] != "RPAREN":
            if peek()["type"] == "STRING":
                kwargs["name"] = {"type": "String", "value": advance()["lexeme"]}
                # Positional spelling: comments before ')' remain trivia.
                skip_comments()
            elif peek_kwarg_shape() is not None:
                while peek_kwarg_shape() is not None:
                    skip_comments()
                    key_token = advance()
                    key = key_token["lexeme"]
                    skip_comments()
                    advance()  # consume ':'
                    skip_comments()  # comment between ':' and the value is trivia
                    if peek()["type"] != "STRING":
                        raise parser_error(
                            "P006",
                            f"Expected string value for subchain {key} {loc_suffix(peek())}",
                            peek(),
                        )
                    val = advance()["lexeme"]
                    if key not in subchain_keys:
                        report_arg_issue(
                            "P008",
                            f"Unknown subchain argument '{key}' {loc_suffix(key_token)}. Valid keys: name, id. The value is discarded.",
                            key_token,
                        )
                    elif key in kwargs:
                        report_arg_issue(
                            "P009",
                            f"Duplicate subchain argument '{key}' {loc_suffix(key_token)}. The last value wins.",
                            key_token,
                        )
                    kwargs[key] = {"type": "String", "value": val}
                    # The last value without a trailing comma ends the argument
                    # list; a comment there stays in front of the token we
                    # expect next instead of pushing the error to EOF.
                    skip_comments_before_rparen()
                    if peek()["type"] == "COMMA":
                        advance()  # consume ','
                        skip_comments()
                    elif peek_kwarg_shape() is not None:
                        report_arg_issue(
                            "P010",
                            f"Missing ',' between subchain arguments {loc_suffix(peek())}",
                            peek(),
                        )
        expect("RPAREN", "Expect ')' after subchain arguments")

        expect("LBRACE", "Expect '{' to start subchain body")

        body = []
        while peek()["type"] != "RBRACE":
            leading_comments = collect_comments()
            if peek()["type"] == "RBRACE":
                break
            if peek()["type"] != "DOT":
                raise parser_error(
                    "P006",
                    f"Expected '.' before chain element in subchain body {loc_suffix(peek())}",
                    peek(),
                )
            advance()  # consume '.'
            post_dot_comments = collect_comments()
            all_comments = list(leading_comments) + list(post_dot_comments)
            call = parse_call()
            if len(all_comments) > 0:
                call["leadingComments"] = all_comments
            body.append(call)

        expect("RBRACE", "Expect '}' to end subchain body")

        if len(body) == 0:
            raise parser_error(
                "P006",
                f"Subchain body cannot be empty {loc_suffix(tok)}",
                tok,
            )

        name_node = kwargs.get("name")
        id_node = kwargs.get("id")
        base_node = {
            "type": "Subchain",
            "name": (name_node["value"] if name_node else None),
            "id": (id_node["value"] if id_node else None),
            "body": body,
            "loc": tok_loc(tok),
        }
        if len(subchain_argument_diagnostics) > 0:
            node = AstNode(base_node)
            node.subchainArgumentDiagnostics = subchain_argument_diagnostics
            return node
        return base_node

    def parse_call():
        name_token = expect("IDENT", "Expected identifier")
        # Inline namespace syntax (e.g., nd.noise()) is forbidden.
        if peek()["type"] == "DOT":
            nxt = tok_at(state["current"] + 1)
            if nxt and nxt.get("type") == "IDENT":
                after = tok_at(state["current"] + 2)
                if after is not None and after.get("type") == "LPAREN":
                    raise parser_error(
                        "P007",
                        f"Inline namespace syntax '{name_token.get('lexeme')}.{nxt.get('lexeme')}()' is not allowed. "
                        f"Use 'search {name_token.get('lexeme')}' at the start of the program instead, "
                        f"{loc_suffix(name_token)}",
                        name_token,
                    )
        expect("LPAREN", "Expect '('")
        args = []
        kwargs = {}
        keyword = False
        skip_comments()
        if peek()["type"] != "RPAREN":
            while True:
                descend_call()
                try:
                    if peek_kwarg_shape() is not None:
                        keyword = True
                        parse_kwarg(kwargs)
                    else:
                        args.append(parse_arg())
                finally:
                    ascend_call()
                skip_comments()
                if peek()["type"] != "COMMA":
                    break
                advance()
                skip_comments()
                if peek()["type"] == "RPAREN":
                    break
        expect("RPAREN", "Expect ')'")
        call = {"type": "Call", "name": name_token["lexeme"], "args": args, "loc": tok_loc(name_token)}
        if keyword:
            call["kwargs"] = kwargs
            if args:
                # Mixed positional + keyword call: positionals fill the next
                # slot that no keyword has claimed instead of index i.
                call["_mixedArgs"] = True
        name = name_token["lexeme"]
        if name == "from":
            return transform_from_invocation(call, name_token)
        # osc() as a value oscillator (not the synth.osc generator effect).
        if name == "osc":
            osc_kwargs = frozenset(["type", "min", "max", "speed", "offset", "seed"])
            has_type_kwarg = bool(kwargs) and ("type" in kwargs)
            first = args[0] if args else {}
            first_arg_is_osc_kind = (
                first.get("type") == "Member"
                and first.get("path")
                and first["path"][0] == "oscKind"
            ) or (
                first.get("type") == "Ident"
                and first.get("name") in STD_ENUMS["oscKind"]
            )
            is_bare_osc = len(args) == 0 and (not kwargs or len(kwargs) == 0)
            has_only_osc_kwargs = (
                bool(kwargs)
                and len(kwargs) > 0
                and all(k in osc_kwargs for k in kwargs.keys())
            )
            if has_type_kwarg or first_arg_is_osc_kind or is_bare_osc or has_only_osc_kwargs:
                return transform_osc_invocation(call, name_token)
            # Fall through to return as regular Call node for synth effect.
        if name == "midi":
            return transform_midi_invocation(call, name_token)
        if name == "audio":
            return transform_audio_invocation(call, name_token)
        # read() is a pipeline built-in for reading 2D surfaces.
        if name == "read":
            surface = None
            if len(args) > 0:
                surface = args[0]
            elif "tex" in kwargs:
                surface = kwargs["tex"]
            elif "surface" in kwargs:
                surface = kwargs["surface"]
            node = {
                "type": "Read",
                **({"_id": kwargs["_id"]} if "_id" in kwargs else {}),
                "surface": surface,
                "loc": tok_loc(name_token),
            }
            skip = kwargs.get("_skip")
            if skip and skip.get("type") == "Boolean" and skip.get("value") is True:
                node["_skip"] = True
            return node
        # read3d() reads from tex3d (and optionally geo) surfaces.
        if name == "read3d":
            tex3d = args[0] if len(args) > 0 else kwargs.get("tex3d")
            geo = args[1] if len(args) > 1 else kwargs.get("geo")
            node = {
                "type": "Read3D",
                **({"_id": kwargs["_id"]} if "_id" in kwargs else {}),
                "tex3d": tex3d,
                "geo": geo if geo else None,
                "loc": tok_loc(name_token),
            }
            skip = kwargs.get("_skip")
            if skip and skip.get("type") == "Boolean" and skip.get("value") is True:
                node["_skip"] = True
            return node
        return call

    def parse_arg():
        return parse_additive()

    def _operand_children(node):
        # Only the call's own operands: ``loc`` and parser metadata carry no
        # expression nodes.
        for value in list(node.get("args") or []) + list((node.get("kwargs") or {}).values()):
            if isinstance(value, dict):
                yield value

    def is_runtime_member(node):
        # ``i.index`` / ``i.pos`` / ``i.count`` (the W26 Phase 1 iterate()
        # counter) have no parse-time value, so arithmetic on them stays a
        # Binary tree instead of "Expected number". Members that ARE resolvable
        # at parse time keep the reference behaviour: ``Math.PI`` is folded by
        # parse_primary, everything else under the ``Math`` namespace (e.g.
        # ``Math.E``) and every standard-enum path (``palette.x``,
        # ``oscKind.sine``) is a statically known leaf, so arithmetic on it is
        # still a hard P001 per reference/01-dsl-frontend.md 4.4 and 10.1.
        path = node.get("path") or []
        head = path[0] if path else None
        if head is None or head == "Math" or head in STD_ENUMS:
            return False
        return True

    def is_deferred(node):
        # Deliberate, documented divergence from reference §4.4 (which only
        # folds literal operands): a ``Member`` whose head is not a static
        # namespace (the iterate() counter) is runtime-dependent, so it is
        # deferred instead of rejected. A ``Call`` inherits deferral only
        # through its operands: ``cos(i.index / i.count)`` is runtime, while a
        # constant-only call such as ``cos(1)`` stays a coercion error (P001).
        # Idents stay non-deferred too (arithmetic on a let binding is P001).
        node_type = node.get("type")
        if node_type in ("Random", "Binary", "Unary"):
            return True
        if node_type == "Member":
            return is_runtime_member(node)
        if node_type == "Call":
            return any(is_deferred(child) for child in _operand_children(node))
        return False

    def expression_loc(node):
        # Identifiers can have a private position without an authored loc.
        return {"loc": node["loc"]} if "loc" in node else {}

    def parse_binary(operand, operators):
        node = operand()
        while peek()["type"] in operators:
            op = advance()["type"]
            right = operand()
            # A zero divisor is never folded: division by zero stays a Binary so
            # inf/NaN surface from the deferred evaluators, not the parser.
            zero_divisor = (
                op == "SLASH"
                and not is_deferred(node)
                and not is_deferred(right)
                and to_number(right) == 0
            )
            # ``x % 0`` is NaN in JS; keep it deferred rather than folding (or
            # letting math.fmod raise). Non-finite operands defer likewise,
            # since fmod(inf, n) raises while JS yields NaN.
            percent_deferred = (
                op == "PERCENT"
                and not is_deferred(node)
                and not is_deferred(right)
                and (to_number(right) == 0
                     or not math.isfinite(_to_js_number(to_number(node))))
            )
            if is_deferred(node) or is_deferred(right) or zero_divisor or percent_deferred:
                node = {"type": "Binary", "op": operators[op], "left": node, "right": right, **expression_loc(node)}
            else:
                node = {"type": "Number", "value": _js_binary_number(to_number(node), to_number(right), op),
                        **expression_loc(node)}
        return node

    def parse_additive():
        return parse_binary(parse_multiplicative, {"PLUS": "+", "MINUS": "-"})

    def parse_multiplicative():
        return parse_binary(parse_unary, {"STAR": "*", "SLASH": "/", "PERCENT": "%"})

    def parse_unary():
        if peek()["type"] == "PLUS":
            advance()
            descend()
            try:
                return parse_unary()
            finally:
                ascend()
        if peek()["type"] == "MINUS":
            advance()
            descend()
            try:
                val = parse_unary()
            finally:
                ascend()
            if is_deferred(val):
                return {"type": "Unary", "op": "-", "arg": val, **expression_loc(val)}
            return {
                "type": "Number",
                "value": _make_number(-_to_js_number(to_number(val))),
                **expression_loc(val),
            }
        return parse_primary()

    def parse_primary():
        token = peek()
        tt = token["type"]
        if tt == "NUMBER":
            advance()
            return {"type": "Number", "value": _parse_js_number(token["lexeme"]), "loc": tok_loc(token)}
        if tt == "STRING":
            advance()
            return {"type": "String", "value": token["lexeme"], "loc": tok_loc(token)}
        if tt == "HEX":
            advance()
            hex_str = token["lexeme"][1:]
            a = 1.0
            if len(hex_str) == 3:
                r = int(hex_str[0] + hex_str[0], 16)
                g = int(hex_str[1] + hex_str[1], 16)
                b = int(hex_str[2] + hex_str[2], 16)
            elif len(hex_str) == 6:
                r = int(hex_str[0:2], 16)
                g = int(hex_str[2:4], 16)
                b = int(hex_str[4:6], 16)
            elif len(hex_str) == 8:
                r = int(hex_str[0:2], 16)
                g = int(hex_str[2:4], 16)
                b = int(hex_str[4:6], 16)
                a = int(hex_str[6:8], 16) / 255
            else:
                # Lexer only emits HEX for lengths 3/6/8, so this is unreachable; mirror JS
                # (where r/g/b would be undefined) defensively by raising.
                raise SyntaxError_(
                    f"Invalid hex color {loc_suffix(token)}"
                )
            return {
                "type": "Color",
                "loc": tok_loc(token),
                "value": [
                    _make_number(r / 255),
                    _make_number(g / 255),
                    _make_number(b / 255),
                    _make_number(a),
                ],
            }
        if tt == "LBRACKET":
            loc = tok_loc(token)
            bracket_pos = getattr(token, "position", None) or (token.get("position") if isinstance(token, dict) else None)
            advance()
            elements = []
            skip_comments()
            if peek()["type"] != "RBRACKET":
                descend()
                try:
                    elements.append(parse_arg())
                finally:
                    ascend()
                skip_comments()
                while peek()["type"] == "COMMA":
                    advance()
                    skip_comments()
                    if peek()["type"] == "RBRACKET":
                        break
                    descend()
                    try:
                        elements.append(parse_arg())
                    finally:
                        ascend()
                    skip_comments()
            if peek()["type"] != "RBRACKET":
                t = peek()
                raise parser_error(
                    "P001",
                    f"Expected ']' {loc_suffix(t)}",
                    t,
                )
            advance()
            base_node = {
                "type": "ArrayLiteral",
                "elements": elements,
                "loc": loc,
            }
            if bracket_pos:
                array_node = AstNode(base_node)
                array_node.position = bracket_pos
                return array_node
            return base_node
        if tt == "FUNC":
            advance()
            return {"type": "Func", "src": token["lexeme"]}
        if tt == "TRUE":
            advance()
            return {"type": "Boolean", "value": True, "loc": tok_loc(token)}
        if tt == "FALSE":
            advance()
            return {"type": "Boolean", "value": False, "loc": tok_loc(token)}
        if tt == "IDENT":
            t1 = tok_at(state["current"] + 1)
            t2 = tok_at(state["current"] + 2)
            if (
                token["lexeme"] == "Math"
                and t1 is not None and t1.get("type") == "DOT"
                and t2 is not None and t2.get("type") == "IDENT" and t2.get("lexeme") == "PI"
            ):
                advance()
                advance()
                advance()
                return {"type": "Number", "value": _make_number(math.pi), "loc": tok_loc(token)}
            if (token["lexeme"] in ("rand", "randInt", "pick", "chance", "randColor", "choices")
                    and t1 and t1.get("type") == "LPAREN"):
                call = parse_call()
                node = {"type": "Random", "fn": call["name"], "args": call["args"], "loc": call["loc"]}
                if call.get("kwargs"):
                    node["kwargs"] = call["kwargs"]
                return node
            if (t1 is not None and t1.get("type") == "LPAREN") or has_call_after_dot(
                state["current"]
            ):
                chain = parse_chain("expression")
                if len(chain) == 1:
                    return chain[0]
                return {"type": "Chain", "chain": chain}
            advance()
            path = [token["lexeme"]]
            while peek()["type"] == "DOT" and not part_let_tail(state["current"]):
                nxt = tok_at(state["current"] + 1)
                if nxt is None:
                    break
                after = tok_at(state["current"] + 2)
                if after is not None and after.get("type") == "LPAREN":
                    break
                if nxt.get("type") not in member_token_types:
                    raise parser_error(
                        "P001",
                        f"Expected identifier after '.' {loc_suffix(nxt)}",
                        nxt,
                    )
                advance()  # consume '.'
                advance()  # consume segment token (nxt)
                path.append(nxt["lexeme"])
            if len(path) > 1:
                return {"type": "Member", "path": path}
            ident = {"type": "Ident", "name": path[0]}
            # Private source position for structured diagnostics; the
            # public AST shape is unchanged.
            ident_position = getattr(token, "position", None)
            if ident_position:
                ident_node = AstNode(ident)
                ident_node.position = {
                    "line": ident_position["line"],
                    "column": ident_position["column"],
                    "start": ident_position["start"],
                    "end": ident_position["end"],
                }
                return ident_node
            return ident
        if tt == "OUTPUT_REF":
            advance()
            return {"type": "OutputRef", "name": token["lexeme"]}
        if tt == "SOURCE_REF":
            advance()
            return {"type": "SourceRef", "name": token["lexeme"]}
        if tt == "VOL_REF":
            advance()
            return {"type": "VolRef", "name": token["lexeme"]}
        if tt == "GEO_REF":
            advance()
            return {"type": "GeoRef", "name": token["lexeme"]}
        if tt == "XYZ_REF":
            advance()
            return {"type": "XyzRef", "name": token["lexeme"]}
        if tt == "VEL_REF":
            advance()
            return {"type": "VelRef", "name": token["lexeme"]}
        if tt == "RGBA_REF":
            advance()
            return {"type": "RgbaRef", "name": token["lexeme"]}
        if tt == "MESH_REF":
            advance()
            return {"type": "MeshRef", "name": token["lexeme"]}
        if tt == "LPAREN":
            advance()
            descend()
            try:
                expr = parse_additive()
            finally:
                ascend()
            expect("RPAREN", "Expect ')'")
            return expr
        raise parser_error(
            "P001",
            f"Unexpected token {tt} {loc_suffix(token)}",
            token,
        )

    def to_number(node):
        if not isinstance(node, dict) or node.get("type") != "Number":
            loc = node.get("loc") if isinstance(node, dict) and isinstance(node.get("loc"), dict) else {}
            token_like = {
                "position": getattr(node, "position", None) or (node.get("position") if isinstance(node, dict) else None),
                "line": loc.get("line"),
                "col": loc.get("col"),
            }
            raise parser_error("P001", "Expected number", token_like)
        return node["value"]

    def parse_kwarg(obj):
        key_token, _colon = peek_kwarg_shape()
        if key_token is None:
            expect("IDENT", "Expected identifier")  # raises the reference diagnostic
        advance()  # key
        skip_comments()
        expect("COLON", "Expect ':'")
        key = key_token["lexeme"]
        skip_comments()
        if peek()["type"] not in expr_start_tokens:
            t = peek()
            raise parser_error(
                "P001",
                f"Expected expression after '=' {loc_suffix(t)}",
                t,
            )
        at = peek()
        obj[key] = parse_arg()
        if key == "_id" and isinstance(obj[key], dict):
            obj[key].setdefault("loc", tok_loc(at))

    return parse_program()


def parse_source(src, options=None):
    """Convenience: lex ``src`` with the stage-1 lexer, then parse. Returns the Program AST."""
    return parse(lex(src), options=options)
