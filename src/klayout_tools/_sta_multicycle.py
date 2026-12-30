"""``constraints.multicycle_paths`` (issue #6921): the standalone-STA half
of the four-phase-sequencer timing exception #6908 asked for -- declare a
setup/hold multiplier pair on a selected set of register-to-register paths,
apply it as paired ``set_multicycle_path`` commands, and measure what it
bought on exactly those paths, with and without the entry.

Born split out of :mod:`klayout_tools.post_route_sta` (the per-file size
ratchet, issue #2766) in the shape of
:mod:`klayout_tools._sta_clock_uncertainty`: pure functions, a lazy
``PostRouteStaError`` import, and no verb-module import at load time -- so
``place_and_route`` (issue #6923) can reuse the validator and the paired
emitter without loading the ``klt sta`` verb. Its sibling ``klt sta``
timing exceptions -- ``constraints.false_path_from`` (issue #2968) and the
edge-qualified ``constraints.false_path_edges`` (issue #10036) -- live in
:mod:`klayout_tools._sta_false_paths`; both families are emitted between the
I/O delays and the report block.

Which paths an entry selects -- the ``from``/``to``/``through`` grammar, the
opt-in ``*_port`` / ``*_edge`` qualifiers (issue #10036), their validation and
their in-session resolution -- is :mod:`klayout_tools._sta_path_selectors`,
shared with ``constraints.report_paths`` (issue #10679). A request without a
qualifier keeps the #6921 block byte for byte.

The measurement itself -- the per-entry ``find_timing_paths`` over the
identical ``-from/-through/-to`` selection in the with-run and in one extra
"without" session per entry that keeps every other entry in place, the
``matched_endpoints`` count, and the "no timed path" / null-with-reason
rules -- is parsed and assembled by
:mod:`klayout_tools.post_route_sta_multicycle`.
"""

from __future__ import annotations

from typing import Any, Literal

from ._jsonnum import is_int
from ._sta_path_selectors import (
    SelectionField,
    is_qualified,
    resolution_lines,
    selection_words,
    validate_selections,
)
from ._sta_selection_errors import NO_TIMED_PATH
from .post_route_sta_errors import PostRouteStaError
from .sdf_export import is_export_line

#: The keys an entry takes beyond the shared path selectors, both required.
_MULTIPLIER_KEYS = ("setup", "hold")

#: Brackets the in-session selector-resolution error rows (one
#: ``MCPERR\\t<index>\\t<field> <problem> [<detail>]`` per rejected entry);
#: a non-empty block ends the session with exit 3.
MCPERR_BEGIN = "===KLT_STA_MCPERR_BEGIN==="
MCPERR_END = "===KLT_STA_MCPERR_END==="

#: Brackets the per-entry path measurements: one
#: ``MCP\\t<index>\\t<max|min>\\t<slack_ns>\\t<endpoint>`` row per timed
#: path end of the selection, or ``MCPERR\\t<index>\\tmeasure\\t<error>``
#: when that side's query itself failed.
MCP_BEGIN = "===KLT_STA_MCP_BEGIN==="
MCP_END = "===KLT_STA_MCP_END==="

#: ``constraints.multicycle_paths`` as a path-selecting request field.
MULTICYCLE_FIELD = SelectionField(
    name="constraints.multicycle_paths",
    tcl="klt_mcp",
    row="MCPERR",
    begin=MCPERR_BEGIN,
    end=MCPERR_END,
    purpose="a multicycle exception",
)

#: One row per endpoint per path group per side: enough to enumerate every
#: distinct endpoint of the selection without an unbounded report, the same
#: ``-group_path_count``/``-endpoint_path_count`` bounding
#: ``post_route_sta_instance_paths`` established (issue #5754).
_MCP_GROUP_PATH_COUNT = 100000


#: The trailing comment tag on every applied ``set_multicycle_path`` line
#: (``... ;# klt mcp <index>``): the marker the per-entry "without" session
#: filters its own two lines out by. Comments are legal Tcl, and a request
#: without entries never sees this block, so legacy byte-identity holds.
def _mcp_tag(index: int) -> str:
    return f" ;# klt mcp {index}"


# --------------------------------------------------------------------------- #
# Request validation (pure Python, before any engine runs)
# --------------------------------------------------------------------------- #


def _validate_multiplier(value: Any, field: str) -> int:
    if not is_int(value) or value < 1:
        raise PostRouteStaError(f"{field} must be a positive integer (got {value!r})")
    return value


def _validate_multipliers(entry: dict[str, Any], field: str) -> dict[str, Any]:
    return {
        key: _validate_multiplier(entry.get(key), f"{field}.{key}")
        for key in _MULTIPLIER_KEYS
    }


def validate_multicycle_paths(
    constraints: dict[str, Any],
) -> list[dict[str, Any]] | None:
    """``constraints.multicycle_paths`` (issue #6921): optional list of
    ``{from, to, setup, hold, through?}`` entries. Returns the normalized
    entries (each carrying its request ``index``), or ``None`` when the
    field is omitted *or* empty -- no Tcl, no response field, byte-identical
    script. Every malformed shape is a request error naming the entry
    index; selector resolution against the linked design happens in the
    engine session (:func:`multicycle_lines`)."""
    return validate_selections(
        constraints,
        MULTICYCLE_FIELD,
        extra_keys=_MULTIPLIER_KEYS,
        validate_extra=_validate_multipliers,
    )


# --------------------------------------------------------------------------- #
# The session Tcl: resolution + paired emission + measurement
# --------------------------------------------------------------------------- #


