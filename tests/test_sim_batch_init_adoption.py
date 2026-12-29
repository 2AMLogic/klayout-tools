"""Issue #11960: a blocking run's shard map written before the resume
fingerprint keyed ``options.ngspice_init`` records no request digest, so it was
refused even for a request that never declared a line. ``--resume
--adopt-legacy-fingerprint`` adopts it on the user's assertion, records that,
and reuses no unit whose job's worker evidence says otherwise. Driven through
``run_sim`` against the intercepted batch transport; the old writer is
simulated by stripping what it did not write."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_batch_harvest
from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_init_lines import ADOPTED_KEY, REQUEST_LINES
from klayout_tools.sim_checkpoint_file import INIT_KEYED
from test_sim_batch import _status
from test_sim_batch_complete_resume import _Fleet, _mc_request

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

REPORT_KEY = "unkeyed_ngspice_init"
LINES = ["set measureprec=12"]
ADOPT = {"resume": True, "adopt_legacy_fingerprint": True}


def _edit(path, change):
    document = json.loads(path.read_text())
    change(document)
    path.write_text(json.dumps(document))


def _strip(path, *keys):
    _edit(path, lambda document: [document.pop(key, None) for key in keys])


def _old_run(tmp_path, monkeypatch, *, checkpoint=False):
    """Six 5-unit shards from the old client, the last one's outputs lost."""
    fleet = _Fleet(monkeypatch)
    fleet.lose = {6}
    path = _mc_request(tmp_path)
    artifacts = tmp_path / "artifacts"
    sim.run_sim(path, artifacts_dir=str(artifacts), resume=checkpoint)
    shard_map = artifacts / sb.BATCH_SHARDS_FILENAME
    _strip(shard_map, INIT_KEYED, "fingerprint_scheme", "dispatch_request_sha256")
    if checkpoint:
        _strip(
            artifacts / "checkpoint.json",
            INIT_KEYED,
            "fingerprint_scheme",
            "request_sha256",
            "worker_ngspice_init",
        )
    fleet.lose = set()
    fleet.uploads.clear()
    return fleet, path, artifacts, shard_map


def _jobs(shard_map):
    shards = json.loads(shard_map.read_text())["shards"]
    return [e["job_id"] for e in sorted(shards, key=lambda e: e["index"])]


def _units(shard_map, *indexes):
    shards = json.loads(shard_map.read_text())["shards"]
    return sorted(u for e in shards if e["index"] in indexes for u in e["units"])


def _evidence(fleet, job_id, source, lines=None):
    """Make the old job's worker report name the init file it read."""
    report = json.loads(fleet.runner.outputs_by_job[job_id]["report.json"])
    report["environment"]["ngspice_init"] = {
        "source": source,
        "lines": lines,
        "sha256": None if source == "none" else "sha256:" + "0" * 64,
    }
    fleet.runner.outputs_by_job[job_id] = {"report.json": json.dumps(report)}


def _samples(fleet):
    return sorted(sample for upload in fleet.uploads for sample, _ in upload)


def _block(report):
    return report["environment"]["remote"][REPORT_KEY]


def _run(path, artifacts, **run):
    return sim.run_sim(path, artifacts_dir=str(artifacts), **run)


def _refused(fleet, path, artifacts, shard_map, **run):
    before = shard_map.read_bytes()
    with pytest.raises(sim.SimError) as error:
        _run(path, artifacts, **run)
    assert error.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert fleet.uploads == []
    assert shard_map.read_bytes() == before
    return str(error.value)


@pytest.mark.parametrize("checkpoint", [False, True])
def test_without_the_opt_in_the_map_is_kept_and_refused(
    tmp_path, monkeypatch, checkpoint
):
    fleet, path, artifacts, shard_map = _old_run(
        tmp_path, monkeypatch, checkpoint=checkpoint
    )
    saved = artifacts / "checkpoint.json"
    before = saved.read_bytes() if checkpoint else None

    message = _refused(fleet, path, artifacts, shard_map, resume=True)

    assert "delete" not in message
    assert "the map is kept" in message
    assert "`--attach <job id>`" in message and _jobs(shard_map)[0] in message
    assert "#11270" in message and "0.10.14.dev1098" in message
    assert "--resume --adopt-legacy-fingerprint" in message
    assert checkpoint is False or saved.read_bytes() == before


