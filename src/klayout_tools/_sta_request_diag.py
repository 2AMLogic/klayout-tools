"""Request-key and SPEF-diagnostic helpers split out of ``post_route_sta``.

``post_route_sta.py`` is under the per-file size ratchet (issue #2766), so
the ``klt sta`` known-request-key list (issue #5065), the SPEF net-name
mismatch hint, the SPEF net-correlation Tcl and its missing-nets parser, the
net exemptions both correlation loops share (issues #6970, #11618), the
opt-in complete annotation lists (issue #11187), the marker-block
extractor every ``klt sta`` stdout parser shares (issue #6767), and the
per-entry slack-measurement reader ``path_delays`` and ``multicycle_paths``
share (issue #12298) live here, alongside the connectivity test shared by
both SPEF correlation loops. The post-``read_spef`` driver evidence those
lists split by is in ``_sta_driver_evidence``.
"""

from __future__ import annotations

import re
from typing import Any, Literal

from ._paths import tcl_net_list
from .post_route_sta_errors import PostRouteStaError

#: Top-level keys ``run_sta`` accepts: the fields it reads (``schema`` is
#: always allowed on top of these), plus ``_comment`` -- the inert annotation
#: of issue #2822, which ``klt sta`` accepts like ``klt synthesize`` and
#: ``klt place-and-route`` do (#10036). It is never read or echoed; any JSON
#: value goes, and it is part of the hashed request like every other field.
#: Anything else is rejected (issue #5065) rather than silently dropped.
KNOWN_REQUEST_FIELDS = (
    "def",
    "verilog",
    "hdl_toplevel",
    "pdk",
    "constraints",
    "spef",
    "sdf",
    "sdf_time_unit",
    "sdf_preset_clear_arcs",
    "spef_annotation_full_lists",
    "min_pulse_width_census",
    "geometry_source",
    "macros",
    "sdc_check",
    "_comment",
)

#: The flag that attaches a ``klt extract --spef`` SPEF's parasitics to pins:
#: without it the SPEF carries no instance ``*CONN`` and ``read_spef`` attaches
#: nothing to any pin (issue #7808). Shared by both hints below.
SPEF_CONNECTIONS_FLAG = "`--def-net-connections <routed.def>`"

#: The ``klt extract`` re-run recipe, valid on every deck (issue #7808). The
#: declared-pin source differs by deck: ``--def-pins`` is refused by name on a
#: FinFET deck (docs/cli/extract.md, "ASAP7 FinFET extraction"), where the same
#: DEF ``PINS`` names go through ``--pins``. ``klt sta`` links a DEF + SPEF and
#: cannot tell which deck produced the SPEF, so the text names both spellings
#: with their applicability rather than guessing one.
SPEF_EXTRACT_RECIPE = (
    f"`--def-net-names`, {SPEF_CONNECTIONS_FLAG} and the declared pins "
    "(`--def-pins <routed.def>` on a planar deck, or on a FinFET deck such as "
    "asap7, where `--def-pins` is refused, `--pins <A,B,...>` listing the "
    "routed DEF `PINS` section's names)"
)

#: Appended to the "only N of M nets are named by this SPEF" reason.
SPEF_NAME_MISMATCH_HINT = (
    " (if this SPEF came from `klt extract`, re-run it with "
    f"{SPEF_EXTRACT_RECIPE} so net names match the linked design and "
    "parasitics attach to pins)"
)

#: Appended to the "every timing path ... is byte-identical" reason: names
#: that never correlated are covered by the hint above; this one covers a SPEF
#: whose names all match but which has no instance ``*CONN``.
SPEF_NO_PIN_ATTACH_HINT = (
    " (a SPEF with no instance `*CONN` entries attaches nothing to any pin; "
    f"if this SPEF came from `klt extract`, re-run it with {SPEF_CONNECTIONS_FLAG})"
)

#: Delimits the aggregate SPEF-side and design-side correlation counts.
SPEF_NET_CHECK_BEGIN = "===KLT_STA_SPEF_NET_CHECK_BEGIN==="
SPEF_NET_CHECK_END = "===KLT_STA_SPEF_NET_CHECK_END==="

