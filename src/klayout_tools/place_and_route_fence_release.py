"""One release retry when the legalizer cannot fit a fence's repeaters (issue #11303).

``klt_fence_bind`` adds a fence's qualifying repeaters to its group before
``detailed_placement``, which keeps them inside the region. A fence that is
already full has no site for them, and the legalizer then ends with
``[WARNING DPL-0701] ... Violations remain`` -- the stage failure
:func:`klayout_tools.place_and_route_stage_output._check_detailed_placement`
rejects. Rather than fail a run that succeeded before it had a binder, the
stage runs once more without the binder call: the linked members legalize as
they always did, and ``fence_audit`` reports the repeaters left outside.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ._openroad_io import write_script
from .place_and_route_base import DETAILED_PLACEMENT_STAGES, PlaceAndRouteError
from .place_and_route_stage_output import _PLACEMENT_NONCONVERGENCE_RE

#: The stage script's binder call, from
#: :func:`klayout_tools.place_and_route_fence_audit.fence_audit_lines`.
BIND_LINE = "klt_fence_bind"


def run_stage_releasing(
    run: Callable[..., Any],
    stage: str,
    released: list[str],
    script_path: str,
    metrics_path: str,
    **kwargs: Any,
) -> tuple[Any, str, list[str]]:
    """``run`` the stage (:func:`~klayout_tools.place_and_route_detour.run_stage`
    with the same arguments) and, when its legalizer did not converge with
    the repeaters bound, run it once more without the binder and note
    ``stage`` in ``released``."""
    completed, script_path, lines = run(script_path, metrics_path, **kwargs)
    nonconverged = any(
        _PLACEMENT_NONCONVERGENCE_RE.search(stream or "")
        for stream in (completed.stdout, completed.stderr)
    )
    if stage in DETAILED_PLACEMENT_STAGES and BIND_LINE in lines and nonconverged:
        kwargs["script_lines"] = [line for line in lines if line != BIND_LINE]
        write_script(
            script_path,
            kwargs["script_lines"],
            label="place-and-route",
            error_cls=PlaceAndRouteError,
        )
        completed, script_path, lines = run(script_path, metrics_path, **kwargs)
        released.append(stage)
    return completed, script_path, lines


def release_warnings(released: list[str]) -> list[str]:
    """One response warning per stage that ran again without the binder."""
    return [
        f"placement fence repeaters were not bound at the '{stage}' stage: "
        "the legalizer did not converge with them inside the fence, so the "
        "stage ran again without binding them; fence_audit reports the "
        "repeaters left outside"
        for stage in released
    ]
