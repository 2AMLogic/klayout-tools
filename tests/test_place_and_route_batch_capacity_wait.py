"""Tests for the capacity wait on `klt place-and-route --backend batch` (issue
#9692): `--wait-for-capacity` and the request's `batch.capacity_wait_s`.

Reuses `test_place_and_route_batch`'s fake transport. A launch the fleet
refuses is a `batch_no_capacity` `launch` failure; `launch_job` retries it
while the budget lasts, on both the multi-corner path and the single-unit one.
The backoff is zeroed so a retry never sleeps, and the invariant every test
keeps is the batch suite's: OpenROAD never runs on this host.
"""

# ruff: noqa: F401, F811  (the `fake` fixture is imported from the sibling test module)

from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import place_and_route, sim_batch
from klayout_tools import place_and_route_batch as par_batch
from klayout_tools import place_and_route_batch_job as par_job
from klayout_tools.cli import main
from klayout_tools.place_and_route import (
    PlaceAndRouteError,
    rerun_place_and_route_report,
    run_place_and_route,
)
from test_place_and_route_batch import _FakeRunner, _status, fake
from test_place_and_route_corners import CORNERS

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: Verbatim shape of 2am's `batch-fleet-provision.sh` `cmd_launch` refusal
#: (the one `sim_batch._classify_launch_failure` maps to `batch_no_capacity`).
_REFUSAL = (
    "error: no capacity in any of the 30 pools after 3 attempt(s) — this is "
    "the capacity-refusal case, and it is now visible instead of silent"
)


class _Fleet:
    """Refuses the first ``refusals`` `launch` calls, then defers to the fake
    transport, and records the `capacity_wait_s` every launch was given."""

    def __init__(self, fake: _FakeRunner, refusals: int) -> None:
        self.fake = fake
        self.refusals = refusals
        self.attempts = 0
        self.budgets: list[float] = []

    def __call__(self, argv: list[str], timeout_s: float) -> object:
        if "launch" in argv:
            self.attempts += 1
            if self.refusals > 0:
                self.refusals -= 1
                return fake_completed(returncode=1, stderr=_REFUSAL)
        return self.fake(argv, timeout_s)


@pytest.fixture
def fleet(fake, monkeypatch):
    """Installs a `_Fleet` (default: no refusals) as the batch transport."""

    def install(refusals: int = 0) -> _Fleet:
        transport = _Fleet(fake, refusals)
        monkeypatch.setattr(sim_batch, "_run_subprocess", transport)
        return transport

    real_launch = sim_batch.launch_job
    budgets: list[float] = []

    def launch_spy(config, *args, **kwargs):
        budgets.append(config.capacity_wait_s)
        return real_launch(config, *args, **kwargs)

    monkeypatch.setattr(sim_batch, "launch_job", launch_spy)
    # A retry waits 0 s, so the suite never sleeps for a real backoff.
    monkeypatch.setattr(sim_batch, "_capacity_backoff_s", lambda *a, **k: 0.0)
    install.budgets = budgets  # type: ignore[attr-defined]
    return install


def _edit_request(fake: _FakeRunner, **changes: Any) -> str:
    path = Path(fake.request_path)
    request = json.loads(path.read_text(encoding="utf-8"))
    request["batch"] = {"poll_interval_s": 0, **changes.pop("batch", {})}
    request.update(changes)
    path.write_text(json.dumps(request), encoding="utf-8")
    return str(path)


def _single_unit(fake: _FakeRunner, **batch: Any) -> str:
    """The fixture's request as a one-corner flow (one job, no `corner_runs`)."""
    return _edit_request(
        fake,
        pdk={"cell_library": "sky130_fd_sc_hd", "corner": CORNERS[0]},
        batch=batch,
    )


def _multi_corner(fake: _FakeRunner, **batch: Any) -> str:
    return _edit_request(fake, batch=batch)


# --------------------------------------------------------------------------- #
# The flag waits, on both paths
# --------------------------------------------------------------------------- #


def test_flag_waits_out_refusals_on_the_single_unit_path(fake, fleet):
    transport = fleet(refusals=2)
    request_path = _single_unit(fake)

    report = run_place_and_route(request_path, backend="batch", capacity_wait_s=600)

    assert report["status"] == "ok"
    assert "corner_runs" not in report
    assert transport.attempts == 3  # two refusals, then the launch that holds
    assert len(fake.launched) == 1
    assert fleet.budgets == [600.0]


