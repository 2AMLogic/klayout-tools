"""The route stage's checkpoints inside the stage loop (issue #11979).

:class:`RouteStage` is what :func:`~klayout_tools.place_and_route.
_run_single_corner` holds for a run: the pass ``--route-checkpoint`` resumes
from, the stage's binding and completed checkpoints, and the response and
error fields built from them. :func:`validate_flag` and
:data:`BATCH_REFUSAL` refuse the flag where it cannot apply;
:func:`failure_recorded` wraps a stage's engine run; the on-disk side
(paths, the record, the binding, the resume refusals) is
:mod:`klayout_tools.place_and_route_checkpoints`.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from .place_and_route_antenna import final_pass as route_final_pass
from .place_and_route_base import ANTENNA_CLEAN_PASS, PlaceAndRouteError
from .place_and_route_checkpoints import (
    STATUS_COMPLETE,
    STATUS_FAILED,
    after_stage,
    before_launch,
    binding_hash,
    resume_entry,
)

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
        self.max_pass = 0
        self.clean_pass: int | None = None
        self._binding: str | None = None
        self._checkpoints: list[dict[str, Any]] = []

    def prepare(
        self,
        stage: str,
        checks: Any,
        previous_hash: str | None,
        request: dict[str, Any],
        files: list[str | None],
        identities: dict[str, str | None] | None = None,
    ) -> dict[str, Any] | None:
        """At ``stage``'s hash time, for the stage's ``previous_hash``,
        ``request`` and input ``files`` (with the stage hash's ``identities``):
        the checkpoint a resumed route stage
        reads (refused here unless it is this request's own), else ``None``.
        ``checks`` is the validated request, whose cell library, library and
        repair count give the stage's last pass. The caller keeps hashing
        the *full* script, so a stage finished from a checkpoint commits
        like one that ran every pass."""
        if stage != "route":
            return None
        self.max_pass = route_final_pass(
            checks.cell_library, checks.library, checks.max_antenna_repair_iterations
        )
        self._binding = binding_hash(
            previous_hash=previous_hash,
            request=request,
            input_files=files,
            identities=identities,
        )
        if self.route_checkpoint is None:
            return None
        self.inherited = resume_entry(
            self.output_dir,
            self.hdl_toplevel,
            pass_index=self.route_checkpoint,
            final_pass=self.max_pass,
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
            final_pass=self.max_pass,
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
            final_pass=self.max_pass,
            input_hash=self._binding,
        )

    def after_stage(self, stage: str, metrics: dict[str, Any]) -> None:
        """The engine returned: the complete checkpoints, in the record
        under ``complete`` and kept for the stage entry."""
        if stage != "route":
            return
        assert self._binding is not None
        self.clean_pass = metrics.get(ANTENNA_CLEAN_PASS)
        self._checkpoints = after_stage(
            self.output_dir,
            self.hdl_toplevel,
            final_pass=self.max_pass,
            input_hash=self._binding,
            status=STATUS_COMPLETE,
            clean_pass=self.clean_pass,
        )

    def stage_fields(self, stage: str) -> dict[str, Any]:
        """The route stage entry's additive ``route_checkpoints`` field."""
        if stage != "route":
            return {}
        fields: dict[str, Any] = {"route_checkpoints": self._checkpoints}
        if self.clean_pass is not None:
            fields["antenna_repair_early_exit"] = {
                "reason": "zero_antenna_violations",
                "last_pass": self.clean_pass,
                "skipped_passes": self.max_pass - self.clean_pass,
            }
        return fields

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
