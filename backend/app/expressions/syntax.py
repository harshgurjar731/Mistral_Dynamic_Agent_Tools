"""
The expression language's syntax: a subset of CEL (design §9.5).

    lines.all(l, l.rejected_qty == 0) ? 'accepted' : 'partial'
    sum(lines.filter(l, l.reject_reason == 'damaged').map(l, decimal(l.rejected_qty) * l.unit_price))
    shipment.shipment_status in ['planned', 'picking']

Literals: integers, decimals (``1.5``), strings in single or double quotes,
``true``, ``false``, ``null``, lists ``[a, b]`` and maps ``{'k': v}``.
Operators, loosest first: ``?:``, ``||``, ``&&``, ``== != < <= > >= in``,
``+ -``, ``* / %``, unary ``! -``, then member ``.f``, index ``[i]`` and calls.
``x.f(a)`` is the same call as ``f(x, a)``. Macros bind a variable:
``all exists exists_one map filter sort_by group_by index_by sum_by`` and
``has(a.b)``.

There are no assignments, loops, imports or attribute access beyond data:
an expression can only compute a value from its inputs.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional

MAX_LENGTH = 4000
MAX_DEPTH = 64

#: Macros: method-style calls whose first argument is a bound variable name.
MACROS = {"all", "exists", "exists_one", "map", "filter", "sort_by", "group_by", "index_by", "sum_by"}


class ExpressionError(ValueError):
    """A syntax, type or evaluation error, with the position when known."""

    def __init__(self, message: str, pos: Optional[int] = None):
        super().__init__(message if pos is None else f"{message} (at {pos})")
        self.reason = message
        self.pos = pos


# ── Tree ──────────────────────────────────────────────────────────────────


@dataclass
class Node:
    pos: int = field(default=0, compare=False)


@dataclass
class Lit(Node):
    value: Any = None
    is_decimal: bool = False


@dataclass
class Ident(Node):
    name: str = ""


@dataclass
class Member(Node):
    target: Node = None
    name: str = ""


@dataclass
class Index(Node):
    target: Node = None
    index: Node = None


@dataclass
class Call(Node):
    name: str = ""
    args: list = field(default_factory=list)


@dataclass
class Macro(Node):
    name: str = ""
    target: Node = None
    var: str = ""
    args: list = field(default_factory=list)


@dataclass
class Has(Node):
    target: Member = None


@dataclass
class Unary(Node):
    op: str = ""
    operand: Node = None


@dataclass
class Binary(Node):
    op: str = ""
    left: Node = None
    right: Node = None


@dataclass
class Cond(Node):
    test: Node = None
    then: Node = None
    other: Node = None


@dataclass
class ListLit(Node):
    items: list = field(default_factory=list)


@dataclass
class MapLit(Node):
    entries: list = field(default_factory=list)      # [(key node, value node)]


# ── Tokens ────────────────────────────────────────────────────────────────

_TOKEN = re.compile(r"""
    (?P<ws>\s+)
  | (?P<num>\d+\.\d+|\d+)
  | (?P<str>'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")
  | (?P<name>[A-Za-z_][A-Za-z0-9_]*)
  | (?P<op>\|\||&&|==|!=|<=|>=|[-+*/%<>!?:.,()\[\]{}])
""", re.VERBOSE)

_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", "'": "'", '"': '"'}


@dataclass
class Tok:
    kind: str
    text: str
    pos: int


def tokens(text: str) -> list[Tok]:
    out: list[Tok] = []
    pos = 0
    while pos < len(text):
        m = _TOKEN.match(text, pos)
        if not m:
            hint = ""
            if text[pos] == "=":
                hint = ("; compare with ==. There is no assignment or => arrow: name a value in"
                        " 'let', and give a macro its variable as in list.map(x, x.field)")
            raise ExpressionError(f"unexpected character {text[pos]!r}{hint}", pos)
        kind = m.lastgroup
        if kind != "ws":
            out.append(Tok(kind, m.group(), pos))
        pos = m.end()
    out.append(Tok("end", "", len(text)))
    return out


def _unquote(raw: str, pos: int) -> str:
    body, out, i = raw[1:-1], [], 0
    while i < len(body):
        c = body[i]
        if c == "\\":
            if i + 1 >= len(body):
                raise ExpressionError("bad escape in string", pos + i)
            # An escape the language does not define keeps its backslash, so a
            # regex such as '\d{4}-\d{2}' reads as written.
            nxt = body[i + 1]
            out.append(_ESCAPES[nxt] if nxt in _ESCAPES else "\\" + nxt)
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


# ── Parser ────────────────────────────────────────────────────────────────

_REL = {"==", "!=", "<", "<=", ">", ">=", "in"}
_RESERVED = {"true", "false", "null", "in", "as", "break", "const", "continue", "else", "for", "function",
             "if", "import", "let", "loop", "package", "namespace", "return", "var", "void", "while"}


class _Parser:
    def __init__(self, text: str):
        self.toks = tokens(text)
        self.i = 0
        self.depth = 0

    def peek(self, k: int = 0) -> Tok:
        return self.toks[min(self.i + k, len(self.toks) - 1)]

    def take(self, text: Optional[str] = None, kind: Optional[str] = None) -> Tok:
        tok = self.peek()
        if (text is not None and tok.text != text) or (kind is not None and tok.kind != kind) \
                or (text is not None and tok.kind not in ("op", "name")):
            want = text or kind
            got = tok.text or "the end"
            raise ExpressionError(f"expected {want!r}, found {got!r}", tok.pos)
        self.i += 1
        return tok

    def at(self, text: str) -> bool:
        tok = self.peek()
        return tok.text == text and tok.kind in ("op", "name")

    def nest(self):
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise ExpressionError("the expression is nested too deeply", self.peek().pos)

    def unnest(self):
        self.depth -= 1

    def expr(self) -> Node:
        self.nest()
        test = self.or_()
        if self.at("?"):
            pos = self.take("?").pos
            then = self.or_()
            self.take(":")
            other = self.expr()
            test = Cond(pos=pos, test=test, then=then, other=other)
        self.unnest()
        return test

    def or_(self) -> Node:
        left = self.and_()
        while self.at("||"):
            pos = self.take("||").pos
            left = Binary(pos=pos, op="||", left=left, right=self.and_())
        return left

    def and_(self) -> Node:
        left = self.rel()
        while self.at("&&"):
            pos = self.take("&&").pos
            left = Binary(pos=pos, op="&&", left=left, right=self.rel())
        return left

    def rel(self) -> Node:
        left = self.add()
        while self.peek().text in _REL and self.peek().kind in ("op", "name"):
            tok = self.take(self.peek().text)
            left = Binary(pos=tok.pos, op=tok.text, left=left, right=self.add())
        return left

    def add(self) -> Node:
        left = self.mul()
        while self.peek().text in ("+", "-") and self.peek().kind == "op":
            tok = self.take(self.peek().text)
            left = Binary(pos=tok.pos, op=tok.text, left=left, right=self.mul())
        return left

    def mul(self) -> Node:
        left = self.unary()
        while self.peek().text in ("*", "/", "%") and self.peek().kind == "op":
            tok = self.take(self.peek().text)
            left = Binary(pos=tok.pos, op=tok.text, left=left, right=self.unary())
        return left

    def unary(self) -> Node:
        if self.peek().text in ("!", "-") and self.peek().kind == "op":
            tok = self.take(self.peek().text)
            self.nest()
            operand = self.unary()
            self.unnest()
            if tok.text == "-" and isinstance(operand, Lit) and isinstance(operand.value, (int, str)) \
                    and not isinstance(operand.value, bool) and (operand.is_decimal or isinstance(operand.value, int)):
                if isinstance(operand.value, int):
                    return Lit(pos=tok.pos, value=-operand.value)
                return Lit(pos=tok.pos, value="-" + operand.value, is_decimal=True)
            return Unary(pos=tok.pos, op=tok.text, operand=operand)
        return self.member()

    def args(self) -> list:
        self.take("(")
        out = []
        if not self.at(")"):
            out.append(self.expr())
            while self.at(","):
                self.take(",")
                out.append(self.expr())
        self.take(")")
        return out

    def member(self) -> Node:
        node = self.primary()
        while True:
            if self.at("."):
                self.take(".")
                tok = self.take(kind="name")
                if self.at("("):
                    if tok.text in MACROS:
                        node = self.macro(tok, node)
                    else:
                        node = Call(pos=tok.pos, name=tok.text, args=[node, *self.args()])
                else:
                    node = Member(pos=tok.pos, target=node, name=tok.text)
            elif self.at("["):
                pos = self.take("[").pos
                index = self.expr()
                self.take("]")
                node = Index(pos=pos, target=node, index=index)
            else:
                return node

    def macro(self, tok: Tok, target: Node) -> Node:
        self.take("(")
        var = self.take(kind="name")
        if var.text in _RESERVED:
            raise ExpressionError(f"'{var.text}' cannot name a variable", var.pos)
        args = []
        while self.at(","):
            self.take(",")
            args.append(self.expr())
        self.take(")")
        want = {"map": (1, 2)}.get(tok.text, (1, 1))
        if not want[0] <= len(args) <= want[1]:
            raise ExpressionError(f"{tok.text}({var.text}, …) takes {want[0]}"
                                  + (f" or {want[1]}" if want[1] != want[0] else "")
                                  + " expression(s) after the variable", tok.pos)
        return Macro(pos=tok.pos, name=tok.text, target=target, var=var.text, args=args)

    def primary(self) -> Node:
        tok = self.peek()
        if tok.kind == "num":
            self.i += 1
            if "." in tok.text:
                return Lit(pos=tok.pos, value=tok.text, is_decimal=True)
            return Lit(pos=tok.pos, value=int(tok.text))
        if tok.kind == "str":
            self.i += 1
            return Lit(pos=tok.pos, value=_unquote(tok.text, tok.pos))
        if tok.kind == "name":
            self.i += 1
            if tok.text in ("true", "false"):
                return Lit(pos=tok.pos, value=tok.text == "true")
            if tok.text == "null":
                return Lit(pos=tok.pos, value=None)
            if tok.text == "has" and self.at("("):
                self.take("(")
                target = self.expr()
                self.take(")")
                if not isinstance(target, Member):
                    raise ExpressionError("has() takes a field: has(x.field)", tok.pos)
                return Has(pos=tok.pos, target=target)
            if self.at("("):
                if tok.text in MACROS:
                    raise ExpressionError(f"{tok.text} is written as list.{tok.text}(x, …)", tok.pos)
                return Call(pos=tok.pos, name=tok.text, args=self.args())
            if tok.text in _RESERVED:
                raise ExpressionError(f"'{tok.text}' is reserved", tok.pos)
            return Ident(pos=tok.pos, name=tok.text)
        if tok.text == "(" and tok.kind == "op":
            self.take("(")
            inner = self.expr()
            self.take(")")
            return inner
        if tok.text == "[" and tok.kind == "op":
            pos = self.take("[").pos
            items = []
            if not self.at("]"):
                items.append(self.expr())
                while self.at(","):
                    self.take(",")
                    if self.at("]"):
                        break
                    items.append(self.expr())
            self.take("]")
            return ListLit(pos=pos, items=items)
        if tok.text == "{" and tok.kind == "op":
            pos = self.take("{").pos
            entries = []
            if not self.at("}"):
                while True:
                    key = self.expr()
                    self.take(":")
                    entries.append((key, self.expr()))
                    if not self.at(","):
                        break
                    self.take(",")
                    if self.at("}"):
                        break
            self.take("}")
            return MapLit(pos=pos, entries=entries)
        raise ExpressionError(f"unexpected {tok.text or 'end of expression'!r}", tok.pos)


def parse(text: str) -> Node:
    if not isinstance(text, str) or not text.strip():
        raise ExpressionError("the expression is empty")
    if len(text) > MAX_LENGTH:
        raise ExpressionError(f"the expression is longer than {MAX_LENGTH} characters")
    p = _Parser(text)
    node = p.expr()
    if p.peek().kind != "end":
        raise ExpressionError(f"unexpected {p.peek().text!r} after the expression", p.peek().pos)
    return node
