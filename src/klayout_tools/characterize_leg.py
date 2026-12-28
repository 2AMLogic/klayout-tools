"""One ``klt characterize`` simulation leg with ``--resume`` support (issue
#5350), split out of :mod:`characterize` (size ratchet)."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from typing import Any

from . import sim
from ._text import read_text as _read_text
from .pdk import PdkNotFoundError, find_pdk


def _without_timeout(request_text: str | None) -> str | None:
    """The sim request minus ``options.timeout_s`` (#5410): a timeout does
    not change what runs, so raising it must not re-simulate a leg.

    Returned as canonical JSON text, not as the parsed object: Python compares
    ``false == 0``, and ``ngspice_options.gminsteps`` renders no card for the
    one and ``gminsteps=0`` for the other (#11270).
    """
    try:
        request = json.loads(request_text or "")
    except ValueError:
        return None
    if isinstance(request, dict) and isinstance(request.get("options"), dict):
        request["options"].pop("timeout_s", None)
    return json.dumps(request, sort_keys=True)


def resolve_resume(request: dict[str, Any], resume: bool | None) -> bool:
    """The explicit ``resume`` argument wins; else ``request.options.resume``."""
    if resume is not None:
        return resume
    return bool((request.get("options") or {}).get("resume", False))


#: The ``code`` of the one error-severity diagnostic a collected corner may
#: carry: a constraint probe's ``.meas`` that captured nothing.
PROBE_MISS_CODE = "measurement"

#: The severities that never mean the analysis failed.
_NON_BLOCKING_SEVERITIES = ("info", "warning")


def blocking_diagnostics(corner: dict[str, Any]) -> list[dict[str, Any]]:
    """The corner's diagnostics that say its analysis did not complete.

    Empty when the corner actually ran. A probe that fails to capture leaves
    its ``.meas`` without a crossing -- the probe's answer, not a simulation
    failure -- and a non-error diagnostic never blocks: ngspice's recovered
    DC-homotopy note (``info`` ``dc_homotopy_recovery``) rides on every deck
    of a cell whose storage nodes float at t=0, and recovered stepping
    narration is downgraded to a warning (issue #11627). Anything else at
    ``error`` (timeout, ``netlist``, ``analysis_aborted``, unrecovered
    stepping, ...) means no trustworthy result exists; so does an entry that
    does not say its severity.
    """
    return [
        d
        for d in corner.get("diagnostics") or []
        if d.get("code") != PROBE_MISS_CODE
        and d.get("severity") not in _NON_BLOCKING_SEVERITIES
    ]


def corner_collected(corner: dict[str, Any]) -> bool:
    """True when the corner actually ran: a ``pass``, or an ``error`` whose
    only error diagnostics are probe misses (:func:`blocking_diagnostics`)."""
    status = corner.get("status")
    return status == "pass" or (status == "error" and not blocking_diagnostics(corner))


def report_collected(report: dict[str, Any]) -> bool:
    """True when every corner actually ran (:func:`corner_collected`): a
    report holding an un-run/errored corner is re-simulated, not reused."""
    corners = report.get("corners")
    if not isinstance(corners, list) or not corners:
        return False
    return all(corner_collected(c) for c in corners if isinstance(c, dict))


def run_sim_leg(
    *,
    testbench_path: str,
    testbench_text: str,
    sim_request: dict[str, Any],
    sim_request_path: str,
    sim_report_path: str,
    sim_dir: str,
    backend: str | None,
    resume: bool,
    **run_sim_kwargs: Any,
) -> dict[str, Any]:
    """Write one leg's testbench + sim request and run it.

    Under ``resume``, a leg whose testbench and request are byte-identical to
    the ones already on disk and whose ``sim-report.json`` survives is not
    re-simulated -- its report is reloaded. A changed input drops the stale
    report; the leg then runs through ``run_sim(resume=True)``, whose own
    fingerprint guard decides what a leftover checkpoint / batch receipt may
    be reused (a mismatch resubmits, never attaches stale results).
    ``run_sim_kwargs`` (e.g. the ``--wait-for-capacity`` shard, #5348) pass
    straight through to ``sim.run_sim``.
    """
    request_text = json.dumps(sim_request, indent=2) + "\n"
    unchanged = (
        _read_text(testbench_path) == testbench_text
        and _without_timeout(_read_text(sim_request_path)) is not None
        and _without_timeout(_read_text(sim_request_path))
        == _without_timeout(request_text)
    )
    if resume and unchanged:
        cached = _read_text(sim_report_path)
        if cached is not None:
            try:
                report = json.loads(cached)
            except ValueError:
                report = None
            if isinstance(report, dict) and report_collected(report):
                return report
    if os.path.exists(sim_report_path):
        os.remove(sim_report_path)
    os.makedirs(os.path.dirname(testbench_path), exist_ok=True)
    with open(testbench_path, "w", encoding="utf-8") as handle:
        handle.write(testbench_text)
    with open(sim_request_path, "w", encoding="utf-8") as handle:
        handle.write(request_text)
    report = sim.run_sim(
        sim_request_path,
        artifacts_dir=sim_dir,
        backend=backend,
        resume=True if resume else None,
        **run_sim_kwargs,
    )
    with open(sim_report_path, "w", encoding="utf-8") as handle:
        json.dump(report, handle, indent=2)
        handle.write("\n")
    return report


def best_effort_pdk(request: dict[str, Any]) -> dict[str, Any] | None:
    """Resolve ``request.models.pdk``/``pdk_root`` for the provenance block,
    or ``None``.

    Best-effort by design, matching ``klt sim``'s own treatment of the same
    field: a request pointing straight at a model library with no PDK
    variant is legitimate, and a PDK that no longer resolves must not fail a
    run whose simulation already completed.
    """
    models = request.get("models")
    if not isinstance(models, dict):
        return None
    variant = models.get("pdk")
    root = models.get("pdk_root")
    if variant is None and root is None:
        return None
    try:
        return find_pdk(variant=variant, root=root)
    except PdkNotFoundError:
        return None


def make_deck_runner(
    *,
    work_dir: str,
    window: dict[str, Any],
    build_request: Callable[..., dict[str, Any]],
    extract: Callable[..., dict[str, Any]],
    error_cls: type[Exception],
    backend: str | None,
    resume: bool,
    batch_shard: dict[str, Any] | None,
) -> Callable[[str, list[Any], str, float], dict[str, Any]]:
    """A ``DeckRunner`` (:mod:`characterize_bisect`) over one cell's work
    directory: each labelled probe deck is written, simulated and read back
    under ``<work_dir>/constraints/<label>/``.

    Probe decks answer with the *absence* of a crossing as readily as a
    value, so the report is extracted with ``allow_missing=True``.
    """

    def run_deck(
        text: str, measurements: list[Any], label: str, stop_ns: float
    ) -> dict[str, Any]:
        deck_dir = os.path.join(work_dir, "constraints", label)
        os.makedirs(deck_dir, exist_ok=True)
        deck_path = os.path.join(deck_dir, "testbench.spice")
        deck_plan = {
            "measurements": measurements,
            "window": {**window, "stop_ns": stop_ns},
        }
        deck_request = build_request(plan=deck_plan, testbench_path=deck_path)
        request_path = os.path.join(deck_dir, "sim-request.json")
        try:
            report = run_sim_leg(
                testbench_path=deck_path,
                testbench_text=text,
                sim_request=deck_request,
                sim_request_path=request_path,
                sim_report_path=os.path.join(deck_dir, "sim-report.json"),
                sim_dir=os.path.join(deck_dir, "sim"),
                backend=backend,
                resume=resume,
                **(batch_shard or {}),
            )
        except sim.SimError as exc:
            raise error_cls(f"constraint simulation failed: {exc}") from exc
        return extract(report, request_path, allow_missing=True)

    return run_deck
