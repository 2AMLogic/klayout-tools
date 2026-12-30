"""Issue #11251: collection skips the published runner gates.

The collected runner identity and post-run ``engine_version`` comparison
still grade the report. Recovery launches from a shard-map attach are covered
in ``test_sim_batch_attach_recovery_gate``.

Offline only -- the fake S3 transport and the published-runner fixtures of
``test_sim_batch``; no fleet is reached.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _identity,
    _image,
    _install_fake_batch_transport,
    _launches,
    _pin_client_version,
    _publish_manifest,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)
from test_sim_batch_resume_attach_map import UNITS, _fleet
from test_sim_decks import TestBatchAsync as _TestBatchAsync
from test_sim_decks_batch_split import _MultiFleet
from test_sim_decks_batch_split import _request as _deck_request
from test_sim_decks_batch_split import _run as _run_deck

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

#: A client whose release has every feature these requests use (``decks[]``
#: included); the image it submitted against, which the collected jobs also
#: name; and what the pointer publishes before the attach -- another minor,
#: so the pre-launch version gate refuses a submit under the default
#: ``enforce``.
CLIENT = "0.9.2"
RUNNER = "0.9.0"
SKEWED = "0.5.0"

JOB_ID = "klt-sim-abc123"
#: The one unit of :func:`_corner_world`'s request.
UNIT_ID = "default/novdd/27C"


def _publish(tmp_path, monkeypatch, *images) -> list:
    """Pin the client, serve the published pointer from ``images``, and
    return the list every later pointer read is appended to."""
    _pin_client_version(monkeypatch, CLIENT)
    _publish_manifest(tmp_path, monkeypatch, list(images))
    reads: list = []
    real = sb.sim_batch_image.read_batch_runner_pointer
    monkeypatch.setattr(
        sb.sim_batch_image,
        "read_batch_runner_pointer",
        lambda *args, **kwargs: reads.append(args) or real(*args, **kwargs),
    )
    return reads


# --------------------------------------------------------------------------- #
# Corner grid
# --------------------------------------------------------------------------- #


def _corner_world(tmp_path, monkeypatch, *, runner=RUNNER, batch=None, **request):
    """A one-corner batch request against the fake S3 transport, whose
    done job ran ``runner`` and collected the report ``report`` describes;
    ``batch`` updates its ``batch`` block. The report names the request's
    unit, as an attach from a directory with no receipt requires (#11633)."""
    report = {"corner_ids": (UNIT_ID,), **request.pop("report", {})}
    transport = _FakeRunner()
    transport.default = fake_completed(_status("done"))
    transport.outputs = {
        "report.json": _sim_report(**report),
        "runner_identity.json": _identity(runner),
    }
    _install_fake_batch_transport(monkeypatch, runner=transport)
    _write_body(tmp_path)
    corner_request = _batch_request(tmp_path, **request)
    corner_request["batch"].update(batch or {})
    path = _write_request(tmp_path, corner_request)
    return transport, path


def test_corner_grid_attach_by_job_id_collects_under_enforce(tmp_path, monkeypatch):
    transport, path = _corner_world(tmp_path, monkeypatch)
    reads = _publish(tmp_path, monkeypatch, _image(klt_version=SKEWED))

    report = sim.run_sim(str(path), attach_job_id=JOB_ID)

    assert [c["status"] for c in report["corners"]] == ["pass"]
    assert _launches(transport) == []
    assert reads == []  # the pre-launch gates did not run
    # The job's own identity still grades the collected report.
    remote = report["environment"]["remote"]
    assert (remote["runner_klt_version"], remote["client_klt_version"]) == (
        RUNNER,
        CLIENT,
    )
    assert remote["runner_compatibility"] == "match"


def test_corner_grid_attach_by_shard_map_collects_under_enforce(tmp_path, monkeypatch):
    world = _fleet(tmp_path, monkeypatch)
    _publish(tmp_path, monkeypatch, _image(klt_version=RUNNER))
    submitted = world.run(submit_only=True)
    jobs = len(world.submitted)
    launches = len(_launches(world.runner))
    reads = _publish(tmp_path, monkeypatch, _image(klt_version=SKEWED))

    report = world.run(attach_job_id=submitted["manifest_path"])

    assert [c["status"] for c in report["corners"]] == ["pass"] * UNITS
    assert len(world.submitted) == jobs
    assert len(_launches(world.runner)) == launches
    assert reads == []


@pytest.mark.parametrize("ran", ["46", "99"], ids=["pin-unmet", "pin-met"])
def test_corner_grid_attach_skips_the_published_engine_pin(tmp_path, monkeypatch, ran):
    """The pointer publishes ngspice 46 only, so a submit pinned to 99 is
    refused before any upload. A job that already ran is collected all the
    same, and the post-run comparison grades what it reports."""
    transport, path = _corner_world(
        tmp_path, monkeypatch, engine_version="99", report={"engine_version": ran}
    )
    reads = _publish(tmp_path, monkeypatch, _image(klt_version=RUNNER))

    if ran == "99":
        report = sim.run_sim(str(path), attach_job_id=JOB_ID)
        assert report["environment"]["engine_version"] == "99"
    else:
        with pytest.raises(sim.SimError) as exc:
            sim.run_sim(str(path), attach_job_id=JOB_ID)
        assert exc.value.code == sim.ENGINE_VERSION_UNMET_CODE
        assert "the batch runner's report found ngspice 46" in str(exc.value)
        assert "not submitted" not in str(exc.value)
    assert _launches(transport) == []
    assert reads == []


def test_a_report_for_other_units_is_refused_before_its_engine_pin(
    tmp_path, monkeypatch
):
    """A report that does not cover the requested units is not the request's
    to grade, its engine version included (#11633)."""
    transport, path = _corner_world(
        tmp_path,
        monkeypatch,
        engine_version="99",
        report={"engine_version": "46", "corner_ids": ("tt_1.800_27",)},
    )
    _publish(tmp_path, monkeypatch, _image(klt_version=RUNNER))

    with pytest.raises(sim.SimError) as exc:
        sim.run_sim(str(path), attach_job_id=JOB_ID)

    assert exc.value.code == "batch_report_invalid"
    assert _launches(transport) == []


def test_corner_grid_attach_under_warn_reports_the_skew_of_the_job(
    tmp_path, monkeypatch, capsys
):
    transport, path = _corner_world(
        tmp_path, monkeypatch, runner=SKEWED, batch={"runner_version_check": "warn"}
    )
    _publish(tmp_path, monkeypatch, _image(klt_version=SKEWED))
    capsys.readouterr()

    report = sim.run_sim(str(path), attach_job_id=JOB_ID)

    assert [c["status"] for c in report["corners"]] == ["pass"]
    assert "submitting anyway" not in capsys.readouterr().err
    remote = report["environment"]["remote"]
    assert remote["runner_klt_version"] == SKEWED
    assert remote["runner_compatibility"] == "mismatch"
    assert "runner_compatibility_warning" in remote
    assert "request_feature_diagnostic" not in remote
    assert _launches(transport) == []


# --------------------------------------------------------------------------- #
# Deck list
# --------------------------------------------------------------------------- #

DECKS = 4
ATTACH_TARGET = (
    pytest.param({}, id="job-id"),
    pytest.param({"max_units_per_job": 2}, id="shard-map"),
)
LAUNCH = {
    "submit": {},
    "dry-run": {"dry_run": True},
    "resume": {"resume": True},
}


def _target(submitted, split):
    return submitted["manifest_path" if split else "job_id"]


def _deck_world(monkeypatch, fleet=None):
    fleet = fleet if fleet is not None else _MultiFleet()
    _TestBatchAsync.install(monkeypatch, fleet)
    return fleet


@pytest.mark.parametrize("split", ATTACH_TARGET)
def test_deck_attach_collects_under_enforce(tmp_path, monkeypatch, split):
    fleet = _deck_world(monkeypatch)
    request = _deck_request(tmp_path, count=DECKS)
    _publish(tmp_path, monkeypatch, _image(klt_version=RUNNER))
    submitted = _run_deck(tmp_path, request, submit_only=True, **split)
    jobs = len(fleet.specs)
    reads = _publish(tmp_path, monkeypatch, _image(klt_version=SKEWED))

    report = _run_deck(
        tmp_path, request, attach_job_id=_target(submitted, split), **split
    )

    assert [u["id"] for u in report["units"]] == [f"d{i}" for i in range(DECKS)]
    assert report["status"] == "pass"
    assert len(fleet.specs) == jobs  # nothing submitted
    assert reads == []


@pytest.mark.parametrize("split", ATTACH_TARGET)
@pytest.mark.parametrize("ran", ["46", "99"], ids=["pin-unmet", "pin-met"])
def test_deck_attach_skips_the_published_engine_pin(tmp_path, monkeypatch, split, ran):
    """As for the corner grid, over the worker's own reported version: the
    job was submitted while the pointer published the pinned ngspice."""
    fleet = _deck_world(monkeypatch)
    request = _deck_request(tmp_path, count=DECKS, **split)
    request["engine_version"] = "99"
    stub = Path(request["options"]["ngspice_binary"])
    stub.write_text(
        stub.read_text(encoding="utf-8").replace("ngspice-46", f"ngspice-{ran}"),
        encoding="utf-8",
    )
    _publish(tmp_path, monkeypatch, _image(klt_version=RUNNER, ngspice_version="99"))
    submitted = _run_deck(tmp_path, request, submit_only=True, **split)
    jobs = len(fleet.specs)
    reads = _publish(tmp_path, monkeypatch, _image(klt_version=RUNNER))

    if ran == "99":
        report = _run_deck(
            tmp_path, request, attach_job_id=_target(submitted, split), **split
        )
        assert report["status"] == "pass"
        assert report["environment"]["engine_version"] == "99"
    else:
        with pytest.raises(sim.SimError) as exc:
            _run_deck(
                tmp_path, request, attach_job_id=_target(submitted, split), **split
            )
        assert exc.value.code == sim.ENGINE_VERSION_UNMET_CODE
        assert "deck 'd0' found ngspice 46" in str(exc.value)
        assert "not submitted" not in str(exc.value)
    assert len(fleet.specs) == jobs
    assert reads == []


class _NamingFleet(_MultiFleet):
    """A fake fleet whose collected outputs name ``runner``."""

    def __init__(self, runner: str):
        super().__init__()
        self.runner = runner

    def collect(self, config, job_id, local_dir, **kwargs):
        super().collect(config, job_id, local_dir, **kwargs)
        Path(local_dir, sb.BATCH_RUNNER_IDENTITY_FILENAME).write_text(
            json.dumps({"runner_klt_version": self.runner}), encoding="utf-8"
        )


@pytest.mark.parametrize("split", ATTACH_TARGET)
def test_deck_attach_under_warn_reports_the_skew_of_the_jobs(
    tmp_path, monkeypatch, capsys, split
):
    """The collected report, not the pre-launch check, carries the finding:
    a skew and a missing feature (``decks[]``) read from the jobs' identity."""
    _deck_world(monkeypatch, _NamingFleet(SKEWED))
    request = _deck_request(tmp_path, count=DECKS, runner_version_check="warn")
    _publish(tmp_path, monkeypatch, _image(klt_version=RUNNER))
    submitted = _run_deck(tmp_path, request, submit_only=True, **split)
    capsys.readouterr()
    _publish(tmp_path, monkeypatch, _image(klt_version=SKEWED))

    report = _run_deck(
        tmp_path, request, attach_job_id=_target(submitted, split), **split
    )

    assert report["status"] == "pass"
    assert "submitting anyway" not in capsys.readouterr().err
    # The merged split report keeps each shard's identity only as this entry.
    (diagnostic,) = report["diagnostics"]
    assert diagnostic["code"] == sb.BATCH_RUNNER_FEATURE_PREDATED_CODE
    assert (diagnostic["source"], diagnostic["features"]) == ("runner", ["decks"])
    if not split:
        remote = report["environment"]["remote"]
        assert remote["runner_klt_version"] == SKEWED
        assert remote["runner_compatibility"] == "mismatch"
        assert "runner_compatibility_warning" in remote


# --------------------------------------------------------------------------- #
# What can still launch is refused as before
# --------------------------------------------------------------------------- #


def test_a_corner_grid_submit_is_refused_before_any_transport_call(
    tmp_path, monkeypatch
):
    transport, path = _corner_world(tmp_path, monkeypatch)
    _publish(tmp_path, monkeypatch, _image(klt_version=SKEWED))

    with pytest.raises(sim.SimError) as exc:
        sim.run_sim(str(path))

    assert exc.value.code == sb.BATCH_RUNNER_MISMATCH_CODE
    assert "not submitted" in str(exc.value)
    assert transport.calls == []


@pytest.mark.parametrize("how", sorted(LAUNCH))
def test_a_corner_grid_launch_is_still_refused_the_skew(tmp_path, monkeypatch, how):
    """A sharded submit against the matching image; then the pointer moves.
    A fresh submit, a dry run and a ``--resume`` with jobs still to collect
    (it would only have re-attached to them) are each refused as before."""
    world = _fleet(tmp_path, monkeypatch)
    _publish(tmp_path, monkeypatch, _image(klt_version=RUNNER))
    world.run(submit_only=True)
    jobs = len(world.submitted)
    launches = len(_launches(world.runner))
    _publish(tmp_path, monkeypatch, _image(klt_version=SKEWED))

    with pytest.raises(sim.SimError) as exc:
        world.run(**LAUNCH[how])

    assert exc.value.code == sb.BATCH_RUNNER_MISMATCH_CODE
    assert "not submitted" in str(exc.value)
    assert len(world.submitted) == jobs
    assert len(_launches(world.runner)) == launches


@pytest.mark.parametrize("split", ATTACH_TARGET)
@pytest.mark.parametrize("how", sorted(LAUNCH))
def test_a_deck_launch_is_still_refused_the_skew(tmp_path, monkeypatch, split, how):
    fleet = _deck_world(monkeypatch)
    request = _deck_request(tmp_path, count=DECKS, **split)
    _publish(tmp_path, monkeypatch, _image(klt_version=RUNNER))
    submitted = _run_deck(tmp_path, request, submit_only=True, **split)
    jobs = len(fleet.specs)
    if how == "resume":
        # Collect the job, then leave one unit outstanding for the resume.
        collected = _run_deck(
            tmp_path, request, attach_job_id=_target(submitted, split), **split
        )
        assert collected["status"] == "pass"
        (tmp_path / "out" / "d0" / "unit.json").unlink()
    _publish(tmp_path, monkeypatch, _image(klt_version=SKEWED))

    with pytest.raises(sim.SimError) as exc:
        _run_deck(tmp_path, request, **LAUNCH[how], **split)

    assert exc.value.code == sb.BATCH_RUNNER_MISMATCH_CODE
    assert "not submitted" in str(exc.value)
    assert len(fleet.specs) == jobs
