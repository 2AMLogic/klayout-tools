"""``klt place-and-route``'s top-level ``warnings[]`` composers (issue
#2086's assembly point, extracted from ``place_and_route.py``).

Every producer of the response's ``warnings`` array lives here so the
response assembly stays a single ``extend`` per producer and
:func:`klayout_tools.place_and_route.run_place_and_route` keeps its
complexity baseline. The composers are re-exported from
``place_and_route.py`` under their original names (the ``X as X`` alias
convention that module documents), so the test suite's direct calls and
``monkeypatch`` targets keep resolving.

Producers:

- the power-delivery audit's strings (issue #2086,
  :func:`klayout_tools.place_and_route_power_audit.power_delivery_warnings`)
  and the row-rail fallback caveat (issue #1985), composed by
  :func:`_response_warnings` together with the supply pins the floorplan
  stage left without a net or on the opposite rail (issue #10923, text from
  :mod:`klayout_tools.place_and_route_power_supplies`);
- the tap and end-cap cells inside a macro `halo`/`keepout` placement
  blockage (issue #10925), composed by :func:`_response_warnings` from
  :mod:`klayout_tools.place_and_route_blockage_audit`;
- the antenna-repair skip caveat (:func:`_antenna_repair_warnings`);
- what the declared clocks do not cover (:func:`clock_warnings`): an
  unconstrained run's skipped passes (issue #5672), the registers no
  declared clock reaches (issue #10034, :func:`unclocked_registers_warning`)
  and what the ``cts`` stage's trees did to each generated clock's own
  feedback path (issue #10098, :func:`feedback_path_warnings`) -- read off
  the ``cts`` entry wherever the run ended, so a ``route``-target response
  still carries it.
- the KLayout layer-map caveat (issue #4481) is composed by
  :func:`klayout_tools.place_and_route_layer_map.layer_map_warnings`, not
  here;
- what the DEF-to-GDS merge says about the stream it wrote
  (:func:`merge_warnings`): library views rounded onto the merge grid (issue
  #12174), single-pin net markers left off the manufacturing grid (issue
  #12379), ASAP7 V3 cuts that still fail ``V3.M4.AUX.2`` on their M4
  landing (issue #12601) and placed macros without a GDS view (issue
  #12594), for both the ``route`` stage and ``--from-def``;
- the Liberty-model caveat (issue #7411,
  :func:`liberty_model_response_warnings` and the stage-loop accumulators):
  when any stage's own Liberty read made OpenSTA **discard a timing model**
  -- ``[WARNING STA-1253]`` (a timing table names a ``lu_table_template``
  the library does not define) followed by ``[WARNING STA-1311]`` (the
  timing group left with no table models) -- one entry names the per-code
  counts and states the consequence. Every stage script reads the same
  deck, so identical lines are deduplicated across stages; a ``--resume``d
  stage never runs in-process, so its lines are recovered from the retained
  ``openroad-logs``.
- the unresolved engine version (issue #10155,
  :func:`engine_version_warning`, :func:`mixed_engine_builds_warning`):
  ``engine_version`` is read off the ``OpenROAD <version>`` banner of every
  retained stage log of the run (:func:`resolve_engine_version`) before the
  one-shot ``openroad -version`` probe is paid, and a report left with
  ``null`` -- nothing resolved, or the logs name more than one build --
  says so here instead of staying silently unnamed or naming one build.
"""

from __future__ import annotations

import os
from typing import Any

from . import _liberty_warnings
from ._openroad_engine import openroad_version
from ._openroad_io import openroad_banner_version
from .place_and_route_blockage_audit import blockage_overlap_warning
from .place_and_route_clock import ClockConstraints
from .place_and_route_gds_grid import view_rounding_warnings
from .place_and_route_macro_gap_probe import PROBE_SCRIPT_SUFFIX
from .place_and_route_macro_pg_pins import response_warnings as macro_pg_warnings
from .place_and_route_power_audit import (
    power_delivery_warnings as power_delivery_warnings,
)
from .place_and_route_power_audit import (
    row_rail_fallback_warning as row_rail_fallback_warning,
)
from .place_and_route_power_supplies import supply_warnings
from .place_and_route_script import (
    _antenna_diode_absent as _antenna_diode_absent,
)
from .place_and_route_single_pin_nets import off_grid_marker_warnings
from .place_and_route_unconstrained import unconstrained_warnings
from .place_and_route_v3_landing import v3_landing_warnings


