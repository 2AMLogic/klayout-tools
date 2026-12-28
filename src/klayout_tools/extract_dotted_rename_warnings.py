"""Prose ``warnings[]`` for the hierarchical-name rewrite (issue #2145).

``extract._rewrite_dotted_net_names`` renames every net whose name carries a
``.`` -- ngspice's own hierarchy separator, which makes the node unaddressable
by its written name -- and :func:`_dotted_rename_warnings` discloses what it
renamed. Moved here verbatim from ``extract_net_renames`` when the file-size
ratchet needed room for the same-named-sibling resolution (issue #9342); the
rewrite itself, which tests import from ``klayout_tools.extract``, stays there.
"""

from __future__ import annotations

from .extract_base import spice_safe_net_name


def _dotted_rename_display(name: str) -> str:
    """:func:`spice_safe_net_name`'s reporting spelling with its ``.`` ->
    ``_`` rewrite (issue #2145) deliberately *left out* -- the only correct
    way to show the "before" side of a :func:`_rewrite_dotted_net_names`
    rename in a ``warnings[]`` message.

    Passing the pre-rename name through ``spice_safe_net_name`` itself would
    apply the very rewrite the message is reporting, printing a useless
    ``X_y -> X_y``; printing the raw ``Net.expanded_name()`` instead would
    show a comma-joined (``X.y,Z``) or bare-``$`` spelling that appears in no
    other artifact. This keeps the other two rewrites so both sides of the
    arrow read in the same namespace as ``nets[].name``.
    """
    shown = name.replace(",", "|")
    return "\\" + shown if shown.startswith("$") else shown


#: How many `before -> after` examples a `_dotted_rename_warnings` entry
#: spells out before collapsing the rest into a `+<n> more` tail -- the same
#: "show a handful, count the rest" shape `--def-net-names`' own unresolved
#: -name warning already uses.
_DOTTED_RENAME_WARNING_EXAMPLES = 5


def _dotted_rename_warnings(renames: list[tuple[str, str, str]]) -> list[str]:
    """Zero or one ``warnings[]`` entry disclosing what
    :func:`_rewrite_dotted_net_names` renamed (issue #2145).

    Returns a list (empty when nothing was renamed, which is the usual case)
    so the call site in :func:`_extract_netlist` stays a single unconditional
    ``warnings.extend(...)`` rather than another branch in an already very
    long function.

    The rename is deliberately loud rather than silent: a caller holding a
    net name from *outside* this run -- a DEF, a schematic, a previous
    report, a hand-written ``--critical-net`` argument -- needs to know its
    dotted spelling no longer appears in any artifact.
    """
    if not renames:
        return []
    shown = renames[:_DOTTED_RENAME_WARNING_EXAMPLES]
    examples = ", ".join(
        f"{_dotted_rename_display(before)} -> {spice_safe_net_name(after)}"
        for _circuit, before, after in shown
    )
    more = len(renames) - len(shown)
    count_phrase = (
        "1 net carried a hierarchical name"
        if len(renames) == 1
        else f"{len(renames)} nets carried hierarchical names"
    )
    verb = "was" if len(renames) == 1 else "were"
    return [
        f"{count_phrase} containing '.' (ngspice's own hierarchy separator, "
        f"which makes the node unaddressable by its written name) and "
        f"{verb} renamed with '_' instead ({examples}"
        + (f", +{more} more" if more > 0 else "")
        + ") -- nets[], the written netlist, the SPEF and any `klt lvs` "
        "output all use the renamed spelling, and so must "
        "--critical-net/--distributed-rc/--mom-net/--mom-rlc-net"
    ]
