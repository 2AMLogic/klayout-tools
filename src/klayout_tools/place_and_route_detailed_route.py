"""The ``"route"`` stage's ``detailed_route`` passes and their request-level
bounds (issue #11677).

On a design whose detailed routing does not converge, every
``detailed_route`` call used to run to the engine's own end iteration -- 64
optimization passes -- and each antenna-repair reroute did the same again,
so a block could spend hours and still end with violations.
``request.stage_timeout_s`` bounded the wall clock, but an expired stage is
a CLI error with partial logs, not a report of what remains.
``request.route_detailed_iterations`` and ``request.route_disable_via_gen``
bound the passes instead, so the run ends with its residual violations in
the report (``route_drc_violation_count`` and
``congestion.detailed_route``).

Engine semantics, read on OpenROAD ``26Q3-1510-g6cb3f2b704`` and probed
through its ``detailed_route`` Tcl wrapper:

- ``-droute_end_iter`` is the *index* of the last iteration, not a count of
  passes. ``FlexDR::main`` (``src/drt/src/dr/FlexDR.cpp``) walks the
  ``strategy()`` table -- entry 0 is the initial route, entries 1..64 the
  optimization passes -- under ``if (iter_ > END_ITERATION) break``, so ``n``
  runs the initial pass plus ``n`` optimization iterations and ``0`` is the
  initial pass alone. A pass still ends early when its violation count
  reaches 0; neither option detects a plateau.
- The wrapper (``src/drt/src/TritonRoute.tcl``) checks the value with
  ``sta::check_positive_integer``, which accepts ``0`` and rejects a negative
  or non-integer with ``STA-0574``, then clamps anything above 64 to 64 with
  ``DRT 518``. The request range is ``0..64`` so a value is never clamped.
- Omitted, the wrapper passes ``-1`` and the engine keeps its own
  ``END_ITERATION = 80`` (``drt-global.h``), past the table's end: every pass.
- ``-disable_via_gen`` is a bare switch that turns off on-the-fly via
  generation for the call; the wrapper accepts no value for it.

:func:`detailed_route_lines` emits one pass. :func:`detailed_route_pass_lines`
emits the route stage's initial pass and every antenna-repair reroute with
the same options, each followed by its checkpoint (issue #11979;
:mod:`klayout_tools.place_and_route_checkpoints`).
:class:`DetailedRouteSettings` is the validated request
shape, read by ``_validate_request_level`` and the ``--eco`` request. The
module lives beside ``place_and_route_reports.py`` and
``place_and_route_script.py`` to keep those files under their size ceilings
(the ``place_and_route_pin_access.py`` precedent).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import partial
from typing import Any

from ._jsonnum import is_int
from ._tcl import tcl_literal
from .place_and_route_antenna import repair_pass_lines
from .place_and_route_base import (
    _ANTENNA_CANDIDATES_BEGIN,
    _ANTENNA_CANDIDATES_END,
    _ANTENNA_CANDIDATES_FAILED,
    _ANTENNA_REPAIR_PASS_LINE,
    ANTENNA_CLEAN_PASS,
    PlaceAndRouteError,
)
from .place_and_route_checkpoints import (
    checkpoint_odb_path,
    pass_drc_report_path,
)
from .place_and_route_pin_access import PinAccessSettings
from .place_and_route_progress import route_operation_lines

#: Upper bound on ``request.route_detailed_iterations``: the engine's own
#: clamp (``DRT 518``) and the length of its optimization table.
_MAX_DETAILED_ROUTE_ITERATIONS = 64

#: Where the iteration count lives in the request, for the error text.
_WHERE = "request.route_detailed_iterations"

#: The flushed stdout marker the checkpoint proc prints once a pass's
#: checkpoint is in place (``pass=<i> <path>``), for the retained transcript.
CHECKPOINT_MARKER = "KLT_ROUTE_CHECKPOINT"

#: The Tcl proc the route script defines once: a pass's checkpoint, written
#: through ``.tmp`` and renamed into place so the final name is complete
#: whenever it exists. ``write_db`` accepts any file name (OpenROAD
#: ``26Q3-1510-g6cb3f2b704``) and Tcl's ``file rename`` is ``rename(2)``.
_CHECKPOINT_PROC = (
    "proc klt_route_checkpoint {pass path} {",
    "  write_db $path.tmp",
    "  file rename -force $path.tmp $path",
    f'  puts "{CHECKPOINT_MARKER} pass=$pass $path"',
    "  flush stdout",
    "}",
)


def _iterations(value: Any) -> int | None:
    """``request.route_detailed_iterations``: ``None`` when omitted or
    ``null``, else an integer in ``0.._MAX_DETAILED_ROUTE_ITERATIONS``. A
    boolean is not an iteration count."""
    if value is None:
        return None
    if not is_int(value):
        raise PlaceAndRouteError(f"{_WHERE} must be an integer")
    if not (0 <= value <= _MAX_DETAILED_ROUTE_ITERATIONS):
        raise PlaceAndRouteError(
            f"{_WHERE} must be between 0 and {_MAX_DETAILED_ROUTE_ITERATIONS}"
        )
    return value


def _disable_via_gen(value: Any) -> bool:
    """``request.route_disable_via_gen``: ``False`` when omitted or ``null``."""
    if value is None:
        return False
    if not isinstance(value, bool):
        raise PlaceAndRouteError("request.route_disable_via_gen must be a boolean")
    return value


@dataclass(frozen=True)
class DetailedRouteSettings:
    """Opt-in ``request.route_detailed_iterations`` and
    ``request.route_disable_via_gen`` (issue #11677): OpenROAD's own
    ``detailed_route -droute_end_iter`` and ``-disable_via_gen``, passed to
    every detailed-route pass of the ``"route"`` stage and to the ``--eco``
    route.

    ``iterations`` is the engine's end iteration (the module docstring has
    the table walk): ``0`` is the initial route alone, ``64`` the engine's
    own effective default. Omitted or ``null`` emits no flag.
    ``disable_via_gen`` is the engine's bare switch, so ``true`` adds
    ``-disable_via_gen`` and ``false`` adds nothing. An omitted or empty
    setting leaves the generated Tcl byte-identical to a pre-#11677 run.
    """

    iterations: int | None = None
    disable_via_gen: bool = False

    @classmethod
    def from_request(cls, request: dict[str, Any]) -> DetailedRouteSettings:
        """The validated shape of the two top-level fields; each malformed
        value is a :class:`PlaceAndRouteError` naming its field."""
        return cls(
            iterations=_iterations(request.get("route_detailed_iterations")),
            disable_via_gen=_disable_via_gen(request.get("route_disable_via_gen")),
        )

    def tcl_flags(self) -> str:
        """The ``detailed_route`` arguments these settings add, each preceded
        by a space -- ``""`` when nothing is set."""
        words = []
        if self.iterations is not None:
            words.append(f"-droute_end_iter {self.iterations}")
        if self.disable_via_gen:
            words.append("-disable_via_gen")
        return "".join(f" {word}" for word in words)

    def applied_fields(self) -> dict[str, Any]:
        """The response's ``applied`` entries for the two request fields."""
        return {
            "route_detailed_iterations": self.iterations,
            "route_disable_via_gen": self.disable_via_gen,
        }