def merge_warnings(merge_info: dict[str, Any]) -> list[str]:
    """The DEF-to-GDS merge's own entries; none when no merge ran."""
    warnings = view_rounding_warnings(merge_info.get("gds_view_rounding"))
    warnings.extend(off_grid_marker_warnings(merge_info.get("def_net_names")))
    warnings.extend(v3_landing_warnings(merge_info.get("m4_grid_repair")))
    for name in merge_info.get("lef_only_macros", []):
        warnings.append(
            f"Macro master '{name}' is missing its GDS view. Its cell is empty "
            "in the merged GDS, so vias on its LEF pins can leave isolated pads "
            "without the macro pin metal. Supply macros[].gds for one placement "
            "of this master."
        )
    return warnings


def unclocked_registers_warning(stage: dict[str, Any]) -> list[str]:
    """Issue #10034: registers no in-flow clock reaches, counted at the last
    completed ``stage`` (its ``unclocked_registers`` inventory field).

    The usual cause is a divided clock driven by a register -- a toggle
    flip-flop's Q -- that ``constraints.generated_clocks`` does not declare.
    Nothing in the flow times them, so every timing field reads clean
    without covering that domain; the entry says so, with the count, and
    points at the clock constraints that can cover the missing domain."""
    count = stage.get("unclocked_registers")
    if not count:
        return []
    registers = "register" if count == 1 else "registers"
    return [
        f"{count} {registers} reached the '{stage['name']}' stage with no clock "
        "reaching them in the in-flow constraints. The post-route corner sweep "
        "and spef_sta exclude these registers "
        "(timing_coverage.corner_sweep_excludes_unclocked_registers is true). "
        "Declare the root clock and use constraints.generated_clocks for a "
        "register-driven clock."
    ]


def _negative(slack: float | None) -> bool:
    return slack is not None and slack < 0


def _ns(slack: float | None) -> str:
    return "unavailable" if slack is None else f"{slack:.4f}"


def feedback_path_warnings(
    stage: dict[str, Any], *, repaired: bool = True
) -> list[str]:
    """Issue #10098: what the ``cts`` stage's clock trees did to each
    generated clock's own feedback path, read off that stage entry's
    ``feedback_paths`` rows.

    One entry per path whose setup slack the tree measurably changed, or
    that still has negative setup slack after the post-CTS repair -- the
    loop the tree broke and nothing repaired. It names the generated clock,
    the divider's pins, the three measured slacks and the loads kept off
    the tree. A path the tree left alone closes clean and says nothing; a
    measurement the engine did not report reads ``unavailable``.
    ``repaired`` is ``False`` when ``request.resizer_repair`` turned the
    post-CTS repair off (issue #11833), and the last slack then says so."""
    return [
        _feedback_warning(stage, path, repaired)
        for path in stage.get("feedback_paths") or []
        if path["cts_changed_slack"] or _negative(path["setup_slack_after_repair_ns"])
    ]


def _feedback_warning(
    stage: dict[str, Any], path: dict[str, Any], repaired: bool
) -> str:
    before = path["setup_slack_before_cts_ns"]
    after = path["setup_slack_after_cts_ns"]
    residual = path["setup_slack_after_repair_ns"]
    change = "" if before is None or after is None else f" ({after - before:+.4f} ns)"
    pins = ", ".join(path["off_tree_pins"])
    kept = (
        f"{pins} stayed on the clock's root net, off the tree"
        if pins
        else "nothing was kept off the tree"
    )
    end = (
        "after post-CTS repair"
        if repaired
        else "at the end of the stage (no post-CTS repair: request.resizer_repair "
        "is false)"
    )
    return (
        f"generated clock {path['clock']}'s own feedback path "
        f"{path['from_pin']} -> {path['to_pin']} at the '{stage['name']}' stage: "
        f"setup slack {_ns(before)} ns before clock_tree_synthesis, "
        f"{_ns(after)} ns after it{change}, {_ns(residual)} ns "
        f"{end}; {kept}"
        + ("; the path is still violated" if _negative(residual) else "")
        + "."
    )


