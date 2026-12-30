"""Pre-flight on the hard-macro Liberty files a ``klt place-and-route`` run
reads from ``request.macros[].lib`` (issue #10204).

An output-pin ``timing()`` arc that states a delay table (``cell_rise`` /
``cell_fall``) and no matching transition table (``rise_transition`` /
``fall_transition``) is a legitimate thing for a view to say when the output
slew was never characterised -- and OpenROAD reads it without a word. The
floorplan stage passes. The ``place`` stage then ends in exit 139:
timing-driven global placement asks the macro's output arc for a drive
resistance, the arc has no transition table to answer from, and the
response's only hint is ``sta::GateTableModel::driveResistance`` in a stack
trace that names no file, cell or pin.

:func:`check_output_transition_tables` names them instead, before the engine
starts. It reads each resolved file, with its ``include_file`` statements
expanded, with the shared Liberty reader
(:mod:`klayout_tools.liberty_parse`) and raises a request error listing every
delay-only output arc. A repair-corner deck must also declare each signal
macro cell bound to that file. Other unparseable files are left to the engine.

The output arcs are those of every group whose ``timing()`` children belong
to one pin (issue #11223): a ``pin`` group, a ``bus`` or ``bundle`` group,
and a ``pin`` group inside one of those. Liberty declares a bussed output
with the ``direction`` on the ``bus`` and the arc on the inner ``pin`` --
the shape of the sky130 SRAM macros' ``dout0`` and ``dout1`` -- so a member
pin takes its group's ``direction`` when it states none and its own when it
does, and the pre-flight had walked past every such pin.

That walk stays here rather than become a helper shared with
``liberty_cells._cell_data``, the other ``cell.children("pin")`` reader,
which sits in the ``characterize`` group this module does not import. The
two want different things from a walk. This check reads every group whose
arcs are an output's and names each by its own name, a bus and its member
pins both; ``_cell_data`` keys ``inputs``, ``outputs`` and ``timing`` by one
pin name each, and there a bus and its members are one port declared at two
levels and a bundle's ``pins`` attribute names pins declared elsewhere in
the cell, so reading bussed pins is a change to ``klt characterize
--compare-to``'s pin names, not a walk to share. Its gap fails open, as an
arc left uncompared; this one failed open on a crash.

``klt characterize`` made the same condition loud on the emitting side
(issue #7518); this module is the reading side.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

from ._digest import content_hash, content_hash_bytes
from ._jsongz import READ_ERRORS, open_text
from .liberty_parse import Group, LibertyParseError, parse_liberty_text
from .place_and_route_base import PlaceAndRouteError

#: The groups whose member ``pin`` groups carry arcs of their own and take
#: the group's ``direction`` when they state none.
_MEMBER_HOSTS = frozenset({"bus", "bundle"})

#: An ``include_file (name);`` statement; comments and strings match first so
#: that one written inside either is left alone.
_INCLUDE = re.compile(
    r'(?s:/\*.*?\*/)|"(?:[^"\\\n]|\\[\s\S])*"'
    r"|(?<![\w.])include_file[ \t]*\((?P<name>[^)\n]*)\)[ \t]*;?"
)

#: A bit range inside a group name, ``[31:0]`` however the file spaces it.
_BIT_RANGE = re.compile(r"\[\s*(-?\d+)\s*:\s*(-?\d+)\s*\]")

#: The transition table each delay table of an output arc needs beside it.
#: The same four table names ``klt characterize --compare-to`` reads
#: (:data:`klayout_tools.liberty_cells.TIMING_FIELDS`), paired rise with
#: rise and fall with fall; this module states its own copy rather than
#: import the characterize group's (import-boundaries.json).
_TRANSITION_FOR = {
    "cell_rise": "rise_transition",
    "cell_fall": "fall_transition",
}

_HEADER = (
    "request.macros[].lib has output-pin timing arcs with a delay table but no "
    "transition table: timing-driven placement asks every output arc for a drive "
    "resistance, read from its transition table, and OpenROAD crashes the place "
    "stage (exit 139) on an arc that has none"
)
_FOOTER = (
    "Add the missing transition table(s) to each arc above, or drop its delay "
    "tables -- see docs/cli/place-and-route.md, `macros[].lib`"
)


@dataclass(frozen=True)
class RequiredMacroCell:
    cell: str
    instance: str
    corner: str

    @property
    def description(self) -> str:
        return f"signal macro '{self.instance}' ({self.cell}) at corner '{self.corner}'"


def _effective_text(path: str) -> str:
    """The Liberty at ``path`` with each ``include_file`` replaced by the file's
    contents, as the engine reads it.

    Like OpenSTA, a name is taken literally, is relative to the working
    directory (which the engine inherits), may not itself include another file,
    and contributes nothing when it cannot be opened (the engine only warns;
    :func:`unopened_includes` names those)."""

    def expand(match: re.Match[str]) -> str:
        if match["name"] is None:
            return match[0]  # a comment or a string
        name = match["name"].lstrip(" ")
        try:
            handle = open_text(name, errors="replace")
        except OSError:
            return " "
        with handle:
            included = handle.read()
        if any(found["name"] is not None for found in _INCLUDE.finditer(included)):
            raise LibertyParseError(
                f"included file '{name}' has its own include_file, which the "
                "engine does not support"
            )
        return f"\n{included}\n"

    with open_text(path, errors="replace") as handle:
        text = handle.read()
    return _INCLUDE.sub(expand, text)


def _include_names(text: str) -> list[str]:
    """The files ``text``'s ``include_file`` statements name, in order."""
    if "include_file" not in text:
        return []  # spares a large deck the scan
    return [
        match["name"].lstrip(" ")
        for match in _INCLUDE.finditer(text)
        if match["name"] is not None  # not inside a comment or a string
    ]


