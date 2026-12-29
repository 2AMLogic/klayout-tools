"""``klt sim --find-completed`` (issue #12097): finding the batch jobs that
already ran a request, from its contents alone. Collecting a match, split
requests and the CLI are in :mod:`test_sim_batch_find_completed_attach`."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from helpers.batch_find_store import Store
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_find_completed as finder
from test_sim_batch import _batch_request, _write_body, _write_request


@pytest.fixture
def store(monkeypatch):
    fake = Store()
    monkeypatch.setattr(sb, "_run_subprocess", fake)
    monkeypatch.setattr(sb.time, "sleep", lambda _s: None)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    return fake


_TEMPERATURES = [0, 1, 2, 3]


def _points(temperatures=None):
    return sim.expand_corners({"temperature_c": temperatures or _TEMPERATURES}, [])


def _request(directory: Path, **overrides) -> str:
    directory.mkdir(parents=True, exist_ok=True)
    _write_body(directory)
    request = _batch_request(directory, corners={"temperature_c": _TEMPERATURES})
    request.update(overrides)
    return str(_write_request(directory, request))


def _edit(path: str, **changes) -> None:
    document = json.loads(Path(path).read_text())
    for dotted, value in changes.items():
        target = document
        *parents, leaf = dotted.split("__")
        for parent in parents:
            target = target.setdefault(parent, {})
        target[leaf] = value
    Path(path).write_text(json.dumps(document))


def _submit(path: str, outdir: Path, **kwargs) -> list[str]:
    """``--submit-only``: the job ids, in shard order."""
    payload = sim.run_sim(path, submit_only=True, artifacts_dir=str(outdir), **kwargs)
    if "job_id" in payload:
        return [payload["job_id"]]
    with open(payload["manifest_path"], encoding="utf-8") as handle:
        return [shard["job_id"] for shard in json.load(handle)["shards"]]


@pytest.fixture
def finished(tmp_path, store):
    """One finished job of the four-corner request: ``(request, job id)``."""
    path = _request(tmp_path / "req")
    (job_id,) = _submit(path, tmp_path / "first")
    store.finish(job_id, _points())
    store.calls.clear()
    return path, job_id


def test_finds_a_finished_job_and_attach_collects_it(tmp_path, store, finished):
    path, job_id = finished

    report = finder.find_completed(path)

    assert report["searched"] is True
    assert report["complete"] is True
    assert report["missing_units"] == []
    assert report["unit_count"] == 4
    assert report["not_matched"] == []
    (match,) = report["matches"]
    assert match == {
        "job_id": job_id,
        "state": "done",
        "exit_code": 0,
        "results_available": True,
        "runner_klt_version": "0.11.0",
        "staged_at": "2026-12-29T00:00:00+00:00",
        "shard_index": 0,
        "shard_count": 1,
        "unit_start": 0,
        "unit_count": 4,
    }
    # Read only, and no job's inputs are downloaded.
    assert store.writes() == []
    assert not [c for c in store.calls if "inputs" in " ".join(c) and "cp" in c]
    # No live-instance inventory is consulted: the job store alone answers.
    assert not [c for c in store.calls if "status" in c[1:2]]

    collected = sim.run_sim(
        path, attach_job_id=job_id, artifacts_dir=str(tmp_path / "other")
    )
    assert [c["corner_id"] for c in collected["corners"]] == [
        p.corner_id for p in _points()
    ]
    assert store.writes() == []


def test_the_same_request_copied_elsewhere_still_matches(tmp_path, store, finished):
    path, job_id = finished
    shutil.copytree(Path(path).parent, tmp_path / "copy")

    report = finder.find_completed(str(tmp_path / "copy" / "request.json"))

    assert [m["job_id"] for m in report["matches"]] == [job_id]


def test_an_absolute_netlist_path_does_not_tie_a_match_to_its_checkout(tmp_path, store):
    """A harness that writes absolute paths composes a new one per worktree."""
    first, second = tmp_path / "one", tmp_path / "two"
    path = _request(first, netlist=str(first / "body.spice"))
    (job_id,) = _submit(path, tmp_path / "out")
    elsewhere = _request(second, netlist=str(second / "body.spice"))

    matches = finder.find_completed(elsewhere)["matches"]

    assert [m["job_id"] for m in matches] == [job_id]


def test_an_absent_runner_version_is_reported_absent(tmp_path, store):
    path = _request(tmp_path / "req")
    (job_id,) = _submit(path, tmp_path / "first")
    store.finish(job_id, _points(), version=None)

    (match,) = finder.find_completed(path)["matches"]

    assert match["runner_klt_version"] is None
    assert match["results_available"] is True


@pytest.mark.parametrize(
    "changes",
    [
        {"analysis__args": "1n 2u"},
        {"corners__temperature_c": [0, 1, 2]},
        {"options__timeout_s": 7},
        {"options__keep_artifacts": True},
        {"options__ngspice_options": {"reltol": 1e-4}},
        {"models__pdk": "gf180mcuC"},
    ],
    ids=lambda c: next(iter(c)),
)
def test_a_changed_request_field_does_not_match(store, finished, changes):
    path, _ = finished
    _edit(path, **changes)

    report = finder.find_completed(path)

    assert report["matches"] == []
    assert report["complete"] is False


@pytest.mark.parametrize(
    "changes",
    [
        {"batch__capacity_wait_s": 600},
        {"batch__poll_interval_s": 3.0},
        {"batch__max_concurrent_jobs": 2},
        {"options__max_workers": 3},
        {"remote__hosts": 2},
    ],
    ids=lambda c: next(iter(c)),
)
def test_changed_submission_settings_still_match(store, finished, changes):
    path, job_id = finished
    _edit(path, **changes)

    report = finder.find_completed(path)

    assert [m["job_id"] for m in report["matches"]] == [job_id]


def test_a_changed_netlist_does_not_match(store, finished):
    path, _ = finished
    body = Path(path).with_name("body.spice")
    body.write_text(body.read_text().replace("R1 vdd out 1k", "R1 vdd out 2k"))

    report = finder.find_completed(path)

    assert report["matches"] == []
    assert report["content_identity"]["sha256"] is not None


@pytest.mark.parametrize("edited", ["dut.spice", "leaf.spice"])
def test_a_changed_include_does_not_match(tmp_path, store, edited):
    directory = tmp_path / "req"
    path = _request(directory)
    with open(directory / "body.spice", "a", encoding="utf-8") as handle:
        handle.write('.include "dut.spice"\n')
    (directory / "dut.spice").write_text('.include "leaf.spice"\n')
    (directory / "leaf.spice").write_text(".param leaf=1\n")
    (job_id,) = _submit(path, tmp_path / "first")
    store.finish(job_id, _points())
    assert [m["job_id"] for m in finder.find_completed(path)["matches"]] == [job_id]

    with open(directory / edited, "a", encoding="utf-8") as handle:
        handle.write("* edited\n")

    assert finder.find_completed(path)["matches"] == []


def test_a_worker_only_include_is_never_matched(tmp_path, store):
    directory = tmp_path / "req"
    path = _request(directory)
    with open(directory / "body.spice", "a", encoding="utf-8") as handle:
        handle.write('.include "$PDK_ROOT/sky130A/x.spice"\n')
    (job_id,) = _submit(path, tmp_path / "first")
    store.finish(job_id, _points())
    store.calls.clear()

    report = finder.find_completed(path)

    assert report["searched"] is False
    assert report["matches"] == []
    assert report["complete"] is False
    reason = report["content_identity"]["unavailable_reason"]
    assert "$PDK_ROOT/sky130A/x.spice" in reason
    assert store.calls == []
    # Nothing on the job claims a content identity either, its id included.
    assert "input-sha256" not in store.metadata[f"jobs/{job_id}/job.json"]
    assert len(job_id) == len("klt-sim-") + 12


def test_an_unresolvable_include_has_no_identity(tmp_path, store):
    directory = tmp_path / "req"
    path = _request(directory)
    with open(directory / "body.spice", "a", encoding="utf-8") as handle:
        handle.write('.include "$KLT_NOT_SET/x.spice"\n')

    report = finder.find_completed(path)

    assert report["searched"] is False
    assert "cannot be resolved" in report["content_identity"]["unavailable_reason"]
    assert store.calls == []


def test_a_job_without_a_content_identity_is_never_matched(store, finished):
    """The request digest alone is not a match, whatever the job is named."""
    path, job_id = finished
    del store.metadata[f"jobs/{job_id}/job.json"]["input-sha256"]

    report = finder.find_completed(path)

    assert report["matches"] == []
    assert "earlier klt release" in report["scope"]


@pytest.mark.parametrize(
    ("damage", "reason"),
    [
        ("no-job-json", "did not finish"),
        ("other-identity", "does not record this content identity"),
        ("other-units", "not a run of this request's units"),
        ("no-units", "not a run of this request's units"),
    ],
)
def test_a_marked_job_that_cannot_be_trusted_says_why(store, finished, damage, reason):
    path, job_id = finished
    key = f"jobs/{job_id}/job.json"
    if damage == "no-job-json":
        del store.objects[key]
    elif damage == "other-identity":
        store.metadata[key]["input-sha256"] = "0" * 64
    elif damage == "other-units":
        store.metadata[key]["units-sha256"] = "0" * 64
    else:
        del store.metadata[key]["units-sha256"]

    report = finder.find_completed(path)

    assert report["matches"] == []
    (refused,) = report["not_matched"]
    assert refused["job_id"] == job_id
    assert reason in refused["reason"]


def test_an_empty_store_is_no_match(tmp_path, store):
    report = finder.find_completed(_request(tmp_path / "req"))

    assert report["searched"] is True
    assert report["matches"] == []
    assert report["complete"] is False
    assert len(report["missing_units"]) == 4


@pytest.mark.parametrize("failing", ["list-objects-v2", "head-object", "status.json -"])
def test_an_unreadable_store_is_an_error(store, finished, failing):
    path, _ = finished
    store.failures[failing] = fake_completed(
        returncode=255, stderr="An error occurred (AccessDenied): denied"
    )

    with pytest.raises(sim.SimError, match="could not read the batch job store"):
        finder.find_completed(path)


@pytest.mark.parametrize(
    ("state", "exit_code", "available"),
    [
        ("done", "0", True),
        ("failed", "3", True),
        ("failed", "1", False),
        ("timeout", "124", False),
        ("running", "0", False),
    ],
)
def test_job_state_decides_whether_it_counts(
    tmp_path, store, state, exit_code, available
):
    path = _request(tmp_path / "req")
    (job_id,) = _submit(path, tmp_path / "first")
    store.finish(job_id, _points(), state=state, exit_code=exit_code)

    report = finder.find_completed(path)

    (match,) = report["matches"]
    assert match["state"] == state
    assert match["results_available"] is available
    assert report["complete"] is available


def test_a_job_with_no_status_is_pending(tmp_path, store):
    path = _request(tmp_path / "req")
    _submit(path, tmp_path / "first")

    (match,) = finder.find_completed(path)["matches"]

    assert match["state"] == "pending"
    assert match["results_available"] is False


def test_a_pdk_model_library_request_is_matched_until_the_library_changes(
    tmp_path, store, monkeypatch
):
    """The common shape: ``models.lib`` inside an installed PDK, process corners."""
    root = tmp_path / "pdkroot"
    library = root / "sky130A" / "libs.tech" / "ngspice" / "sky130.lib.spice"
    library.parent.mkdir(parents=True)
    library.write_text(".lib tt\n.endl tt\n.lib ss\n.endl ss\n")
    monkeypatch.setenv("PDK_ROOT", str(root))
    path = _request(
        tmp_path / "req",
        models={"pdk": "sky130A", "lib": "libs.tech/ngspice/sky130.lib.spice"},
        corners={"process": ["tt", "ss"]},
    )
    (job_id,) = _submit(path, tmp_path / "first")

    report = finder.find_completed(path)

    assert report["content_identity"]["unavailable_reason"] is None
    assert [m["job_id"] for m in report["matches"]] == [job_id]

    library.write_text(library.read_text() + "* edited\n")

    assert finder.find_completed(path)["matches"] == []


@pytest.mark.parametrize(
    ("document", "kind"),
    [
        ({"decks": [{"id": "a", "netlist": "a.spice"}]}, "deck-list"),
        ({"commands": [{"id": "a", "argv": ["true"]}]}, "command-list"),
    ],
)
def test_other_request_kinds_are_refused_by_name(tmp_path, store, document, kind):
    path = _write_request(tmp_path, document)

    with pytest.raises(sim.SimError, match=kind) as error:
        finder.find_completed(str(path))

    assert error.value.code == finder.UNSUPPORTED_CODE
    assert store.calls == []


def test_staged_model_inputs_are_part_of_the_identity(tmp_path, store):
    directory = tmp_path / "req"
    path = _request(directory)
    (directory / "models.lib").write_text(".lib tt\n.param k=1\n.endl\n")
    _edit(
        path,
        models={"lib": "models.lib"},
        corners__process=["tt"],
        options__stage_model_inputs=True,
    )
    _submit(path, tmp_path / "first")
    before = finder.find_completed(path)
    assert len(before["matches"]) == 1

    (directory / "models.lib").write_text(".lib tt\n.param k=2\n.endl\n")

    assert finder.find_completed(path)["matches"] == []


def test_the_identity_does_not_outlive_its_run(tmp_path, store):
    """A later batch submit by another verb must not inherit it."""
    path = _request(tmp_path / "req")
    _submit(path, tmp_path / "first")

    config = sb.BatchConfig(
        provision_script=os.devnull,
        bucket="b",
        jobs_prefix="jobs",
        profile="p",
        region=None,
        poll_interval_s=0.0,
        poll_timeout_s=1.0,
    )

    assert config.input_identity_sha256 is None


@pytest.mark.parametrize("listing", ["not json", "{}", "[1]"])
def test_an_unreadable_listing_is_an_error_not_no_match(store, finished, listing):
    path, _ = finished
    store.failures["list-objects-v2"] = fake_completed(listing)

    with pytest.raises(sim.SimError, match="unreadable output") as error:
        finder.find_completed(path)

    assert error.value.code == finder.STORE_UNREADABLE_CODE


def test_an_unreadable_status_document_is_not_a_result(store, finished):
    path, job_id = finished
    store.objects[f"jobs/{job_id}/status.json"] = "cut off"

    (match,) = finder.find_completed(path)["matches"]

    assert match["state"] == "unknown"
    assert match["results_available"] is False


def test_attach_reports_a_job_whose_metadata_cannot_be_read(tmp_path, store, finished):
    path, job_id = finished
    store.failures["head-object"] = fake_completed(
        returncode=255, stderr="An error occurred (AccessDenied): denied"
    )

    with pytest.raises(sim.SimError, match="batch backend failed"):
        sim.run_sim(path, attach_job_id=job_id, artifacts_dir=str(tmp_path / "o"))


def test_the_lookup_lists_only_the_identitys_job_prefix(store, finished):
    """The store holds every job ever run: listing all of it is not an option."""
    path, job_id = finished

    identity = finder.find_completed(path)["content_identity"]["sha256"]

    (listing,) = [c for c in store.calls if "list-objects-v2" in c]
    prefix = listing[listing.index("--prefix") + 1]
    assert prefix == f"jobs/klt-sim-{identity[:16]}"
    assert job_id.startswith(prefix.removeprefix("jobs/"))


@pytest.mark.parametrize("hosts", [None, 2])
def test_jobs_of_a_blocking_run_are_found_too(tmp_path, store, hosts):
    """The blocking path names its jobs elsewhere, on shard threads included."""
    path = _request(tmp_path / "req")
    _edit(path, batch__poll_timeout_s=0.05)
    sim.run_sim(path, hosts=hosts, artifacts_dir=str(tmp_path / "out"))

    matches = finder.find_completed(path)["matches"]

    assert len(matches) == (hosts or 1)
    assert {m["shard_count"] for m in matches} == {hosts or 1}