def _feedback_stage(stages: list[dict[str, Any]]) -> dict[str, Any]:
    """The stage entry carrying ``feedback_paths``: the ``cts`` stage, which
    is not the last one once the run went on to ``route``."""
    return next((stage for stage in stages if "feedback_paths" in stage), {})


def clock_warnings(
    target_stage: str,
    clocks: ClockConstraints,
    stages: list[dict[str, Any]],
    request: dict[str, Any] | None = None,
) -> list[str]:
    """What the declared clocks do not cover: an unconstrained run's skipped
    passes (:func:`~klayout_tools.place_and_route_unconstrained.
    unconstrained_warnings`), issue #10034's registers no clock reaches at
    the last completed stage (:func:`unclocked_registers_warning`) and
    issue #10098's feedback-path findings at the ``cts`` stage. ``request``
    is the validated request, read for ``resizer_repair`` (issue #11833)."""
    repaired = (request or {}).get("resizer_repair") is not False
    return [
        *unconstrained_warnings(target_stage, clocks.port, clocks.period_ns),
        *unclocked_registers_warning(stages[-1]),
        *feedback_path_warnings(_feedback_stage(stages), repaired=repaired),
    ]


def _antenna_repair_warnings(
    target_stage: str, library: dict[str, Any] | None
) -> list[str]:
    """Warn when a ``route`` run skips antenna repair (``antenna_diode: null``)."""
    if target_stage != "route" or not _antenna_diode_absent(library):
        return []
    return [
        "antenna repair did not run: the effective request.library.antenna_diode is "
        "null (the library has no antenna diode), so repair_antennas "
        "was not called; the antenna check still ran"
    ]


def _response_warnings(
    power: dict[str, Any], *, stages: list[dict[str, Any]]
) -> list[str]:
    """Compose the response's top-level ``warnings`` array for one run from
    its own ``power`` block.

    - the power-delivery audit's own strings (issue #2086,
      :func:`power_delivery_warnings`), read off ``power.placed``: what the
      DEF was measured to place, for an omitted ``request.power`` or a
      supplied one whose grid came back incomplete/unverifiable;
    - the row-rail fallback caveat (issue #1985,
      :func:`row_rail_fallback_warning`) for ``power.row_rail``, appended --
      never folded into the audit's strings, so each entry stays true to its
      own evidence: the audit's prose is measured from the DEF and already
      refuses to claim "no rails" on the fallback path, while the caveat
      states the structural fact (horizontal rails only, no vertical straps,
      no tapcells, no multi-layer PDN vias) that makes the grid incomplete
      even when every measured count came back nonzero;
    - the unconnected and crossed supply pins of the floorplan stage (issue
      #10923, :func:`supply_warnings`), read off that stage's entry in
      ``stages``;
    - the tap and end-cap cells inside a macro ``halo``/``keepout`` blockage
      (issue #10925, :func:`blockage_overlap_warning`), read off
      ``power.placed`` when either count is nonzero;
    - the macro supply pins no stub or wiring reached (issue #11122), read
      off ``power.macro_pg_pins``;
    - a pin connectivity audit its time limit ended (issue #11743), read off
      the route stage's entry in ``stages``.
    """
    row_rail = power["row_rail"]
    warnings = power_delivery_warnings(power["placed"], power_requested=power["pdn"])
    if row_rail["emitted"]:
        warnings.append(row_rail_fallback_warning(row_rail["layer"]))
    warnings.extend(supply_warnings(stages))
    warnings.extend(blockage_overlap_warning(power["placed"]))
    warnings.extend(macro_pg_warnings(power))
    warnings.extend(_pin_audit_limit_warnings(stages))
    return warnings


def _pin_audit_limit_warnings(stages: list[dict[str, Any]]) -> list[str]:
    """One entry when the pin audit's time limit ended it (issue #11743): the
    run's ``status`` then says nothing about open instance pins."""
    completeness = ((stages[-1] if stages else {}).get("congestion") or {}).get(
        "completeness"
    )
    check = (completeness or {}).get("pin_connectivity") or {}
    if not check.get("time_limit_exceeded"):
        return []
    return [f"pin connectivity unchecked (issue #11743): {check['reason']}"]


