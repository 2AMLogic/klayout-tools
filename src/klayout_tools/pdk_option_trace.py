"""Which scope supplies the mapping the runner turns into ``-rd`` flags (#10314).

A mapping is evidence of what the variant selects only when the runner is shown
to pass it to KLayout, so the link is followed backwards over one bounded
shape: the single ``f"-rd {k}={v}" for k, v in NAME.items()``, its text handed
unconditionally to every process the runner launches, and ``NAME`` traced through single
assignments, ``.copy()`` and single-caller parameters to the scope that builds
it, unchanged by a scope once that link has read it, so what is read of the
mapping is what the flags held. Anything else traces to nothing. Nodes are
read; nothing is evaluated.
"""

from __future__ import annotations

import ast
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal, NamedTuple

_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_LAUNCHERS = frozenset({"check_call", "check_output", "run", "call", "Popen", "system"})
_MAX_HOPS = 8
#: List methods that drop part of what a command already holds.
_DROPPING = frozenset({"clear", "pop", "remove"})
#: Mapping methods that change it.
_MUTATORS = frozenset(
    {"update", "pop", "popitem", "clear", "setdefault", "__setitem__"}
)
# A shell command is text. A direct launch needs separately tokenized
# arguments. Fragments such as `["-rd key=value"]` need joining and splitting.
_Form = Literal["text", "argv", "fragments"]
_TEXT_METHODS: dict[str, _Form] = {"split": "argv", "strip": "text"}


class Supplier(NamedTuple):
    """Where the mapping behind the ``-rd`` flags comes from."""

    #: Each ``(module or function, name)`` the mapping is held under.
    names: frozenset[tuple[ast.AST, str]]
    #: The function whose return value it is, if it comes from a call.
    function: ast.AST | None


def flag_supplier(
    tree: ast.Module, escapes: Callable[[ast.Name], bool]
) -> Supplier | None:
    """The mapping behind the ``-rd`` flags, ``None`` when it is not shown.
    ``escapes`` says whether a use of a mapping's name may change it."""
    return _Trace(tree, escapes).supplier()


def _flag_source(node: ast.AST) -> ast.Name | None:
    """``NAME`` of ``f"-rd {k}={v}" for k, v in NAME.items()``."""
    if not isinstance(node, (ast.GeneratorExp, ast.ListComp)):
        return None
    loop, text = node.generators[0], node.elt
    source = loop.iter
    if not (
        len(node.generators) == 1
        and not loop.ifs
        and isinstance(loop.target, ast.Tuple)
        and len(loop.target.elts) == 2
        and isinstance(source, ast.Call)
        and not source.args
        and isinstance(source.func, ast.Attribute)
        and source.func.attr == "items"
        and isinstance(source.func.value, ast.Name)
        and isinstance(text, ast.JoinedStr)
        and all(
            part.conversion == -1 and part.format_spec is None
            for part in text.values
            if isinstance(part, ast.FormattedValue)
        )
    ):
        return None
    # Names are compared as strings: before Python 3.13 a constructed node has
    # no `ctx`, so it never equals a parsed one.
    key, value = (_name(target) for target in loop.target.elts)
    parts = [
        _name(part.value) if isinstance(part, ast.FormattedValue) else part.value  # type: ignore[attr-defined]
        for part in text.values
    ]
    if key is None or value is None or parts != ["-rd ", key, "=", value]:
        return None
    return source.func.value


