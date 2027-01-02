"""A deck-list ``--dry-run --backend batch`` report carries the whole-job-ceiling
assessment its preflight already made (issue #10488), as a corner dry run
does: the slice with the greatest bound, in the shape a deck ``--submit-only``
payload reports.

Lives beside ``tests/test_sim_decks_batch_ceiling.py`` rather than inside it:
that module sits near its file-size ratchet ceiling. Same fake fleet as
``tests/test_sim_decks.py`` -- nothing here touches AWS or S3, and a dry run
submits nothing.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools import sim, sim_batch_plan
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from test_sim_decks import TestBatchAsync as _TestBatchAsync
from test_sim_decks import _FakeFleet, write_request
from test_sim_decks_batch_ceiling import _deck_batch

#: The fleet file beside the request's provision script: each ``klt sim``
#: profile's whole-job ceiling, read as ``fleet_config``.
_FLEET_ENV = (
    "BATCH_MAX_JOB_SECONDS=3600\nBATCH_SIMLONG_MAX_JOB_SECONDS=7200\n"
    "BATCH_SIMXLONG_MAX_JOB_SECONDS=14400\n"
)
_OVERHEAD_S = 120


@pytest.fixture(autouse=True)
def _no_host_fleet_config(monkeypatch):
    """Every batch knob comes from the request or the fleet file the test
    writes, none from this host."""
    for name in (
        sb.MAX_JOB_SECONDS_ENV,
        sb.PROVISION_SCRIPT_ENV,
        sb.BUCKET_ENV,
        sim.BACKEND_ENV,
    ):
        monkeypatch.delenv(name, raising=False)


def _dry_run(tmp_path, request: dict, **kwargs) -> dict:
    return sim.run_sim(
        str(write_request(tmp_path, request)), backend="batch", dry_run=True, **kwargs
    )


def _timed(tmp_path, timeouts: tuple[int, ...], **batch) -> dict:
    """A batch deck list whose decks state ``timeouts``, one after another."""
    request = _deck_batch(tmp_path, **batch)
    for deck, timeout_s in zip(request["decks"], timeouts, strict=True):
        deck["timeout_s"] = timeout_s
    return request


def _submit_only(tmp_path, request: dict) -> dict:
    return _TestBatchAsync.run(
        tmp_path, request, submit_only=True, artifacts_dir=str(tmp_path / "out")
    )


def test_fitting_list_reports_the_assessment_a_submit_reports(
    tmp_path, monkeypatch, capsys
):
    calls = _TestBatchAsync.install(monkeypatch, _FakeFleet({"state": "done"}))
    request = _deck_batch(tmp_path)

    report = _dry_run(tmp_path, request)

    assert report["status"] == "valid"
    assert calls == []
    ceiling = report["job_ceiling"]
    assert ceiling["exceeds_ceiling"] is False
    assert ceiling["image_profile"] == "sim"
    assert "warning" not in ceiling
    assert report["warnings"] == []
    assert "klt sim: warning:" not in capsys.readouterr().err
    # The same assessment the submit paths report, key for key.
    path = str(tmp_path / "request.json")
    assert ceiling == sim_batch_plan.preflight_batch_request(path)
    assert ceiling == _submit_only(tmp_path, request)["job_ceiling"]


@pytest.mark.parametrize(
    ("image_profile", "ceiling_s", "timeout_s", "exceeds"),
    [
        pytest.param("simlong", 7200, 60, False, id="simlong-fits"),
        pytest.param("simlong", 7200, 3600, True, id="simlong-over-ceiling"),
        # Issue #10889: the same two decks fit the four-hour profile.
        pytest.param("simxlong", 14400, 3600, False, id="simxlong-fits"),
        pytest.param("simxlong", 14400, 7200, True, id="simxlong-over-ceiling"),
        pytest.param(None, 3600, 3600, True, id="default-profile-over-ceiling"),
    ],
)
def test_report_names_the_selected_profile_and_its_ceiling(
    tmp_path, monkeypatch, capsys, image_profile, ceiling_s, timeout_s, exceeds
):
    """The rows of issue #10488: the selected profile is readable from the
    report, and under the default ``warn`` an over-ceiling list stays
    ``valid`` with the stderr warning's own text at ``job_ceiling.warning``."""
    calls = _TestBatchAsync.install(monkeypatch, _FakeFleet({"state": "done"}))
    (tmp_path / "batch-fleet.env").write_text(_FLEET_ENV)
    request = _timed(tmp_path, (timeout_s, timeout_s))
    if image_profile is not None:
        request["batch"]["image_profile"] = image_profile

    report = _dry_run(tmp_path, request)

    assert report["status"] == "valid"
    assert calls == []
    ceiling = report["job_ceiling"]
    assert ceiling["image_profile"] == (image_profile or "sim")
    assert (ceiling["max_job_seconds"], ceiling["max_job_seconds_source"]) == (
        ceiling_s,
        "fleet_config",
    )
    assert ceiling["job_bound_s"] == 2 * timeout_s + _OVERHEAD_S
    assert ceiling["exceeds_ceiling"] is exceeds
    # Neither the stderr line nor the top-level ``warnings[]`` moved.
    assert report["warnings"] == []
    err = capsys.readouterr().err
    if exceeds:
        assert f"whole-job ceiling of {ceiling_s:g}s" in ceiling["warning"]
        assert err.count("klt sim: warning:") == 1
        assert f"klt sim: warning: {ceiling['warning']}" in err
    else:
        assert "warning" not in ceiling
        assert "klt sim: warning:" not in err