def engine_log_texts(records: list[dict[str, Any]], output_dir: str) -> list[str]:
    """Issue #7411: the retained stdout/stderr log texts for one resumed
    stage's OpenROAD invocations.

    A ``--resume``d stage never runs in this process, so its own Liberty
    read survives only in the retained ``openroad-logs/<invocation_id>/
    {stdout,stderr}.log`` files under this run's ``output_dir`` (the layout
    ``_openroad_engine._LiveLogs`` owns). An invocation whose logs are
    absent or unreadable contributes nothing rather than failing the run --
    the resumed artifacts are already trusted evidence, and a missing log
    must not turn a recoverable stage into an error.
    """
    texts: list[str] = []
    for record in records:
        invocation_id = record.get("invocation_id")
        if not invocation_id:
            continue
        for stream in ("stdout", "stderr"):
            path = os.path.join(
                output_dir, "openroad-logs", invocation_id, f"{stream}.log"
            )
            try:
                with open(path, encoding="utf-8", errors="replace") as handle:
                    texts.append(handle.read())
            except OSError:
                continue
    return texts


def liberty_warning_lines_after_stage(
    lines: list[str], stdout: str, stderr: str
) -> list[str]:
    """Issue #7411: ``lines`` extended by one live stage's own stream pair
    -- every stage script re-reads the same deck, so identical lines are
    deduplicated and a repeated warning across stages is counted once."""
    return _liberty_warnings.merge_liberty_model_warning_lines(lines, stdout, stderr)


def liberty_warning_lines_from_resumed(
    lines: list[str], records: list[dict[str, Any]], output_dir: str
) -> list[str]:
    """Issue #7411: ``lines`` extended by one resumed stage's retained-log
    warning lines -- the ``--resume`` counterpart of
    :func:`liberty_warning_lines_after_stage`.

    The macro pin gap probe's run (issue #11124) times nothing, and the live
    path does not scan it, so it is skipped here too."""
    timed = [
        record
        for record in records
        if not str(record.get("script_name", "")).endswith(PROBE_SCRIPT_SUFFIX)
    ]
    return _liberty_warnings.merge_liberty_model_warning_lines(
        lines, *engine_log_texts(timed, output_dir)
    )


def liberty_model_response_warnings(lines: list[str]) -> list[str]:
    """Issue #7411: the zero-or-one-element ``warnings`` slice for the
    deduplicated Liberty-model warning lines -- ``[]`` on a clean deck, so
    a clean run's ``warnings`` array is byte-identical to a pre-#7411
    run."""
    message = _liberty_warnings.format_liberty_model_warning(
        _liberty_warnings.liberty_model_warning_block(lines)
    )
    return [message] if message is not None else []


# --------------------------------------------------------------------------- #
# Engine version (issue #10155)
# --------------------------------------------------------------------------- #

#: Bytes read from the head of a retained transcript when looking for the
#: engine's banner. The splash is the first line, and a large design's
#: route-stage log runs to tens of MB, so a log is never read whole here.
_BANNER_HEAD_BYTES = 4096


def engine_banner_builds(
    records: list[dict[str, Any]], output_dir: str
) -> list[tuple[str, str]]:
    """Issue #10155: ``(invocation, build)`` for every retained OpenROAD
    transcript under ``output_dir`` that opens with the engine's banner, in
    record order. ``invocation`` is the record's ``script_name`` (its
    ``invocation_id`` when that is missing).

    Reads the same ``openroad-logs/<invocation_id>/{stdout,stderr}.log``
    files :func:`engine_log_texts` does, but only each file's head, as raw
    bytes (:func:`openroad_banner_version` decodes the banner line
    strictly). Every record is read, not just the first with a banner: on
    ``--resume`` the resumed stages' logs were written by the interrupted
    run's engine, which need not be the build that ran the live stages. A
    missing or unreadable log, or one with no banner, contributes nothing.
    """
    builds: list[tuple[str, str]] = []
    for record in records:
        invocation_id = record.get("invocation_id")
        if not invocation_id:
            continue
        for stream in ("stdout", "stderr"):
            path = os.path.join(
                output_dir, "openroad-logs", invocation_id, f"{stream}.log"
            )
            try:
                with open(path, "rb") as handle:
                    head = handle.read(_BANNER_HEAD_BYTES)
            except OSError:
                continue
            version = openroad_banner_version(head)
            if version is not None:
                builds.append((record.get("script_name") or invocation_id, version))
                break
    return builds


