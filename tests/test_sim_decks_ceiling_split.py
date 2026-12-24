"""The same deck slices must fit at dry run, batch-set preflight and launch."""

import json

import pytest

from klayout_tools import sim, sim_batch_plan
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from test_sim_decks import write_request
from test_sim_decks_batch_split import _request, _run, _staged_ids
from test_sim_decks_split_submit import _install


def _timed_decks(tmp_path, mode, timeouts=(400, 800, 1500, 1500, 1500, 1500)):
    request = _request(
        tmp_path, count=len(timeouts), job_ceiling_check=mode, max_job_seconds=7200
    )
    for deck, timeout in zip(request["decks"], timeouts, strict=True):
        deck["timeout_s"] = timeout
    return request


@pytest.mark.parametrize(("mode", "cap"), [("split", None), ("split", 1), ("warn", 1)])
def test_preflight_and_dry_run_size_real_jobs(tmp_path, monkeypatch, capsys, mode, cap):
    _fleet, calls = _install(monkeypatch)
    request = _timed_decks(tmp_path, mode)
    path = str(write_request(tmp_path, request))
    ceiling = sim_batch_plan.preflight_batch_request(path, max_units_per_job=cap)
    assert ceiling["job_bound_s"] == (4620 if cap is None else 1620)
    assert not ceiling["exceeds_ceiling"]
    report = sim.run_sim(path, dry_run=True, max_units_per_job=cap)
    assert report["status"] == "valid" and report["unit_count"] == 6
    # The dry run reports that same slice (#10488), not the whole list.
    assert report["job_ceiling"] == ceiling
    argv = ["sim", "--batch-set", path, "--dry-run", "--format", "json"]
    if cap is not None:
        argv += ["--max-units-per-job", str(cap)]
    assert main(argv) == 0
    member = json.loads(capsys.readouterr().out)["requests"][0]
    assert member["status"] == "dry_run"
    # The reported plan counts the jobs a submission would launch.
    assert member["plan"] == {
        "unit_count": 6,
        "shard_count": 2 if cap is None else 6,
        "warnings": [],
    }
    assert calls == []


@pytest.mark.parametrize("submit_only", [False, True])
@pytest.mark.parametrize(("mode", "cap"), [("split", None), ("split", 1), ("warn", 1)])
def test_submits_the_planned_decks_in_order(
    tmp_path, monkeypatch, mode, cap, submit_only
):
    fleet, calls = _install(monkeypatch)
    report = _run(
        tmp_path,
        _timed_decks(tmp_path, mode),
        max_units_per_job=cap,
        submit_only=submit_only,
    )
    expected = (
        [[f"d{i}"] for i in range(6)]
        if cap
        else [["d0", "d1", "d2"], ["d3", "d4", "d5"]]
    )
    manifest = json.loads((tmp_path / "out" / sb.BATCH_SHARDS_FILENAME).read_text())
    specs = [fleet.specs[entry["job_id"]] for entry in manifest["shards"]]
    assert manifest["deck_slices"] == [_staged_ids(spec) for spec in specs] == expected
    assert [spec.timeout_seconds for spec in specs] == (
        [520, 920, 1620, 1620, 1620, 1620] if cap else [2820, 4620]
    )
    assert calls.count("launch") == len(expected)
    assert report["status"] == ("submitted" if submit_only else "pass")


@pytest.mark.parametrize("entry", ["preflight", "dry_run", "blocking", "submit_only"])
def test_overlong_deck_refused_before_upload(tmp_path, monkeypatch, entry):
    fleet, calls = _install(monkeypatch)
    request = _timed_decks(tmp_path, "split", (20, 7081))
    path = str(write_request(tmp_path, request))
    with pytest.raises(sim.SimError) as error:
        if entry == "preflight":
            sim_batch_plan.preflight_batch_request(path)
        else:
            _run(
                tmp_path,
                request,
                dry_run=entry == "dry_run",
                submit_only=entry == "submit_only",
            )
    assert error.value.code == sb.BATCH_JOB_CEILING_CODE
    assert "decks[].timeout_s" in str(error.value) and "7080s" in str(error.value)
    assert "options.timeout_s" not in str(error.value)
    assert not fleet.specs and not calls


def test_split_keeps_exact_fit_in_one_job(tmp_path, monkeypatch):
    fleet, _ = _install(monkeypatch)
    report = _run(tmp_path, _timed_decks(tmp_path, "split", (400, 6680)))
    assert report["status"] == "pass"
    assert [spec.timeout_seconds for spec in fleet.specs.values()] == [7200]


def test_fewest_balanced_jobs_with_unequal_timeouts(tmp_path, monkeypatch):
    # Two jobs fit exactly, but three jobs put the two long decks together.
    fleet, _ = _install(monkeypatch)
    request = _timed_decks(tmp_path, "split", (1000, 1000, 4000, 4000, 1000))
    request["batch"]["max_job_seconds"] = 6120
    report = _run(tmp_path, request, submit_only=True)
    assert len(fleet.specs) == 2 and report["job_ceiling"]["job_bound_s"] == 6120


@pytest.mark.parametrize("bound", [7200, 7201])
def test_stated_bound_applies_to_every_slice(tmp_path, monkeypatch, bound):
    fleet, calls = _install(monkeypatch)
    request = _timed_decks(tmp_path, "split")
    request["batch"]["job_timeout_s"] = bound
    if bound == 7200:
        report = _run(tmp_path, request, submit_only=True)
        assert len(fleet.specs) == 1 and report["job_ceiling"]["job_bound_s"] == bound
    else:
        with pytest.raises(
            sim.SimError, match="lower request.batch.job_timeout_s"
        ) as error:
            _run(tmp_path, request, submit_only=True)
        assert error.value.code == sb.BATCH_JOB_CEILING_CODE and not calls