def connected_check(tcl: str, qualified: bool) -> tuple[str, ...]:
    """:func:`~klayout_tools._sta_path_selectors.resolution_lines`'
    ``connected_check`` for one exception field
    (``tcl`` is its ``SelectionField.tcl`` prefix): run per entry once its
    selectors resolved, it asks the engine for one timed path end over the
    entry's own selection, either side, and rejects the entry
    (:data:`~klayout_tools._sta_selection_errors.NO_TIMED_PATH`) when there is
    none -- before any physical floorplan work in P&R, before the cut for
    ``false_paths``. The qualified loop names each entry's own edge-qualified
    options, so the probe covers the same paths the applied exception does."""
    from_flag, to_flag = ("$klt_fopt", "$klt_topt") if qualified else ("-from", "-to")
    return (
        f"        set klt_args [list {from_flag} ${tcl}_from($klt_i) "
        f"{to_flag} ${tcl}_to($klt_i)]",
        '        if {$klt_thr ne ""} { '
        f"lappend klt_args -through ${tcl}_thr($klt_i) }}",
        "        foreach klt_side {max min} {",
        "            set klt_paths [find_timing_paths {*}$klt_args "
        "-path_delay $klt_side "
        "-group_path_count 1 -endpoint_path_count 1]",
        "            if {[llength $klt_paths]} { break }",
        "        }",
        "        if {![llength $klt_paths]} {",
        f'            error "{NO_TIMED_PATH}"',
        "        }",
    )


def multicycle_lines(
    entries: list[dict[str, Any]] | None,
    *,
    mode: Literal["measure", "validate", "apply"] = "measure",
) -> list[str]:
    """The complete multicycle block for one OpenSTA session, emitted after
    the I/O-delay/false-path lines and before the report block:

    1. **Resolve** every entry's selectors against the linked design
       (:func:`~klayout_tools._sta_path_selectors.resolution_lines`). A
       rejected one is an ``MCPERR`` row that ends the session with exit 3 --
       a request error naming the entry index, surfaced by
       :func:`~klayout_tools.post_route_sta_multicycle.multicycle_request_error`.
    2. **Apply** each entry as a paired ``set_multicycle_path <setup>
       -setup ...`` / ``<hold> -hold ...`` over the identical selection,
       each line tagged with its entry index (the tag the "without"
       session's script is derived from, :func:`without_script_lines`).
    3. **Measure**: per entry, ``find_timing_paths`` over the identical
       selection, ``max`` and ``min`` separately, one row per endpoint.

    P&R uses ``validate`` to check for a connecting timed path at floorplan,
    then ``apply`` to restore the paired constraints in later sessions.
    ``None``/``[]`` emit nothing at all, so a request without entries
    generates a byte-identical script; so does a request whose entries use
    no port or edge qualifier (the #6921 block, unchanged)."""
    if not entries:
        return []
    lines = resolution_lines(
        entries,
        MULTICYCLE_FIELD,
        connected_check=(
            connected_check(MULTICYCLE_FIELD.tcl, is_qualified(entries))
            if mode == "validate"
            else ()
        ),
    )
    for entry in entries:
        selection = selection_words(entry, MULTICYCLE_FIELD.tcl)
        for multiplier, kind in ((entry["setup"], "-setup"), (entry["hold"], "-hold")):
            lines.append(
                f"set_multicycle_path {multiplier} {kind} "
                f"{selection}{_mcp_tag(entry['index'])}"
            )
    if mode != "measure":
        return lines
    lines.append(f'puts "{MCP_BEGIN}"')
    for entry in entries:
        index = entry["index"]
        selection = selection_words(entry, MULTICYCLE_FIELD.tcl)
        for side in ("max", "min"):
            lines += [
                "if {[catch {",
                "    foreach klt_pe [find_timing_paths "
                f"{selection} -path_delay {side} "
                f"-group_path_count {_MCP_GROUP_PATH_COUNT} "
                "-endpoint_path_count 1] {",
                '                puts "MCP\\t' + str(index) + f"\\t{side}\\t"
                "[expr {[$klt_pe slack] * 1e9}]\\t"
                '[get_full_name [get_property $klt_pe endpoint]]"',
                "    }",
                "} klt_mcp_measure_msg]} {",
                '    puts "MCPERR\\t' + str(index) + f"\\t{side}\\t"
                '[string map [list \\n { } \\t { }] $klt_mcp_measure_msg]"',
                "}",
            ]
    lines.append(f'puts "{MCP_END}"')
    return lines


def without_script_lines(lines: list[str], index: int) -> list[str]:
    """The per-entry "without" session's script: the with-run's own lines
    minus that entry's tagged ``set_multicycle_path`` pair (every other
    entry stays applied -- the unambiguous baseline) and minus any SDF
    export (the SDF of record is the with-run's own)."""
    tag = _mcp_tag(index)
    return [
        line for line in lines if not line.endswith(tag) and not is_export_line(line)
    ]


def multicycle_session_lines(
    block: list[str] | None, parasitics: list[str]
) -> list[str]:
    """``multicycle_lines``' ``measure`` ``block`` around a session's
    ``parasitics`` (issue #10097). When they read a SPEF, the resolution and
    tagged pairs stay ahead of ``read_spef`` -- the delay fingerprints need
    the applied exceptions -- and the measurement (:data:`MCP_BEGIN` on)
    follows it, so the recorded slack sees the parasitics every other report
    does. Without a SPEF the whole block keeps its place ahead of them."""
    block = block or []
    if not any(line.startswith("read_spef ") for line in parasitics):
        return [*block, *parasitics]
    marker = f'puts "{MCP_BEGIN}"'
    begin = block.index(marker) if marker in block else len(block)
    return [*block[:begin], *parasitics, *block[begin:]]
