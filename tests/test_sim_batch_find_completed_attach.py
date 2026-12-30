"""Collecting what ``klt sim --find-completed`` reports (issue #12097):
split requests, ``--attach`` of a match, and the CLI."""

# ruff: noqa: F811  (fixtures imported from the sibling test module)

from __future__ import annotations

import json

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch_find_completed as finder
from klayout_tools.cli import main
from klayout_tools.sim_request_overrides import CAPACITY_WAIT_IGNORED_CODE
from test_sim_batch import _write_request
from test_sim_batch_find_completed import (
    _edit,
    _points,
    _request,
    _submit,
    finished,  # noqa: F401 -- fixture
    store,  # noqa: F401 -- fixture
)
from test_sim_decks import TestBatchAsync as _DeckBatch
from test_sim_decks import _FakeFleet, batch_deck_request, write_stub_engine


def test_a_split_request_names_missing_shards(tmp_path, store):
    path = _request(tmp_path / "req")
    jobs = _submit(path, tmp_path / "first", hosts=2)
    store.finish(jobs[0], _points()[:2])

    report = finder.find_completed(path)

    assert report["complete"] is False
    assert report["missing_units"] == [p.corner_id for p in _points()[2:]]
    assert report["splits"] == [
        {"shard_count": 2, "shards_found": [0], "shards_missing": [1]}
    ]
    assert {m["job_id"]: m["unit_start"] for m in report["matches"]} == {
        jobs[0]: 0,
        jobs[1]: 2,
    }

    store.finish(jobs[1], _points()[2:])
    report = finder.find_completed(path)

    assert report["complete"] is True
    assert report["splits"][0]["shards_missing"] == []


@pytest.mark.parametrize("shard", [0, 1])
def test_attach_of_one_shard_collects_its_own_units(tmp_path, store, shard):
    path = _request(tmp_path / "req")
    jobs = _submit(path, tmp_path / "first", hosts=2)
    units = _points()[shard * 2 : shard * 2 + 2]
    store.finish(jobs[shard], units)
    store.calls.clear()

    report = sim.run_sim(
        path, attach_job_id=jobs[shard], artifacts_dir=str(tmp_path / "other")
    )

    assert [c["corner_id"] for c in report["corners"]] == [p.corner_id for p in units]
    (note,) = [
        d for d in report["diagnostics"] if d["code"] == "attach_partial_request"
    ]
    assert f"units {shard * 2} to {shard * 2 + 1} of the request's 4" in note["message"]
    assert store.writes() == []


def test_attach_of_one_shard_when_the_request_itself_asks_for_hosts(tmp_path, store):
    """A match of a ``remote.hosts`` request attaches: attach never fans out."""
    path = _request(tmp_path / "req", remote={"hosts": 2})
    jobs = _submit(path, tmp_path / "first")
    assert len(jobs) == 2
    store.finish(jobs[1], _points()[2:])

    match = finder.find_completed(path)["matches"]
    assert [m["job_id"] for m in match if m["results_available"]] == [jobs[1]]
    # The submitting run's directory holds a shard map; a fresh one does not.
    for outdir in ("other", "first"):
        report = sim.run_sim(
            path, attach_job_id=jobs[1], artifacts_dir=str(tmp_path / outdir)
        )

        assert [c["corner_id"] for c in report["corners"]] == [
            p.corner_id for p in _points()[2:]
        ]


def test_attach_under_hosts_takes_the_units_a_receipt_names(tmp_path, store):
    path = _request(tmp_path / "req")
    (job_id,) = _submit(path, tmp_path / "first")
    store.finish(job_id, _points())
    del store.metadata[f"jobs/{job_id}/job.json"]

    report = sim.run_sim(
        path, attach_job_id=job_id, artifacts_dir=str(tmp_path / "first"), hosts=2
    )

    assert [c["corner_id"] for c in report["corners"]] == [
        p.corner_id for p in _points()
    ]


