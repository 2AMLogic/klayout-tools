"""The runner's syntax tree, walked for the switches it supplies (#10314).

The walk under :func:`klayout_tools.pdk_option_runner.read_runner`, which says
what counts as evidence. It reads nodes only; nothing is evaluated.
"""

from __future__ import annotations

import ast
from collections.abc import Iterator
from dataclasses import dataclass, field

#: Statements whose body is a scope of its own, walked separately.
_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
_WITH = (ast.With, ast.AsyncWith)
#: The spellings of the runner's variant option.
_SELECTOR_KEYS = ("--variant", "variant")
#: Methods that leave a mapping unchanged.
_READ_METHODS = frozenset({"get", "keys", "values", "items", "copy"})
#: Methods that write the one key their first argument names.
_KEY_METHODS = frozenset({"pop", "setdefault", "__setitem__"})
_METHODS = _READ_METHODS | _KEY_METHODS | {"update", "clear", "popitem"}
#: Calls that only report what they are given.
_REPORTING_CALLS = frozenset({"len", "sorted", "print", "str", "repr", "bool"})
_LOGGERS = frozenset({"logging", "logger", "log"})
#: Parents under which a mapping's name is read and nothing more.
_READING_PARENTS = (
    ast.Return,
    ast.Compare,
    ast.FormattedValue,
    ast.UnaryOp,
    ast.If,
    ast.While,
)
_DICTS = (ast.Dict, ast.DictComp)
_CONTAINERS = (ast.List, ast.ListComp, ast.Set, ast.SetComp)


def _both(first: bool | None, second: bool | None) -> bool | None:
    """Three-valued ``and``: ``None`` is a condition not decided here."""
    if first is False or second is False:
        return False
    return None if first is None or second is None else True


