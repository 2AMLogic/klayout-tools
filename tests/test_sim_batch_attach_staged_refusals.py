"""What ``klt sim --attach <job id>`` still refuses when a staged corner
section library is not on this host (issue #12558), and the policy behind it.
Collection itself is in :mod:`test_sim_batch_attach_staged`."""

# ruff: noqa: F811  (fixtures imported from sibling test modules)

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_errors
from klayout_tools import sim_batch_attach_staged as attach_staged
from klayout_tools import sim_batch_corner_libs as corner_libs
from test_sim_batch import _batch_request, _write_body, _write_request
from test_sim_batch_attach_staged import (
    _FIELD,
    _NOT_FOUND,
    _add_worker_evidence,
    _archived,
    _attach,
    _job,
    _reads_of,
    elsewhere,  # noqa: F401 -- fixture
)
from test_sim_batch_find_completed import store  # noqa: F401 -- fixture


def _drop_marker(document: dict) -> str:
    del document["_staged_model_inputs"]
    return json.dumps(document)


def _unstaged_path(document: dict) -> str:
    document["corners"]["process"][0]["sections"][0]["lib"] = "/submitter/extra.lib"
    return json.dumps(document)


def _shard_points(document: dict) -> str:
    del document["corners"]
    document["_explicit_points"] = [{"process_section_libs": ["extra.lib"]}]
    return json.dumps(document)


@pytest.mark.parametrize(
    ("rewrite", "reason"),
    [
        (_drop_marker, "records no staged model inputs"),
        (_unstaged_path, f"stages no file for {_FIELD}"),
        (_shard_points, f"stages no file for {_FIELD}"),
        (lambda _document: "[]", "is missing or unreadable"),
        (
            lambda _document: '{"_staged_model_inputs": true, "corners": "x"}',
            "is missing or unreadable",
        ),
        (
            lambda _document: '{"_staged_model_inputs": true, "corners": 3}',
            "is missing or unreadable",
        ),
        (
            lambda _document: '{"_staged_model_inputs": true}',
            f"stages no file for {_FIELD}",
        ),
        (lambda _document: "{not json", "is missing or unreadable"),
        (None, "is missing or unreadable"),
    ],
)
def test_a_job_that_shows_no_staged_copy_does_not_excuse_the_missing_file(
    tmp_path, store, elsewhere, rewrite, reason
):
    """``options.stage_model_inputs`` in the supplied request is a claim about
    the job; only the job's own archived request is evidence of it."""
    key = _job(store, elsewhere.job_id, "inputs/request.json")
    if rewrite is None:
        del store.objects[key]
    else:
        store.objects[key] = rewrite(_archived(store, elsewhere.job_id))
    elsewhere.strand()

    with pytest.raises(sim.SimError) as refused:
        _attach(elsewhere, tmp_path / "fresh")

    message = str(refused.value)
    assert message.startswith(f"{_NOT_FOUND}: {elsewhere.library}")
    assert reason in message
    assert str(elsewhere.library) in refused.value.carried
    # Refused before the job's status or outputs are read.
    assert not _reads_of(store, "status.json")
    assert not _reads_of(store, "/outputs/")
    assert store.writes() == []
    assert not (tmp_path / "fresh" / "report.json").exists()


def test_a_request_that_does_not_stage_models_keeps_the_plain_refusal(
    tmp_path, store, elsewhere
):
    document = json.loads(Path(elsewhere.request).read_text())
    del document["options"]["stage_model_inputs"]
    Path(elsewhere.request).write_text(json.dumps(document))
    elsewhere.strand()

    for dry_run in (False, True):
        with pytest.raises(sim.SimError) as refused:
            _attach(elsewhere, tmp_path / "fresh", dry_run=dry_run)
        assert str(refused.value) == f"{_NOT_FOUND}: {elsewhere.library}"
    assert store.calls == []


def test_an_unreadable_job_store_is_a_transport_error(tmp_path, store, elsewhere):
    elsewhere.strand()
    store.failures["inputs/request.json"] = fake_completed(
        returncode=255, stderr="Could not connect to the endpoint URL"
    )

    with pytest.raises(sim.SimError, match="batch backend failed"):
        _attach(elsewhere, tmp_path / "fresh")

    assert not _reads_of(store, "/outputs/")


@pytest.mark.parametrize(
    "kwargs", [{}, {"submit_only": True}, {"dry_run": True}, {"resume": True}]
)
def test_a_submission_and_its_dry_run_still_refuse_the_missing_library(
    tmp_path, store, elsewhere, kwargs
):
    elsewhere.strand()

    with pytest.raises(sim.SimError) as refused:
        sim.run_sim(
            elsewhere.request,
            backend="batch",
            artifacts_dir=str(tmp_path / "fresh"),
            **kwargs,
        )

    assert str(refused.value) == f"{_NOT_FOUND}: {elsewhere.library}"
    # Before any upload, launch or read of the store.
    assert store.calls == []


