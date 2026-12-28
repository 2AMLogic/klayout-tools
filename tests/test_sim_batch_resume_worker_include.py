"""``--resume`` on an unsharded ``batch`` deck whose ``.include`` the worker
reads from its own PDK does not pay for a job beside the recorded one (issue
#10652).

The receipt keys such an include under a fresh nonce, so it matches no later
run. That mismatch used to read as "submit afresh", and every ``--resume``
launched one more job while the first was still running. Offline throughout:
the fake transport stands in for the fleet.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_set
from klayout_tools import sim_batch as sb
from klayout_tools.sim import SimError
from klayout_tools.sim_batch_netlist import resume_blockers
from test_sim_batch import (
    FAKE_BUCKET,
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _launches,
    _sim_report,
    _status,
    _write_request,
)

#: A root only the worker has, so the client can never hash the include.
WORKER_PDK = "/runner/only/pdks"
TARGET = f"{WORKER_PDK}/r.inc"
REFUSED = sb.BATCH_SHARD_MANIFEST_CODE


class _Fleet(_FakeRunner):
    """Every job reports ``state``, or its own entry in ``states``. ``None``
    is a job with no ``status.json``."""

    def __init__(self, state: str | None) -> None:
        super().__init__()
        self.state = state
        self.states: dict[str, list[str]] = {}
        self.outputs = {"report.json": _sim_report(corner_ids=("default/novdd/27C",))}

    def __call__(self, argv: list[str], timeout_s: float) -> object:
        if not argv[-2].endswith("/status.json"):
            return super().__call__(argv, timeout_s)
        self.calls.append(list(argv))
        job_id = argv[-2].split("/")[-2]
        queued = self.states.get(job_id)
        state = queued.pop(0) if queued else self.state
        if state is None:
            return fake_completed(returncode=1, stderr="NoSuchKey")
        return fake_completed(_status(state, job_id=job_id, exit_code="1"))

    @property
    def launched(self) -> list[str]:
        return [argv[3] for argv in _launches(self)]


def _deck(
    tmp_path, monkeypatch, state: str | None, *, poll_timeout_s: float = 0.05
) -> tuple[_Fleet, Path]:
    fleet = _Fleet(state)
    _install_fake_batch_transport(monkeypatch, runner=fleet)
    (tmp_path / "local.inc").write_text("C1 out 0 1n\n")
    (tmp_path / "body.spice").write_text(
        f'* tb\nV1 vdd 0 1\n.include "local.inc"\n.include "{TARGET}"\n'
    )
    request = _batch_request(
        tmp_path, models={"pdk": "sky130A", "pdk_root": WORKER_PDK}
    )
    request["batch"].update(poll_timeout_s=poll_timeout_s, interrupted_grace_s=0.02)
    return fleet, _write_request(tmp_path, request)


def _invoke(path: Path, out: Path, *, as_set: bool, **options) -> dict | None:
    """One ``klt sim`` command. Returns the structured error it ended with, or
    ``None`` when it produced a report."""
    if as_set:
        result = sim_set.run_sim_set(
            [str(path)], outdir=str(out), sleep=lambda _: None, **options
        )
        return result["requests"][0]["error"]
    try:
        sim.run_sim(str(path), artifacts_dir=str(out / path.stem), **options)
    except SimError as exc:
        return {"code": exc.code, "message": str(exc)}
    return None


def _receipt(path: Path, out: Path) -> dict:
    return json.loads((out / path.stem / sb.BATCH_RECEIPT_FILENAME).read_text())


@pytest.mark.parametrize("as_set", [False, True], ids=["single", "batch-set"])
@pytest.mark.parametrize("state", ["running", "interrupted", "pending", None])
def test_resume_never_launches_beside_an_unfinished_job(
    tmp_path, monkeypatch, state, as_set
):
    fleet, path = _deck(tmp_path, monkeypatch, state)
    out = tmp_path / "out"
    _invoke(path, out, as_set=as_set)
    (job_id,) = fleet.launched
    recorded = _receipt(path, out)

    for _ in range(3):
        error = _invoke(path, out, as_set=as_set, resume=True)

        assert error is not None and error["code"] == REFUSED
        assert fleet.launched == [job_id]
        assert _receipt(path, out) == recorded

    message = error["message"]
    assert (f"{state!r}" if state else "could not be read") in message
    assert TARGET in message
    # How to follow the job, and where its files land. The bucket name carries
    # the cloud account id, so it stays out of the report.
    assert f"--job-status {job_id}" in message
    assert f"s3://<bucket>/jobs/{job_id}/outputs/" in message
    assert FAKE_BUCKET not in message


def test_resume_refuses_beside_a_submit_only_job(tmp_path, monkeypatch):
    fleet, path = _deck(tmp_path, monkeypatch, "running")
    out = tmp_path / "out"
    assert _invoke(path, out, as_set=False, submit_only=True) is None

    error = _invoke(path, out, as_set=False, resume=True)

    assert error is not None and error["code"] == REFUSED
    assert fleet.launched == [_receipt(path, out)["job_id"]]


def test_legacy_receipt_cannot_reuse_an_unshipped_include(tmp_path, monkeypatch):
    fleet, path = _deck(tmp_path, monkeypatch, "done")
    out = tmp_path / "out"
    assert _invoke(path, out, as_set=False, submit_only=True) is None
    receipt = _receipt(path, out)
    del receipt["netlist_closure"]
    (out / path.stem / sb.BATCH_RECEIPT_FILENAME).write_text(json.dumps(receipt))

    fleet.calls.clear()
    error = _invoke(path, out, as_set=False, resume=True)

    assert error is not None and error["code"] == REFUSED
    assert TARGET in error["message"] and receipt["job_id"] in error["message"]
    assert fleet.calls == []


@pytest.mark.parametrize("state", ["done", "failed"])
def test_resume_still_submits_once_the_recorded_job_has_finished(
    tmp_path, monkeypatch, state
):
    """Its result cannot be matched to this deck and nothing runs beside the
    new job, so the earlier rule stands."""
    fleet, path = _deck(tmp_path, monkeypatch, "running")
    out = tmp_path / "out"
    _invoke(path, out, as_set=False)
    (first,) = fleet.launched
    fleet.state = "done"
    fleet.states[first] = [state]

    assert _invoke(path, out, as_set=False, resume=True) is None

    assert fleet.launched == [first, _receipt(path, out)["job_id"]]


@pytest.mark.parametrize("edited", ["body.spice", "local.inc"])
def test_an_edited_deck_is_still_a_new_request(tmp_path, monkeypatch, edited):
    fleet, path = _deck(tmp_path, monkeypatch, "running")
    out = tmp_path / "out"
    _invoke(path, out, as_set=False)
    with (tmp_path / edited).open("a") as handle:
        handle.write("R9 out 0 1k\n")

    assert _invoke(path, out, as_set=False, resume=True) is None

    assert len(fleet.launched) == 2


@pytest.mark.parametrize("relaunched", [False, True], ids=["stuck", "relaunched"])
def test_retry_interrupted_keeps_its_policy(tmp_path, monkeypatch, relaunched):
    """``--retry-interrupted`` continues the job this same command submitted:
    it collects the job when the fleet has brought it back, and only replaces
    one that is still interrupted."""
    monkeypatch.setattr(sb, "_RESUME_INTERRUPTED_GRACE_S", 0.01)
    fleet, path = _deck(tmp_path, monkeypatch, "interrupted", poll_timeout_s=60.0)
    out = tmp_path / "out"

    def back_off(_seconds: float) -> None:
        (first,) = fleet.launched
        fleet.state = "done"
        if not relaunched:
            fleet.states[first] = ["interrupted"] * 1_000_000

    (entry,) = sim_set.run_sim_set(
        [str(path)], outdir=str(out), retry_interrupted=1, sleep=back_off
    )["requests"]

    assert entry["error"] is None
    assert entry["interrupted_retries"] == 1
    assert len(fleet.launched) == (1 if relaunched else 2)
    assert entry["job_id"] == fleet.launched[-1]


@pytest.mark.parametrize("supplied", [None, []], ids=["no key", "include removed"])
def test_a_closure_that_really_differs_is_a_changed_request(supplied):
    receipt = {
        "netlist_closure": [
            {"host_resolved": TARGET, "reason": "pdk_root", "nonce": "submitted"}
        ]
    }

    assert resume_blockers(receipt, supplied) is None
