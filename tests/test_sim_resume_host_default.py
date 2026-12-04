"""A resumed run's backend under a host default (issue #8915).

`$KLT_SIM_BACKEND=batch` is a preference: `--resume` steps it back to
`local`, because a checkpoint is recovered where it was written. But a shard
map, submit receipt or completion record in the output directory says the
interrupted run was a batch run, so the resume keeps `batch`, and the batch
readers decide whether that state belongs to this request. The decision
helpers are covered here; the end-to-end harvest, receipt and record cases
live in test_sim_batch_resume_harvest_run.py,
test_sim_batch_receipt_closure.py and test_sim_batch_complete_resume.py.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import _stub_subprocess_run
from klayout_tools import sim, sim_batch_complete
from klayout_tools import sim_batch as sb
from klayout_tools.sim import SimError
from test_sim_batch import _launches
from test_sim_batch_receipt_closure import _divider, _submitted_job
from test_sim_batch_resume_harvest_run import _harvest_run_fixture
from test_sim_subckt_override import _request as _override_request

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


@pytest.mark.parametrize(
    ("resume", "backend", "files", "expected"),
    [
        (True, "batch", [sb.BATCH_SHARDS_FILENAME], True),
        (True, "batch", [sb.BATCH_RECEIPT_FILENAME], True),
        (True, "batch", [sim_batch_complete.COMPLETE_FILENAME], True),
        (True, "batch", ["checkpoint.json"], False),
        (False, "batch", [sb.BATCH_SHARDS_FILENAME], False),
        (True, "local", [sb.BATCH_SHARDS_FILENAME], False),
        (True, "batch", [], False),
    ],
)
def test_continues_batch_run_needs_resume_batch_and_retained_state(
    tmp_path, resume, backend, files, expected
):
    """A resume continues a batch run only when the output directory holds
    one of the three artifacts a batch run writes."""
    artifacts = tmp_path / "out"
    artifacts.mkdir()
    for name in files:
        (artifacts / name).write_text("{}")
    decide = sim_batch_complete.continues_batch_run

    assert decide(str(artifacts), resume, backend) is expected
    assert decide(str(tmp_path / "missing"), resume, backend) is False
    assert decide(None, resume, backend) is False


def test_yield_sites_keep_batch_only_for_a_retained_batch_run(tmp_path):
    """Both of ``sim``'s yield sites: no batch state steps an env-sourced
    default back to ``local`` as before, retained state keeps it on
    ``batch``, and an explicit choice is never second-guessed either way."""
    retained = tmp_path / "retained"
    retained.mkdir()
    (retained / sb.BATCH_SHARDS_FILENAME).write_text("{}")
    empty = tmp_path / "empty"
    empty.mkdir()
    resume_yield = sim_batch_complete.resume_yield
    single_unit_yield = sim_batch_complete.single_unit_yield

    assert resume_yield("batch", True, True, str(empty)) == "local"
    assert resume_yield("batch", True, True, str(retained)) == "batch"
    assert resume_yield("batch", True, False, str(empty)) == "batch"
    assert single_unit_yield("batch", True, [1], str(empty), True) == "local"
    assert single_unit_yield("batch", True, [1], str(retained), True) == "batch"
    assert single_unit_yield("batch", True, [], str(retained), True) == "batch"
    assert single_unit_yield("batch", True, [1, 2], str(empty), False) == "batch"
    assert resume_yield("local", False, True, str(retained)) == "local"
    assert single_unit_yield("local", False, [1], str(retained), True) == "local"
    assert resume_yield("batch", False, True, str(empty)) == "batch"


def test_env_selected_resume_refuses_a_map_written_for_another_request(
    tmp_path, monkeypatch
):
    """The retained map keeps the resume on ``batch``; whether it belongs to
    this request is still the harvest's decision, so an edited request is
    refused before any launch -- not re-run on the submitting host."""
    runner, run, submitted, artifacts = _harvest_run_fixture(
        tmp_path, monkeypatch, fail_second_shard=True, host_default=True
    )
    run()
    assert (artifacts / sb.BATCH_SHARDS_FILENAME).exists()
    request_path = tmp_path / "request.json"
    request = json.loads(request_path.read_text())
    request["analysis"]["args"] = "1n 2u"
    request_path.write_text(json.dumps(request))
    submitted.clear()
    launches = len(_launches(runner))

    with pytest.raises(SimError) as error:
        run(resume=True)

    assert error.value.code == "resume_fingerprint_mismatch"
    assert submitted == [] and len(_launches(runner)) == launches


def test_env_selected_resume_keeps_subckt_override_local_with_a_batch_receipt(
    tmp_path, monkeypatch
):
    runner, path, artifacts = _divider(tmp_path, monkeypatch, host_default=True)
    _submitted_job(runner, path, artifacts)
    assert (Path(artifacts) / sb.BATCH_RECEIPT_FILENAME).is_file()
    _stub_subprocess_run(monkeypatch)
    request = _override_request(tmp_path, batch=json.loads(path.read_text())["batch"])

    report = sim.run_sim(request, resume=True, artifacts_dir=artifacts)

    assert report["environment"]["backend"] == {
        "resolved": "local",
        "source": "env",
        "requested": "batch",
    }
    assert report["environment"]["netlist_overrides"]["subckt"][0]["name"] == "big"
    assert [corner["status"] for corner in report["corners"]] == ["pass"]
    assert runner.calls == []


def test_env_selected_resume_refuses_multi_corner_subckt_override_before_harvest(
    tmp_path, monkeypatch
):
    monkeypatch.setenv(sim.BACKEND_ENV, "batch")
    request = _override_request(tmp_path, corners={"temperature_c": [10, 20]})
    (tmp_path / sb.BATCH_SHARDS_FILENAME).write_text("{}")

    with pytest.raises(SimError, match="this request has 2 corners"):
        sim.run_sim(request, resume=True, artifacts_dir=str(tmp_path))


def test_explicit_local_flag_resumes_on_host_despite_a_retained_map(
    tmp_path, monkeypatch
):
    """``--backend local`` keeps its precedence over the host default and
    the retained map alike: the interrupted grid is re-run on this host."""
    real_local = sim._BACKENDS["local"]
    runner, run, submitted, artifacts = _harvest_run_fixture(
        tmp_path, monkeypatch, fail_second_shard=True, host_default=True
    )
    run()
    assert (artifacts / sb.BATCH_SHARDS_FILENAME).exists()
    monkeypatch.setitem(sim._BACKENDS, "local", real_local)
    _stub_subprocess_run(monkeypatch)
    submitted.clear()
    launches = len(_launches(runner))

    report = run(resume=True, backend="local")

    assert report["environment"]["backend"] == {
        "resolved": "local",
        "source": "flag",
        "requested": "local",
    }
    assert [c["status"] for c in report["corners"]] == ["pass"] * 4
    assert submitted == [] and len(_launches(runner)) == launches
    assert (artifacts / sb.BATCH_SHARDS_FILENAME).exists()