def test_a_conflicting_receipt_for_the_same_job_still_refuses(
    tmp_path, store, elsewhere
):
    """The submitting run's directory holds the job's receipt: a request that
    is not the submitted one is refused there, library or no library."""
    document = json.loads(Path(elsewhere.request).read_text())
    document["analysis"]["args"] = "1n 2u"
    Path(elsewhere.request).write_text(json.dumps(document))
    elsewhere.strand()

    with pytest.raises(sim.SimError) as refused:
        _attach(elsewhere, elsewhere.receipt_dir)

    assert refused.value.code == "resume_fingerprint_mismatch"
    assert "is not the request this job was submitted from" in str(refused.value)
    assert not _reads_of(store, "/outputs/")


def test_the_unchanged_request_collects_beside_its_own_receipt(
    tmp_path, store, elsewhere
):
    elsewhere.strand()

    report = _attach(elsewhere, elsewhere.receipt_dir)

    assert report["environment"]["remote"]["job_id"] == elsewhere.job_id
    assert report["environment"][attach_staged.UNVERIFIED_KEY][0]["field"] == _FIELD


def test_an_edited_deck_still_fails_the_runners_netlist_digest(
    tmp_path, store, elsewhere
):
    _add_worker_evidence(store, elsewhere)
    deck = elsewhere.b / "body.spice"
    deck.write_text(deck.read_text() + "R2 out 0 2k\n")
    elsewhere.strand()

    with pytest.raises(sim.SimError, match="expected staged netlist sha256"):
        _attach(elsewhere, tmp_path / "fresh")


# --------------------------------------------------------------------------- #
# The policy and the comparison, directly
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("backend", "job", "options"),
    [
        ("batch", None, {"stage_model_inputs": True}),
        ("batch", "out/batch-shards.json", {"stage_model_inputs": True}),
        ("batch", "not a job id", {"stage_model_inputs": True}),
        ("local", "klt-sim-0123456789ab", {"stage_model_inputs": True}),
        ("remote", "klt-sim-0123456789ab", {"stage_model_inputs": True}),
        ("batch", "klt-sim-0123456789ab", {"stage_model_inputs": False}),
        ("batch", "klt-sim-0123456789ab", {}),
    ],
)
def test_only_a_single_job_attach_of_a_staging_request_defers_the_refusal(
    backend, job, options
):
    policy = attach_staged.absent_library_policy({"options": options}, backend, job)

    assert policy is sim_errors.refuse_missing


def test_a_single_job_attach_of_a_staging_request_defers_the_refusal():
    policy = attach_staged.absent_library_policy(
        {"options": {"stage_model_inputs": True}}, "batch", "klt-sim-0123456789ab"
    )

    assert policy is not sim_errors.refuse_missing
    assert policy("corner section library", "/nowhere/extra.lib") is None


@pytest.mark.parametrize("name", ["", ".", "..", "dir/extra.lib", "/abs/extra.lib", 3])
def test_a_path_is_not_a_staged_name(name):
    assert attach_staged._is_staged_name(name) is False
    assert attach_staged._is_staged_name("extra.lib") is True


def test_a_library_the_client_could_not_hash_is_not_a_mismatch():
    compare = corner_libs._compare_corner_section_libs
    runner = [
        {"name": "kept.lib", "sha256": "1" * 64},
        {"name": "lost.lib", "sha256": "2" * 64},
    ]
    kept = {"name": "kept.lib", "sha256": "1" * 64}
    unhashed = {"name": "lost.lib", "sha256": None}

    # Neither matched nor mismatched: the client has no digest to set beside it.
    assert compare(runner, [kept, unhashed]) == {
        "status": "not_comparable",
        "reason": "client_libs_incomplete",
    }
    # A library that really differs is still named, and only that one.
    differing = compare(runner, [{"name": "kept.lib", "sha256": "9" * 64}, unhashed])
    assert differing["status"] == "mismatch"
    assert differing["names"] == ["kept.lib"]
    # Every runner library accounted for is a match, as before.
    assert compare(runner[:1], [kept, unhashed]) == {"status": "match"}
    assert compare(runner, [kept, {"name": "lost.lib", "sha256": "2" * 64}]) == {
        "status": "match"
    }


# --------------------------------------------------------------------------- #
# Scope: what the docs say this does and does not cover
# --------------------------------------------------------------------------- #