def test_adoption_without_evidence_is_recorded_as_asserted(tmp_path, monkeypatch):
    fleet, path, artifacts, shard_map = _old_run(tmp_path, monkeypatch)
    finished = _units(shard_map, 0, 1, 2, 3, 4)

    report = _run(path, artifacts, **ADOPT)

    assert report["status"] == "pass"
    assert _samples(fleet) == list(range(25, 30))  # only the outstanding shard
    assert _block(report) == {
        "established_by": "user_assertion",
        "worker_verified_units": [],
        "asserted_units": finished,
        "unverified_units": [],
    }

    fleet.uploads.clear()
    again = _run(path, artifacts, resume=True)  # from the completion record
    assert fleet.uploads == [] and _block(again) == _block(report)


@pytest.mark.parametrize(
    ("source", "lines"),
    [("none", None), ("home", None), ("thread_pin", ["set num_threads=1"])],
)
def test_adoption_verified_from_worker_evidence(tmp_path, monkeypatch, source, lines):
    fleet, path, artifacts, shard_map = _old_run(tmp_path, monkeypatch)
    finished = _units(shard_map, 0, 1, 2, 3, 4)
    for job_id in _jobs(shard_map)[:5]:
        _evidence(fleet, job_id, source, lines)

    block = _block(_run(path, artifacts, **ADOPT))

    assert block["established_by"] == "worker_evidence"
    assert block["worker_verified_units"] == finished
    assert block["asserted_units"] == []
    assert _samples(fleet) == list(range(25, 30))


def test_contradicting_evidence_is_not_reused_and_the_record_persists(
    tmp_path, monkeypatch
):
    fleet, path, artifacts, shard_map = _old_run(tmp_path, monkeypatch)
    jobs = _jobs(shard_map)
    contradicted = _units(shard_map, 0, 1)
    verified = _units(shard_map, 2)
    asserted = _units(shard_map, 3, 4)
    _evidence(fleet, jobs[0], "request", LINES)
    _evidence(fleet, jobs[1], "request", LINES)
    _evidence(fleet, jobs[2], "none")
    fleet.lose = {3}  # one replacement is lost too, so the map stays

    report = _run(path, artifacts, **ADOPT)

    assert _samples(fleet) == [*range(10), *range(25, 30)]
    block = _block(report)
    assert block["established_by"] == "user_assertion"  # jobs 3 and 4
    assert block["worker_verified_units"] == verified
    assert block["asserted_units"] == asserted
    assert [u["corner_id"] for u in block["unverified_units"]] == contradicted
    assert {u["reason"] for u in block["unverified_units"]} == {REQUEST_LINES}
    document = json.loads(shard_map.read_text())
    assert INIT_KEYED not in document
    assert document[ADOPTED_KEY] == {"job_ids": jobs, **block}

    # A later --resume needs no flag, keeps the record and runs the lost units.
    fleet.uploads.clear()
    fleet.lose = set()
    again = _run(path, artifacts, resume=True)
    assert again["status"] == "pass"
    assert len(_samples(fleet)) == 5
    assert _block(again) == block


@pytest.mark.parametrize("collect", ["map", "job"])
def test_attach_reads_an_adopted_map_through_its_record(tmp_path, monkeypatch, collect):
    fleet, path, artifacts, shard_map = _old_run(tmp_path, monkeypatch)
    jobs = _jobs(shard_map)
    contradicted = _units(shard_map, 0)
    _evidence(fleet, jobs[0], "none")
    fleet.lose = {1}
    _run(path, artifacts, **ADOPT)
    fleet.uploads.clear()
    _evidence(fleet, jobs[0], "request", LINES)

    target = str(shard_map) if collect == "map" else jobs[0]
    if collect == "job":
        request = json.loads(Path(path).read_text())
        del request["batch"]["max_units_per_job"]
        Path(path).write_text(json.dumps(request))
    report = _run(path, artifacts, attach_job_id=target)

    assert fleet.uploads == []
    block = _block(report)
    assert [u["corner_id"] for u in block["unverified_units"]] == contradicted
    assert not set(contradicted) & set(block["worker_verified_units"])


def test_checkpointed_units_are_reused_when_outputs_are_gone(tmp_path, monkeypatch):
    fleet, path, artifacts, shard_map = _old_run(tmp_path, monkeypatch, checkpoint=True)
    finished = _units(shard_map, 0, 1, 2, 3, 4)
    for job_id in _jobs(shard_map):
        fleet.runner.outputs_by_job[job_id] = {}

    report = _run(path, artifacts, **ADOPT)

    assert report["status"] == "pass"
    assert _samples(fleet) == list(range(25, 30))
    assert _block(report)["asserted_units"] == finished