def _text(node: ast.AST | None) -> str | None:
    """The value of a string literal, else ``None``."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def _merged_keys(
    mappings: list[ast.expr], keywords: list[ast.keyword]
) -> list[str] | None:
    """The keys a dict merge writes, or ``None`` when they are not all literal."""
    keys: list[str] = []
    for keyword in keywords:
        if keyword.arg is None:
            return None
        keys.append(keyword.arg)
    for mapping in mappings:
        if not isinstance(mapping, ast.Dict):
            return None
        for node in mapping.keys:
            key = _text(node)
            if key is None:
                return None
            keys.append(key)
    return keys


def _is_call_of(node: ast.AST | None, names: frozenset[str] | set[str]) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in names
    )


def _display_keys(value: ast.expr | None) -> list[str] | None:
    """The keys of a freshly built dict, ``None`` for any other value."""
    if isinstance(value, ast.Dict):
        return _merged_keys([value], [])
    if isinstance(value, ast.Call) and _is_call_of(value, {"dict"}):
        return _merged_keys(value.args, value.keywords)
    return None


def _selector(node: ast.expr, bare_name: bool) -> list[str] | None:
    """The string methods applied to the runner's variant selector
    (``x["--variant"]``, ``x.get("--variant")``, ``x.variant`` or, when
    ``bare_name``, ``variant``), innermost first; ``None`` when ``node`` is not
    the selector. ``--reference-variant`` is not."""
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        if node.func.attr in ("upper", "lower", "strip") and not node.args:
            inner = _selector(node.func.value, bare_name)
            return None if inner is None else [*inner, node.func.attr]
        found = (
            node.func.attr == "get"
            and bool(node.args)
            and _text(node.args[0]) in _SELECTOR_KEYS
        )
    elif isinstance(node, ast.Subscript):
        found = _text(node.slice) in _SELECTOR_KEYS
    elif isinstance(node, ast.Attribute):
        found = node.attr == "variant"
    else:
        found = bare_name and isinstance(node, ast.Name) and node.id == "variant"
    return [] if found else None


def _aborts(node: ast.stmt) -> bool:
    """A direct raise or the usual Python process exit in a branch."""
    if isinstance(node, ast.Raise):
        return True
    if not isinstance(node, ast.Expr) or not isinstance(node.value, ast.Call):
        return False
    func = node.value.func
    return _is_call_of(node.value, {"exit", "quit"}) or (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and (func.value.id, func.attr) == ("sys", "exit")
    )


def _own_nodes(statements: list[ast.stmt]) -> Iterator[ast.AST]:
    """Every node of a scope, leaving out the scopes nested in it."""
    stack: list[ast.AST] = list(statements)
    while stack:
        node = stack.pop()
        if isinstance(node, _SCOPES):
            continue
        yield node
        stack.extend(ast.iter_child_nodes(node))


def _receivers(nodes: list[ast.AST], method: str) -> set[str]:
    """The names ``.<method>`` is taken from."""
    return {
        node.value.id
        for node in nodes
        if isinstance(node, ast.Attribute)
        and node.attr == method
        and isinstance(node.value, ast.Name)
    }


def _written(nodes: list[ast.AST]) -> set[str]:
    """The names a ``<name>[key]`` store or delete is made on."""
    return {
        node.value.id
        for node in nodes
        if isinstance(node, ast.Subscript)
        and not isinstance(node.ctx, ast.Load)
        and isinstance(node.value, ast.Name)
    }


@dataclass
class Reading:
    """What the runner's scopes show for the variant's possible spellings."""

    parents: dict[ast.AST, ast.AST]
    #: Whether a bare ``variant`` name only ever holds the selector.
    bare_name: bool
    #: Alternatives for each supplier. A function supplies its return
    #: values under ``None``, the module supplies mappings by name.
    suppliers: dict[tuple[ast.AST, str | None], list[dict[str, str | None]]] = field(
        default_factory=dict
    )
    #: Keys written to a mapping the writing scope did not build.
    foreign: set[str] = field(default_factory=set)
    #: Such a write whose keys are not listed was reached.
    foreign_unlisted: bool = False
    #: A supplied mapping may have changed in a way not read.
    opaque: bool = False
    selects_variant: bool = False
    #: Literal bindings read inside a branch that selects the variant.
    branch_bindings: int = 0

    @classmethod
    def of(cls, tree: ast.Module, keys: set[str]) -> Reading:
        nodes = list(ast.walk(tree))
        parents = {
            child: node for node in nodes for child in ast.iter_child_nodes(node)
        }
        bare_name = all(
            _selector(node.value, False) == []
            for node in nodes
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "variant"
                for target in node.targets
            )
        )
        reading = cls(parents, bare_name)
        scopes = [tree, *(node for node in nodes if isinstance(node, _SCOPES))]
        supplied: set[str] = set()
        for node in scopes:
            for spelling in keys:
                scope = _Scope(
                    reading, node.body, module=node is tree, spelling=spelling
                )
                scope.block(node.body, holds=True, selected=False)
                reading.add_suppliers(node, scope)
                supplied.update(scope.supplied)
        # A mapping declared `global`/`nonlocal` can be rebound from there.
        if any(
            supplied.intersection(node.names)
            for node in nodes
            if isinstance(node, (ast.Global, ast.Nonlocal))
        ):
            reading.foreign_unlisted = True
        return reading

    def add_suppliers(self, node: ast.AST, scope: _Scope) -> None:
        if isinstance(node, ast.Module):
            for name, mapping in scope.supplied.items():
                self.suppliers.setdefault((node, name), []).append(mapping)
        elif scope.returns:
            self.suppliers.setdefault((node, None), []).extend(scope.returns)

    def bindings(
        self, names: frozenset[tuple[ast.AST, str]], function: ast.AST | None
    ) -> dict[str, str]:
        """Read a binding only when every alternative at its source agrees.

        Distinct names on the flag path are successive sources (for example
        a returned mapping and a copy of it), with their writes combined.
        """
        if self.foreign_unlisted:
            return {}
        found: dict[str, set[str | None]] = {}
        for (scope, name), alternatives in self.suppliers.items():
            if not (name is None and scope is function or (scope, name) in names):
                continue
            for key in set().union(*alternatives):
                found.setdefault(key, set()).update(m.get(key) for m in alternatives)
        return {
            key: value
            for key, values in found.items()
            if len(values) == 1
            and key not in self.foreign
            and (value := next(iter(values))) is not None
        }

    def condition(self, test: ast.expr, spelling: str) -> bool | None:
        """Whether ``test`` holds for the variant: decided for the variant
        selector compared with ``==`` against a literal (and
        ``and``/``or``/``not`` over those), else ``None``."""
        if isinstance(test, ast.Compare) and isinstance(test.ops[0], ast.Eq):
            literal = _text(test.comparators[0])
            methods = _selector(test.left, self.bare_name)
            if len(test.ops) == 1 and literal is not None and methods is not None:
                for method in methods:
                    spelling = getattr(spelling, method)()
                return spelling == literal
        elif isinstance(test, ast.BoolOp):
            parts = [self.condition(value, spelling) for value in test.values]
            settles = isinstance(test.op, ast.Or)
            if settles in parts:
                return settles
            return None if None in parts else not settles
        elif isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
            part = self.condition(test.operand, spelling)
            return None if part is None else not part
        return None

    def escapes(self, name: ast.Name) -> bool:
        """Whether this use of a mapping's name may let it be changed unseen."""
        parent = self.parents[name]
        if isinstance(parent, ast.Subscript):
            return parent.value is not name
        if isinstance(parent, ast.Attribute):
            call = self.parents[parent]
            return not (
                isinstance(call, ast.Call)
                and call.func is parent
                and parent.attr in _METHODS
            )
        if isinstance(parent, ast.Call):
            func = parent.func
            logged = (
                isinstance(func, ast.Attribute)
                and isinstance(func.value, ast.Name)
                and func.value.id in _LOGGERS
            )
            return not (logged or _is_call_of(parent, _REPORTING_CALLS))
        if isinstance(parent, (ast.For, ast.AsyncFor, ast.comprehension)):
            return parent.iter is not name
        return not isinstance(parent, _READING_PARENTS)


