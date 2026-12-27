"""Shared fakes for the ``request.utilization_search`` tests (issue #11291):
a full-route request over ``test_place_and_route``'s fake PDK install, and a
stubbed OpenROAD whose per-trial outcome is keyed on the requested
utilization found in the trial's script path -- which is what makes a
non-monotone response, a hard placement failure and a timing cliff all
expressible without OpenROAD.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import place_and_route
from test_place_and_route import (
    _base_request,
    _make_pdk_install,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
    _write,
    _write_request,
)

_PASSING_SWEEP = {
    "timing__setup__ws": 0.5,
    "timing__hold__ws": 0.1,
    "timing__setup__tns": 0.0,
    "timing__hold__tns": 0.0,
}

_GRT_REPORT = """\
[INFO GRT-0096] Final congestion report:
Layer     Resource    Demand    Usage (%)    Max H / Max V / Total Congestion
---------------------------------------------------------------------------------------
met1              2811           695           24.72%             0 /  0 /  0
met2              2730           841           30.81%             0 /  0 /  0
---------------------------------------------------------------------------------------
Total             9116          1544           16.94%             0 /  0 /  {overflow}

[INFO GRT-0014] Routed nets: 492
"""


def _setup(tmp_path, monkeypatch, search: dict, **request_overrides) -> str:
    """A full-route request carrying ``utilization_search`` over the fake PDK."""
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    _make_pdk_install(install_root, "sky130A")
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    _write(tmp_path / "gcd_synth.v", "// fake mapped netlist\n")
    return _write_request(
        tmp_path / "request.json",
        _base_request(utilization_search=search, **request_overrides),
    )


def _areas(aspect_index: int, utilization: float) -> dict:
    """The measured areas of a trial: core shrinks as ``1 / utilization`` per
    aspect ratio (halved for the second), die is 1000 um^2 larger."""
    core = round(300000 / utilization, 2) / (aspect_index + 1)
    return {"design__core__area": core, "design__die__area": core + 1000.0}


def _trial_of(script: str):
    match = re.search(r"trials[/\\](ar\d+)_u([0-9.]+)[/\\]", script)
    return None if match is None else (int(match[1][2:]), float(match[2]))


def _patch_metrics(path: str, values: dict) -> None:
    metrics = json.loads(Path(path).read_text(encoding="utf-8"))
    metrics.update(values)
    Path(path).write_text(json.dumps(metrics), encoding="utf-8")


class _SearchFake:
    """The per-trial OpenROAD fake: ``__call__`` dispatches on the stage."""

    def __init__(
        self, inner, place_fail_at, route_fail_at, setup_slack_at, overflow_at, drc_at
    ):
        self.inner = inner
        self.place_fail_at = place_fail_at
        self.route_fail_at = route_fail_at
        self.setup_slack_at = setup_slack_at
        self.overflow_at = overflow_at
        self.drc_at = drc_at
        self.invoked: list[str] = []

    def __call__(self, cmd, **kwargs):
        script = cmd[-1] if len(cmd) > 1 else ""
        trial = _trial_of(script)
        if cmd[:2] == ["openroad", "-version"] or trial is None:
            return self.inner(cmd, **kwargs)
        aspect_index, utilization = trial
        stem = os.path.basename(script)
        if stem.endswith("_route.tcl"):
            return self._route_stage(cmd, kwargs, script, aspect_index, utilization)
        return self._other_stage(cmd, kwargs, stem, aspect_index, utilization)

    def _route_stage(self, cmd, kwargs, script, aspect_index, utilization):
        if utilization in self.route_fail_at:
            self.invoked.append(os.path.basename(script))
            return fake_completed(returncode=1, stderr="[ERROR DRT-0199] no route")
        completed = self.inner(cmd, **kwargs)
        if utilization in self.drc_at:
            report = os.path.join(os.path.dirname(script), "gcd_route_drc.rpt")
            Path(report).write_text(
                "violation type: Metal Short\n\tsrcs:\n net: n1\n"
                * self.drc_at[utilization]
            )
        _patch_metrics(cmd[-2], _areas(aspect_index, utilization))
        return fake_completed(
            returncode=0,
            stdout=completed.stdout
            + _GRT_REPORT.format(overflow=self.overflow_at.get(utilization, 0)),
        )

    def _other_stage(self, cmd, kwargs, stem, aspect_index, utilization):
        if stem.endswith("_place.tcl") and utilization in self.place_fail_at:
            self.invoked.append(stem)
            return fake_completed(returncode=1, stderr="[ERROR GPL-0100] overflow")
        completed = self.inner(cmd, **kwargs)
        slack = self.setup_slack_at.get(utilization)
        if "corner" in stem and slack is not None:
            _patch_metrics(cmd[-2], {"timing__setup__ws": slack})
        elif stem.endswith(".tcl"):
            _patch_metrics(cmd[-2], _areas(aspect_index, utilization))
        return completed


def _stub_search_openroad(
    monkeypatch,
    *,
    route_fail_at: frozenset[float] = frozenset(),
    place_fail_at: frozenset[float] = frozenset(),
    setup_slack_at: dict[float, float] | None = None,
    overflow_at: dict[float, int] | None = None,
    drc_at: dict[float, int] | None = None,
    sweep_metrics: dict | None = None,
):
    """The success stub, with per-trial outcomes and area keyed on the trial.

    ``place_fail_at`` makes the ``place`` stage exit non-zero (a hard
    failure: no place checkpoint); ``route_fail_at`` the ``route`` stage (a
    soft one). ``setup_slack_at``/``overflow_at``/``drc_at`` give a trial a
    failing corner-sweep setup slack, GRT overflow or route DRC count. The
    measured core area shrinks as ``1 / utilization`` per aspect ratio, the
    die is 1000 um^2 larger, so the winner selection has real ordering.
    Returns the list of stage scripts the stub failed on purpose.
    """
    _stub_openroad_success(
        monkeypatch,
        corner_sweep_metrics=dict(
            _PASSING_SWEEP if sweep_metrics is None else sweep_metrics
        ),
    )
    fake = _SearchFake(
        place_and_route.subprocess.run,
        place_fail_at,
        route_fail_at,
        setup_slack_at or {},
        overflow_at or {},
        drc_at or {},
    )
    patch_openroad_run(monkeypatch, fake)
    _stub_merge_def_to_gds(monkeypatch)
    return fake.invoked


def _stage_root(tmp_path) -> Path:
    return tmp_path / ".klt" / "place-and-route"