@dataclass
class _Carriers:
    """What is known to carry the flags."""

    builder: ast.AST
    scope: dict[ast.AST, ast.AST]
    names: dict[tuple[ast.AST, str], _Form] = field(default_factory=dict)
    functions: dict[str, _Form] = field(default_factory=dict)

    def form(self, value: ast.expr) -> _Form | None:
        """How ``value`` carries the flags, if every way of building it does."""
        if value is self.builder:
            return "fragments"
        if isinstance(value, ast.Name):
            return self.names.get((self.scope[value], value.id))
        if isinstance(value, ast.IfExp):
            then = self.form(value.body)
            return then if then == self.form(value.orelse) else None
        if isinstance(value, ast.Call):
            return self.call_form(value)
        return self.expression_form(value)

    def expression_form(self, value: ast.expr) -> _Form | None:
        if isinstance(value, ast.JoinedStr):
            return (
                "text"
                if any(
                    self.form(part.value) == "text"
                    for part in value.values
                    if isinstance(part, ast.FormattedValue)
                    and part.format_spec is None
                    and part.conversion == -1
                )
                else None
            )
        if isinstance(value, ast.BinOp) and isinstance(value.op, ast.Add):
            left, right = self.form(value.left), self.form(value.right)
            return "argv" if "argv" in (left, right) else left or right
        if isinstance(value, (ast.List, ast.Tuple)):
            if any(
                isinstance(item, ast.Starred) and self.form(item.value) == "argv"
                for item in value.elts
            ):
                return "argv"
            if any(self.form(item) == "text" for item in value.elts):
                return "fragments"
        return None

    def call_form(self, node: ast.Call) -> _Form | None:
        func, args = node.func, node.args
        if isinstance(func, ast.Name) and func.id in self.functions:
            return self.functions[func.id]
        if node.keywords:
            return None
        if isinstance(func, ast.Name) and len(args) == 1:
            form = self.form(args[0])
            if (
                func.id == "str"
                and form == "text"
                or func.id in ("list", "tuple")
                and form != "text"
            ):
                return form
        if isinstance(func, ast.Attribute):
            return self.method_form(func, args)
        return None

    def method_form(self, func: ast.Attribute, args: list[ast.expr]) -> _Form | None:
        if not args and self.form(func.value) == "text":
            return _TEXT_METHODS.get(func.attr)
        if len(args) == 1:
            form = self.form(args[0])
            if func.attr == "split" and _name(func.value) == "shlex" and form == "text":
                return "argv"
            if (
                func.attr == "join"
                and isinstance(func.value, ast.Constant)
                and func.value.value == " "
                and form in ("argv", "fragments")
            ):
                return "text"
        return None


def _name(node: ast.AST) -> str | None:
    return node.id if isinstance(node, ast.Name) else None


def _writes(node: ast.AST, name: str) -> bool:
    """Whether ``node`` rebinds ``name`` or changes the mapping it holds."""
    if isinstance(node, ast.Name):
        return node.id == name and not isinstance(node.ctx, ast.Load)
    if isinstance(node, ast.Subscript):
        return _name(node.value) == name and not isinstance(node.ctx, ast.Load)
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in _MUTATORS
        and _name(node.func.value) == name
    )


def _called(node: ast.Call) -> str | None:
    func = node.func
    if isinstance(func, ast.Attribute):
        return func.attr
    return func.id if isinstance(func, ast.Name) else None


def _delivers(node: ast.Call, flags: _Carriers) -> bool:
    """Check the executed command, accounting for subprocess's shell mode."""
    kwargs = {kw.arg: kw.value for kw in node.keywords}
    if len(node.args) > 1 or None in kwargs:
        return False
    if _called(node) == "system":
        command = node.args[0] if node.args else kwargs.get("command")
        return command is not None and flags.form(command) == "text"
    command = node.args[0] if node.args else kwargs.get("args")
    shell = kwargs.get("shell", ast.Constant(False))
    # With shell=True, extra items in a sequence are parameters to the shell,
    # so only a command string is accepted as evidence.
    if (
        command is None
        or not isinstance(shell, ast.Constant)
        or type(shell.value) is not bool
    ):
        return False
    return flags.form(command) == ("text" if shell.value else "argv")


