"""Per-pass ``detailed_route`` checkpoints of the ``"route"`` stage (issue
#11979).

The route stage runs ``global_route``, the initial ``detailed_route`` and
each ``repair_antennas``/reroute pair in one OpenROAD script, and writes its
database and DEF only at the end. A repair reroute that does not converge,
or a run stopped by ``stage_timeout_s``, therefore discarded a completed
initial route -- observed at 0 violations after about 35 minutes.

Now every ``detailed_route`` pass of the route stage leaves a checkpoint
right after it returns: ``<top>_route_pass_<i>.odb``, the design as the pass
left it (no fillers, none of the end-of-stage reports). The script writes it
through a ``.tmp`` name and renames it into place, so a file at the final
name is complete and an interrupted write is only ever the ``.tmp``. The
per-pass DRC report beside it (``<top>_route_pass_<i>_drc.rpt``;
``<top>_route_drc.rpt`` for the last pass) is the pass's violation count.

``<top>_route_checkpoints.json`` is the on-disk record: the route stage's
checkpoint binding (an input hash, :func:`binding_hash`), a ``status`` and
the complete checkpoints. Python writes it before the stage launches
(``running``) and again once the engine returned, failed or was stopped.
The response's route ``stages[]`` entry carries the same list as
``route_checkpoints``; a failed route error carries it as
``error.route_checkpoints``.

``--resume --route-checkpoint <i>`` finishes the route stage from pass
``i``'s checkpoint: ``read_db`` of that file replaces ``global_route`` and
the passes up to ``i``, the repair passes after it and every finishing step
(fillers, reports, DEF, netlist, ODB) run as before, and the stage commits
like any other. The record's binding must equal the current one, so changed
inputs refuse the checkpoint. The binding follows the stage records' own
exclusions (:data:`~klayout_tools.place_and_route_resume._REQUEST_HASH_EXCLUDE`),
which leave out ``max_antenna_repair_iterations`` and
``antenna_repair_ratio_margin``: no stage before ``route`` reads them and a
checkpoint does not depend on them, so a request may finish from a
checkpoint with no further repair, or retry with another margin, without
routing the earlier passes again.

Format: OpenROAD's ``write_db``/``read_db`` carry the global-route guides
and the detailed wiring -- ORFS's own ``detail_route.tcl`` loads
``5_1_grt.odb`` through ``read_db`` in a separate process and checks
``grt::have_routes`` before ``detailed_route`` and ``repair_antennas`` --
and the ``--eco`` repair reads a routed ODB the same way. Measured on
OpenROAD ``26Q3-1510-g6cb3f2b704``: ``write_db`` accepts the ``.tmp`` name
and the rename is atomic on Linux.
"""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from glob import escape as _glob_escape
from glob import glob as _glob
from shutil import copyfile
from typing import Any

from .place_and_route_antenna import final_pass as route_final_pass
from .place_and_route_base import PlaceAndRouteError
from .place_and_route_reports import count_route_drc_violations
from .place_and_route_resume import _REQUEST_HASH_EXCLUDE, stage_input_hash

RECORD_SCHEMA = "klt.place_and_route.route_checkpoints/1"

#: The record's ``status``: written before the stage launches, and once the
#: engine returned (``complete``), exited nonzero or was stopped (``failed``).
STATUS_RUNNING = "running"
STATUS_COMPLETE = "complete"
STATUS_FAILED = "failed"

RESUME_WARNING = (
    "the route stage resumed from the detailed_route pass {pass_index} "
    "checkpoint: global_route and the earlier passes did not run in this "
    "session, so congestion.global_route and the pass-0 series of "
    "congestion.detailed_route are null; the interrupted run's retained "
    "log holds them"
)


def resume_warnings(route_checkpoint: int | None) -> list[str]:
    """The response ``warnings`` slice of a route stage resumed from pass
    ``route_checkpoint``'s checkpoint; empty for every other run."""
    return (
        []
        if route_checkpoint is None
        else [RESUME_WARNING.format(pass_index=route_checkpoint)]
    )


def checkpoint_odb_path(output_dir: str, hdl_toplevel: str, pass_index: int) -> str:
    """``<top>_route_pass_<i>.odb``: the checkpoint after pass ``i``."""
    return os.path.join(output_dir, f"{hdl_toplevel}_route_pass_{pass_index}.odb")