def test_find_completed_still_refuses_the_missing_library(store, elsewhere):
    from klayout_tools import sim_batch_find_completed as finder

    elsewhere.strand()

    with pytest.raises(sim.SimError) as refused:
        finder.find_completed(elsewhere.request)

    assert str(refused.value) == f"{_NOT_FOUND}: {elsewhere.library}"
    assert store.calls == []


def _bundle(library: Path) -> dict:
    return {"name": "p", "sections": [{"lib": str(library), "section": "tt"}]}


def _staging_request(tmp_path, corners_of):
    """A request that stages a library it names by absolute path, built by
    ``corners_of(library)``: ``(request path, corners, library)``."""
    a = tmp_path / "A"
    a.mkdir()
    library = a / "extra.lib"
    library.write_text(".lib tt\n.param foo=1\n.endl tt\n")
    corners = corners_of(library)
    _write_body(a)
    request = _batch_request(
        a, models={}, corners=corners, options={"stage_model_inputs": True}
    )
    return str(_write_request(a, request)), corners, library


def test_a_library_named_by_an_explicit_unit_is_collected_the_same_way(tmp_path, store):
    path, corners, library = _staging_request(
        tmp_path, lambda library: {"units": [{"process": _bundle(library)}]}
    )
    job_id = sim.run_sim(path, submit_only=True, artifacts_dir=str(tmp_path / "first"))[
        "job_id"
    ]
    store.finish(job_id, sim.expand_corners(corners, []), version="0.10.0")
    library.unlink()

    report = sim.run_sim(
        path, backend="batch", attach_job_id=job_id, artifacts_dir=str(tmp_path / "o")
    )

    (entry,) = report["environment"][attach_staged.UNVERIFIED_KEY]
    assert entry["field"] == "corners.units[0].process.sections[0].lib"
    assert entry["job_staged_name"] == "extra.lib"
    assert [corner["job_id"] for corner in report["corners"]] == [job_id]


def test_a_shard_of_a_split_request_is_not_collected_without_the_library(
    tmp_path, store
):
    """A shard's archived request carries its units as explicit points, so it
    stages no file under the request's own field: out of scope, and refused."""
    path, corners, library = _staging_request(
        tmp_path,
        lambda library: {"process": [_bundle(library)], "temperature_c": [0, 1]},
    )
    submitted = sim.run_sim(
        path, submit_only=True, artifacts_dir=str(tmp_path / "first"), hosts=2
    )
    with open(submitted["manifest_path"], encoding="utf-8") as handle:
        jobs = [shard["job_id"] for shard in json.load(handle)["shards"]]
    points = sim.expand_corners(corners, [])
    store.finish(jobs[0], points[:1], version="0.10.0")
    library.unlink()
    store.calls.clear()

    with pytest.raises(sim.SimError) as refused:
        sim.run_sim(
            path,
            backend="batch",
            attach_job_id=jobs[0],
            artifacts_dir=str(tmp_path / "o"),
        )

    assert str(refused.value).startswith(f"{_NOT_FOUND}: {library}")
    assert "stages no file for corners.process[0].sections[0].lib" in str(refused.value)
    assert not _reads_of(store, "/outputs/")
    assert store.writes() == []


def test_a_present_models_lib_beside_an_absent_section_library(tmp_path, store):
    """``models.lib`` must still resolve here; only the section library that
    does not is listed as unverified."""
    a = tmp_path / "A"
    a.mkdir()
    (a / "top.lib").write_text(".lib tt\n.param top=1\n.endl tt\n")
    library = a / "extra.lib"
    library.write_text(".lib ss\n.param foo=1\n.endl ss\n")
    sections = ["tt", {"lib": str(library), "section": "ss"}]
    corners = {"process": [{"name": "p", "sections": sections}]}
    _write_body(a)
    request = _batch_request(
        a,
        models={"lib": "top.lib"},
        corners=corners,
        options={"stage_model_inputs": True},
    )
    path = str(_write_request(a, request))
    job_id = sim.run_sim(path, submit_only=True, artifacts_dir=str(tmp_path / "first"))[
        "job_id"
    ]
    store.finish(job_id, sim.expand_corners(corners, []), version="0.10.0")
    library.unlink()

    environment = sim.run_sim(
        path, backend="batch", attach_job_id=job_id, artifacts_dir=str(tmp_path / "o")
    )["environment"]

    (entry,) = environment[attach_staged.UNVERIFIED_KEY]
    assert entry["field"] == "corners.process[0].sections[1].lib"
    assert environment["models_lib_sha256"] is not None
    (a / "top.lib").unlink()
    with pytest.raises(sim.SimError, match="model library not found"):
        sim.run_sim(
            path,
            backend="batch",
            attach_job_id=job_id,
            artifacts_dir=str(tmp_path / "o2"),
        )