def test_flag_waits_out_refusals_on_the_multi_corner_path(fake, fleet):
    transport = fleet(refusals=2)
    request_path = _multi_corner(fake)

    report = run_place_and_route(request_path, backend="batch", capacity_wait_s=600)

    assert report["status"] == "ok"
    assert [run["status"] for run in report["corner_runs"]] == ["ok"] * len(CORNERS)
    assert transport.attempts == len(CORNERS) + 2
    assert len(fake.launched) == len(CORNERS)
    # Every corner's launch carries the budget: it is per launch.
    assert fleet.budgets == [600.0] * len(CORNERS)


def test_without_a_wait_a_refusal_is_one_attempt_with_its_code(fake, fleet):
    transport = fleet(refusals=1)
    request_path = _single_unit(fake)

    with pytest.raises(PlaceAndRouteError) as excinfo:
        run_place_and_route(request_path, backend="batch")

    assert excinfo.value.code == "batch_no_capacity"
    assert transport.attempts == 1
    assert fleet.budgets == [0.0]


class _TickingTime:
    """Stands in for ``sim_batch.time`` only (never the process-wide module):
    every `monotonic()` read moves ``step`` seconds, so a refusing fleet
    outlasts any budget without a real wait."""

    def __init__(self, step: float) -> None:
        self.now = -step
        self.step = step

    def monotonic(self) -> float:
        self.now += self.step
        return self.now

    def __getattr__(self, name: str) -> Any:
        return getattr(time, name)


def test_a_budget_the_fleet_outlasts_still_fails_with_the_code(
    fake, fleet, monkeypatch
):
    """The retry loop ends when its budget does, with the original code."""
    fleet(refusals=100)
    request_path = _single_unit(fake)
    monkeypatch.setattr(sim_batch, "time", _TickingTime(step=400.0))

    with pytest.raises(PlaceAndRouteError, match="capacity wait budget of 600s") as exc:
        run_place_and_route(request_path, backend="batch", capacity_wait_s=600)

    assert exc.value.code == "batch_no_capacity"
    assert fake.launched == []


# --------------------------------------------------------------------------- #
# The request field (regression: it already waited, nothing covered it)
# --------------------------------------------------------------------------- #


def test_request_field_waits_on_the_single_unit_path(fake, fleet):
    transport = fleet(refusals=2)
    request_path = _single_unit(fake, capacity_wait_s=600)

    report = run_place_and_route(request_path, backend="batch")

    assert report["status"] == "ok"
    assert transport.attempts == 3
    assert fleet.budgets == [600.0]


def test_request_field_waits_on_the_multi_corner_path(fake, fleet):
    transport = fleet(refusals=2)
    request_path = _multi_corner(fake, capacity_wait_s=600)

    report = run_place_and_route(request_path, backend="batch")

    assert report["status"] == "ok"
    assert transport.attempts == len(CORNERS) + 2
    assert fleet.budgets == [600.0] * len(CORNERS)


# --------------------------------------------------------------------------- #
# Precedence and validation
# --------------------------------------------------------------------------- #


def test_flag_overrides_the_request_field(fake, fleet):
    fleet()
    request_path = _single_unit(fake, capacity_wait_s=30)

    run_place_and_route(request_path, backend="batch", capacity_wait_s=600)

    assert fleet.budgets == [600.0]


def test_a_zero_flag_beats_a_request_field_that_waits(fake, fleet):
    transport = fleet(refusals=1)
    request_path = _single_unit(fake, capacity_wait_s=600)

    with pytest.raises(PlaceAndRouteError) as excinfo:
        run_place_and_route(request_path, backend="batch", capacity_wait_s=0)

    assert excinfo.value.code == "batch_no_capacity"
    assert transport.attempts == 1


def test_the_loaded_request_is_not_mutated_by_the_override():
    request = {"batch": {"poll_interval_s": 5}}

    folded = par_job.with_capacity_wait_override(request, 90, "batch")

    assert folded["batch"] == {"poll_interval_s": 5, "capacity_wait_s": 90.0}
    assert request == {"batch": {"poll_interval_s": 5}}
    assert par_job.with_capacity_wait_override(request, None, "local") is request


@pytest.mark.parametrize("bad", [-1, -0.5, math.nan, math.inf, True])
def test_a_bad_value_is_refused_before_any_cloud_call(fake, fleet, bad):
    fleet()
    request_path = _single_unit(fake)

    with pytest.raises(PlaceAndRouteError, match="capacity_wait_s must be a non-neg"):
        run_place_and_route(request_path, backend="batch", capacity_wait_s=bad)

    assert fake.calls == []