def pass_drc_report_path(
    output_dir: str, hdl_toplevel: str, pass_index: int, final_pass: int
) -> str:
    """The ``detailed_route -output_drc`` report of pass ``pass_index`` when
    ``final_pass`` is the last pass: the historical unqualified name for the
    last pass, ``_pass_<i>`` before it (:func:`detailed_route_lines`)."""
    suffix = "" if pass_index == final_pass else f"_pass_{pass_index}"
    return os.path.join(output_dir, f"{hdl_toplevel}_route{suffix}_drc.rpt")


def record_path(output_dir: str, hdl_toplevel: str) -> str:
    """The on-disk record of the route stage's checkpoints."""
    return os.path.join(output_dir, f"{hdl_toplevel}_route_checkpoints.json")


def binding_hash(
    *,
    previous_hash: str | None,
    request: dict[str, Any],
    input_files: list[str | None],
) -> str:
    """What a checkpoint depends on: the previous stage's hash, the request
    without :data:`~klayout_tools.place_and_route_resume._REQUEST_HASH_EXCLUDE`
    (the repair keys included), and the input files' content hashes -- the
    route stage's own :func:`~klayout_tools.place_and_route_resume.
    stage_input_hash` over no script text, since the script is what a resume
    leaves out. A later run computes the same digest to decide whether an
    earlier run's checkpoint is its own."""
    trimmed = {k: v for k, v in request.items() if k not in _REQUEST_HASH_EXCLUDE}
    return stage_input_hash(
        stage="route",
        previous_hash=previous_hash,
        request=trimmed,
        script_lines=[],
        input_files=input_files,
    )


def entry(
    output_dir: str, hdl_toplevel: str, pass_index: int, final_pass: int
) -> dict[str, Any]:
    """One checkpoint as the response and the record list it: the pass, its
    ODB, its DRC report and that report's distinct violation count (``None``
    when the report is unreadable)."""
    report = pass_drc_report_path(output_dir, hdl_toplevel, pass_index, final_pass)
    return {
        "pass_index": pass_index,
        "odb_path": checkpoint_odb_path(output_dir, hdl_toplevel, pass_index),
        "drc_report_path": report,
        "drc_violation_count": count_route_drc_violations(report),
    }


def completed(
    output_dir: str, hdl_toplevel: str, final_pass: int
) -> list[dict[str, Any]]:
    """Every pass ``0..final_pass`` whose checkpoint ODB is on disk, in pass
    order. The script renames each into place, so presence means complete;
    a ``.tmp`` is never one."""
    return [
        entry(output_dir, hdl_toplevel, index, final_pass)
        for index in range(final_pass + 1)
        if os.path.isfile(checkpoint_odb_path(output_dir, hdl_toplevel, index))
    ]


def _unlink(path: str) -> None:
    if os.path.isfile(path):
        try:
            os.unlink(path)
        except OSError:
            pass


def clear(output_dir: str, hdl_toplevel: str, *, keep: int | None = None) -> None:
    """Delete every per-pass artifact of an earlier run, so a rerun never
    reports a checkpoint it did not write. With ``keep``, pass ``keep``'s
    checkpoint ODB and DRC report stay: a run resuming from that pass stands
    on them."""
    kept: set[str] = set()
    if keep is not None:
        # The resumed pass's own report, under the name it had unless the
        # earlier run made that pass its last (`<top>_route_drc.rpt`, which
        # the pattern below never matches).
        kept = {
            os.path.basename(checkpoint_odb_path(output_dir, hdl_toplevel, keep)),
            f"{hdl_toplevel}_route_pass_{keep}_drc.rpt",
        }
    for path in _glob(
        os.path.join(
            _glob_escape(output_dir), f"{_glob_escape(hdl_toplevel)}_route_pass_*"
        )
    ):
        if os.path.basename(path) not in kept:
            _unlink(path)
    _unlink(record_path(output_dir, hdl_toplevel))