def detailed_route_lines(
    output_dir: str,
    top: str,
    seed: int,
    pass_index: int,
    final_pass: int,
    *,
    pin_access: PinAccessSettings | None = None,
    detailed: DetailedRouteSettings | None = None,
    checkpoint_odb: str | None = None,
    ratio_margin: int = 0,
) -> list[str]:
    """Keep the historical paths for the final pass, isolate earlier passes.

    Delete this pass's artifacts first: rerunning the same request must not
    append yesterday's violations to today's report. Nonfinal metrics use
    OpenROAD's metrics-stage formatter so their counters cannot collide with
    the final pass's unqualified keys (including the entire iteration series).
    Before the repair cap, the candidate check closes the scope and decides
    whether another repair is needed at the requested ratio margin.
    API: OpenROAD src/utl/include/utl/Logger.h, log_metric / metrics_stages_.
    ``pin_access`` (issue #10349) appends ``request.route_pin_access``'s
    arguments after the seed, so the report and maze paths keep their
    positions for the parsers that index them; ``detailed`` (issue #11677)
    appends its flags after those. The ``detailed_route`` call itself sits
    between flushed boundaries (issue #11564).

    ``checkpoint_odb`` (issue #11979) is the ODB the route stage keeps of
    this pass: its stale copies go with the first line's delete, and once
    ``detailed_route`` has returned -- after its end boundary, before the
    antenna check -- the checkpoint proc writes it through ``.tmp`` and
    renames it into place. ``None`` (the ``--eco`` route) keeps nothing.
    """
    suffix = "" if pass_index == final_pass else f"_pass_{pass_index}"
    drc_report = pass_drc_report_path(output_dir, top, pass_index, final_pass)
    maze_log = os.path.join(output_dir, f"{top}_route{suffix}_maze.log")
    stale = [drc_report, maze_log]
    if checkpoint_odb is not None:
        stale += [checkpoint_odb, f"{checkpoint_odb}.tmp"]
    lines = ["file delete -force " + " ".join(tcl_literal(path) for path in stale)]
    if pass_index != final_pass:
        lines.append(f'utl::push_metrics_stage "route_pass:{pass_index}__{{}}"')
    flags = "".join(
        settings.tcl_flags() for settings in (pin_access, detailed) if settings
    )
    lines += route_operation_lines(
        f"detailed_route:{pass_index}",
        [
            f"detailed_route -output_drc {tcl_literal(drc_report)} "
            f"-output_maze {tcl_literal(maze_log)} -or_seed {seed}{flags}"
        ],
    )
    if checkpoint_odb is not None:
        lines.append(f"klt_route_checkpoint {pass_index} {tcl_literal(checkpoint_odb)}")
    if pass_index < final_pass:
        lines += _candidate_lines(pass_index, final_pass, ratio_margin)
    return lines