def test_checkpointed_unit_with_recorded_contradiction_runs_again(
    tmp_path, monkeypatch
):
    fleet, path, artifacts, shard_map = _old_run(tmp_path, monkeypatch, checkpoint=True)
    unit = _units(shard_map, 0)[0]
    block = {"source": "request", "lines": LINES, "sha256": "sha256:" + "0" * 64}
    _edit(
        artifacts / "checkpoint.json",
        lambda d: d.update(
            worker_ngspice_init={"observations": [block], "corners": {unit: 0}}
        ),
    )
    for job_id in _jobs(shard_map):
        fleet.runner.outputs_by_job[job_id] = {}

    report = _run(path, artifacts, **ADOPT)

    assert len(_samples(fleet)) == 6  # that unit and the lost shard's five
    assert [u["corner_id"] for u in _block(report)["unverified_units"]] == [unit]
    assert unit not in _block(report)["asserted_units"]


@pytest.mark.parametrize("partly", [False, True])
def test_job_contradiction_drops_its_checkpointed_units_too(
    tmp_path, monkeypatch, partly
):
    """The old checkpoint recorded no evidence, so the job's outputs are read
    again; what they show also removes the units the checkpoint had taken."""
    fleet, path, artifacts, shard_map = _old_run(tmp_path, monkeypatch, checkpoint=True)
    contradicted = _units(shard_map, 0)
    if partly:
        _edit(
            artifacts / "checkpoint.json",
            lambda d: d["completed"].pop(contradicted[0]),
        )
    _evidence(fleet, _jobs(shard_map)[0], "request", LINES)
    fleet.lose = {1, 2}

    report = _run(path, artifacts, **ADOPT)

    assert _samples(fleet) == [*range(5), *range(25, 30)]
    kept = json.loads((artifacts / "checkpoint.json").read_text())["completed"]
    set_aside = [u["corner_id"] for u in _block(report)["unverified_units"]]
    assert set_aside == contradicted and not set(set_aside) & set(kept)


class _Stop(Exception):
    pass


def test_stopped_harvest_does_not_keep_a_set_aside_unit(tmp_path, monkeypatch):
    """The map takes each shard's verdicts as it is collected (#11772), so the
    checkpoint must have dropped a set-aside result by then: a later
    ``--resume`` trusts the record and does not read that job again."""
    fleet, path, artifacts, shard_map = _old_run(tmp_path, monkeypatch, checkpoint=True)
    contradicted = _units(shard_map, 0)
    first = _jobs(shard_map)[0]
    _evidence(fleet, first, "request", LINES)
    collect = sb._run_batch_job

    def stop_after_first(**job):
        if job["job_id"] != first:
            raise _Stop
        return collect(**job)

    with monkeypatch.context() as stopped:
        stopped.setattr(sim_batch_harvest, "HARVEST_MAX_CONCURRENT", 1)
        stopped.setattr(sb, "_run_batch_job", stop_after_first)
        with pytest.raises(_Stop):
            _run(path, artifacts, **ADOPT)

    recorded = json.loads(shard_map.read_text())[ADOPTED_KEY]["unverified_units"]
    assert [u["corner_id"] for u in recorded] == contradicted
    kept = json.loads((artifacts / "checkpoint.json").read_text())["completed"]
    assert kept and not set(contradicted) & set(kept)

    report = _run(path, artifacts, resume=True)

    assert report["status"] == "pass"
    assert _samples(fleet) == [*range(5), *range(25, 30)]


def test_checkpointed_units_are_verified_from_retained_outputs(tmp_path, monkeypatch):
    fleet, path, artifacts, shard_map = _old_run(tmp_path, monkeypatch, checkpoint=True)
    finished = _units(shard_map, 0, 1, 2, 3, 4)
    for job_id in _jobs(shard_map)[:5]:
        _evidence(fleet, job_id, "none")

    report = _run(path, artifacts, **ADOPT)

    assert _samples(fleet) == list(range(25, 30))
    assert _block(report)["established_by"] == "worker_evidence"
    assert _block(report)["worker_verified_units"] == finished


def test_checkpoint_naming_this_request_is_reused_without_a_second_read(
    tmp_path, monkeypatch
):
    """An old checkpoint that records this request's digest needs no assertion:
    the ordinary reuse rule takes its units."""
    fleet = _Fleet(monkeypatch)
    fleet.lose = {6}
    path = _mc_request(tmp_path)
    artifacts = tmp_path / "artifacts"
    _run(path, artifacts, resume=True)
    shard_map = artifacts / sb.BATCH_SHARDS_FILENAME
    _strip(shard_map, INIT_KEYED, "fingerprint_scheme", "dispatch_request_sha256")
    saved = artifacts / "checkpoint.json"
    _strip(saved, INIT_KEYED, "fingerprint_scheme", "worker_ngspice_init")
    assert "request_sha256" in json.loads(saved.read_text())
    fleet.lose = set()
    fleet.uploads.clear()
    for job_id in _jobs(shard_map)[:5]:
        fleet.runner.outputs_by_job[job_id] = {}

    report = _run(path, artifacts, **ADOPT)

    assert report["status"] == "pass"
    assert _samples(fleet) == list(range(25, 30))
    assert _block(report)["asserted_units"] == []