def write_record(
    output_dir: str,
    hdl_toplevel: str,
    *,
    input_hash: str,
    status: str,
    checkpoints: list[dict[str, Any]],
) -> None:
    """Atomically rewrite the record. A record that cannot be written costs
    the run its discoverability and its resume path, never the run."""
    record = {
        "schema": RECORD_SCHEMA,
        "input_hash": input_hash,
        "status": status,
        "checkpoints": checkpoints,
    }
    path = record_path(output_dir, hdl_toplevel)
    tmp = f"{path}.tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(record, handle)
        os.replace(tmp, path)
    except (OSError, TypeError, ValueError):
        _unlink(tmp)


def load_record(output_dir: str, hdl_toplevel: str) -> dict[str, Any] | None:
    """The record iff it parses with this schema and lists checkpoints as
    ``{"pass_index": <int>, ...}`` entries; else ``None``."""
    try:
        with open(record_path(output_dir, hdl_toplevel), encoding="utf-8") as handle:
            record = json.load(handle)
    except (OSError, ValueError):
        return None
    checkpoints = record.get("checkpoints") if isinstance(record, dict) else None
    if (
        not isinstance(record, dict)
        or record.get("schema") != RECORD_SCHEMA
        or not isinstance(record.get("input_hash"), str)
        or not isinstance(checkpoints, list)
        or not all(
            isinstance(item, dict) and isinstance(item.get("pass_index"), int)
            for item in checkpoints
        )
    ):
        return None
    return record


def before_launch(
    output_dir: str,
    hdl_toplevel: str,
    *,
    input_hash: str,
    inherited: dict[str, Any] | None,
) -> None:
    """Clear an earlier run's per-pass artifacts (keeping ``inherited``'s
    checkpoint, when a run resumes from one) and write the ``running``
    record naming the checkpoint this run stands on."""
    keep = None if inherited is None else inherited["pass_index"]
    clear(output_dir, hdl_toplevel, keep=keep)
    write_record(
        output_dir,
        hdl_toplevel,
        input_hash=input_hash,
        status=STATUS_RUNNING,
        checkpoints=[] if inherited is None else [inherited],
    )


def after_stage(
    output_dir: str,
    hdl_toplevel: str,
    *,
    final_pass: int,
    input_hash: str,
    status: str,
) -> list[dict[str, Any]]:
    """Once the engine returned, failed or was stopped: the complete
    checkpoints on disk, written into the record under ``status``."""
    checkpoints = completed(output_dir, hdl_toplevel, final_pass)
    write_record(
        output_dir,
        hdl_toplevel,
        input_hash=input_hash,
        status=status,
        checkpoints=checkpoints,
    )
    return checkpoints


def resume_entry(
    output_dir: str,
    hdl_toplevel: str,
    *,
    pass_index: int,
    final_pass: int,
    input_hash: str,
) -> dict[str, Any]:
    """The checkpoint ``--route-checkpoint <pass_index>`` resumes from, as
    the response lists it, after refusing one that is not this request's:

    - a pass the request does not have (``pass_index`` outside
      ``0..final_pass``);
    - no record on disk, or one whose binding is another input's -- changed
      inputs refuse the checkpoint;
    - a record for these inputs whose pass was never completed (no ODB at
      the final name; a ``.tmp`` does not count).

    Each refusal is a :class:`PlaceAndRouteError` naming the flag.
    """
    odb = checkpoint_odb_path(output_dir, hdl_toplevel, pass_index)
    if not 0 <= pass_index <= final_pass:
        raise PlaceAndRouteError(
            f"--route-checkpoint {pass_index}: this request's route stage has "
            f"{final_pass + 1} detailed_route pass(es) (0..{final_pass}); set "
            "max_antenna_repair_iterations to at least that pass"
        )
    record = load_record(output_dir, hdl_toplevel)
    if record is None:
        raise PlaceAndRouteError(
            f"--route-checkpoint {pass_index}: no route checkpoint record at "
            f"{record_path(output_dir, hdl_toplevel)}; an earlier run of this "
            "request wrote none"
        )
    if record["input_hash"] != input_hash:
        raise PlaceAndRouteError(
            f"--route-checkpoint {pass_index}: the route checkpoints on disk "
            "were written for different inputs (the record at "
            f"{record_path(output_dir, hdl_toplevel)} does not match this "
            "request's route-stage inputs); rerun without --route-checkpoint"
        )
    if not os.path.isfile(odb):
        done = [
            str(item["pass_index"])
            for item in completed(output_dir, hdl_toplevel, final_pass)
        ]
        raise PlaceAndRouteError(
            f"--route-checkpoint {pass_index}: {odb} was not completed; "
            "complete checkpoints on disk: " + (", ".join(done) if done else "none")
        )
    listed = next(
        (
            item
            for item in record["checkpoints"]
            if item["pass_index"] == pass_index
            and isinstance(item.get("drc_report_path"), str)
        ),
        None,
    )
    report = (
        listed["drc_report_path"]
        if listed
        else pass_drc_report_path(output_dir, hdl_toplevel, pass_index, final_pass)
    )
    return {
        "pass_index": pass_index,
        "odb_path": odb,
        "drc_report_path": report,
        "drc_violation_count": count_route_drc_violations(report),
    }


