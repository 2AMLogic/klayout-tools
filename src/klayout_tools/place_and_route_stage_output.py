"""OpenROAD stage-output parsing, engine-failure diagnosis and stage metrics.

Split out of ``place_and_route.py`` (issue #8224) as a self-contained leaf:
the helpers that turn one stage's captured ``OpenRoadResult`` and
``-metrics`` dump into this verb's own vocabulary -- the multicycle
request-error check, the actionable engine-failure message with its
``DRT-0305`` constant-tie diagnosis, the antenna-violation count, the
routability-driven placement figures and the ``stages[]`` entry itself.
Nothing here depends on the orchestrator, which is why
``place_and_route_sta.py`` imports the two engine-failure helpers from here
at module level rather than deferring them to dodge an import cycle.
"""

from __future__ import annotations

import re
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
)
from .place_and_route_hints import grt_hint, null_unconstrained_fmax
from .place_and_route_multicycle import MulticycleConstraintError
from .place_and_route_pins import slot_shortage_hint
from .place_and_route_reports import parse_placement_routability
from .post_route_sta_multicycle import multicycle_request_error

#: Matches `check_antennas`'s own stdout summary line, e.g.
#: ``"[INFO ANT-0002] Found 3 net violations."`` -- see
#: :func:`_count_antenna_violations`.
_ANTENNA_VIOLATION_COUNT_RE = re.compile(r"Found (\d+) net violations")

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


