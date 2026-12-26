"""Register-to-register worst paths for ``klt sta``: the
``constraints.report_reg_to_reg`` request field, the ``reg_to_reg`` response
block it adds (issue #10955), the Tcl that queries the engine and the parser
for the rows.

Own module for the same reason :mod:`klayout_tools.post_route_sta_stages`
was: ``post_route_sta.py`` sits at its file-size ceiling. Of the STA record
modules it imports only :mod:`klayout_tools.post_route_sta_path_groups`,
whose row builder and block shape it reuses so the two blocks cannot drift
apart; nothing here imports ``post_route_sta``, so there is no import cycle.

With one clock, ``worst_slack_ns`` and ``worst_paths_by_group`` reduce over
every constrained path, port paths included. When port budgets are assumed
rather than known, the figure that does not depend on the assumptions -- the
slack between registers alone -- is therefore not in the response. The
OpenSTA form is ``report_checks -from [all_registers] -to [all_registers]``.

Engine facts, measured on OpenROAD 26Q3-1510 (sky130A):

- ``all_registers`` lists flip-flops and latches as instances, a hard macro
  included when its Liberty has a clocked output arc, ``ff`` group or not.
  A macro with only setup/hold arcs, an integrated clock gate and a gating
  AND are not listed, so a path into one of them is not reported.
- ``find_timing_paths -from [all_registers] -to [all_registers] -path_delay
  <max|min> -group_path_count 1 -endpoint_path_count 1`` returns the worst
  path end of every path group over the paths that launch from a listed
  register and capture at one. A path a port launches or captures is
  excluded. An asynchronous reset that a register launches stays, as a
  ``recovery`` / ``removal`` row of its own path group; one that a port
  launches does not appear. Time a port-launched path borrows through a
  transparent latch is carried into the row that starts at the latch.
- An empty register list makes the engine refuse the query (``STA-0511``),
  so a design with no register asks nothing and reports two empty lists,
  the same as a design whose registers have no path between them.
"""

from __future__ import annotations

from typing import Any

from .post_route_sta_errors import PostRouteStaError as PostRouteStaError
from .post_route_sta_path_groups import _paths_by_group_block, parse_side_path_block
from .post_route_sta_register_nets import note_path_pins

#: Issue #10955: brackets the register-to-register rows
#: (:func:`_reg_to_reg_lines`) a ``constraints.report_reg_to_reg`` request
#: emits. One ``PATH\t<max|min>\t<check_role>\t<slack_s>\t<startpoint>\t
#: <endpoint>`` row per path group per side -- the worst-path row's own
#: columns -- or a single ``ERROR\t<message>`` row when the query failed.
_REG_TO_REG_BEGIN = "===KLT_STA_REG_TO_REG_BEGIN==="
_REG_TO_REG_END = "===KLT_STA_REG_TO_REG_END==="


def _validate_report_reg_to_reg(constraints: dict[str, Any]) -> bool:
    """``constraints.report_reg_to_reg`` (issue #10955): optional boolean,
    ``False`` when the key is absent, so an unrequested session is
    byte-identical. A supplied value must be a JSON boolean; anything else,
    ``null`` included, is a request error, so a caller that sent the key
    never loses the report silently."""
    field = "request.constraints.report_reg_to_reg"
    value = constraints.get("report_reg_to_reg", False)
    if not isinstance(value, bool):
        raise PostRouteStaError(f"{field} must be a boolean")
    return value


def _reg_to_reg_lines(report_reg_to_reg: bool) -> list[str]:
    """Register-to-register worst setup (``max``) and hold (``min``) path
    ends, marker-delimited (issue #10955); no lines at all without
    ``report_reg_to_reg``, so an unrequested session is byte-identical.

    ``find_timing_paths -from [all_registers] -to [all_registers]
    -group_path_count 1 -endpoint_path_count 1`` returns the worst
    constrained path end of every path group over the paths that start and
    end at a register, so output is bounded by the number of path groups,
    never by design size. The register list is collected once; when it is
    empty nothing is queried, because the engine refuses an empty
    ``-from``/``-to`` and a design without a register has no
    register-to-register path to report -- that is an empty result, not a
    failed query. Each row is followed by the pin note the register-net
    fields resolve from (:func:`note_path_pins`). The whole query is
    ``catch``-wrapped: a failure yields an ``ERROR`` row (reported as
    ``status: "unavailable"``), never a fabricated path."""
    if not report_reg_to_reg:
        return []
    row = (
        'puts "PATH\\t$klt_rr_side\\t[$klt_pe check_role]\\t[$klt_pe slack]\\t'
        "[get_full_name [get_property $klt_pe startpoint]]\\t"
        '[get_full_name [get_property $klt_pe endpoint]]"'
    )
    return [
        f'puts "{_REG_TO_REG_BEGIN}"',
        "if {[catch {",
        "    set klt_rr_registers [all_registers]",
        "    if {[llength $klt_rr_registers] > 0} {",
        "        foreach klt_rr_side {max min} {",
        "            foreach klt_pe [find_timing_paths -from $klt_rr_registers "
        "-to $klt_rr_registers -path_delay $klt_rr_side -group_path_count 1 "
        "-endpoint_path_count 1] {",
        f"                {row}",
        f"                {note_path_pins('klt_pe')}",
        "            }",
        "        }",
        "    }",
        "} klt_reg_to_reg_error]} {",
        '    puts "ERROR\\t[string map [list \\n { } \\t { }] $klt_reg_to_reg_error]"',
        "}",
        f'puts "{_REG_TO_REG_END}"',
    ]


def _reg_to_reg_block(stdout: str) -> dict[str, Any]:
    """``reg_to_reg`` for one session (issue #10955): the shape of
    ``worst_paths_by_group`` built over :func:`_reg_to_reg_lines`' block --
    each side's rows worst first, each labelled by its own ``check_type``
    so a recovery row cannot hide the data setup figure. A side with no
    register-to-register path is an empty list under ``status: "ok"``; an
    absent block, an engine error or a malformed row is
    ``"unavailable"`` with a ``reason``, and the rows are never partially
    reported."""
    rows, reason = parse_side_path_block(
        stdout,
        begin=_REG_TO_REG_BEGIN,
        end=_REG_TO_REG_END,
        row_prefix="PATH",
        label="register-to-register",
        error_prefix="engine path introspection failed: ",
    )
    return _paths_by_group_block(rows, reason)


def _reg_to_reg_corner_field(stdout: str, report_reg_to_reg: bool) -> dict[str, Any]:
    """The ``{name: value}`` fragment ``post_route_sta`` folds into its
    per-corner fields: ``{"reg_to_reg": ...}`` when the request set
    ``report_reg_to_reg``, ``{}`` when it did not -- so the caller needs no
    branch of its own and an unrequested corner's fields stay
    byte-identical."""
    if not report_reg_to_reg:
        return {}
    return {"reg_to_reg": _reg_to_reg_block(stdout)}