def test_attach_of_a_whole_request_job_under_a_request_that_asks_for_hosts(
    tmp_path, store
):
    """A job that ran every unit is matched by a ``remote.hosts`` request too."""
    path = _request(tmp_path / "req")
    (job_id,) = _submit(path, tmp_path / "first")
    store.finish(job_id, _points())
    _edit(path, remote__hosts=2)

    (match,) = finder.find_completed(path)["matches"]
    report = sim.run_sim(
        path, attach_job_id=match["job_id"], artifacts_dir=str(tmp_path / "other")
    )

    assert [c["corner_id"] for c in report["corners"]] == [
        p.corner_id for p in _points()
    ]
    assert "attach_partial_request" not in [
        d["code"] for d in report.get("diagnostics", [])
    ]


def test_attach_by_id_under_hosts_stays_refused_without_recorded_units(tmp_path, store):
    path = _request(tmp_path / "req")
    (job_id,) = _submit(path, tmp_path / "first")
    store.finish(job_id, _points())
    del store.metadata[f"jobs/{job_id}/job.json"]
    _edit(path, remote__hosts=2)

    with pytest.raises(sim.SimError, match="requires a single job"):
        sim.run_sim(path, attach_job_id=job_id, artifacts_dir=str(tmp_path / "other"))


def test_attach_of_a_shard_refuses_units_the_request_does_not_have(tmp_path, store):
    path = _request(tmp_path / "req")
    jobs = _submit(path, tmp_path / "first", hosts=2)
    store.finish(jobs[0], _points()[:2])
    _edit(path, corners__temperature_c=[10, 11, 12, 13])

    with pytest.raises(sim.SimError, match="cannot recover the job's units"):
        sim.run_sim(path, attach_job_id=jobs[0], artifacts_dir=str(tmp_path / "o"))


def test_attach_of_a_full_job_over_other_units_does_not_pass(tmp_path, store, finished):
    """Same unit count, other units: the collection's row checks grade it."""
    path, job_id = finished
    _edit(path, corners__temperature_c=[10, 11, 12, 13])

    report = sim.run_sim(path, attach_job_id=job_id, artifacts_dir=str(tmp_path / "o"))

    assert report["status"] != "pass"


def test_attach_ignores_wait_for_capacity_with_a_notice(tmp_path, store, finished):
    path, job_id = finished

    report = sim.run_sim(
        path,
        attach_job_id=job_id,
        artifacts_dir=str(tmp_path / "other"),
        capacity_wait_s=600,
    )

    assert len(report["corners"]) == 4
    (note,) = [
        d for d in report["diagnostics"] if d["code"] == CAPACITY_WAIT_IGNORED_CODE
    ]
    assert "--attach" in note["message"]
    assert store.writes() == []


def test_a_deck_list_attach_ignores_wait_for_capacity_too(tmp_path, monkeypatch):
    write_stub_engine(tmp_path)
    decks = _DeckBatch()
    decks.install(monkeypatch, _FakeFleet({"state": "done", "exit_code": "0"}))
    request = batch_deck_request(tmp_path)
    submitted = decks.run(tmp_path, request, submit_only=True)

    attached = decks.run(
        tmp_path,
        request,
        attach_job_id=submitted["job_id"],
        artifacts_dir=str(tmp_path / "attached"),
        capacity_wait_s=60.0,
    )

    assert attached["status"] == "pass"
    assert CAPACITY_WAIT_IGNORED_CODE in [d["code"] for d in attached["diagnostics"]]


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"capacity_wait_s": -1}, "capacity_wait_s"),
        ({"capacity_wait_s": 600, "backend": "local"}, "resolved to backend 'local'"),
    ],
)
def test_attach_still_refuses_a_bad_wait(tmp_path, store, finished, kwargs, message):
    path, job_id = finished

    with pytest.raises(sim.SimError, match=message):
        sim.run_sim(
            path,
            attach_job_id=job_id,
            artifacts_dir=str(tmp_path / "other"),
            **kwargs,
        )


