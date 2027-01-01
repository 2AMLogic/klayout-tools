"""Tests for `klt place-and-route --job-status` and the CLI surface of
`--submit-only` / `--attach` (issue #9761,
`src/klayout_tools/cli/place_and_route_async_cmd.py`).

Same hermetic fake fleet as `test_place_and_route_batch_async`; the submit is
done through the library, the reads and collections through `main`.
"""

# ruff: noqa: F401, F811  (fixtures are imported from the sibling test modules)

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from helpers.batch_status_fakes import freeze_status_clock
from klayout_tools import place_and_route_batch_async as par_async
from klayout_tools.cli import main
from klayout_tools.place_and_route import PlaceAndRouteError
from klayout_tools.sim_batch_knobs import CAPACITY_WAIT_ENV
from test_place_and_route_batch import _FakeRunner, _status, fake
from test_place_and_route_batch_async import (
    UNSUPPORTED,
    _edit_request,
    _error,
    _stage_root,
    _submit,
)
from test_place_and_route_batch_single import _single
from test_place_and_route_corners import CORNERS

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


# --------------------------------------------------------------------------- #
# --job-status
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("state", "terminal"), [("done", True), ("running", False), ("failed", True)]
)
def test_job_status_reads_one_state(fake, state, terminal, monkeypatch):
    request_path = _single(fake)
    monkeypatch.setenv(CAPACITY_WAIT_ENV, "bad")
    job_id = _submit(request_path)["job_id"]
    fake.status[CORNERS[0]] = _status(
        state, exit_code="1" if state == "failed" else "0"
    )
    launched = list(fake.launched)

    status = par_async.job_status(
        json.loads(Path(request_path).read_text()), job_id, pdk_variant=None
    )

    assert status["job_id"] == job_id
    assert status["state"] == state
    assert status["terminal"] is terminal
    assert fake.launched == launched
    assert not (_stage_root(request_path) / "gcd_floorplan.odb").exists()


def test_job_status_accepts_this_verbs_image_profile(fake):
    """The shared status read validates `klt sim`'s profiles; `heavy` is ours."""
    request_path = _single(fake)
    _edit_request(request_path, batch={"poll_interval_s": 0, "image_profile": "heavy"})
    job_id = _submit(request_path)["job_id"]

    status = par_async.job_status(
        json.loads(Path(request_path).read_text()), job_id, pdk_variant=None
    )

    assert status["state"] == "done"


def test_job_status_of_a_bad_id_is_an_error_with_its_code(fake):
    with pytest.raises(PlaceAndRouteError) as excinfo:
        par_async.job_status({}, "../x", pdk_variant=None)

    assert excinfo.value.code == "batch_job_id_invalid"


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def _cli(request_path: str, *args: str, fmt: str = "json") -> int:
    return main(["place-and-route", request_path, *args, "--format", fmt])


def test_cli_submit_then_status_then_attach(fake, capsys):
    request_path = _single(fake)

    assert _cli(request_path, "--backend", "batch", "--submit-only") == 0
    submitted = json.loads(capsys.readouterr().out)
    assert submitted["status"] == "submitted"
    job_id, manifest = submitted["job_id"], submitted["manifest_path"]
    assert Path(manifest).is_file()

    assert _cli(request_path, "--job-status", job_id) == 0
    status = json.loads(capsys.readouterr().out)
    assert (status["job_id"], status["state"], status["terminal"]) == (
        job_id,
        "done",
        True,
    )

    assert _cli(request_path, "--backend", "batch", "--attach", manifest) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "ok"
    assert report["environment"]["remote"]["job_id"] == job_id
    assert fake.launched == [job_id]


def test_cli_job_status_of_a_running_job_reports_running_seconds(
    fake, capsys, monkeypatch
):
    """The status read is `klt sim`'s, so a running P&R job carries the wall
    time since its `started_at` beside the runner's own figure (#12458)."""
    request_path = _single(fake)
    job_id = _submit(request_path)["job_id"]
    record = json.loads(_status("running", detail="executing")) | {
        "started_at": "2027-01-01T09:48:28Z",
        "updated_at": "2027-01-01T09:48:32Z",
    }
    fake.status[CORNERS[0]] = json.dumps(record)
    freeze_status_clock(monkeypatch, datetime(2027, 1, 1, 9, 58, 28, tzinfo=UTC))

    assert _cli(request_path, "--job-status", job_id) == 0
    status = json.loads(capsys.readouterr().out)

    assert status["state"] == "running"
    assert status["running_seconds"] == 600.0
    assert status["elapsed_seconds"] == 41
    assert "stale" not in status


def test_cli_submit_only_text_names_both_follow_up_commands(fake, capsys):
    request_path = _single(fake)

    code = _cli(request_path, "--backend", "batch", "--submit-only", fmt="text")

    out = capsys.readouterr().out
    assert code == 0
    assert f"job: {fake.launched[0]}" in out
    assert f"--job-status {fake.launched[0]}" in out
    assert f"--attach {_stage_root(request_path) / par_async.MANIFEST_NAME}" in out


def test_cli_a_refused_run_is_an_envelope_error_with_its_code(fake, capsys):
    request_path = _single(fake)

    code = _cli(request_path, "--backend", "local", "--submit-only")

    error = _error(capsys)
    assert code == 1
    assert error["code"] == UNSUPPORTED
    assert "requires the batch backend" in error["message"]
    assert fake.calls == []


def test_cli_a_failed_attach_exits_1_with_the_batch_code(fake, capsys):
    request_path = _single(fake)
    manifest = _submit(request_path)["manifest_path"]
    capsys.readouterr()  # the submit's own stderr progress line
    fake.status[CORNERS[0]] = _status("failed", exit_code="1", detail="boom")

    code = _cli(request_path, "--backend", "batch", "--attach", manifest)

    error = _error(capsys)
    assert code == 1
    assert fake.launched[0] in error["message"]
    assert error["code"] == "batch_job_failed"


@pytest.mark.parametrize(
    "extra",
    [
        ("--submit-only", "--attach", "m.json"),
        ("--submit-only", "--job-status", "par-1"),
        ("--attach", "m.json", "--job-status", "par-1"),
        ("--submit-only", "--check", "report.json"),
        ("--attach", "m.json", "--check", "report.json", "--rerun"),
        ("--submit-only", "--from-def", "routed.def"),
        ("--submit-only", "--resume"),
        ("--attach", "m.json", "--resume"),
        ("--job-status", "par-1", "--wait-for-capacity", "5"),
        ("--job-status", "par-1", "--backend", "local"),
    ],
)
def test_cli_refuses_flag_combinations_that_cannot_run_together(fake, capsys, extra):
    request_path = _single(fake)

    code = _cli(request_path, *extra)

    error = _error(capsys)
    assert code == 1
    assert error["code"] == UNSUPPORTED
    assert extra[0] in error["message"]
    assert (
        "cannot be combined" in error["message"]
        or "reads a batch job" in (error["message"])
    )
    assert fake.calls == []
    assert fake.launched == []


def test_cli_attach_with_a_capacity_wait_is_refused(fake, capsys):
    request_path = _single(fake)

    code = _cli(
        request_path,
        "--backend",
        "batch",
        "--attach",
        "m.json",
        "--wait-for-capacity",
        "5",
    )

    assert code == 1
    assert _error(capsys)["code"] == UNSUPPORTED
    assert fake.calls == []