def _engine_error_message(
    stage: str,
    completed: OpenRoadResult,
    *,
    pdk_info: dict[str, Any] | None = None,
    pin_constraints: list[dict[str, Any]] | None = None,
    top_ports: list[str] | None = None,
) -> str:
    """Build an actionable error message from a failed per-stage OpenROAD
    run: this verb's ``DRT-0305`` pre-check and hint list wrapped around the
    shared diagnostic scraper
    :func:`~klayout_tools._openroad_io.format_engine_error`, whose
    bracket-first, bare-``Error:``-second, three-line-tail-last preference
    (issue #1079) applies unchanged -- the same preference
    ``synthesize.py``'s ``_synthesis_error_message`` uses.

    ``DRT-0305`` (a constant-tie net reaching TritonRoute) is additionally
    *diagnosed* rather than passed through -- see
    :func:`_constant_tie_diagnosis`.

    ``pdk_info`` -- when the caller has one (``run_place_and_route`` always
    does, once liberty/LEF resolution has happened) -- feeds
    :func:`~klayout_tools._openroad_mount_hint.mount_namespace_hint`, appended
    as a further ``--`` clause when
    the failure looks like the container-wrapper mount gap issue #1868
    describes: ``openroad`` couldn't read a file this process just resolved
    and can itself still read. ``pdk_info`` is ``None`` in the existing
    ``DRT-0305``/bracket/trailer unit tests, which keep their pre-#1868
    messages unchanged.
    """
    diagnosis = _constant_tie_diagnosis(completed)
    if diagnosis is not None:
        error_line, hint = diagnosis
        return f"openroad '{stage}' stage failed: {error_line} -- {hint}"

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
            macro_spec.missing_lef_master_hint(streams),
            slot_shortage_hint(streams, pin_constraints, top_ports),
            grt_hint(stage, streams, completed.stdout or ""),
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
) -> dict[str, Any]:
    """Map one stage's raw OpenROAD ``-metrics`` JSON dump onto this
    contract's field names. See "Stage granularity and invocation shape"
    in ``docs/cli/place-and-route.md`` for how each stage produces the dump.
    This function defines the key mapping and includes only the keys that
    the stage's reports populate (contract spike section 5: "each with whatever
    subset of the top-level metric fields that stage's own OpenROAD reports
    provide")."""
    entry: dict[str, Any] = {"name": stage}

    die_area = metrics.get("design__die__area")
    if die_area is not None:
        entry["die_area_um2"] = round(die_area, 4)
    core_area = metrics.get("design__core__area")
    if core_area is not None:
        entry["core_area_um2"] = round(core_area, 4)
    utilization = metrics.get("design__instance__utilization")
    if utilization is not None:
        entry["utilization_pct"] = round(utilization * 100, 4)
    worst_slack = metrics.get("timing__setup__ws")
    if worst_slack is not None:
        entry["worst_slack_ns"] = round(worst_slack, 5)
    tns = metrics.get("timing__setup__tns")
    if tns is not None:
        entry["total_negative_slack_ns"] = round(tns, 5)

    if stage != "floorplan":
        wirelength = metrics.get(
            "route__wirelength", metrics.get("route__wirelength__estimated")
        )
        if wirelength is not None:
            entry["wirelength_um"] = round(wirelength, 4)
        fmax_hz = metrics.get("timing__fmax")
        if fmax_hz is not None:
            entry["fmax_mhz"] = round(fmax_hz / 1e6, 4)
        power_w = metrics.get("power__total")
        if power_w is not None:
            entry["estimated_power_mw"] = round(power_w * 1000, 4)
        # Only the `"cts"`/`"route"` stages' own generated Tcl runs
        # `report_clock_skew_metric` (see `_stage_script_lines`), so this
        # key is simply absent -- never present-but-zero -- on the other
        # stages; `.get` degrades that to `None` the same way every other
        # field above does (#783).
        clock_skew = metrics.get("clock__skew__setup")
        if clock_skew is not None:
            entry["clock_skew_ns"] = round(clock_skew, 5)
        if setup_violation_count is not None:
            entry["setup_violation_count"] = setup_violation_count
        if hold_violation_count is not None:
            entry["hold_violation_count"] = hold_violation_count
        # Issue #1826: the single, nominal-corner hold WNS, populated from
        # the same `"place"` stage onward as `hold_violation_count` above --
        # a real slack-in-ns margin, not just the pass/fail count that field
        # already provides. Named `nominal_hold_slack_ns` (not
        # `worst_hold_slack_ns`) to avoid colliding with that existing,
        # `"route"`-stage-only, corner-swept aggregate (issue #949) a few
        # lines below -- this field never replaces it, the same way
        # `worst_slack_ns` above is untouched by `worst_setup_slack_ns`.
        nominal_hold_slack = metrics.get("timing__hold__ws")
        if nominal_hold_slack is not None:
            entry["nominal_hold_slack_ns"] = round(nominal_hold_slack, 5)
        if antenna_violation_count is not None:
            entry["antenna_violation_count"] = antenna_violation_count
        if route_drc_violation_count is not None:
            entry["route_drc_violation_count"] = route_drc_violation_count
        # Issue #949: the corner-swept worst-case setup/hold slack, from the
        # post-route corner sweep (`_run_corner_sweep`) -- absent (never
        # present-but-null) on every stage but `"route"`, the same
        # `.get`-degrades-to-absent convention every other route-only field
        # above follows.
        if worst_setup_slack_ns is not None:
            entry["worst_setup_slack_ns"] = worst_setup_slack_ns
        if worst_hold_slack_ns is not None:
            entry["worst_hold_slack_ns"] = worst_hold_slack_ns
        # Issue #1092: the per-corner setup/hold slack breakdown backing the
        # two aggregates above -- `is not None` (not truthiness) so an
        # explicit `request.pdk.sweep_corners: []` (sweep zero corners)
        # reports `corners: []`, distinct from the `None`/absent value every
        # pre-`"route"` stage reports.
        if corners is not None:
            entry["corners"] = corners
            entry["library_limit_report_path"] = library_limit_report_path
        # Issue #1709: the design-rule-check verdict at those same swept
        # corners -- absent (never present-but-null) on every stage but
        # `"route"`, exactly like the two slack aggregates above, since the
        # corner-sweep invocation is the only session that loads the swept
        # decks' own max-transition/max-capacitance limits. `is not None`
        # (not truthiness) so a genuinely clean run reports an explicit `0`
        # rather than dropping the field, the same way
        # `route_drc_violation_count` already does.
        if max_transition_violation_count is not None:
            entry["max_transition_violation_count"] = max_transition_violation_count
        if max_capacitance_violation_count is not None:
            entry["max_capacitance_violation_count"] = max_capacitance_violation_count
        # Issue #2357: the library-only counterpart of the two fields above
        # -- checked against whatever the loaded liberty decks declare on
        # their own, *before* any `request.constraints.max_transition_ns`/
        # `.max_capacitance_pf` override is applied to the same session.
        # Same absent-before-`"route"`/present-but-zero-when-clean gating.
        # Reading this pair alongside the two above lets a caller tell a
        # guard-band overrun (this pair `0`, the effective pair nonzero)
        # apart from a genuine library violation (both pairs nonzero)
        # without opening the retained OpenROAD `stdout.log`.
        if max_transition_violation_count_vs_library is not None:
            entry["max_transition_violation_count_vs_library"] = (
                max_transition_violation_count_vs_library
            )
        if max_capacitance_violation_count_vs_library is not None:
            entry["max_capacitance_violation_count_vs_library"] = (
                max_capacitance_violation_count_vs_library
            )
        # Issue #2994: route-stage-only, absent elsewhere like the fields above.
        entry.update(_congestion_entry(congestion))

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