class _Scope:
    """One function body (or the module), walked in source order."""

    def __init__(
        self, reading: Reading, body: list[ast.stmt], *, module: bool, spelling: str
    ) -> None:
        self.reading, self.spelling = reading, spelling
        nodes = list(_own_nodes(body))
        dicts: set[str] = set()
        others: set[str] = set()
        for node in nodes:
            if not isinstance(node, (ast.Assign, ast.AnnAssign)):
                continue
            value = node.value
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            names = {target.id for target in targets if isinstance(target, ast.Name)}
            if isinstance(value, _DICTS) or _is_call_of(value, {"dict"}):
                dicts |= names
            elif isinstance(value, _CONTAINERS) or _is_call_of(value, {"list", "set"}):
                others |= names
        returned = {
            node.value.id
            for node in nodes
            if isinstance(node, ast.Return) and isinstance(node.value, ast.Name)
        }
        escaped = {
            node.id
            for node in nodes
            if isinstance(node, ast.Name)
            and isinstance(node.ctx, ast.Load)
            and reading.escapes(node)
        }
        #: Containers the scope builds and keeps to itself: unrelated.
        self.private = (dicts | others) - returned - escaped
        supplied = dicts & returned
        if module:
            self.private -= _receivers(nodes, "items")
            unbuilt = _written(nodes) - dicts - others - escaped
            supplied = (dicts - self.private) | unbuilt
        #: The mappings that supply the switches.
        self.supplied: dict[str, dict[str, str | None]] = {
            name: {} for name in supplied
        }
        self.returns: list[dict[str, str | None]] = []

    def block(
        self, statements: list[ast.stmt], *, holds: bool | None, selected: bool
    ) -> bool:
        """Walk a block and report whether it may proceed to the next statement."""
        if holds is False:
            return False
        for node in statements:
            if isinstance(node, _SCOPES):
                continue
            if isinstance(node, ast.If):
                self.apply(node.test, holds=holds, selected=selected)
                if not self.branch(node, holds=holds, selected=selected):
                    return False
            elif isinstance(node, _WITH):
                for item in node.items:
                    self.apply(item, holds=holds, selected=selected)
                self.block(node.body, holds=holds, selected=selected)
            else:
                # A loop, `try`, `match`: whether its writes run is not known.
                compound = hasattr(node, "body") or hasattr(node, "cases")
                self.apply(node, holds=None if compound else holds, selected=selected)
                self.record_returns(node)
                if isinstance(node, ast.Return) or _aborts(node):
                    return False
        return True

    def branch(self, node: ast.If, *, holds: bool | None, selected: bool) -> bool:
        test = self.reading.condition(node.test, self.spelling)
        matched = test is True
        self.reading.selects_variant = self.reading.selects_variant or matched
        then = self.block(
            node.body, holds=_both(holds, test), selected=selected or matched
        )
        other = _both(holds, None if test is None else not test)
        otherwise = self.block(node.orelse, holds=other, selected=selected)
        return then or otherwise

    def record_returns(self, node: ast.stmt) -> None:
        """Record each reachable return's mapping as it stands at that point."""
        if not self.supplied:
            return
        for child in _own_nodes([node]):
            if not isinstance(child, ast.Return):
                continue
            value = child.value
            mapping = (
                self.supplied.get(value.id) if isinstance(value, ast.Name) else None
            )
            if mapping is None:
                self.reading.opaque = True
            self.returns.append(dict(mapping or {}))

    def apply(self, node: ast.AST, *, holds: bool | None, selected: bool) -> None:
        """Apply what one statement or expression does to any mapping."""
        if holds is False:
            return
        for child in ast.walk(node):
            if isinstance(child, ast.Subscript):
                self.subscript(child, holds=holds, selected=selected)
            elif isinstance(child, ast.Call):
                self.call(child)
            elif isinstance(child, ast.AugAssign):
                if isinstance(child.op, ast.BitOr) and isinstance(
                    child.target, ast.Name
                ):
                    self.merge(child.target.id, _merged_keys([child.value], []))
            elif isinstance(child, ast.Name) and child.id in self.supplied:
                self.use(child, holds=holds)

    def use(self, name: ast.Name, *, holds: bool | None) -> None:
        """A supplied mapping's own name: read, rebound, deleted or let out."""
        parent = self.reading.parents[name]
        if isinstance(name.ctx, ast.Load):
            if self.reading.escapes(name):
                self.lose(name.id)
        elif isinstance(parent, ast.AugAssign):
            if not isinstance(parent.op, ast.BitOr):
                self.lose(name.id)
        elif isinstance(parent, ast.AnnAssign) and parent.value is None:
            return
        else:
            fresh = (
                _display_keys(parent.value)
                if isinstance(parent, (ast.Assign, ast.AnnAssign))
                else None
            )
            if fresh is None or not holds:
                self.lose(name.id)
            else:
                self.supplied[name.id].clear()
                self.supplied[name.id].update(dict.fromkeys(fresh))

    def lose(self, name: str) -> None:
        self.supplied[name].clear()
        self.reading.opaque = True

    def subscript(
        self, node: ast.Subscript, *, holds: bool | None, selected: bool
    ) -> None:
        """Apply ``<name>[key] = value`` or ``del <name>[key]``."""
        if isinstance(node.ctx, ast.Load) or not isinstance(node.value, ast.Name):
            return
        if isinstance(node.slice, ast.Slice) or (
            isinstance(node.slice, ast.Constant) and _text(node.slice) is None
        ):
            return  # a sequence index, not a switch name
        parent = self.reading.parents[node]
        literal = (
            _text(parent.value)
            if holds and isinstance(parent, (ast.Assign, ast.AnnAssign))
            else None
        )
        self.write(node.value.id, _text(node.slice), literal)
        if literal is not None and node.value.id in self.supplied:
            self.reading.branch_bindings += selected

    def write(self, name: str, key: str | None, value: str | None) -> None:
        """One write to ``<name>``; ``key`` ``None`` may be any key."""
        if name in self.supplied:
            if key is None:
                self.lose(name)
            else:
                self.supplied[name][key] = value
        elif name not in self.private:
            if key is None:
                self.reading.foreign_unlisted = True
            else:
                self.reading.foreign.add(key)

    def merge(self, name: str, keys: list[str] | None) -> None:
        """A write of ``keys`` whose values are not read."""
        for key in [None] if keys is None else keys:
            self.write(name, key, None)

    def call(self, node: ast.Call) -> None:
        """Apply a mapping method; any other call changes nothing here."""
        func = node.func
        if not (isinstance(func, ast.Attribute) and isinstance(func.value, ast.Name)):
            return
        name, method = func.value.id, func.attr
        if method == "update":
            self.merge(name, _merged_keys(node.args, node.keywords))
        elif method == "popitem" or (method == "clear" and name not in self.supplied):
            self.merge(name, None)
        elif method == "clear":
            self.supplied[name].clear()
        elif method in _KEY_METHODS and node.args:
            first = node.args[0]
            key = _text(first)
            # `list.pop(0)` names no switch; a computed key may name any.
            if key is not None:
                self.merge(name, [key])
            elif not isinstance(first, ast.Constant):
                self.merge(name, None)