#: Upper bound on ``design_nets_missing_sample``. Unless the request asks for
#: the full lists, the generated Tcl also stops collecting here, so a design
#: with thousands of misnamed nets doesn't balloon the OpenSTA stdout.
SPEF_MISSING_NETS_SAMPLE_LIMIT = 20

#: Delimits the design-side net names that failed to correlate against the
#: SPEF's own declared name set (capped unless the request asks for the full
#: lists) -- see :func:`spef_net_check_lines`.
SPEF_MISSING_NETS_BEGIN = "===KLT_STA_SPEF_MISSING_NETS_BEGIN==="
SPEF_MISSING_NETS_END = "===KLT_STA_SPEF_MISSING_NETS_END==="

#: Delimits one line: how many linked nets :data:`SPEF_SKIP_EXEMPT_NET`
#: dropped from the design-side pair (issue #11618), so the raw design-side
#: total stays derivable as ``design_nets_total + design_nets_exempt``.
SPEF_EXEMPT_NETS_BEGIN = "===KLT_STA_SPEF_EXEMPT_NETS_BEGIN==="
SPEF_EXEMPT_NETS_END = "===KLT_STA_SPEF_EXEMPT_NETS_END==="

#: Exempts a linked net from design-side SPEF coverage, in both STA flows
#: (#6970, #7367, #11618). Three shapes have no interconnect a SPEF could or
#: should describe: a supply net (OpenDB signal type POWER or GROUND, which
#: STA never times); an internal net with no pins or just one output pin; and
#: a loadless input -- a single top-level input port on a net with no instance
#: terminal and no other port, whose only "driver" is the port itself. OpenSTA
#: omits some physical terminals, including supply pins, from get_pins, so
#: zero connectivity is confirmed against OpenDB before a net is dropped:
#: ``getTermCount`` also counts the net's own port terminal, hence the
#: instance-only ``getITermCount`` for the loadless-input test. Any other
#: port, sink, a signal net with a supply-like name, or a probe OpenSTA cannot
#: answer keeps the net eligible. The fragment initializes the counter it
#: increments on first use, so a consumer that splices it needs no preamble.
SPEF_SKIP_EXEMPT_NET = (
    "    if {![catch {",
    "        set klt_pins [get_pins -quiet -of_objects $klt_design_net]",
    "        set klt_ports [get_ports -quiet -of_objects $klt_design_net]",
    "        catch {[sta::sta_to_db_net $klt_design_net] getSigType} klt_sig",
    "        if {$klt_sig in {POWER GROUND}} {",
    "            set klt_exempt supply",
    "        } elseif {(([llength $klt_pins] == 0",
    "                && [[sta::sta_to_db_net $klt_design_net] getTermCount] == 0)",
    "            || ([llength $klt_pins] == 1",
    '            && [get_property [lindex $klt_pins 0] direction] eq "output"))',
    "            && [llength $klt_ports] == 0} {",
    "            set klt_exempt driver_only",
    "        } elseif {[llength $klt_pins] == 0 && [llength $klt_ports] == 1",
    "            && [sta::is_object [lindex $klt_ports 0]]",
    '            && [get_property [lindex $klt_ports 0] direction] eq "input"',
    "            && [[sta::sta_to_db_net $klt_design_net] getITermCount] == 0} {",
    "            set klt_exempt loadless_input",
    "        } else {",
    '            set klt_exempt ""',
    "        }",
    "        set klt_exempt",
    '    } klt_exempt_reason] && $klt_exempt_reason ne ""} {',
    "        if {![info exists klt_design_exempt]} {set klt_design_exempt 0}",
    "        incr klt_design_exempt",
    "        continue",
    "    }",
)


def extract_block(
    text: str, begin: str, end: str, *, whole_lines: bool = False
) -> str | None:
    """The text between the ``begin``/``end`` markers, or ``None`` when
    either marker is absent (an OpenROAD build that never reached that part
    of the script, a truncated run, or a caller parsing a stream the markers
    aren't in). Adjacent markers give ``""`` -- a present, empty block, which
    callers must keep distinct from a missing one. The first ``begin`` and
    the first ``end`` after it win when markers repeat. With ``whole_lines``,
    marker text embedded in a pin name or other record is data."""
    if whole_lines:
        start = re.search(rf"^{re.escape(begin)}(?=\r?$)", text, re.MULTILINE)
        if start is None:
            return None
        stop = re.compile(rf"^{re.escape(end)}(?=\r?$)", re.MULTILINE).search(
            text, start.end()
        )
        return text[start.end() : stop.start()] if stop else None
    try:
        start_idx = text.index(begin) + len(begin)
        stop_idx = text.index(end, start_idx)
    except ValueError:
        return None
    return text[start_idx:stop_idx]