@pytest.mark.parametrize("missing", ["provision_script_path", "bucket"])
def test_deck_dry_run_requires_the_script_and_bucket(tmp_path, missing):
    request = _deck_batch(tmp_path, image_profile="simxlong")
    del request["batch"][missing]

    with pytest.raises(sim.SimError, match=rf"request\.batch\.{missing}"):
        _dry_run(tmp_path, request)


def test_deck_dry_run_requires_the_simxlong_key_once_configured(tmp_path):
    request = _deck_batch(tmp_path, image_profile="simxlong")
    (tmp_path / "batch-fleet.env").write_text("BATCH_MAX_JOB_SECONDS=3600\n")

    with pytest.raises(sim.SimError, match="BATCH_SIMXLONG_MAX_JOB_SECONDS") as error:
        _dry_run(tmp_path, request)
    assert error.value.code == "batch_image_profile_invalid"


def test_report_out_document_carries_the_assessment(tmp_path, monkeypatch, capsys):
    _TestBatchAsync.install(monkeypatch, _FakeFleet({"state": "done"}))
    out = tmp_path / "plan.json"
    path = write_request(tmp_path, _deck_batch(tmp_path, image_profile="simlong"))
    (tmp_path / "batch-fleet.env").write_text(_FLEET_ENV)

    argv = [
        "sim",
        str(path),
        "--backend",
        "batch",
        "--dry-run",
        "--format",
        "json",
        "--report-out",
        str(out),
    ]
    assert main(argv) == 0

    stdout = capsys.readouterr().out
    assert out.read_text() == stdout
    assert json.loads(stdout)["job_ceiling"]["image_profile"] == "simlong"


@pytest.mark.parametrize("cap", [None, 1], ids=["one-job", "capped"])
def test_text_output_states_the_list_and_no_unit_plan(
    tmp_path, monkeypatch, capsys, cap
):
    """``--format text`` is as before: the deck list is counted by its decks,
    and no ``batch plan:`` line reads one slice's assessment as the list's
    plan (deck slicing is not the assessment's ``effective_hosts``)."""
    _TestBatchAsync.install(monkeypatch, _FakeFleet({"state": "done"}))
    argv = [
        "sim",
        str(write_request(tmp_path, _deck_batch(tmp_path))),
        "--backend",
        "batch",
        "--dry-run",
        "--format",
        "text",
    ]
    if cap is not None:
        argv += ["--max-units-per-job", str(cap)]
    assert main(argv) == 0

    lines = capsys.readouterr().out.splitlines()
    assert lines[:3] == [
        "klt sim --dry-run: valid (2 unit(s), engine=ngspice, backend=batch)",
        "  tt_27c",
        "  ss_125c",
    ]
    assert not [line for line in lines if "batch plan:" in line]
