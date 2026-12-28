"""A capacity retry reuses a partial result only for the inputs it was made from."""

import hashlib
import json
import tempfile
from pathlib import Path

import pytest

from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_transport, sim_set
from klayout_tools.sim_batch_verified_input import (
    INPUT_CHANGED_CODE,
    VerifiedBatchInput,
)
from test_sim_decks import write_request
from test_sim_set_partial_capacity_retry import _corner_fleet, _deck_fleet


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def test_verified_input_checks_the_staged_copy(tmp_path):
    source = tmp_path / "deck.sp"
    source.write_text("* stub-exit: 0\n")
    root = tmp_path / "inputs"
    VerifiedBatchInput(
        name="u0.sp",
        label="deck d0",
        local_path=str(source),
        sha256=_digest("* stub-exit: 0\n"),
    ).materialize(str(root))
    assert (root / "u0.sp").read_text() == "* stub-exit: 0\n"

    stale = VerifiedBatchInput(
        name="u1.sp", label="deck d1", local_path=str(source), sha256=_digest("old\n")
    )
    with pytest.raises(sb.BatchError, match="deck d1 input changed") as raised:
        stale.materialize(str(root))
    assert raised.value.code == INPUT_CHANGED_CODE

    unchecked = VerifiedBatchInput(
        name="u2.sp", label="deck d2", local_path=str(source)
    )
    unchecked.materialize(str(root))
    assert (root / "u2.sp").exists()


def test_changed_worker_setting_stops_the_corner_retry(tmp_path, monkeypatch):
    path, submitted, jobs, cancelled = _corner_fleet(tmp_path, monkeypatch, 1)
    directory = tmp_path / "out" / path.stem
    before_retry = {}

    def add_init(_):
        before_retry.update(
            {p.name: p.read_bytes() for p in directory.iterdir() if p.is_file()}
        )
        request = json.loads(path.read_text())
        request.setdefault("options", {})["ngspice_init"] = ["set wnflag=1"]
        path.write_text(json.dumps(request))

    (entry,) = sim_set.run_sim_set(
        [str(path)],
        outdir=str(tmp_path / "out"),
        capacity_retries=1,
        member_capacity_retries=0,
        capacity_wait_s=0,
        sleep=add_init,
    )["requests"]
    assert (entry["error"] or {}).get("code") == "resume_fingerprint_mismatch", entry
    # Refused before the replacement was uploaded or launched, and before any
    # record of the mixed result: the member's files are as the backoff found them.
    assert len(jobs) == 2 and len(submitted) == 2 and cancelled == jobs[1:]
    assert before_retry
    assert {
        p.name: p.read_bytes() for p in directory.iterdir() if p.is_file()
    } == before_retry


def _stage_on_submit(fleet, before_stage):
    """Make the fake fleet stage the upload tree as ``submit_job`` does,
    calling ``before_stage(<jobs already uploaded>)`` right before the copy."""
    record = fleet.submit

    def submit(config, job_id, spec, **kwargs):
        before_stage(len(fleet.specs))
        with tempfile.TemporaryDirectory() as staging:
            sim_batch_transport.stage_job_inputs(spec, staging)
        record(config, job_id, spec, **kwargs)

    fleet.submit = submit


def _two_decks(tmp_path, request, codes=(0, 1)):
    first, second = tmp_path / "first.spice", tmp_path / "second.spice"
    for unit, deck, code in zip(request["decks"], (first, second), codes, strict=True):
        unit["deck"] = deck.name
        deck.write_text(f"* stub-exit: {code}\n")
    return first, second, write_request(tmp_path, request)


def _retry(tmp_path, path):
    (entry,) = sim_set.run_sim_set(
        [str(path)],
        outdir=str(tmp_path / "out"),
        capacity_wait_s=0,
        capacity_retries=1,
        sleep=lambda _: None,
    )["requests"]
    return entry


def test_deck_retry_uploads_the_bytes_the_identity_covered(tmp_path, monkeypatch):
    fleet, request, launches, cancelled = _deck_fleet(tmp_path, monkeypatch, {2})
    _, _, path = _two_decks(tmp_path, request, codes=(0, 0))
    _stage_on_submit(fleet, lambda uploaded: None)

    entry = _retry(tmp_path, path)

    # Control for the regression below: with nothing edited the retry is
    # staged, verified and finishes, and every deck file it ships was checked.
    assert entry["status"] == "pass" and entry["capacity_retries"] == 1, entry
    assert len(fleet.specs) == 3
    retry_spec = list(fleet.specs.values())[-1]
    decks = [i for i in retry_spec.inputs if i.local_path is not None]
    assert decks and all(isinstance(i, VerifiedBatchInput) for i in decks)
    assert all(i.sha256 for i in decks)


def test_deck_edit_at_the_copy_boundary_cannot_pass_the_retry(tmp_path, monkeypatch):
    fleet, request, launches, cancelled = _deck_fleet(tmp_path, monkeypatch, {2})
    first, second, path = _two_decks(tmp_path, request)

    def swap_exits(uploaded):
        if uploaded == 2:  # the replacement of d1, after the identity check passed
            first.write_text("* stub-exit: 1\n")
            second.write_text("* stub-exit: 0\n")

    _stage_on_submit(fleet, swap_exits)

    entry = _retry(tmp_path, path)

    assert entry["status"] == "error", entry
    assert len(fleet.specs) == 2, "the replacement job must not have been uploaded"
    report = json.loads(Path(entry["report"]).read_text())
    by_id = {unit["id"]: unit for unit in report["units"]}
    assert by_id["d1"]["status"] != "pass"
    codes = {
        d.get("code") for unit in report["units"] for d in unit.get("diagnostics", ())
    }
    assert INPUT_CHANGED_CODE in codes, report["units"]
