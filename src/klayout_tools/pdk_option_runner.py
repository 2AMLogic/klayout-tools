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

Whatever keeps an option unread is named (:meth:`Runner.hidden_by`), so a
runner this reader should follow and does not is visible in the report.
"""

from __future__ import annotations

import ast
import re
import warnings
from dataclasses import dataclass, field

from .pdk_option_flow import Reading
from .pdk_option_trace import flag_supplier

#: A runset file name in a string; the stem is empty when the name is computed.
_RUNSET_RE = re.compile(r"([\w.\-]*)\.(lvs|lylvs)(?![\w.])")


@dataclass
class Runner:
    """What was read of the variant's LVS runner (empty when it ships none)."""

    #: ``{switch key: literal value}`` the runner binds for the variant.
    bindings: dict[str, str] = field(default_factory=dict)
    #: The runner's text without its comment lines.
    code: str = ""
    #: Why any key without a literal binding may still be bound, ``None`` when
    #: the runner was read: ``unreadable_file``, ``parse_failed (<error>)``,
    #: ``flags_not_traced``, ``mapping_changed_unread``,
    #: ``unlisted_keys_written`` or ``variant_branch_binds_nothing``.
    cause: str | None = None
    #: The runset files the runner's strings name, ``""`` for a computed one.
    runsets: frozenset[str] = frozenset()

    def hidden_by(self, key: str) -> str | None:
        """Why the runner may bind ``key`` in a form not read here -- so the
        deck's default is no evidence of what the variant selects -- or
        ``None``. A key merely named in an otherwise read runner is
        ``no_literal_binding``."""
        if key in self.bindings:
            return None
        if self.cause is not None:
            return self.cause
        if re.search(rf"\b{re.escape(key)}\b", self.code):
            return "no_literal_binding"
        return None

    def hides(self, key: str) -> bool:
        return self.hidden_by(key) is not None


def read_runner(text: str | None, variant: str) -> Runner:
    """Read the ``-rd`` switch bindings the runner makes for ``variant``; a
    later write of the same key wins, as the runner's own dict assignment
    would. ``text`` is ``None`` for a runner that is present but unreadable."""
    if text is None:
        return Runner(cause="unreadable_file")
    try:
        with warnings.catch_warnings():
            # The PDK's own lint (invalid escapes) must not reach our stderr.
            warnings.simplefilter("ignore")
            tree = ast.parse(text)
        reading = Reading.of(tree, _variant_keys(variant))
        traced = _choose_supplier(tree, reading)
    except (SyntaxError, ValueError, RecursionError) as exc:
        return Runner(cause=f"parse_failed ({type(exc).__name__})")
    lines = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    return Runner(
        reading.bindings(),
        "\n".join(lines),
        _cause(reading, traced),
        _runsets(tree),
    )


def _runsets(tree: ast.Module) -> frozenset[str]:
    """:attr:`Runner.runsets`, docstrings and other bare strings aside."""
    prose = {node.value for node in ast.walk(tree) if isinstance(node, ast.Expr)}
    return frozenset(
        f"{stem}.{suffix}" if stem else ""
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node not in prose
        for stem, suffix in _RUNSET_RE.findall(node.value)
    )


def _choose_supplier(tree: ast.Module, reading: Reading) -> bool:
    """Take the mappings of the scope shown to supply the ``-rd`` flags;
    ``False`` when none is."""
    source = flag_supplier(tree, reading.escapes)
    reading.mappings = [
        mapping
        for node, mappings in reading.suppliers
        if node is source
        for mapping in mappings
    ]
    return source is not None


def _cause(reading: Reading, traced: bool) -> str | None:
    """:attr:`Runner.cause` of a runner that parsed."""
    if not traced:
        return "flags_not_traced"
    if reading.opaque:
        return "mapping_changed_unread"
    if reading.foreign_unlisted:
        return "unlisted_keys_written"
    if reading.selects_variant and not reading.branch_bindings:
        return "variant_branch_binds_nothing"
    return None


def _variant_keys(variant: str) -> set[str]:
    """The spellings a runner's ``--variant`` selector may be given for
    ``variant``: the name itself, and a trailing suite letter
    (``gf180mcuD`` -> ``D``)."""
    keys = {variant}
    if variant[-1].isalnum():
        keys.add(variant[-1])
    return keys