#: The engine's ``-path_delay`` side of a measurement row, as responses name it.
_MEASURE_SIDES = {"max": "setup", "min": "hold"}


def parse_measurement_block(
    stdout: str,
    entries: list[dict[str, Any]],
    *,
    begin: str,
    end: str,
    row_tag: str,
    error_tag: str,
    missing_reason: str,
) -> dict[int, dict[str, Any]]:
    """``{index: {"setup": rows, "hold": rows, "reason": str | None}}`` from
    one session's ``begin``/``end`` block of per-entry slack measurements:
    one ``<row_tag>\\t<index>\\t<max|min>\\t<slack_ns>\\t<endpoint>`` row per
    timed path end, or ``<error_tag>\\t<index>\\t<side>\\t<error>`` when that
    side's query itself failed. ``rows`` is a list of ``(slack_ns, endpoint)``
    pairs in engine order, and ``reason`` is set when a side's query failed
    or returned a malformed row (that side's rows are ``None`` then, never
    ``0`` and never the global WNS). A present-but-empty list is "no timed
    path on this side" -- distinct from a missing block, which leaves every
    side ``None`` with ``missing_reason``.

    ``constraints.path_delays`` and ``constraints.multicycle_paths`` both
    read their block through here (issue #12298), so one set of rules
    decides which rows count as measured."""
    rows: dict[int, dict[str, list[tuple[float, str]]]] = {
        entry["index"]: {"setup": [], "hold": []} for entry in entries
    }
    failed: dict[int, dict[str, str]] = {index: {} for index in rows}
    block = extract_block(stdout, begin, end)
    if block is None:
        return {
            index: {"setup": None, "hold": None, "reason": missing_reason}
            for index in rows
        }
    for line in block.splitlines():
        _fold_measure_row(line, row_tag, error_tag, rows, failed)
    return {
        index: {
            "setup": None if "setup" in failed[index] else sides["setup"],
            "hold": None if "hold" in failed[index] else sides["hold"],
            "reason": "; ".join(
                f"{side}: {why}" for side, why in sorted(failed[index].items())
            )
            or None,
        }
        for index, sides in rows.items()
    }


def _fold_measure_row(
    line: str,
    row_tag: str,
    error_tag: str,
    rows: dict[int, dict[str, list[tuple[float, str]]]],
    failed: dict[int, dict[str, str]],
) -> None:
    """Fold one measurement or error row into ``rows``/``failed`` in place,
    ignoring every line that carries neither tag (stray engine warnings) or
    names an unknown entry index."""
    parts = line.split("\t")
    if parts[0] not in (row_tag, error_tag) or len(parts) < 2:
        return
    try:
        index = int(parts[1])
    except ValueError:
        return
    if index not in rows:
        return
    side = _MEASURE_SIDES.get(parts[2] if len(parts) > 2 else "")
    if parts[0] == error_tag:
        reason = "engine query failed: " + "\t".join(parts[3:]).strip()
        # An error row that names no side fails both.
        for failed_side in ("setup", "hold") if side is None else (side,):
            failed[index][failed_side] = reason
    elif side is not None:
        problem = _measure_row_problem(parts)
        if problem is None:
            rows[index][side].append((float(parts[3]), parts[4]))
        else:
            failed[index][side] = f"{problem}: {line!r}"


def _measure_row_problem(parts: list[str]) -> str | None:
    """Why one measurement row cannot be measured, or ``None`` if it can."""
    if len(parts) != 5:
        return "malformed engine row"
    try:
        slack = float(parts[3])
    except ValueError:
        return "malformed engine slack"
    if slack != slack or abs(slack) == float("inf"):
        return "non-finite engine slack"
    if not parts[4].strip():
        return "malformed engine row"
    return None