def test_a_local_backend_refuses_the_flag(fake, fleet):
    fleet()

    with pytest.raises(
        PlaceAndRouteError, match="--wait-for-capacity requires backend 'batch'"
    ):
        run_place_and_route(fake.request_path, backend="local", capacity_wait_s=600)

    assert fake.calls == []


def test_a_host_default_batch_that_stepped_back_to_local_refuses_the_flag(
    fake, fleet, monkeypatch
):
    """One unit under `$KLT_SIM_BACKEND=batch` stays local, so the flag has
    nothing to wait for; it is refused, not silently dropped."""
    fleet()
    monkeypatch.setenv(par_batch.BACKEND_ENV, "batch")
    request_path = _single_unit(fake)

    with pytest.raises(PlaceAndRouteError, match=r"requires backend 'batch' \(got 'lo"):
        run_place_and_route(request_path, capacity_wait_s=600)

    assert fake.calls == []


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def _error(capsys) -> dict[str, Any]:
    return json.loads(capsys.readouterr().err)["error"]


def test_cli_flag_waits_and_reports_the_job(fake, fleet, capsys):
    transport = fleet(refusals=2)
    request_path = _single_unit(fake)

    code = main(
        [
            "place-and-route",
            request_path,
            "--backend",
            "batch",
            "--wait-for-capacity",
            "600",
            "--format",
            "json",
        ]
    )

    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["environment"]["remote"]["job_id"] == fake.launched[0]
    assert transport.attempts == 3


def test_cli_local_backend_gives_a_one_line_envelope_error(fake, fleet, capsys):
    fleet()

    code = main(
        [
            "place-and-route",
            fake.request_path,
            "--backend",
            "local",
            "--wait-for-capacity",
            "600",
            "--format",
            "json",
        ]
    )

    assert code == 1
    error = _error(capsys)
    assert error["command"] == "place-and-route"
    assert "--wait-for-capacity requires backend 'batch'" in error["message"]
    assert "\n" not in error["message"].strip()
    assert fake.calls == []


def test_cli_negative_value_is_an_envelope_error(fake, fleet, capsys):
    fleet()

    code = main(
        [
            "place-and-route",
            fake.request_path,
            "--backend",
            "batch",
            "--wait-for-capacity=-5",
            "--format",
            "json",
        ]
    )

    assert code == 1
    assert "non-negative number" in _error(capsys)["message"]
    assert fake.calls == []


def test_cli_non_numeric_value_is_a_usage_error(fake, capsys):
    with pytest.raises(SystemExit) as excinfo:
        main(["place-and-route", fake.request_path, "--wait-for-capacity", "soon"])

    assert excinfo.value.code == 2
    assert "invalid float value" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("extra", "needle"),
    [
        (["--check", "report.json"], "needs --rerun with --check"),
        (["--from-def", "routed.def"], "cannot be combined with --from-def"),
    ],
)
def test_cli_refuses_the_flag_where_nothing_is_launched(fake, capsys, extra, needle):
    code = main(
        [
            "place-and-route",
            fake.request_path,
            "--wait-for-capacity",
            "600",
            *extra,
            "--format",
            "json",
        ]
    )

    assert code == 1
    assert needle in _error(capsys)["message"]
    assert fake.calls == []


def test_cli_check_rerun_forwards_the_flag(fake, monkeypatch, capsys):
    seen: dict[str, Any] = {}

    def fake_rerun(report_path, request_path, **kwargs):
        seen.update(kwargs)
        return {"status": "match"}

    from klayout_tools.cli import place_and_route_cmd

    monkeypatch.setattr(place_and_route_cmd, "rerun_place_and_route_report", fake_rerun)

    code = main(
        [
            "place-and-route",
            fake.request_path,
            "--check",
            "report.json",
            "--rerun",
            "--backend",
            "batch",
            "--wait-for-capacity",
            "600",
            "--format",
            "json",
        ]
    )

    assert code == 0
    assert seen["capacity_wait_s"] == 600.0
    assert seen["backend"] == "batch"


def test_rerun_hands_the_budget_to_the_run(tmp_path, monkeypatch):
    committed = tmp_path / "report.json"
    committed.write_text(json.dumps({"status": "ok"}), encoding="utf-8")
    seen: dict[str, Any] = {}

    def fake_run(request_path, **kwargs):
        seen.update(kwargs)
        return {"status": "ok"}

    monkeypatch.setattr(place_and_route, "run_place_and_route", fake_run)

    rerun_place_and_route_report(
        str(committed), "request.json", backend="batch", capacity_wait_s=45
    )

    assert seen["capacity_wait_s"] == 45
    assert seen["backend"] == "batch"
