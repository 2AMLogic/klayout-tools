"""Which runset a variant's LVS runner launches, read from its syntax tree.

Issue #10314. The runner's ``-rd`` switches say something only about the file
it hands to ``klayout -r``, and a file name does not identify that file: two
directories may each hold a ``gf180mcu.lvs``. So every ``-r`` argument is
resolved to a path relative to the runner's directory. Nothing is executed.

The argument is read after a ``-r`` in a command string (literal or f-string)
or as the element after ``"-r"`` in an argument list, and followed through the
path spellings a runner uses: literals, ``os.path`` and ``pathlib`` joins
anchored on ``__file__``, a name assigned once, and a parameter, at every call
of its function. Only a path anchored on ``__file__`` names a deck: a relative
one is read from the child process's working directory, which the launch need
not leave at the runner's. Anything else is unresolved, and the pairing is then
unknown.
"""

from __future__ import annotations

import ast
import itertools
import posixpath
import re

#: Stands for the runner's own directory while a path is being built, deep
#: enough that a path climbing out of it does not stop at the root.
_HERE = "/<up>" * 16 + "/<runner-dir>"
#: Bounds on the names followed and the alternatives kept.
_MAX_HOPS = 8
_MAX_VALUES = 16
#: Calls that leave the path they are given unchanged.
_SAME_PATH = frozenset({"normpath", "fspath", "str", "Path"})

_Function = (ast.FunctionDef, ast.AsyncFunctionDef)


def launched_runsets(tree: ast.Module) -> frozenset[str] | None:
    """The paths, relative to the runner's directory, of every ``-r`` argument
    in ``tree``: ``None`` when one cannot be resolved, empty when there is no
    ``-r`` to read."""
    reader = _Reader(tree)
    found: set[str] = set()
    for node, parts in reader.arguments():
        values = None if parts is None else reader.join(parts, node, "", 0)
        if values is None or not all(v.startswith(f"{_HERE}/") for v in values):
            return None
        found.update(posixpath.relpath(value, _HERE) for value in values)
    return frozenset(found)


