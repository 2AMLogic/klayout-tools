"""OpenROAD stage-output parsing, engine-failure diagnosis and stage metrics.

Split out of ``place_and_route.py`` (issue #8224) as a self-contained leaf:
the helpers that turn one stage's captured ``OpenRoadResult`` and
``-metrics`` dump into this verb's own vocabulary -- the request-error
checks (a rejected multicycle selector, an unresolved generated-clock
target), the actionable engine-failure message with its
``DRT-0305`` constant-tie diagnosis, the antenna-violation count, the
routability-driven placement figures and the ``stages[]`` entry itself.
Nothing here depends on the orchestrator, which is why
``place_and_route_sta.py`` imports the two engine-failure helpers from here
at module level rather than deferring them to dodge an import cycle.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from operator import mul, truediv
from typing import Any

from . import macros as macro_spec
from ._openroad_engine import (
    OpenRoadResult,
    container_runtime_hint,
    timing_status,
)
from ._openroad_io import format_engine_error
from ._openroad_mount_hint import mount_namespace_hint
from .place_and_route_base import (
    _ANTENNA_VIOLATIONS_BEGIN,
    _ANTENNA_VIOLATIONS_END,
    DETAILED_PLACEMENT_STAGES,
    PlaceAndRouteError,
    RequestRejectedError,
)
from .place_and_route_clock import generated_clock_link_error
from .place_and_route_dont_touch import dont_touch_hint, dont_touch_link_error
from .place_and_route_hints import (
    antenna_repair_hint,
    grt_hint,
    null_unconstrained_fmax,
    pin_access_hint,
)
from .place_and_route_io_delays import io_delay_port_error
from .place_and_route_multicycle import MulticycleConstraintError
from .place_and_route_pins import slot_shortage_hint
from .place_and_route_reports import parse_placement_routability
from .place_and_route_tap_gap import TapGapRisk, tap_gap_details
from .post_route_sta_multicycle import multicycle_request_error

#: Matches `check_antennas`'s own stdout summary line, e.g.
#: ``"[INFO ANT-0002] Found 3 net violations."`` -- see
#: :func:`_count_antenna_violations`.
_ANTENNA_VIOLATION_COUNT_RE = re.compile(r"Found (\d+) net violations")

_PLACEMENT_NONCONVERGENCE_RE = re.compile(
    r"\[WARNING DPL-0701\][^\r\n]*?\bViolations remain:[ \t]*(\d+)\b"
)

#: Matches TritonRoute's own constant-tie rejection, e.g. ``"[ERROR
#: DRT-0305] Net zero_ of signal type GROUND is not routable by TritonRoute.
#: Move to special nets."`` -- see :func:`_constant_tie_diagnosis` (#854).
_DRT_CONSTANT_NET_RE = re.compile(
    r"\[ERROR DRT-0305\][^\n]*?Net (?P<net>\S+) of signal type "
    r"(?P<sig_type>\S+)[^\n]*"
)


def _check_multicycle_error(completed: OpenRoadResult) -> None:
    if completed.returncode and (message := multicycle_request_error(completed.stdout)):
        with completed.diagnostics(MulticycleConstraintError):
            raise MulticycleConstraintError(message)


def _check_request_errors(completed: OpenRoadResult) -> None:
    """The request errors a session's own script can stop it on before it
    does any work: a rejected multicycle selector
    (:func:`_check_multicycle_error`), a ``constraints.generated_clocks``
    source or pin, or a ``dont_touch`` name (issue #11745), naming no -- or
    several -- linked objects, and an ``input_delays``/``output_delays`` key
    naming no port of a suitable direction (issue #10678). Each surfaces as
    the request error it is, ahead of the generic engine-failure message."""
    _check_multicycle_error(completed)
    if not completed.returncode:
        return
    for message in (
        generated_clock_link_error(completed.stdout or ""),
        io_delay_port_error(completed.stdout or ""),
        dont_touch_link_error(completed.stdout or ""),
    ):
        if message:
            with completed.diagnostics(RequestRejectedError):
                raise RequestRejectedError(message)


def _check_detailed_placement(
    stage: str, completed: OpenRoadResult, tap_gap_risk: TapGapRisk | None = None
) -> None:
    """Reject the legalizer's final nonconvergence verdict on either stream.

    ``tap_gap_risk`` is the run's tap-gap pre-flight finding (issue #11402),
    ``None`` when it flagged nothing: a nonconvergence then also carries
    :func:`~klayout_tools.place_and_route_tap_gap.tap_gap_details` of it, so
    the ``--format json`` envelope names the risk a ``--format text`` run
    has already printed. Reported as detected, never as the cause.
    """
    if stage not in DETAILED_PLACEMENT_STAGES:
        return
    for stream in (completed.stdout, completed.stderr):
        if match := _PLACEMENT_NONCONVERGENCE_RE.search(stream):
            raise PlaceAndRouteError(
                f"openroad '{stage}' stage failed: {match[0]}",
                details={
                    "stage": stage,
                    "placement": {"remaining_violation_count": int(match[1])},
                    **tap_gap_details(tap_gap_risk),
                },
            )


def _engine_error_message(
    stage: str,
    completed: OpenRoadResult,
    *,
    pdk_info: dict[str, Any] | None = None,
    pin_constraints: list[dict[str, Any]] | None = None,
    top_ports: list[str] | None = None,
    macros: list[dict[str, Any]] | None = None,
    antenna_repair: dict[str, Any] | None = None,
    pin_access: Sequence[str] = (),
) -> str:
    """Build an actionable error message from a failed per-stage OpenROAD
    run: this verb's ``DRT-0305`` pre-check and hint list wrapped around the
    shared diagnostic scraper
    :func:`~klayout_tools._openroad_io.format_engine_error`, whose
    bracket-first, bare-``Error:``-second, three-line-tail-last preference
    (issue #1079) applies unchanged -- the same preference
    ``synthesize.py``'s ``synthesis_error_message`` uses.

    ``DRT-0305`` (a constant-tie net reaching TritonRoute) is additionally
    *diagnosed* rather than passed through -- see
    :func:`_constant_tie_diagnosis`.

    ``antenna_repair`` (issue #10015) is the context
    :func:`~klayout_tools.place_and_route_hints.antenna_repair_failure`
    derived for a route stage that failed inside its repair loop; it adds the
    antenna repair ``--`` clause.

    ``pdk_info`` -- when the caller has one (``run_place_and_route`` always
    does, once liberty/LEF resolution has happened) -- feeds
    :func:`~klayout_tools._openroad_mount_hint.mount_namespace_hint`, appended
    as a further ``--`` clause when
    the failure looks like the container-wrapper mount gap issue #1868
    describes: ``openroad`` couldn't read a file this process just resolved
    and can itself still read. ``pdk_info`` is ``None`` in the existing
    ``DRT-0305``/bracket/trailer unit tests, which keep their pre-#1868
    messages unchanged.

    ``pin_access`` is the run's pre-flight pin-access ``warnings`` slice
    (issue #10010); it adds a ``--`` clause only to a ``route`` failure
    that itself reported ``DRT-0218``.
    """
    repair_hint = antenna_repair_hint(antenna_repair)
    diagnosis = _constant_tie_diagnosis(completed)
    if diagnosis is not None:
        error_line, hint = diagnosis
        message = f"openroad '{stage}' stage failed: {error_line} -- {hint}"
        return f"{message} -- {repair_hint}" if repair_hint else message

    # Each recognized-hint helper appends a further `--` clause. Issue
    # #2635: `ORD-2013` is what a hard macro with no `request.macros` entry
    # looks like, and the raw diagnostic says nothing about which request
    # field would have supplied its physical view.
    streams = f"{completed.stdout or ''}\n{completed.stderr or ''}"
    return format_engine_error(
        completed,
        context=f"'{stage}' stage",
        hints=(
            mount_namespace_hint(completed, pdk_info),
            container_runtime_hint(completed),
            macro_spec.missing_lef_master_hint(streams, macros=macros),
            slot_shortage_hint(streams, pin_constraints, top_ports),
            grt_hint(stage, streams, completed.stdout or ""),
            repair_hint,
            pin_access_hint(stage, streams, pin_access),
            dont_touch_hint(streams),
        ),
    )


def _constant_tie_diagnosis(
    completed: OpenRoadResult,
) -> tuple[str, str] | None:
    """``(error_line, hint)`` when a failed run hit ``DRT-0305``, else
    ``None`` (issue #854).

    ``DRT-0305`` is the one OpenROAD error this module translates rather
    than echoes, because its default surface is actively unhelpful: the
    informative line goes to **stdout** (utl's logger) while the
    uninformative Tcl summary -- ``Error: pnr_<top>_route.tcl, 6 DRT-0305``
    -- goes to **stderr**, which :func:`_engine_error_message`'s stderr-first
    preference would otherwise pick. So a caller saw a script line number
    and nothing else.

    What it actually means: OpenSTA's Verilog reader materialises one net
    per constant *value* it reads in a netlist (conventionally ``zero_`` and
    ``one_``), OpenROAD types those nets ``GROUND``/``POWER``, and
    TritonRoute refuses to route a power/ground-typed net as signal. The fix
    is upstream, in synthesis: map constants onto real tie cells so no bare
    constant literal ever reaches place-and-route -- which ``klt synthesize``
    now does for every ``cell_library`` in its own tie-cell table (#854).

    **Coverage correction (issue #1973).** Until #1973, the hint below said
    ``hilomap`` alone covered this -- which was only true for concrete
    ``1'b0``/``1'b1`` literals. ``hilomap`` does not recognise an ``x`` bit
    as a constant to map at all, so an ``x``-valued literal (a Verilog
    ``function``'s dangling argument wire is the usual source) survived
    synthesis and produced this exact ``DRT-0305`` anyway. ``klt synthesize``
    now runs ``setundef -zero`` **before** ``hilomap``, resolving every
    ``x`` bit to a concrete ``0`` that ``hilomap`` then tie-cell-maps
    identically to a literal constant -- so the hint's claim now holds for
    ``x`` too, for any ``cell_library`` in the tie-cell table. A
    ``cell_library`` *not* in that table still gets neither pass, which is
    why the hint keeps its "for every standard-cell library in its tie-cell
    table" qualifier and its hand-edit fallback.

    Reaching this diagnosis at all now implies the netlist did **not** come
    from a tie-cell-table ``klt synthesize`` run: a bare constant of either
    kind in a caller-supplied netlist is rejected up front by
    :func:`~klayout_tools.place_and_route_request._reject_unsupported_netlist_constructs`
    (the ``x`` case) or was already mapped (the ``0``/``1`` case). This stays
    as the last line of defense for the cases neither covers -- an unmapped
    ``1'b0``/``1'b1`` literal, or a constant OpenROAD materialises from
    something other than a literal in the Verilog text.
    """
    combined = f"{completed.stdout or ''}\n{completed.stderr or ''}"
    match = _DRT_CONSTANT_NET_RE.search(combined)
    if match is None:
        return None
    net, sig_type = match.group("net"), match.group("sig_type")
    return (
        match.group(0).strip(),
        f"net '{net}' is a constant tie, not a real signal: a bare 1'b0/1'b1 "
        f"literal in the netlist becomes a net OpenROAD types {sig_type}, and "
        f"TritonRoute will not route one. Re-synthesize the netlist so its "
        f"constants are driven by real tie cells -- `klt synthesize` does this "
        f"via yosys's `setundef -zero` + `hilomap` passes (which together "
        f"cover x-valued bits as well as 1'b0/1'b1 literals) for every "
        f"standard-cell library in its tie-cell table -- or hand-edit the "
        f"netlist to instantiate tie-high/tie-low cells before "
        f"place-and-route.",
    )


def _count_antenna_violations(stdout: str) -> int | None:
    """Parse the post-repair antenna-*violating-net* count from
    `check_antennas`'s own stdout, isolated between the
    ``_ANTENNA_VIOLATIONS_BEGIN``/``_END`` markers -- same marker-scrape
    convention as
    :func:`~klayout_tools._openroad_engine.count_violations`, but
    `check_antennas` prints one summary count line (``"Found N net
    violations."``, verified live against a real ``openroad/orfs:latest``
    run) rather than one line per violation, so this parses that count
    directly instead of counting lines. Returns ``None`` (never ``0``
    defensively) when the markers or the expected message aren't found --
    should not happen for a successful ``"route"`` stage run, and keeps a
    genuinely missing signal distinguishable from a confirmed-zero violation
    count."""
    try:
        start_idx = stdout.index(_ANTENNA_VIOLATIONS_BEGIN) + len(
            _ANTENNA_VIOLATIONS_BEGIN
        )
        stop_idx = stdout.index(_ANTENNA_VIOLATIONS_END, start_idx)
    except ValueError:
        return None
    match = _ANTENNA_VIOLATION_COUNT_RE.search(stdout[start_idx:stop_idx])
    return int(match.group(1)) if match else None


def _placement_routability_after(
    stage: str, stdout: str, previous: dict[str, Any]
) -> dict[str, Any]:
    """Issue #2994: the routability-driven placement figures to carry forward
    once ``stage`` has run -- parsed fresh from the ``place`` stage's log,
    unchanged for every other stage."""
    return parse_placement_routability(stdout) if stage == "place" else previous


def _congestion_entry(congestion: dict[str, Any] | None) -> dict[str, Any]:
    """Issue #2994: the route-stage-only ``congestion`` key for a stage entry
    (empty when the stage produced no congestion block)."""
    return {} if congestion is None else {"congestion": congestion}


#: ``(entry key, metrics keys, scale, operand, digits)`` -- one OpenROAD
#: ``-metrics`` key mapped onto a stage-entry field; see the two tables below.
_ScaledMetric = tuple[str, tuple[str, ...], Callable[[Any, Any], Any], float, int]

#: The fields every stage's own reports may populate, in response key order.
#: The value of the first metrics key the dump carries is scaled by
#: ``scale(value, operand)`` -- ``mul``/``truediv`` exactly as the hand-written
#: mapping applied them, so the rounded result and its JSON scalar type
#: (``0`` vs ``0.0``) are unchanged -- then rounded to ``digits``.
_COMMON_SCALED_METRICS: tuple[_ScaledMetric, ...] = (
    ("die_area_um2", ("design__die__area",), mul, 1, 4),
    ("core_area_um2", ("design__core__area",), mul, 1, 4),
    ("utilization_pct", ("design__instance__utilization",), mul, 100, 4),
    ("worst_slack_ns", ("timing__setup__ws",), mul, 1, 5),
    ("total_negative_slack_ns", ("timing__setup__tns",), mul, 1, 5),
)

#: Same shape, for the fields only the stages after ``"floorplan"`` report.
#: A later metrics key stands in when the earlier one is absent: an estimated
#: wirelength for an unmeasured one (an explicitly ``null`` measurement is
#: present, not absent, and leaves the field out). ``clock__skew__setup`` is
#: simply absent -- never present-but-zero -- on the stages whose generated Tcl
#: does not run ``report_clock_skew_metric`` (see ``_stage_script_lines``,
#: #783). Issue #1826: ``nominal_hold_slack_ns`` is the single, nominal-corner
#: hold WNS, named to avoid colliding with the ``"route"``-stage-only,
#: corner-swept ``worst_hold_slack_ns`` aggregate (issue #949); the two never
#: replace one another, the same way ``worst_slack_ns`` and
#: ``worst_setup_slack_ns`` coexist.
_POST_FLOORPLAN_SCALED_METRICS: tuple[_ScaledMetric, ...] = (
    ("wirelength_um", ("route__wirelength", "route__wirelength__estimated"), mul, 1, 4),
    ("fmax_mhz", ("timing__fmax",), truediv, 1e6, 4),
    ("estimated_power_mw", ("power__total",), mul, 1000, 4),
    ("clock_skew_ns", ("clock__skew__setup",), mul, 1, 5),
    ("nominal_hold_slack_ns", ("timing__hold__ws",), mul, 1, 5),
)

#: The order the response has always carried the post-floorplan fields in:
#: the scaled metrics, the caller-supplied counts and aggregates, the corner
#: breakdown and its library-limit report, and the congestion block.
_POST_FLOORPLAN_FIELD_ORDER = (
    "wirelength_um",
    "fmax_mhz",
    "estimated_power_mw",
    "clock_skew_ns",
    "setup_violation_count",
    "hold_violation_count",
    "nominal_hold_slack_ns",
    "antenna_violation_count",
    "antenna_violations",
    "antenna_violation_entry_count",
    "antenna_report_path",
    "route_drc_violation_count",
    "worst_setup_slack_ns",
    "worst_hold_slack_ns",
    "corners",
    "library_limit_report_path",
    "max_transition_violation_count",
    "max_capacitance_violation_count",
    "max_transition_violation_count_vs_library",
    "max_capacitance_violation_count_vs_library",
    "congestion",
)


def _first_present(metrics: dict[str, Any], keys: tuple[str, ...]) -> Any:
    """The value of the first key the dump carries, whatever it is (``None``
    included); ``None`` when the dump carries none of them."""
    for key in keys:
        if key in metrics:
            return metrics[key]
    return None


def _scaled_metrics(
    metrics: dict[str, Any], table: tuple[_ScaledMetric, ...]
) -> dict[str, Any]:
    """``{entry key: scaled and rounded value}`` for the table's metrics keys
    the dump populated, in table order -- an unpopulated key leaves its field
    out rather than reporting it as present-but-null."""
    fields: dict[str, Any] = {}
    for key, metrics_keys, scale, operand, digits in table:
        value = _first_present(metrics, metrics_keys)
        if value is not None:
            fields[key] = round(scale(value, operand), digits)
    return fields


def _present(pairs: tuple[tuple[str, Any], ...]) -> dict[str, Any]:
    """``{key: value}`` over the pairs whose value is not ``None`` -- so a
    caller that reported nothing for a field leaves it out, while a reported
    ``0`` or ``[]`` is kept."""
    return {key: value for key, value in pairs if value is not None}


def _extract_stage_metrics(
    stage: str,
    metrics: dict[str, Any],
    setup_violation_count: int | None,
    hold_violation_count: int | None,
    antenna_violation_count: int | None = None,
    route_drc_violation_count: int | None = None,
    worst_setup_slack_ns: float | None = None,
    worst_hold_slack_ns: float | None = None,
    corners: list[dict[str, Any]] | None = None,
    max_transition_violation_count: int | None = None,
    max_capacitance_violation_count: int | None = None,
    max_transition_violation_count_vs_library: int | None = None,
    max_capacitance_violation_count_vs_library: int | None = None,
    library_limit_report_path: str | None = None,
    congestion: dict[str, Any] | None = None,
    antenna: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Map one stage's raw OpenROAD ``-metrics`` JSON dump onto this
    contract's field names. See "Stage granularity and invocation shape"
    in ``docs/cli/place-and-route.md`` for how each stage produces the dump.
    This function defines the key mapping and includes only the keys that
    the stage's reports populate (contract spike section 5: "each with whatever
    subset of the top-level metric fields that stage's own OpenROAD reports
    provide").

    The scaled metrics come from the two tables above; the remaining
    post-floorplan parameters are copied through unchanged. Every field is
    gated on ``is not None`` (never truthiness): a field the stage did not
    report is absent, never present-but-null, while a genuinely clean run
    reports an explicit ``0``, an explicit ``request.pdk.sweep_corners: []``
    reports ``corners: []`` (issue #1092), and that same corner breakdown
    brings ``library_limit_report_path`` along even when it is ``null``.
    The four violation counts are ``None`` -- and so absent here, ``null`` at
    top level -- when the captured stdout lacks a complete marker-delimited
    report for them (issue #11363): never a fabricated ``0``.
    ``antenna`` (issue #11119, ``"route"`` only) is
    :func:`~klayout_tools.place_and_route_antenna.antenna_fields`' block,
    copied whole so an unreadable report states ``null``.
    The max-transition/max-capacitance pair (issue #1709) and its
    library-only counterpart (issue #2357, before any
    ``request.constraints`` override) come from the corner sweep alone, so
    like the aggregates beside them they only ever appear on ``"route"``.
    """
    entry: dict[str, Any] = {"name": stage}
    entry.update(_scaled_metrics(metrics, _COMMON_SCALED_METRICS))

    if stage != "floorplan":
        # `reported` holds exactly the fields this stage reported -- a field
        # whose value is `None` never enters it, except the corner breakdown's
        # companion path, which is reported (as `null`) whenever the
        # breakdown is -- and the order table emits them in response order.
        reported = _present(
            (
                ("setup_violation_count", setup_violation_count),
                ("hold_violation_count", hold_violation_count),
                ("antenna_violation_count", antenna_violation_count),
                ("route_drc_violation_count", route_drc_violation_count),
                ("worst_setup_slack_ns", worst_setup_slack_ns),
                ("worst_hold_slack_ns", worst_hold_slack_ns),
                ("max_transition_violation_count", max_transition_violation_count),
                ("max_capacitance_violation_count", max_capacitance_violation_count),
                (
                    "max_transition_violation_count_vs_library",
                    max_transition_violation_count_vs_library,
                ),
                (
                    "max_capacitance_violation_count_vs_library",
                    max_capacitance_violation_count_vs_library,
                ),
            )
        )
        reported.update(_scaled_metrics(metrics, _POST_FLOORPLAN_SCALED_METRICS))
        if corners is not None:
            reported["corners"] = corners
            reported["library_limit_report_path"] = library_limit_report_path
        # Issue #11119: route-stage-only; its `null`s are reported, not dropped.
        reported.update(antenna or {})
        # Issue #2994: route-stage-only, absent elsewhere like the fields above.
        reported.update(_congestion_entry(congestion))
        entry.update(
            {
                key: reported[key]
                for key in _POST_FLOORPLAN_FIELD_ORDER
                if key in reported
            }
        )

    # Issue #1865: whether the slack fields above are measurements at all.
    # OpenSTA reports the worst slack of a design with no constrained
    # startpoint/endpoint as `1e+39` -- a *positive* number, which a naive
    # `worst_slack_ns >= 0` gate reads as "timing closed with enormous
    # margin" on a design that was never timed. This field states the
    # difference mechanically, so no consumer has to special-case `1e+39` by
    # value. Computed over every slack field this stage actually reported
    # (TNS is excluded deliberately: an unconstrained run reports `0` there,
    # which is indistinguishable by value from a genuinely clean one).
    entry["timing_status"] = timing_status(
        (
            entry.get("worst_slack_ns"),
            entry.get("nominal_hold_slack_ns"),
            entry.get("worst_setup_slack_ns"),
            entry.get("worst_hold_slack_ns"),
        )
    )
    # Issue #4914: `timing__fmax` derives from the same unconstrained design
    # and is not backed by any timed path then; null it (keeping the key's
    # `number | null` type) so it cannot be read as an achievable clock.
    null_unconstrained_fmax(entry)

    return entry