def test_cli_reports_json_and_ignores_the_wait_flag(store, finished, capsys):
    path, job_id = finished

    code = main(
        ["sim", path, "--backend", "batch", "--find-completed"]
        + ["--wait-for-capacity", "600", "--format", "json"]
    )

    assert code == 0
    report = json.loads(capsys.readouterr().out)
    assert [m["job_id"] for m in report["matches"]] == [job_id]
    assert report["diagnostics"][0]["code"] == CAPACITY_WAIT_IGNORED_CODE


def test_cli_text_marks_a_partial_set(tmp_path, store, capsys):
    path = _request(tmp_path / "req")
    jobs = _submit(path, tmp_path / "first", hosts=2)
    store.finish(jobs[0], _points()[:2])
    capsys.readouterr()

    assert main(["sim", path, "--find-completed"]) == 0

    out = capsys.readouterr().out
    assert "coverage: PARTIAL, 2 of 4 unit(s) have results" in out
    assert "shards found [0], missing [1]" in out


@pytest.mark.parametrize(
    "flags",
    [
        ["--dry-run"],
        ["--submit-only"],
        ["--attach", "klt-sim-000000000000"],
        ["--list-jobs"],
        ["--job-status", "klt-sim-000000000000"],
        ["--report-out", "r.json"],
        ["--retry-errored"],
        ["--backend", "local"],
    ],
    ids=lambda f: f[0],
)
def test_cli_refuses_other_modes(tmp_path, store, flags, capsys):
    path = _request(tmp_path / "req")

    assert main(["sim", path, "--find-completed", *flags]) == 2

    assert "--find-completed" in capsys.readouterr().err
    assert store.calls == []


@pytest.mark.parametrize(
    "argv",
    [
        ["sim", "--check", "report.json", "--find-completed"],
        [
            "sim",
            "body.spice",
            "--regrade",
            "r.json",
            "--check-id",
            "x",
            "--find-completed",
        ],
        ["sim", "--find-completed", "--check-models", "body.spice"],
        ["sim", "--batch-set", "set.json", "--find-completed"],
    ],
    ids=["check", "regrade", "check-models", "batch-set"],
)
def test_cli_modes_with_their_own_dispatch_refuse_the_lookup(store, argv, capsys):
    assert main(argv) == 2

    assert "--find-completed" in capsys.readouterr().err
    assert store.calls == []


def test_cli_text_says_no_match_and_why_a_job_was_set_aside(tmp_path, store, capsys):
    path = _request(tmp_path / "req")
    assert main(["sim", path, "--find-completed"]) == 0
    assert "no matching job" in capsys.readouterr().out

    (job_id,) = _submit(path, tmp_path / "first")
    store.metadata[f"jobs/{job_id}/job.json"]["input-sha256"] = "0" * 64
    capsys.readouterr()

    assert main(["sim", path, "--find-completed"]) == 0
    assert f"not matched: {job_id}: job.json does not" in capsys.readouterr().out


def test_cli_text_says_why_nothing_was_searched(tmp_path, store, capsys):
    path = _request(tmp_path / "req")
    with open(tmp_path / "req" / "body.spice", "a", encoding="utf-8") as handle:
        handle.write('.include "$PDK_ROOT/sky130A/x.spice"\n')

    assert main(["sim", path, "--find-completed"]) == 0

    assert capsys.readouterr().out.startswith("not searched: ")


def test_cli_reports_a_refused_request_as_an_error(tmp_path, store, capsys):
    path = _write_request(tmp_path, {"decks": [{"id": "a", "netlist": "a.spice"}]})

    code = main(["sim", str(path), "--find-completed", "--format", "json"])

    assert code == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == finder.UNSUPPORTED_CODE