class _Reader:
    """``tree`` with what is needed to follow a name back to its values."""

    def __init__(self, tree: ast.Module) -> None:
        self.tree = tree
        self.nodes = list(ast.walk(tree))
        #: The function (else the module) each node belongs to.
        self.scope: dict[ast.AST, ast.AST] = {}
        self.parent: dict[ast.AST, ast.AST] = {}
        pending: list[tuple[ast.AST, ast.AST]] = [(tree, tree)]
        while pending:
            node, scope = pending.pop()
            inner = node if isinstance(node, _Function) else scope
            for child in ast.iter_child_nodes(node):
                self.scope[child], self.parent[child] = inner, node
                pending.append((child, inner))

    # -- where a `-r` argument is written ---------------------------------- #

    def arguments(self):
        """``(node, parts)`` per ``-r``: the literal strings and expressions
        that make up its argument, ``None`` when that is not shown."""
        for node in self.nodes:
            parent = self.parent.get(node)
            # A docstring or bare string launches nothing.
            if isinstance(parent, (ast.Expr, ast.JoinedStr)):
                continue
            if isinstance(node, ast.Constant) and node.value == "-r":
                yield from self._element_after(node, parent)
            elif isinstance(node, ast.JoinedStr) or (
                isinstance(node, ast.Constant) and isinstance(node.value, str)
            ):
                yield from ((node, parts) for parts in _after_switch(node))

    def _element_after(self, node: ast.AST, parent: ast.AST | None):
        """The argument following a ``"-r"`` that is an item of its own."""
        if isinstance(parent, (ast.List, ast.Tuple)):
            rest = parent.elts[parent.elts.index(node) + 1 :]  # type: ignore[arg-type]
            yield node, [rest[0]] if rest else None
        # An option the runner itself accepts is not one it passes on.
        elif not (
            isinstance(parent, ast.Call) and _called(parent.func) == "add_argument"
        ):
            yield node, None

    # -- what an argument resolves to -------------------------------------- #

    def join(self, parts, node: ast.AST, separator: str, hops: int) -> set[str] | None:
        """Every string ``parts`` may spell, joined by ``separator`` as path
        components (``"/"``) or as text (``""``)."""
        choices = []
        for part in parts:
            values = (
                {part} if isinstance(part, str) else self.values(part, node, hops + 1)
            )
            if values is None:
                return None
            choices.append(sorted(values))
        if not choices:
            return None
        found: set[str] = set()
        for combination in itertools.product(*choices):
            found.add(
                posixpath.join(*combination) if separator else "".join(combination)
            )
            if len(found) > _MAX_VALUES:
                return None
        return found

    def values(self, node: ast.expr, at: ast.AST, hops: int) -> set[str] | None:
        """Every path ``node`` may evaluate to, ``None`` when not shown."""
        if hops > _MAX_HOPS:
            return None
        if isinstance(node, ast.Constant):
            return {node.value} if isinstance(node.value, str) else None
        if isinstance(node, ast.Name):
            if node.id == "__file__":
                return {f"{_HERE}/run_lvs.py"}
            return self._bound(node.id, self.scope.get(at, self.tree), hops)
        if isinstance(node, ast.JoinedStr):
            parts = _template_parts(node)
            return None if parts is None else self.join(parts, at, "", hops)
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Div)):
            separator = "/" if isinstance(node.op, ast.Div) else ""
            return self.join([node.left, node.right], at, separator, hops)
        if isinstance(node, ast.Attribute) and node.attr == "parent":
            return self._parents(node.value, at, hops, pure=True)
        if isinstance(node, ast.Call) and not node.keywords:
            return self._call(node, at, hops)
        return None

    def _call(self, node: ast.Call, at: ast.AST, hops: int) -> set[str] | None:
        name, args = _called(node.func), list(node.args)
        if name in ("resolve", "absolute") and not args:
            func = node.func
            return (
                self._absolute(func.value, at, hops)
                if isinstance(func, ast.Attribute)
                else None
            )
        if name in ("abspath", "realpath") and len(args) == 1:
            return self._absolute(args[0], at, hops)
        if name == "dirname" and len(args) == 1:
            return self._parents(args[0], at, hops)
        if name == "joinpath" and isinstance(node.func, ast.Attribute):
            return self.join([node.func.value, *args], at, "/", hops)
        if name == "join" or (name == "Path" and len(args) > 1):
            return self.join(args, at, "/", hops)
        if name in _SAME_PATH and len(args) == 1:
            return self.values(args[0], at, hops + 1)
        return None

    def _absolute(self, node: ast.expr, at: ast.AST, hops: int) -> set[str] | None:
        """``node`` made absolute: unchanged when it is, else not shown, since
        the working directory would anchor it."""
        values = self.values(node, at, hops + 1)
        if values is None or not all(map(posixpath.isabs, values)):
            return None
        return values

    def _parents(
        self, node: ast.expr, at: ast.AST, hops: int, *, pure: bool = False
    ) -> set[str] | None:
        """``os.path.dirname``, or with ``pure`` pathlib's ``.parent``. Written
        as ``..`` so a path above the runner's directory stays anchored."""
        values = self.values(node, at, hops + 1)
        if values is None:
            return None
        return {
            v.rstrip("/")
            if v.endswith("/") and not pure
            else posixpath.join(v.rstrip("/"), "..")
            for v in values
        }

    def _bound(self, name: str, scope: ast.AST, hops: int) -> set[str] | None:
        """The values of ``name`` as read in ``scope``."""
        if isinstance(scope, _Function):
            arguments = scope.args
            params = [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs]
            stores = self._stores(name, scope)
            if any(param.arg == name for param in params):
                return None if stores else self._passed(name, scope, hops)
            if stores:
                return self._assigned(name, scope, stores, hops)
        stores = self._stores(name, self.tree)
        # A `global` statement lets a function rebind the module's name.
        if any(isinstance(n, ast.Global) and name in n.names for n in self.nodes):
            return None
        return self._assigned(name, self.tree, stores, hops)

    def _stores(self, name: str, scope: ast.AST) -> list[ast.Name]:
        return [
            node
            for node in self.nodes
            if isinstance(node, ast.Name)
            and node.id == name
            and not isinstance(node.ctx, ast.Load)
            and self.scope.get(node) is scope
        ]

    def _assigned(
        self, name: str, scope: ast.AST, stores: list[ast.Name], hops: int
    ) -> set[str] | None:
        if len(stores) != 1:
            return None
        statement = self.parent.get(stores[0])
        if not isinstance(statement, ast.Assign) or stores[0] not in statement.targets:
            return None
        return self.values(statement.value, statement, hops + 1)

    def _passed(self, name: str, function: ast.AST, hops: int) -> set[str] | None:
        """The values every call of ``function`` passes for ``name``."""
        assert isinstance(function, _Function)
        uses = [
            node
            for node in self.nodes
            if isinstance(node, ast.Name) and node.id == function.name
        ]
        positional = [*function.args.posonlyargs, *function.args.args]
        names = [param.arg for param in positional]
        found: set[str] = set()
        for use in uses:
            call = self.parent.get(use)
            # A function handed on may be called with anything.
            if not isinstance(call, ast.Call) or call.func is not use:
                return None
            argument = next(
                (word.value for word in call.keywords if word.arg == name), None
            )
            if argument is None and name in names:
                index = names.index(name)
                before = call.args[: index + 1]
                if len(before) > index and not any(
                    isinstance(item, ast.Starred) for item in before
                ):
                    argument = before[index]
            values = None if argument is None else self.values(argument, call, hops + 1)
            if values is None:
                return None
            found |= values
        return found if uses and len(found) <= _MAX_VALUES else None