def spef_net_check_lines(
    net_names: list[str], *, full_lists: bool = False
) -> list[str]:
    """Correlate SPEF names with the linked design before reading parasitics.

    ``net_names`` uses the unescaped design spelling returned by
    ``post_route_sta._spef_net_names`` and OpenSTA's ``get_full_name`` (issue
    #1422). Both count pairs resolve names against one ``get_nets -quiet *``
    enumeration of the linked design, keyed by ``get_full_name`` in a Tcl
    array, so the OpenSTA query count stays at one bulk query per session
    however many names the SPEF declares (issue #11351: the per-name
    ``get_nets`` pattern search it replaced -- one per SPEF name, each over
    the whole linked design -- was reported to keep the first corner of a
    660,000-instance DEF from reaching ``read_spef`` for tens of minutes).

    The SPEF side counts every listed name found in the design, including
    nets the design side's own eligibility test excludes. The design side
    skips supply, empty, driver-only and loadless-input nets
    (:data:`SPEF_SKIP_EXEMPT_NET`), counts what it dropped in the
    :data:`SPEF_EXEMPT_NETS_BEGIN` block, and collects missing names: the
    first :data:`SPEF_MISSING_NETS_SAMPLE_LIMIT`, or all of them with
    ``full_lists`` (issue #11187)."""
    if full_lists:
        limit_lines: list[str] = []
        missing_branch = "    } else {"
    else:
        limit_lines = [f"set klt_design_missing_limit {SPEF_MISSING_NETS_SAMPLE_LIMIT}"]
        missing_branch = (
            "    } elseif {[llength $klt_design_missing] < $klt_design_missing_limit} {"
        )
    return [
        f"set klt_spef_nets [list {tcl_net_list(net_names)}]",
        "foreach klt_spef_net $klt_spef_nets {",
        "    set klt_spef_have($klt_spef_net) 1",
        "}",
        "set klt_design_total 0",
        "set klt_design_annotated 0",
        "set klt_design_exempt 0",
        "set klt_design_missing {}",
        *limit_lines,
        "foreach klt_design_net [get_nets -quiet *] {",
        "    set klt_design_name [get_full_name $klt_design_net]",
        "    set klt_design_have($klt_design_name) 1",
        *SPEF_SKIP_EXEMPT_NET,
        "    incr klt_design_total",
        "    if {[info exists klt_spef_have($klt_design_name)]} {",
        "        incr klt_design_annotated",
        missing_branch,
        "        lappend klt_design_missing $klt_design_name",
        "    }",
        "}",
        "set klt_spef_annotated 0",
        "foreach klt_spef_net $klt_spef_nets {",
        "    if {[info exists klt_design_have($klt_spef_net)]} {",
        "        incr klt_spef_annotated",
        "    }",
        "}",
        f'puts "{SPEF_NET_CHECK_BEGIN}"',
        'puts "$klt_spef_annotated [llength $klt_spef_nets]"',
        'puts "$klt_design_annotated $klt_design_total"',
        f'puts "{SPEF_NET_CHECK_END}"',
        f'puts "{SPEF_MISSING_NETS_BEGIN}"',
        "foreach klt_missing_net $klt_design_missing {",
        "    puts $klt_missing_net",
        "}",
        f'puts "{SPEF_MISSING_NETS_END}"',
        f'puts "{SPEF_EXEMPT_NETS_BEGIN}"',
        'puts "$klt_design_exempt"',
        f'puts "{SPEF_EXEMPT_NETS_END}"',
    ]


def _missing_net_names(stdout: str) -> list[str] | None:
    """Every name in the missing-nets block (one per line, already the design's
    real ``get_full_name`` spelling), or ``None`` when the block is absent."""
    block = extract_block(stdout, SPEF_MISSING_NETS_BEGIN, SPEF_MISSING_NETS_END)
    if block is None:
        return None
    return [line.strip() for line in block.splitlines() if line.strip()]


def parse_spef_exempt_net_count(stdout: str) -> int | None:
    """How many linked nets :data:`SPEF_SKIP_EXEMPT_NET` dropped from the
    design-side pair, or ``None`` when the block is absent (an older script
    or a run that never reached it)."""
    block = extract_block(stdout, SPEF_EXEMPT_NETS_BEGIN, SPEF_EXEMPT_NETS_END)
    if block is None:
        return None
    count = block.strip()
    return int(count) if count.isdigit() else None