def _included_hash(name: str) -> str:
    """An included file's content hash; ``-`` when the engine cannot open it."""
    try:
        return content_hash(name) or "-"
    except OSError:
        return "-"


def liberty_identity(path: str) -> str | None:
    """The ``sha256:`` digest of what the engine reads for the Liberty at
    ``path``: the file's own content hash when it has no ``include_file``, else
    one digest over it and every file it includes. ``None`` when ``path`` is
    not a file.

    Included names resolve as :func:`_effective_text` resolves them; they do not
    enter the digest, so hosts with the same bytes agree."""
    own = content_hash(path)
    if own is None:
        return None
    try:
        with open_text(path, errors="replace") as handle:
            text = handle.read()
    except READ_ERRORS:
        return own  # left to the engine; the bytes still identify it
    included = [_included_hash(name) for name in _include_names(text)]
    if not included:
        return own
    return content_hash_bytes("\0".join([own, *included]).encode())


def unopened_includes(path: str) -> list[str]:
    """The ``include_file`` names of the Liberty at ``path`` that cannot be
    opened from the working directory; the engine drops what each one held."""
    try:
        with open_text(path, errors="replace") as handle:
            text = handle.read()
    except READ_ERRORS:
        return []  # left to the engine
    return [name for name in _include_names(text) if _included_hash(name) == "-"]


def _checked_library(path: str, models: list[RequiredMacroCell]) -> Group | None:
    """Read a macro deck once and verify every repair binding that uses it."""
    try:
        text = _effective_text(path)
        library = parse_liberty_text(text, source=path)
    except READ_ERRORS + (LibertyParseError,) as exc:
        if models:
            raise PlaceAndRouteError(
                f"request.pdk.repair_corners cannot read request.macros[].lib "
                f"'{path}' for {models[0].description}: {exc}"
            ) from exc
        return None
    if models:
        cells = {group.args[0] for group in library.children("cell") if group.args}
        for model in models:
            if model.cell not in cells:
                raise PlaceAndRouteError(
                    f"request.pdk.repair_corners requires request.macros[].lib "
                    f"'{path}' to define cell '{model.cell}' for "
                    f"{model.description}"
                )
    return library


def delay_only_output_arc_findings(
    paths: Iterable[str],
    required_cells: dict[str, list[RequiredMacroCell]] | None = None,
) -> list[str]:
    """One line per output arc in the Liberty files ``paths`` that states a
    delay table with no matching transition table, in file order -- what
    :func:`check_output_transition_tables` raises on. ``klt liberty check``
    does not report the condition, so the timing models ``klt
    place-and-route`` emits are checked with this (:func:`klayout_tools.
    place_and_route_macro_views.check_timing_model`).

    Each distinct path is read once, in order. A path the shared reader
    cannot parse is skipped unless a repair corner requires proof of its cell.
    """
    findings: list[str] = []
    for path in dict.fromkeys(paths):
        library = _checked_library(path, (required_cells or {}).get(path, []))
        if library is not None:
            findings.extend(_delay_only_output_arcs(library, path))
    return findings