def inherit_final_report(
    output_dir: str, hdl_toplevel: str, inherited: dict[str, Any], final_pass: int
) -> None:
    """When the resumed pass *is* the request's last pass, no reroute writes
    ``<top>_route_drc.rpt``; the checkpoint's own report is that pass's, so
    it becomes the final report the response's ``route_drc_violation_count``
    is read from. A source that is missing stays missing: the count reads
    ``null``, never a stale report."""
    if inherited["pass_index"] != final_pass:
        return
    target = pass_drc_report_path(
        output_dir, hdl_toplevel, inherited["pass_index"], final_pass
    )
    source = inherited["drc_report_path"]
    if source != target and os.path.isfile(source):
        try:
            copyfile(source, target)
        except OSError:
            pass


#: Why ``--route-checkpoint`` cannot run on the batch backend.
BATCH_REFUSAL = (
    "--route-checkpoint is not supported with --backend batch (the job runs "
    "on the fleet, without the earlier run's checkpoint directory)"
)


def validate_flag(
    route_checkpoint: int | None, resume: bool, request: dict[str, Any]
) -> None:
    """Refuse ``--route-checkpoint`` where it cannot apply: without
    ``--resume``, negative, or for a request that stops short of the
    ``route`` stage. Nothing to check, nothing raised."""
    if route_checkpoint is None:
        return
    if not resume:
        raise PlaceAndRouteError(
            "--route-checkpoint requires --resume: the earlier stages are "
            "reused and the route stage finishes from the checkpoint"
        )
    if route_checkpoint < 0:
        raise PlaceAndRouteError(
            "--route-checkpoint must be a detailed_route pass index (0 or more)"
        )
    if request.get("target_stage", "route") != "route":
        raise PlaceAndRouteError(
            "--route-checkpoint needs target_stage route (the route stage is "
            "the one with detailed_route passes)"
        )