def test_skip_saved_in_an_old_checkpoint_is_not_judged_as_a_result(
    tmp_path, monkeypatch
):
    """An old checkpoint may hold a skipped corner; it is no result to keep."""
    fleet, path, artifacts, shard_map = _old_run(tmp_path, monkeypatch, checkpoint=True)
    unit = _units(shard_map, 0)[0]
    skip = [{"code": "budget_exceeded", "severity": "error", "message": "skipped"}]
    _edit(
        artifacts / "checkpoint.json",
        lambda d: d["completed"][unit].update(diagnostics=skip),
    )

    report = _run(path, artifacts, **ADOPT)

    assert report["status"] == "pass"  # the job's own row for it is taken
    assert _samples(fleet) == list(range(25, 30))


def test_unit_filed_twice_in_an_old_job_report_is_not_reused(tmp_path, monkeypatch):
    fleet, path, artifacts, shard_map = _old_run(tmp_path, monkeypatch)
    job_id = _jobs(shard_map)[0]
    unit = _units(shard_map, 0)[0]
    report = json.loads(fleet.runner.outputs_by_job[job_id]["report.json"])
    report["corners"].append(report["corners"][0])
    fleet.runner.outputs_by_job[job_id] = {"report.json": json.dumps(report)}

    result = _run(path, artifacts, **ADOPT)

    assert unit not in _block(result)["asserted_units"]
    assert unit in [u["corner_id"] for u in _block(result)["unverified_units"]]


def test_failed_read_of_a_job_keeps_its_checkpointed_units(
    tmp_path, monkeypatch, capsys
):
    """Reading a job again for evidence must not hold back what is reused."""
    fleet, path, artifacts, shard_map = _old_run(tmp_path, monkeypatch, checkpoint=True)
    finished = _units(shard_map, 0, 1, 2, 3, 4)
    broken = _jobs(shard_map)[0]
    fleet.runner.queue(
        f"{broken}/outputs/", sb.BatchError("collect refused", code="batch_failed")
    )

    report = _run(path, artifacts, **ADOPT)

    assert f"could not re-attach to shard job {broken}" in capsys.readouterr().err
    assert report["status"] == "pass"
    assert _samples(fleet) == list(range(25, 30))
    assert _block(report)["asserted_units"] == finished


def test_job_still_running_at_resume_is_judged_when_collected(tmp_path, monkeypatch):
    fleet, path, artifacts, shard_map = _old_run(tmp_path, monkeypatch)
    running = _jobs(shard_map)[0]
    contradicted = _units(shard_map, 0)
    _evidence(fleet, running, "request", LINES)
    _edit(shard_map, lambda d: d["shards"][0].update(state="launched"))
    fleet.runner.queue(f"{running}/status.json", fake_completed(_status("running")))

    report = _run(path, artifacts, **ADOPT)

    block = _block(report)
    assert [u["corner_id"] for u in block["unverified_units"]] == contradicted
    assert len(block["asserted_units"]) == 20
    lost = [c for c in report["corners"] if c["corner_id"] in contradicted]
    assert all(REQUEST_LINES in c["diagnostics"][-1]["message"] for c in lost)
    assert _samples(fleet) == list(range(25, 30))

    fleet.uploads.clear()
    assert _run(path, artifacts, resume=True)["status"] == "pass"
    assert _samples(fleet) == list(range(5))


def _change_seed(request):
    request["monte_carlo"]["seed"] = 43


def _declare_lines(request):
    request.setdefault("options", {})["ngspice_init"] = LINES


@pytest.mark.parametrize("change", [_change_seed, _declare_lines])
def test_opt_in_does_not_admit_a_mismatched_fingerprint(tmp_path, monkeypatch, change):
    fleet, path, artifacts, shard_map = _old_run(tmp_path, monkeypatch)
    _edit(Path(path), change)

    message = _refused(fleet, path, artifacts, shard_map, **ADOPT)

    assert "different request" in message


@pytest.mark.parametrize("field", ["request_sha256", "dispatch_request_sha256"])
def test_opt_in_does_not_admit_a_mismatched_request_digest(
    tmp_path, monkeypatch, field
):
    fleet, path, artifacts, shard_map = _old_run(tmp_path, monkeypatch)
    _edit(shard_map, lambda d: d.update({field: "0" * 64}))

    message = _refused(fleet, path, artifacts, shard_map, **ADOPT)

    assert "--adopt-legacy-fingerprint" not in message
    assert "delete" not in message