def check_output_transition_tables(
    paths: Iterable[str],
    required_cells: dict[str, list[RequiredMacroCell]] | None = None,
) -> None:
    """Raise :class:`PlaceAndRouteError` naming every output arc in the
    Liberty files ``paths`` that states a delay table with no matching
    transition table; return quietly when there is none."""
    findings = delay_only_output_arc_findings(paths, required_cells)
    if findings:
        raise PlaceAndRouteError("\n".join([_HEADER, *findings, _FOOTER]))


def _delay_only_output_arcs(library: Group, path: str) -> list[str]:
    """One line per delay-only output arc of ``library``, in file order."""
    findings: list[str] = []
    for cell in library.children("cell"):
        if not cell.args:
            continue
        for host, direction, within, timing in _timing_arcs(cell):
            if direction != "output":
                continue
            stated, missing = _missing_transitions(timing)
            if not missing:
                continue
            name = _named(host)
            related = timing.attributes.get("related_pin", "?")
            findings.append(
                f"  '{path}' cell '{cell.args[0]}' output "
                f"{_described(host, name, within)}, "
                f"arc '{related} -> {name}': "
                f"{', '.join(stated)} stated; {', '.join(missing)} missing"
            )
    return findings


def _timing_arcs(cell: Group) -> Iterator[tuple[Group, str, Group | None, Group]]:
    """``(host, direction, enclosing group, timing)`` for every ``timing()``
    group of ``cell`` that belongs to one pin, in file order. The host is a
    ``pin`` group, a ``bus`` / ``bundle`` group, or a member ``pin`` of one of
    those. A nameless group is skipped together with its members."""
    for group in cell.groups:
        if group.args and (group.kind == "pin" or group.kind in _MEMBER_HOSTS):
            yield from _host_arcs(group, group.attributes.get("direction", ""), None)


def _host_arcs(
    host: Group, direction: str, within: Group | None
) -> Iterator[tuple[Group, str, Group | None, Group]]:
    """:func:`_timing_arcs` for one host. A ``bus`` / ``bundle`` states its
    own arcs and its member pins in any order, so both are read in one pass
    over its children. A member's direction is its own ``direction`` or, when
    it states none, its enclosing group's; the enclosing group is ``None``
    for a host directly under the cell."""
    for child in host.groups:
        if child.kind == "timing":
            yield host, direction, within, child
        elif child.kind == "pin" and child.args and host.kind in _MEMBER_HOSTS:
            yield from _host_arcs(
                child, child.attributes.get("direction", direction), host
            )


def _described(host: Group, name: str, within: Group | None) -> str:
    """``pin 'Z'`` or ``bus 'dout0'``, and ``pin 'dout0[31:0]' (bus 'dout0')``
    for a member pin."""
    where = f"{host.kind} '{name}'"
    if within is None:
        return where
    return f"{where} ({within.kind} '{_named(within)}')"


def _named(group: Group) -> str:
    """``group``'s name, with a member's bit range spelled as the file
    spells it (``dout0[31:0]``): the shared reader tokenizes on the ``:``
    inside the range and rejoins the pieces with spaces."""
    return _BIT_RANGE.sub(r"[\1:\2]", group.args[0])


def _missing_transitions(timing: Group) -> tuple[list[str], list[str]]:
    """``(delay tables the arc states, transition tables they need and it
    lacks)``, each in ``cell_rise``, ``cell_fall`` order."""
    stated = [delay for delay in _TRANSITION_FOR if _states(timing, delay)]
    return stated, [
        _TRANSITION_FOR[delay]
        for delay in stated
        if not _states(timing, _TRANSITION_FOR[delay])
    ]


def _states(timing: Group, table: str) -> bool:
    """Whether arc ``timing`` states ``table``, as a table group or a scalar."""
    return table in timing.attributes or any(
        group.kind == table for group in timing.groups
    )