class RouteStage:
    """The route stage's checkpoint bookkeeping for one run of the stage
    loop: the pass it resumes from, what it wrote, and the response and
    error fields. Every method but :meth:`prepare` is a no-op for the other
    stages, so the loop calls them unconditionally."""

    def __init__(
        self, output_dir: str, hdl_toplevel: str, route_checkpoint: int | None
    ) -> None:
        self.output_dir = output_dir
        self.hdl_toplevel = hdl_toplevel
        self.route_checkpoint = route_checkpoint
        self.inherited: dict[str, Any] | None = None
        self.final_pass = 0
        self._binding: str | None = None
        self._checkpoints: list[dict[str, Any]] = []

    def prepare(
        self,
        stage: str,
        checks: Any,
        previous_hash: str | None,
        request: dict[str, Any],
        files: list[str | None],
    ) -> dict[str, Any] | None:
        """At ``stage``'s hash time, for the stage's ``previous_hash``,
        ``request`` and input ``files``: the checkpoint a resumed route stage
        reads (refused here unless it is this request's own), else ``None``.
        ``checks`` is the validated request, whose cell library, library and
        repair count give the stage's last pass. The caller keeps hashing
        the *full* script, so a stage finished from a checkpoint commits
        like one that ran every pass."""
        if stage != "route":
            return None
        self.final_pass = route_final_pass(
            checks.cell_library, checks.library, checks.max_antenna_repair_iterations
        )
        self._binding = binding_hash(
            previous_hash=previous_hash, request=request, input_files=files
        )
        if self.route_checkpoint is None:
            return None
        self.inherited = resume_entry(
            self.output_dir,
            self.hdl_toplevel,
            pass_index=self.route_checkpoint,
            final_pass=self.final_pass,
            input_hash=self._binding,
        )
        return self.inherited

    def before_launch(self, stage: str) -> None:
        """Clear an earlier run's per-pass artifacts, keeping the resumed
        checkpoint, write the ``running`` record and, when the resumed pass
        is the last one, make its report the final ``<top>_route_drc.rpt``."""
        if stage != "route":
            return
        assert self._binding is not None
        before_launch(
            self.output_dir,
            self.hdl_toplevel,
            input_hash=self._binding,
            inherited=self.inherited,
        )
        if self.inherited is not None:
            inherit_final_report(
                self.output_dir, self.hdl_toplevel, self.inherited, self.final_pass
            )

    def attach_failure(self, stage: str, exc: PlaceAndRouteError) -> None:
        """A failed or stopped route stage still has every pass that
        returned before it: record and name them on ``exc``. A route error
        with no completed pass gains the empty list and no clause."""
        if stage != "route":
            return
        assert self._binding is not None
        attach_failure(
            exc,
            self.output_dir,
            self.hdl_toplevel,
            final_pass=self.final_pass,
            input_hash=self._binding,
        )

    def after_stage(self, stage: str) -> None:
        """The engine returned: the complete checkpoints, in the record
        under ``complete`` and kept for the stage entry."""
        if stage != "route":
            return
        assert self._binding is not None
        self._checkpoints = after_stage(
            self.output_dir,
            self.hdl_toplevel,
            final_pass=self.final_pass,
            input_hash=self._binding,
            status=STATUS_COMPLETE,
        )

    def stage_fields(self, stage: str) -> dict[str, Any]:
        """The route stage entry's additive ``route_checkpoints`` field."""
        return {"route_checkpoints": self._checkpoints} if stage == "route" else {}

    def pass_zero_ran(self, stage: str) -> bool:
        """False only for a route stage resumed from a checkpoint: no
        ``detailed_route`` pass 0 ran in that session."""
        return stage != "route" or self.inherited is None


@contextmanager
def failure_recorded(book: RouteStage, stage: str) -> Iterator[None]:
    """Around a stage's engine run: a route stage that raises has its
    completed checkpoints recorded and named on the error, and every error
    passes through unchanged."""
    try:
        yield
    except PlaceAndRouteError as exc:
        book.attach_failure(stage, exc)
        raise


def _count_text(checkpoint: dict[str, Any]) -> str:
    count = checkpoint["drc_violation_count"]
    return f"{count} DRC violations" if count is not None else "unreadable DRC count"


def failure_hint(checkpoints: list[dict[str, Any]]) -> str | None:
    """The ``--`` clause naming each complete checkpoint of a route stage
    that failed or was stopped, or ``None`` when none is on disk."""
    if not checkpoints:
        return None
    named = "; ".join(
        f"pass {item['pass_index']} ({_count_text(item)}) {item['odb_path']}"
        for item in checkpoints
    )
    return (
        "completed detailed_route checkpoint(s) on disk: "
        f"{named}; finish the route stage from one without repeating the "
        "earlier passes: klt place-and-route <request> --resume "
        "--route-checkpoint <pass>"
    )


def attach_failure(
    exc: PlaceAndRouteError,
    output_dir: str,
    hdl_toplevel: str,
    *,
    final_pass: int,
    input_hash: str,
) -> None:
    """Record a failed or stopped route stage's checkpoints and put them on
    its error: ``details["route_checkpoints"]`` and the :func:`failure_hint`
    clause at the end of the message. A route error with no checkpoint on
    disk gains the empty list and no clause."""
    checkpoints = after_stage(
        output_dir,
        hdl_toplevel,
        final_pass=final_pass,
        input_hash=input_hash,
        status=STATUS_FAILED,
    )
    exc.details = {**(exc.details or {}), "route_checkpoints": checkpoints}
    hint = failure_hint(checkpoints)
    if hint:
        exc.args = (f"{exc} -- {hint}",)