def parse_spef_missing_nets(stdout: str) -> list[str]:
    """A capped sample of design-side net names that failed to correlate
    against the SPEF's own declared name set, parsed from
    :func:`spef_net_check_lines`'s own
    ``===KLT_STA_SPEF_MISSING_NETS_BEGIN===``/``===END===``-delimited stdout
    block. Returns ``[]`` when the markers aren't found (defensive; should not
    happen for a successful run) or the block is empty (nothing missing)."""
    return (_missing_net_names(stdout) or [])[:SPEF_MISSING_NETS_SAMPLE_LIMIT]


def validate_min_pulse_width_census(request: dict[str, Any]) -> bool:
    """Keep the complete pulse-width census unless explicitly disabled (#12641)."""
    value = request.get("min_pulse_width_census", True)
    if not isinstance(value, bool):
        raise PostRouteStaError("request.min_pulse_width_census must be a boolean")
    return value


def validate_full_lists(request: dict[str, Any], *, has_spef: bool) -> bool:
    """The optional top-level ``request.spef_annotation_full_lists`` boolean
    (issue #11187), ``False`` when omitted or ``null``. ``true`` needs a
    ``spef``: without one there is no ``spef_annotation`` block to extend."""
    value = request.get("spef_annotation_full_lists")
    if value is None:
        return False
    if not isinstance(value, bool):
        raise PostRouteStaError("request.spef_annotation_full_lists must be a boolean")
    if value and not has_spef:
        raise PostRouteStaError("request.spef_annotation_full_lists requires spef")
    return value


def full_annotation_lists(
    stdout: str,
    *,
    design_missing_count: int | None,
    gating_count: int | None,
    gating_pins: list[str] | None,
    floating_excluded: bool,
    loadless_input_excluded: bool,
) -> dict[str, Any]:
    """The ``spef_annotation.full_lists`` block (issue #11187): every missing
    design net and every gating unannotated driver, uncapped.

    A list is ``complete`` only when its length agrees with the count for
    that population, so a short or unavailable listing never reads as
    "nothing missing"; ``names`` is ``None`` when there is nothing trustworthy
    to show. ``floating_excluded`` / ``loadless_input_excluded`` are ``False``
    when that exempt split is unknown, in which case the driver names may
    include those exempt drivers."""
    missing = _missing_net_names(stdout) if design_missing_count is not None else None
    drivers_complete = gating_pins is not None and len(gating_pins) == gating_count
    return {
        "design_nets_missing": {
            "names": missing,
            "complete": missing is not None and len(missing) == design_missing_count,
        },
        "unannotated_drivers": {
            "names": gating_pins if drivers_complete or gating_pins else None,
            "complete": drivers_complete,
            "floating_excluded": floating_excluded,
            "loadless_input_excluded": loadless_input_excluded,
        },
    }


def validate_name_list(
    constraints: dict[str, object],
    key: str,
    *,
    list_kind: Literal["port", "input port", "instance"] = "port",
    clock_port: str | None = None,
    clock_reason: str = "",
) -> list[str] | None:
    """Validate literal STA names in request order and return a fresh list."""
    field = f"request.constraints.{key}"
    value = constraints.get(key)
    if value is None:
        return None
    if not isinstance(value, list):
        raise PostRouteStaError(f"{field} must be a list of {list_kind} names")
    name_kind, repeat_noun = (
        ("instance", "an instance") if list_kind == "instance" else ("port", "a port")
    )
    seen: set[str] = set()
    for name in value:
        if not isinstance(name, str) or not name or name != name.strip():
            raise PostRouteStaError(
                f"{field} entries must be non-empty {name_kind}-name strings "
                f"without leading/trailing whitespace (got {name!r})"
            )
        if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in name):
            raise PostRouteStaError(
                f"{field} entry {name!r} contains a control character"
            )
        if name == clock_port:
            raise PostRouteStaError(
                f"{field} must not name the clock port {name!r} -- {clock_reason}"
            )
        if name in seen:
            raise PostRouteStaError(f"{field} must not repeat {repeat_noun} ({name!r})")
        seen.add(name)
    return list(value) or None