def resolve_engine_version(
    records: list[dict[str, Any]], output_dir: str
) -> tuple[str | None, list[str]]:
    """Issue #10155: one run's ``engine_version`` and its ``warnings`` slice.

    The banners of the run's own stage logs come first: when every banner
    names the same build, that build is the version and the probe is not
    launched. Behind a container wrapper every invocation pays ``docker
    run`` startup, so on a loaded host the probe can exceed its budget
    while every stage, with its own larger one, completes. When the banners
    name more than one build (a ``--resume`` across an engine upgrade), no
    single build is true of the run: the version is ``None`` and the
    warning names each build and the invocations it ran
    (:func:`mixed_engine_builds_warning`). Only when no log carries a
    banner is the ``openroad -version`` probe run; ``None`` from it adds
    :func:`engine_version_warning`'s entry.
    """
    builds = engine_banner_builds(records, output_dir)
    distinct = {build for _invocation, build in builds}
    if len(distinct) == 1:
        return distinct.pop(), []
    if distinct:
        return None, [mixed_engine_builds_warning(builds)]
    version = openroad_version()
    return version, engine_version_warning(version)


def _grouped_builds(builds: list[tuple[str, str | None]]) -> str:
    """``build: a, b; other: c`` in first-seen order (``unresolved`` for
    ``None``)."""
    grouped: dict[str, list[str]] = {}
    for name, build in builds:
        grouped.setdefault(build or "unresolved", []).append(name)
    return "; ".join(f"{build}: {', '.join(names)}" for build, names in grouped.items())


def mixed_engine_builds_warning(builds: list[tuple[str, str]]) -> str:
    """Issue #10155: the ``warnings`` entry of a run whose retained stage
    logs name more than one OpenROAD build -- each build with the
    invocations whose log it opened."""
    return (
        "engine version mixed: engine_version is null because this run's "
        "retained stage logs name more than one OpenROAD build ("
        f"{_grouped_builds(list(builds))}), as a --resume across an engine "
        "upgrade does; this report does not name a single engine build"
    )


def engine_version_warning(engine_version: str | None) -> list[str]:
    """Issue #10155: the zero-or-one-element ``warnings`` slice for the
    engine build string -- ``[]`` for a resolved version; one entry,
    saying the report does not name its engine, for ``None``, which
    :func:`resolve_engine_version` reaches here only after the run's own
    stage logs carried no banner and the ``openroad -version`` probe
    failed, timed out or printed no version."""
    if engine_version is not None:
        return []
    return [
        "engine version unresolved: engine_version is null because no "
        "retained stage log opens with the OpenROAD banner and the "
        "openroad -version probe failed, timed out or printed no version; "
        "this report does not name the engine build that produced it"
    ]


def aggregate_engine_version(corner_runs: list[dict[str, Any]]) -> dict[str, Any]:
    """Issue #10155: the local ``pdk.rebuild_corners`` aggregate's version
    fields -- ``engine_version``, plus ``warnings`` only when it is
    ``null``.

    Every unit that produced a report resolved its own version through
    :func:`resolve_engine_version`. When they all name the same build, that
    is the aggregate's, and the slow probe is not paid again. When they do
    not -- different builds, or a unit left ``null`` (unresolved, or a
    mixed-build unit) -- no single build is true of the aggregate: it is
    ``null``, and its warning names each corner's build. Only when no unit
    produced a report (every unit failed before any stage ran) is the probe
    the aggregate's fallback.
    """
    reported = [
        (run.get("corner", "?"), run["engine_version"])
        for run in corner_runs
        if "engine_version" in run
    ]
    if not reported:
        version = openroad_version()
        fields: dict[str, Any] = {"engine_version": version}
        if version is None:
            fields["warnings"] = engine_version_warning(version)
        return fields
    distinct = {build for _corner, build in reported}
    if len(distinct) == 1 and None not in distinct:
        return {"engine_version": distinct.pop()}
    return {
        "engine_version": None,
        "warnings": [
            "engine version unresolved: engine_version is null because the "
            "corner units do not name one common OpenROAD build ("
            f"{_grouped_builds(reported)}); this report does not name a "
            "single engine build"
        ],
    }
