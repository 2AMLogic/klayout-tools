"""What a variant's LVS runner binds, read from its syntax tree.

Issue #10314. ``run_lvs.py`` selects a variant's LVS options with per-variant
``-rd`` switch bindings (``switches["poly_res"] = "1k"`` under ``if
arguments["--variant"] == "D":``). The file is PDK code: it is parsed
(:func:`ast.parse`) and walked, never imported, spawned or evaluated.

Nothing ties a mapping to the runner's ``-rd`` flags but where it is built, so
one scope must be the only candidate supplier: in a script, only what the
module's own statements reach by name is run; with several candidates left,
none is read and every option the deck default does not settle is unknown.

The evidence is scoped to the mapping that supplies the switches: a dict a
function builds *and returns*; a module returns nothing, so there it is what the
module writes and does not let out, or builds and turns into flags
(``.items()``). A dict a scope builds and keeps to itself is unrelated. A write
to a mapping a function did not build -- a caller's
override, a helper's parameter -- may reach the supplied one, so it leaves that
key unread, and so does anything that may change the supplied mapping unseen
(rebinding it, passing it to a call, aliasing it).

A write counts only when every condition around it is decided by the runner's
``--variant`` selector. One that depends on anything else -- a nested ``if`` on
another argument, a loop, a ``try`` -- assigns a non-literal or goes through a
dict merge (``.update()``, ``|=``) leaves the key unread, so the caller reports
that option unknown instead of picking one of its values. A merge whose keys
are not all written out may overwrite any key, so it leaves every earlier one
unread.
"""

from __future__ import annotations

import ast
import re
import warnings
from dataclasses import dataclass, field

from .pdk_option_flow import Reading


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
        reading = Reading.of(tree, _variant_keys(variant))
        _choose_supplier(tree, reading)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return Runner(opaque=True)
    lines = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    return Runner(
        reading.bindings(),
        "\n".join(lines),
        opaque=reading.opaque
        or reading.foreign_unlisted
        or (reading.selects_variant and not reading.branch_bindings),
    )


def _choose_supplier(tree: ast.Module, reading: Reading) -> None:
    """Take the mappings of the one scope that can be the runner's supplier;
    leave the reading opaque when more than one can."""
    reached = _reached(tree)
    candidates = [
        mappings
        for node, mappings in reading.suppliers
        if not reached or node is tree or node in reached
    ]
    if len(candidates) > 1:
        reading.opaque = True
    else:
        reading.mappings = [mapping for found in candidates for mapping in found]


def _reached(tree: ast.Module) -> set[ast.AST]:
    """The functions and classes the module's own statements reach by name;
    empty for a file that runs none."""
    scopes = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    definitions: dict[str, list[ast.AST]] = {}
    for node in ast.walk(tree):
        if isinstance(node, scopes):
            definitions.setdefault(node.name, []).append(node)
    reached: set[ast.AST] = set()
    pending: list[ast.AST] = [n for n in tree.body if not isinstance(n, scopes)]
    while pending:
        for node in ast.walk(pending.pop()):
            if isinstance(node, ast.Name):
                name = node.id
            elif isinstance(node, ast.Attribute):
                name = node.attr
            else:
                continue
            for target in definitions.get(name, []):
                if target not in reached:
                    reached.add(target)
                    pending.append(target)
    return reached


def _variant_keys(variant: str) -> set[str]:
    """The spellings a runner's ``--variant`` selector may use for ``variant``:
    the name itself, and a trailing suite letter (``gf180mcuD`` -> ``d``)."""
    keys = {variant.lower()}
    if variant[-1].isalnum():
        keys.add(variant[-1].lower())
    return keys