def _candidate_lines(pass_index: int, final_pass: int, ratio_margin: int) -> list[str]:
    """Measure the current design inside its pass's metrics scope, then close it."""
    repair_pass = _ANTENNA_REPAIR_PASS_LINE.format(
        index=pass_index + 1, count=final_pass
    )
    # The engine's Tcl wrapper returns the integer from ant::check_antennas.
    # catch distinguishes a thrown error (even "0") from a count. Unknown
    # results leave repair enabled. Keep the verbose output for failure hints.
    lines = [
        f'puts "{_ANTENNA_CANDIDATES_BEGIN}"',
        f'puts "{repair_pass}"',
        "if {[catch {",
        "check_antennas -verbose",
        "} klt_antenna_count]} {",
        f'  puts "{_ANTENNA_CANDIDATES_FAILED} $klt_antenna_count"',
        "  set klt_antenna_count unknown",
        "}",
        f'puts "{_ANTENNA_CANDIDATES_END}"',
        "utl::pop_metrics_stage",
    ]
    if not ratio_margin:
        lines += [
            'set klt_antenna_clean [expr {$klt_antenna_count eq "0"}]',
            "if {$klt_antenna_clean} {",
            f"  utl::metric_integer {ANTENNA_CLEAN_PASS} {pass_index}",
            "}",
        ]
    return lines


def detailed_route_pass_lines(
    output_dir: str,
    top: str,
    seed: int,
    *,
    final_pass: int,
    diode_cell: str | None,
    ratio_margin: int,
    pin_access: PinAccessSettings | None = None,
    detailed: DetailedRouteSettings | None = None,
    first_pass: int = 0,
) -> list[str]:
    """The route stage's ``detailed_route`` passes (issue #11677): the
    initial route, then for each necessary antenna-repair iteration a
    ``repair_antennas`` pass followed by its reroute. Every pass is
    :func:`detailed_route_lines` with the same options, so a bound the
    request sets reaches the initial pass and each reroute alike.
    ``final_pass`` is the maximum reroute count (zero when ``diode_cell`` is
    ``None``: the library has no diode to insert).

    Each pass keeps a checkpoint (issue #11979): the proc
    :data:`_CHECKPOINT_PROC` is defined once, and every emitted pass calls
    it right after its ``detailed_route`` returns, so a reroute or repair
    that fails later leaves the earlier passes on disk.
    ``first_pass`` is the first pass this script runs: a route stage that
    resumes from pass ``i``'s checkpoint (``--resume --route-checkpoint
    <i>``) reads that checkpoint through ``read_db`` and emits ``i + 1``
    onward only -- nothing at all when ``i`` is the last pass.

    Post-route antenna repair (survey section 2.7/3.3): inserting a diode
    instance on a violating net changes that net's routing, so -- mirroring
    ORFS's own ``flow/scripts/detail_route.tcl``, which re-runs
    ``detailed_route`` immediately after ``repair_antennas`` to
    route/legalize each new diode instance -- this repeats the
    ``repair_antennas``/``detailed_route`` pair up to ``final_pass`` times (issue
    #939, default ``1``). A positive margin keeps all remaining passes.
    ``repair_antennas`` itself is never called with ``-iterations`` here --
    OpenROAD's own ``GlobalRouter.cpp`` explicitly warns against
    ``-iterations != 1`` once ``detailed_route`` has already run, exactly
    this stage's own call pattern (see :mod:`klayout_tools.place_and_route_
    script`'s module docstring for the full citation) -- so the bounded
    multi-pass behaviour is built at the flow level instead, mirroring
    ORFS's own opt-in ``MAX_REPAIR_ANTENNAS_ITER_DRT`` loop shape (unset,
    and therefore inactive/single-pass, in ORFS's own default flow). Each
    pass's candidates are recorded in the preceding route's metrics (#10015),
    and detour guides are rechecked before the final antenna report (#10002).
    """
    if first_pass > final_pass:
        return []
    route_pass = partial(  # every pass: initial route and each reroute
        detailed_route_lines,
        final_pass=final_pass,
        pin_access=pin_access,
        detailed=detailed,
        ratio_margin=ratio_margin,
    )
    lines = [*_CHECKPOINT_PROC]
    if first_pass:
        # The ODB is already routed. Check it before entering its first repair.
        lines.append(f'utl::push_metrics_stage "route_pass:{first_pass - 1}__{{}}"')
        lines += _candidate_lines(first_pass - 1, final_pass, ratio_margin)
    for pass_index in range(first_pass, final_pass + 1):
        guarded = pass_index > 0 and ratio_margin == 0
        if guarded:
            lines.append("if {!$klt_antenna_clean} {")
        if pass_index:
            assert diode_cell is not None  # no diode: zero passes
            lines += repair_pass_lines(diode_cell, ratio_margin, pass_index)
        lines += route_pass(
            output_dir,
            top,
            seed,
            pass_index,
            checkpoint_odb=checkpoint_odb_path(output_dir, top, pass_index),
        )
        if guarded:
            lines.append("}")
    return lines
