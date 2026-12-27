"""What a variant's LVS runner binds, read from its syntax tree.

Issue #10314. ``run_lvs.py`` selects a variant's LVS options with per-variant
``-rd`` switch bindings (``switches["poly_res"] = "1k"`` under ``if
arguments["--variant"] == "D":``). The file is PDK code: it is parsed
(:func:`ast.parse`) and walked, never imported, spawned or evaluated.

A mapping is read only when :mod:`klayout_tools.pdk_option_trace` follows the
runner's ``-rd`` flags back to the scope that builds it; otherwise every option
is unknown.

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
from .pdk_option_trace import flag_supplier


@dataclass
class Runner:
    """What was read of the variant's LVS runner (empty when it ships none)."""

    #: ``{switch key: literal value}`` the runner binds for the variant.
    bindings: dict[str, str] = field(default_factory=dict)
    #: The runner's text without its comment lines.
    code: str = ""
    #: The runner is not readable Python, its ``-rd`` flags are not traced to
    #: a mapping, it has a branch selecting the variant from which not one
    #: literal binding was read, or it merges keys it does not list.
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
    """Take the mappings of the scope shown to supply the ``-rd`` flags;
    leave the reading opaque when none is."""
    source = flag_supplier(tree, reading.escapes)
    if source is None:
        reading.opaque = True
    reading.mappings = [
        mapping
        for node, mappings in reading.suppliers
        if node is source
        for mapping in mappings
    ]


def _variant_keys(variant: str) -> set[str]:
    """The spellings a runner's ``--variant`` selector may be given for
    ``variant``: the name itself, and a trailing suite letter
    (``gf180mcuD`` -> ``D``)."""
    keys = {variant}
    if variant[-1].isalnum():
        keys.add(variant[-1])
    return keys