class _Trace:
    def __init__(self, tree: ast.Module, escapes: Callable[[ast.Name], bool]) -> None:
        self.tree = tree
        self.escapes = escapes
        self.nodes: list[ast.AST] = []
        #: The function (or module) each node's names belong to.
        self.scope: dict[ast.AST, ast.AST] = {}
        #: The function each parameter belongs to.
        self.owner: dict[ast.AST, ast.AST] = {}
        #: The statement each node is part of.
        self.statement: dict[ast.AST, ast.stmt] = {}
        #: The names the traced mapping is held under.
        self.held: set[tuple[ast.AST, str]] = set()
        pending: list[tuple[ast.AST, ast.AST]] = [(tree, tree)]
        while pending:
            node, scope = pending.pop()
            self.nodes.append(node)
            self.scope[node] = scope
            inner = node if isinstance(node, _FUNCTIONS) else scope
            if isinstance(node, _FUNCTIONS):
                args = node.args
                every = [*args.posonlyargs, *args.args, *args.kwonlyargs]
                every += [a for a in (args.vararg, args.kwarg) if a is not None]
                self.owner.update(dict.fromkeys(every, node))
            for child in ast.iter_child_nodes(node):
                pending.append((child, inner))
                part_of = child if isinstance(child, ast.stmt) else None
                part_of = part_of or self.statement.get(node)
                if part_of is not None:
                    self.statement[child] = part_of

    def supplier(self) -> Supplier | None:
        builders = [
            (node, source)
            for node in self.nodes
            if (source := _flag_source(node)) is not None
        ]
        if len(builders) != 1 or self._other_flags():
            return None
        builder, source = builders[0]
        if not self._delivered(builder):
            return None
        return self._origin(self.scope[builder], source, _MAX_HOPS)

    def _changed_since(self, scope: ast.AST, use: ast.Name) -> bool:
        """Whether ``scope`` may change the mapping after ``use`` has read it,
        leaving what is read of it other than what the flags were given."""
        read_at = (use.lineno, use.col_offset)
        return any(
            (end.end_lineno, end.end_col_offset) > read_at
            for node in self.nodes
            if self.scope[node] is scope and _writes(node, use.id)
            for end in [self.statement[node]]
        )

    def _other_flags(self) -> bool:
        """Whether a second string, not a docstring, spells a ``-rd`` flag."""
        prose = {node.value for node in self.nodes if isinstance(node, ast.Expr)}
        flags = [
            node
            for node in self.nodes
            if isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and "-rd" in node.value
            and node not in prose
        ]
        return len(flags) != 1

    def _delivered(self, builder: ast.AST) -> bool:
        """Whether every process the runner launches is given the flags,
        however its conditions turn out."""
        flags = _Carriers(builder, self.scope)
        self._spread(flags)
        launches = [
            node
            for node in self.nodes
            if isinstance(node, ast.Call) and _called(node) in _LAUNCHERS
        ]
        return bool(launches) and all(_delivers(node, flags) for node in launches)

    def _spread(self, flags: _Carriers) -> None:
        """Follow the flags into names and function results."""
        stored = self._stores()
        definitions = [node for node in self.nodes if isinstance(node, _FUNCTIONS)]
        for _ in range(_MAX_HOPS):
            for node in self.nodes:
                if isinstance(node, ast.Assign) and (form := flags.form(node.value)):
                    scope = self.scope[node]
                    flags.names.update(
                        {
                            (scope, t.id): form
                            for t in node.targets
                            if isinstance(t, ast.Name) and stored[scope, t.id] == 1
                        }
                    )
            for name in {d.name for d in definitions}:
                forms = {self._gives(d, flags) for d in definitions if d.name == name}
                if len(forms) == 1 and (form := next(iter(forms))) is not None:
                    flags.functions[name] = form

    def _gives(self, function: ast.AST, flags: _Carriers) -> _Form | None:
        """The form in which every call of ``function`` returns the flags."""
        if (
            isinstance(function, ast.FunctionDef)
            and not function.decorator_list
            and isinstance(function.body[-1], ast.Return)
        ):
            forms = {
                flags.form(node.value) if node.value is not None else None
                for node in self.nodes
                if isinstance(node, ast.Return) and self.scope[node] is function
            }
            if len(forms) == 1:
                return next(iter(forms))
        return None

    def _stores(self) -> Counter[tuple[ast.AST, str]]:
        """How often each scope's name may be given or lose a value: one that
        does so more than once may no longer hold the flags."""
        stored: Counter[tuple[ast.AST, str]] = Counter()
        for node in self.nodes:
            scope = self.scope[node]
            if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
                stored[scope, node.id] += 1
            elif isinstance(node, ast.arg) and node in self.owner:
                # The function's own name, not one of the scope around it.
                stored[self.owner[node], node.arg] += 1
            elif isinstance(node, ast.Subscript) and not isinstance(node.ctx, ast.Load):
                if isinstance(node.value, ast.Name):
                    stored[scope, node.value.id] += 1
            elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                target = node.func.value
                if node.func.attr in _DROPPING and isinstance(target, ast.Name):
                    stored[scope, target.id] += 1
            elif isinstance(node, (ast.Global, ast.Nonlocal)):
                # Rebound from another scope, at a time not read.
                for name in node.names:
                    stored.update({(s, name): 2 for s in {self.tree, scope}})
        return stored

    def _origin(self, scope: ast.AST, use: ast.Name, hops: int) -> Supplier | None:
        """Where the mapping ``use`` names is built."""
        name = use.id
        self.held.add((scope, name))
        mine = [
            node
            for node in self.nodes
            if isinstance(node, ast.Name)
            and node.id == name
            and self.scope[node] is scope
        ]
        # Any other use that may change the mapping breaks the link.
        if (
            hops == 0
            or any(
                node is not use
                and isinstance(node.ctx, ast.Load)
                and self.escapes(node)
                for node in mine
            )
            or self._changed_since(scope, use)
        ):
            return None
        stores = [node for node in mine if not isinstance(node.ctx, ast.Load)]
        if isinstance(scope, _FUNCTIONS):
            params = [a.arg for a in [*scope.args.posonlyargs, *scope.args.args]]
            if name in params:
                return None if stores else self._argument(scope, params, name, hops - 1)
        values = [
            node.value
            for node in self.nodes
            if isinstance(node, ast.Assign)
            and len(node.targets) == 1
            and node.targets[0] in stores
        ]
        if len(stores) != 1 or len(values) != 1:
            return None
        return self._built(scope, values[0], hops - 1)

    def _built(self, scope: ast.AST, value: ast.expr, hops: int) -> Supplier | None:
        if isinstance(value, ast.Dict):
            return Supplier(frozenset(self.held), None)
        if not isinstance(value, ast.Call):
            return None
        func = value.func
        if isinstance(func, ast.Attribute):
            if func.attr == "copy" and isinstance(func.value, ast.Name):
                return self._origin(scope, func.value, hops)
            return None
        if not isinstance(func, ast.Name):
            return None
        if func.id == "dict":
            if len(value.args) == 1 and isinstance(value.args[0], ast.Name):
                # A keyword overrides what the copied mapping holds.
                if value.keywords:
                    return None
                return self._origin(scope, value.args[0], hops)
            return Supplier(frozenset(self.held), None)
        return self._function(func.id)

    def _function(self, name: str) -> Supplier | None:
        found = [
            node
            for node in self.nodes
            if isinstance(node, _FUNCTIONS) and node.name == name
        ]
        if len(found) != 1:
            return None
        return Supplier(frozenset(self.held), found[0])

    def _argument(
        self, function: ast.AST, params: list[str], name: str, hops: int
    ) -> Supplier | None:
        """Follow parameter ``name`` to the function's only caller."""
        uses = [
            node
            for node in self.nodes
            if isinstance(node, ast.Name) and node.id == function.name  # type: ignore[attr-defined]
        ]
        calls = [
            node
            for node in self.nodes
            if isinstance(node, ast.Call) and node.func in uses
        ]
        if len(uses) != 1 or len(calls) != 1:
            return None
        index = params.index(name)
        given = [k.value for k in calls[0].keywords if k.arg == name]
        given += calls[0].args[index : index + 1]
        if len(given) != 1 or not isinstance(given[0], ast.Name):
            return None
        return self._origin(self.scope[calls[0]], given[0], hops)
