"""What a variant's LVS runner binds, read from its syntax tree.

Issue #10314. ``run_lvs.py`` selects a variant's LVS options with per-variant
``-rd`` switch bindings (``switches["poly_res"] = "1k"`` under ``if
arguments["--variant"] == "D":``). The file is PDK code: it is parsed
(:func:`ast.parse`) and walked, never imported, spawned or evaluated.

A write counts only when every condition around it is decided by the variant.
One that depends on anything else -- a nested ``if`` on another argument, a
loop, a ``try`` -- assigns a non-literal or goes through a dict merge
(``.update()``, ``|=``) leaves the key unread, so the caller reports that option
unknown instead of picking one of its values. A merge whose keys are not all
written out may overwrite any key, so it leaves every earlier one unread.
"""

from __future__ import annotations

import ast
import re
import warnings
from dataclasses import dataclass, field

_ASSIGNMENTS = (ast.Assign, ast.AnnAssign, ast.AugAssign)
#: Statements whose body runs whenever the statement itself is reached.
_TRANSPARENT = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.With)


@dataclass
class Runner:
    """What was read of the variant's LVS runner (empty when it ships none)."""

    #: ``{switch key: literal value}`` the runner binds for the variant.
    bindings: dict[str, str] = field(default_factory=dict)
    #: The runner's text without its comment lines.
    code: str = ""
    #: The runner is not readable Python, it has a branch selecting the
    #: variant from which not one literal binding was read, or it merges keys
    #: it does not list.
    opaque: bool = False

    def hides(self, key: str) -> bool:
        """Whether the runner may bind ``key`` in a form not read here, so
        the deck's default is no evidence of what the variant selects."""
        if key in self.bindings:
            return False
        return self.opaque or re.search(rf"\b{re.escape(key)}\b", self.code) is not None


def read_runner(text: str | None, variant: str) -> Runner:
    """Read the ``-rd`` switch bindings the runner makes for ``variant``; a
    later write of the same key wins, as the runner's own dict assignment
    would. ``text`` is ``None`` for a runner that is present but unreadable."""
    if text is None:
        return Runner(opaque=True)
    try:
        with warnings.catch_warnings():
            # The PDK's own lint (invalid escapes) must not reach our stderr.
            warnings.simplefilter("ignore")
            tree = ast.parse(text)
        walk = _Walk(_variant_keys(variant))
        walk.block(tree.body, holds=True, selected=False)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return Runner(opaque=True)
    lines = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    return Runner(
        walk.bindings,
        "\n".join(lines),
        opaque=walk.unlisted_merge
        or (walk.selects_variant and not walk.branch_bindings),
    )


def _variant_keys(variant: str) -> set[str]:
    """The spellings a runner's ``--variant`` selector may use for ``variant``:
    the name itself, and a trailing suite letter (``gf180mcuD`` -> ``d``)."""
    keys = {variant.lower()}
    if variant[-1].isalnum():
        keys.add(variant[-1].lower())
    return keys


def _both(first: bool | None, second: bool | None) -> bool | None:
    """Three-valued ``and``: ``None`` is a condition not decided here."""
    if first is False or second is False:
        return False
    return None if first is None or second is None else True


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
        for key in mapping.keys:
            if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
                return None
            keys.append(key.value)
    return keys


@dataclass
class _Walk:
    """One pass over the runner's statements, in source order."""

    keys: set[str]
    bindings: dict[str, str] = field(default_factory=dict)
    selects_variant: bool = False
    #: Literal bindings read inside a branch that selects the variant.
    branch_bindings: int = 0
    #: A merge whose keys are not all listed was reached.
    unlisted_merge: bool = False

    def condition(self, test: ast.expr) -> bool | None:
        """Whether ``test`` holds for the variant: decided for a
        ``variant``-named expression compared with ``==`` against a literal
        (and ``and``/``or``/``not`` over those), else ``None``."""
        if isinstance(test, ast.Compare) and isinstance(test.ops[0], ast.Eq):
            literal = test.comparators[0]
            if (
                len(test.ops) == 1
                and isinstance(literal, ast.Constant)
                and isinstance(literal.value, str)
                and "variant" in ast.unparse(test.left).lower()
            ):
                return literal.value.lower() in self.keys
        elif isinstance(test, ast.BoolOp):
            parts = [self.condition(value) for value in test.values]
            settles = isinstance(test.op, ast.Or)
            if settles in parts:
                return settles
            return None if None in parts else not settles
        elif isinstance(test, ast.UnaryOp) and isinstance(test.op, ast.Not):
            part = self.condition(test.operand)
            return None if part is None else not part
        return None

    def block(
        self, statements: list[ast.stmt], *, holds: bool | None, selected: bool
    ) -> None:
        for node in statements:
            if isinstance(node, ast.If):
                self.branch(node, holds=holds, selected=selected)
            elif isinstance(node, _TRANSPARENT):
                self.block(node.body, holds=holds, selected=selected)
            elif isinstance(node, _ASSIGNMENTS):
                self.write(node, holds=holds, selected=selected)
            elif holds is not False:
                # A loop, `try`, `match`: whether its writes run is not known.
                for nested in ast.walk(node):
                    if isinstance(nested, _ASSIGNMENTS):
                        self.write(nested, holds=None, selected=selected)
                    elif isinstance(nested, ast.Call):
                        self.forget_updated(nested)

    def branch(self, node: ast.If, *, holds: bool | None, selected: bool) -> None:
        test = self.condition(node.test)
        taken = _both(holds, test)
        matched = test is True and holds is not False
        self.selects_variant = self.selects_variant or matched
        self.block(node.body, holds=taken, selected=selected or matched)
        other = _both(holds, None if test is None else not test)
        self.block(node.orelse, holds=other, selected=selected)

    def forget_updated(self, call: ast.Call) -> None:
        """Apply a ``<name>.update(...)``; any other call changes nothing."""
        if isinstance(call.func, ast.Attribute) and call.func.attr == "update":
            self.forget_merged(call.args, call.keywords)

    def forget_merged(
        self, mappings: list[ast.expr], keywords: list[ast.keyword]
    ) -> None:
        """Drop what a dict merge may overwrite: the keys it lists, or every
        binding when it does not list them all."""
        keys = _merged_keys(mappings, keywords)
        if keys is None:
            self.unlisted_merge = True
            self.bindings.clear()
            return
        for key in keys:
            self.bindings.pop(key, None)

    def write(
        self,
        node: ast.Assign | ast.AnnAssign | ast.AugAssign,
        *,
        holds: bool | None,
        selected: bool,
    ) -> None:
        """Apply one assignment to the ``<name>["key"]`` targets it names,
        or the merge a ``<name> |= ...`` makes."""
        if holds is False:
            return
        if (
            isinstance(node, ast.AugAssign)
            and isinstance(node.op, ast.BitOr)
            and not isinstance(node.target, ast.Subscript)
        ):
            self.forget_merged([node.value], [])
            return
        value = None if isinstance(node, ast.AugAssign) else node.value
        literal = value.value if isinstance(value, ast.Constant) else None
        targets = node.targets if isinstance(node, ast.Assign) else [node.target]
        for target in targets:
            if not isinstance(target, ast.Subscript):
                continue
            key = target.slice
            if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
                continue
            if holds and isinstance(literal, str):
                self.bindings[key.value] = literal
                self.branch_bindings += selected
            else:
                self.bindings.pop(key.value, None)