def _called(func: ast.expr) -> str | None:
    if isinstance(func, ast.Attribute):
        return func.attr
    return func.id if isinstance(func, ast.Name) else None


def _template_parts(node: ast.expr) -> list | None:
    """An f-string as literal strings and expressions, ``None`` when a value is
    reformatted."""
    if isinstance(node, ast.Constant):
        return [node.value]
    assert isinstance(node, ast.JoinedStr)
    parts: list = []
    for part in node.values:
        if isinstance(part, ast.Constant):
            parts.append(part.value)
        elif (
            isinstance(part, ast.FormattedValue)
            and part.conversion == -1
            and part.format_spec is None
        ):
            parts.append(part.value)
        else:
            return None
    return parts


def _after_switch(node: ast.expr):
    """The parts of each word that follows a ``-r`` word of the string
    ``node``, ``None`` for a ``-r`` whose argument is not in the string."""
    pieces = (
        node.values if isinstance(node, ast.JoinedStr) else [node]  # a plain string
    )
    words: list[list] = [[]]
    for piece in pieces:
        if isinstance(piece, ast.Constant):
            for index, text in enumerate(re.split(r"\s", str(piece.value))):
                if index:
                    words.append([])
                if text:
                    words[-1].append(text)
        else:
            words[-1].append(piece)
    words = [word for word in words if word]
    for index, word in enumerate(words):
        if word != ["-r"]:
            continue
        following = words[index + 1] if index + 1 < len(words) else []
        yield _argument(following)


def _argument(word: list) -> list | None:
    """One command word as path parts, its surrounding quotes removed."""
    parts: list = []
    for piece in word:
        if isinstance(piece, str):
            parts.append(piece.strip("\"'"))
        elif piece.conversion == -1 and piece.format_spec is None:
            parts.append(piece.value)
        else:
            return None
    return parts or None
