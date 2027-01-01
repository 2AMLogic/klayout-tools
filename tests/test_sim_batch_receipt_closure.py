"""The single-job submit receipt and the collected report pin the netlist's
``.include`` closure (issue #8400).

``klt sim --attach <job_id>`` and an implicit ``--resume`` used to identify a
job by its request digest and top-deck digest only, so editing a nested
include between submit and collect graded the *submitted* (old) bytes against
the *edited* closure -- a stale pass. The receipt now records the shared
closure key, and a collected report's own include digests are checked against
the staged inputs before anything is graded. Offline throughout: the fake
batch transport stands in for the fleet, and the divider fixture is the one
``tests/test_sim_resume_include_closure.py`` runs against real ngspice.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_batch_receipt
from klayout_tools import sim_batch as sb
from klayout_tools.sim import SimError
from klayout_tools.sim_batch_netlist import BatchNetlist
from klayout_tools.sim_batch_receipt import check_attach_receipt
from test_sim_batch import (
    _batch_request,
    _corner_points,
    _FakeRunner,
    _install_fake_batch_transport,
    _receipt_job_kwargs,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)
from test_sim_resume_include_closure import BODY, _vout, _write_divider

VDD = (1.0, 1.2, 1.4)
#: The divider's ``v(out)`` per supply corner for a 1 kOhm and a 900 Ohm load.
VOUT = {1000: (0.5, 0.6, 0.7), 900: (0.473684, 0.568421, 0.663158)}
REFUSED = sb.BATCH_SHARD_MANIFEST_CODE
MISMATCH = sim_batch_receipt.COLLECTED_NETLIST_MISMATCH


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def _parts_directive(nested: bool) -> str:
    """The ``parts.inc`` a nested source tree carries, versus the staged
    file's rewritten flat directive."""
    return '.include "sub/load.inc"\n' if nested else '.include "load.inc"\n'


def _staged(load_ohms: int) -> list[str]:
    """The staged divider's digests in resolution order, as a runner hashes
    them: the deck and ``parts.inc`` under their flat directives, then
    ``load.inc`` byte-for-byte."""
    return [_sha(BODY), _sha('.include "load.inc"\n'), _sha(f"R2 out 0 {load_ohms}\n")]


def _source(load_ohms: int, *, nested: bool) -> list[str]:
    """The same three files as this host carries them."""
    return [_sha(BODY), _sha(_parts_directive(nested)), _sha(f"R2 out 0 {load_ohms}\n")]


def _runner_report(load_ohms: int, staged: list[str], *, closure=True) -> str:
    """What the job instance's ``klt sim`` reports for the staged divider: the
    staged inputs it hashed and the divider's ``vout`` for ``load_ohms``."""
    corners = []
    for vdd, vout in zip(VDD, VOUT[load_ohms], strict=True):
        status = "pass" if vout >= 0.49 else "fail"
        corners.append(
            {
                "corner_id": f"default/{vdd:.3f}V/27C",
                "process": None,
                "supply_v": {"vdd": vdd},
                "temperature_c": 27,
                "status": status,
                "runtime_s": 1.0,
                "measurements": [
                    {
                        "name": "vout",
                        "value": vout,
                        "unit": "V",
                        "status": status,
                        "margin": vout - 0.49,
                    }
                ],
                "diagnostics": [],
                "artifacts": {"log": None, "raw": None, "waveform": None, "deck": None},
                "monte_carlo": None,
            }
        )
    env = {"engine": "ngspice", "engine_version": "46", "netlist_sha256": staged[0]}
    if closure:
        env["netlist_closure"] = [
            {"path": None, "scope": "external", "sha256": digest} for digest in staged
        ]
    failed = sum(corner["status"] == "fail" for corner in corners)
    return json.dumps(
        {
            "schema_version": 2,
            "status": "fail" if failed else "pass",
            "corner_count": 3,
            "passed": 3 - failed,
            "failed": failed,
            "errored": 0,
            "environment": env,
            "measurements": [],
            "corners": corners,
        }
    )


def _divider(
    tmp_path, monkeypatch, *, nested=False, host_default=False
) -> tuple[_FakeRunner, Path, str]:
    """The divider as an unsharded three-corner ``batch`` request over the
    fake transport. ``nested`` moves ``load.inc`` under ``sub/`` so the staged
    ``parts.inc`` is a rewritten intermediate. ``host_default`` (issue #8915)
    leaves the request with no ``backend`` field, so only
    ``$KLT_SIM_BACKEND=batch`` selects the backend."""
    _write_divider(tmp_path)
    if nested:
        (tmp_path / "sub").mkdir()
        (tmp_path / "load.inc").rename(tmp_path / "sub" / "load.inc")
        (tmp_path / "parts.inc").write_text(_parts_directive(nested))
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    _install_fake_batch_transport(monkeypatch, runner=runner)
    request = _batch_request(
        tmp_path,
        analysis={"kind": "tran", "args": "1n 5u"},
        corners={"supply_v": {"vdd": list(VDD)}},
        measurements=[
            {
                "name": "vout",
                "unit": "V",
                "limits": {"min": 0.49},
                "spice": ".meas tran vout FIND v(out) AT=5u",
            }
        ],
        options={"timeout_s": 25},
    )
    del request["models"]
    if host_default:
        del request["backend"]
        monkeypatch.setenv(sim.BACKEND_ENV, "batch")
    return runner, _write_request(tmp_path, request), str(tmp_path / "out")


def _collections(runner: _FakeRunner) -> int:
    return len(runner.argvs_matching("outputs/", "--recursive"))


def _receipt(artifacts: str | Path) -> dict:
    return json.loads((Path(artifacts) / sb.BATCH_RECEIPT_FILENAME).read_text())


def _submitted_job(runner: _FakeRunner, path: Path, artifacts: str) -> str:
    """``--submit-only`` the request, then arm the fake fleet with a finished
    job whose runner reported the staged 1 kOhm divider."""
    job_id = sim.run_sim(str(path), artifacts_dir=artifacts, submit_only=True)["job_id"]
    runner.calls.clear()
    runner.default = fake_completed(_status("done", job_id=job_id))
    runner.outputs = {"report.json": _runner_report(1000, _staged(1000))}
    return job_id


# --------------------------------------------------------------------------- #
# Both receipt producers record the closure.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("nested", [False, True])
def test_submit_only_receipt_records_the_include_closure(tmp_path, monkeypatch, nested):
    runner, path, artifacts = _divider(tmp_path, monkeypatch, nested=nested)

    _submitted_job(runner, path, artifacts)

    # Ordered *source* digests, top deck excluded: a nested parts.inc is
    # rewritten on staging, and the receipt still keys the bytes on this host.
    assert _receipt(artifacts)["netlist_closure"] == [
        {"sha256": digest} for digest in _source(1000, nested=nested)[1:]
    ]


@pytest.mark.parametrize("worker_closure", [True, False], ids=["worker", "legacy"])
def test_blocking_receipt_records_the_include_closure(
    tmp_path, monkeypatch, worker_closure
):
    runner, path, artifacts = _divider(tmp_path, monkeypatch)
    runner.outputs = {
        "report.json": _runner_report(1000, _staged(1000), closure=worker_closure)
    }

    report = sim.run_sim(str(path), artifacts_dir=artifacts)

    assert _receipt(artifacts)["netlist_closure"] == [
        {"sha256": digest} for digest in _source(1000, nested=False)[1:]
    ]
    assert report["environment"]["netlist_closure_scope"] == "staged"
    assert report["environment"]["netlist_sha256_scope"] == "staged"
    assert report["environment"]["remote"].get("netlist_closure_verified_by") == (
        "worker" if worker_closure else None
    )


# --------------------------------------------------------------------------- #
# Explicit attach: the receipt decides before any poll, collection or launch.
# --------------------------------------------------------------------------- #


def test_attach_refuses_an_edited_nested_include_before_any_collection(
    tmp_path, monkeypatch
):
    """The stale pass: the submitted job ran 1 kOhm, only ``load.inc`` now
    says 900 Ohm, and the top deck is unchanged."""
    runner, path, artifacts = _divider(tmp_path, monkeypatch)
    job_id = _submitted_job(runner, path, artifacts)
    (tmp_path / "load.inc").write_text("R2 out 0 900\n")

    with pytest.raises(SimError, match="include closure") as error:
        sim.run_sim(str(path), artifacts_dir=artifacts, attach_job_id=job_id)

    assert error.value.code == REFUSED
    assert not runner.calls


def test_attach_with_an_unchanged_closure_collects_without_launching(
    tmp_path, monkeypatch
):
    runner, path, artifacts = _divider(tmp_path, monkeypatch)
    job_id = _submitted_job(runner, path, artifacts)

    report = sim.run_sim(str(path), artifacts_dir=artifacts, attach_job_id=job_id)

    assert _vout(report) == pytest.approx(VOUT[1000], abs=1e-5)
    assert report["status"] == "pass"
    assert not runner.argvs_matching("launch")
    assert _collections(runner) == 1
    remote = report["environment"]["remote"]
    assert [e["sha256"] for e in remote["runner_netlist_closure"]] == _staged(1000)
    assert remote["netlist_closure_verified_by"] == "worker"
    assert report["environment"]["netlist_closure_scope"] == "staged"
    assert report["environment"]["netlist_sha256_scope"] == "client-at-collection"


def test_copied_matching_receipt_verifies_a_receiptless_artifacts_dir(
    tmp_path, monkeypatch
):
    """The job id selects the receipt wherever it was copied to."""
    runner, path, artifacts = _divider(tmp_path, monkeypatch)
    job_id = _submitted_job(runner, path, artifacts)
    copied = tmp_path / "copied"
    copied.mkdir()
    shutil.move(str(Path(artifacts) / sb.BATCH_RECEIPT_FILENAME), copied)
    (tmp_path / "load.inc").write_text("R2 out 0 900\n")

    with pytest.raises(SimError) as error:
        sim.run_sim(str(path), artifacts_dir=str(copied), attach_job_id=job_id)

    assert error.value.code == REFUSED
    assert not runner.calls


# --------------------------------------------------------------------------- #
# Implicit resume: a changed closure launches afresh.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("host_default", [False, True], ids=["request", "env"])
@pytest.mark.parametrize("edited", [False, True])
def test_resume_reattaches_only_to_a_receipt_with_the_same_closure(
    tmp_path, monkeypatch, edited, host_default
):
    """A genuine blocking receipt is eligible for implicit reuse; a changed
    closure must launch afresh and grade the edited deck, not re-attach.

    Under the host default alone (issue #8915) the receipt in the output
    directory is what keeps the resume on ``batch``: the same job is
    re-attached and nothing launched, or a changed closure launches afresh --
    as for ``request.backend`` -- never a run on the submitting host."""

    def must_not_run(*args, **kwargs):
        raise AssertionError("the local backend must not be reached")

    monkeypatch.setitem(sim._BACKENDS, "local", must_not_run)
    runner, path, artifacts = _divider(tmp_path, monkeypatch, host_default=host_default)
    runner.outputs = {"report.json": _runner_report(1000, _staged(1000))}
    sim.run_sim(str(path), artifacts_dir=artifacts)
    stale = _receipt(artifacts)["job_id"]
    launches = len(runner.argvs_matching("launch"))
    if edited:
        (tmp_path / "load.inc").write_text("R2 out 0 900\n")
        # A fresh job's runner reports the edited deck; the old job keeps its own.
        runner.outputs = {"report.json": _runner_report(900, _staged(900))}
        runner.outputs_by_job[stale] = {
            "report.json": _runner_report(1000, _staged(1000))
        }

    resumed = sim.run_sim(str(path), artifacts_dir=artifacts, resume=True)

    assert resumed["environment"]["backend"] == {
        "resolved": "batch",
        "source": "env" if host_default else "request",
        "requested": "batch",
    }
    assert (resumed["environment"]["remote"]["job_id"] == stale) is not edited
    assert len(runner.argvs_matching("launch")) == launches + int(edited)
    assert _vout(resumed) == pytest.approx(VOUT[900 if edited else 1000], abs=1e-5)
    assert resumed["status"] == ("fail" if edited else "pass")


# --------------------------------------------------------------------------- #
# Without a usable receipt, the runner's own report decides.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("edited", [False, True])
def test_receiptless_attach_leaves_the_edited_deck_to_the_runner_evidence(
    tmp_path, monkeypatch, edited
):
    """No receipt in the artifacts dir: the receipt rules let collection
    proceed, and the runner's own report refuses the edited deck; unchanged
    inputs -- here with a rewritten intermediate -- succeed."""
    runner, path, _ = _divider(tmp_path, monkeypatch, nested=True)
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    job_id = _submitted_job(runner, path, str(tmp_path / "submitted"))
    staged = _staged(1000)
    runner.outputs = {"report.json": _runner_report(1000, staged)}
    if edited:
        (tmp_path / "sub" / "load.inc").write_text("R2 out 0 900\n")

    if edited:
        with pytest.raises(SimError, match="include closure") as error:
            sim.run_sim(str(path), artifacts_dir=str(fresh), attach_job_id=job_id)
        assert error.value.code == MISMATCH
        assert _collections(runner) == 1
        assert not runner.argvs_matching("launch")
        return
    report = sim.run_sim(str(path), artifacts_dir=str(fresh), attach_job_id=job_id)

    assert report["status"] == "pass"
    assert _collections(runner) == 1
    assert report["environment"]["netlist_closure_scope"] == "staged"
    assert report["environment"]["netlist_sha256_scope"] == "client-at-collection"
    assert [
        e["sha256"] for e in report["environment"]["remote"]["runner_netlist_closure"]
    ] == staged
    # The client's own closure still describes the source files it scanned.
    assert [e["sha256"] for e in report["environment"]["netlist_closure"]] == _source(
        1000, nested=True
    )


@pytest.mark.parametrize("receipt", [False, True], ids=["receiptless", "receipt"])
def test_legacy_runner_closure_scope_follows_the_receipt(
    tmp_path, monkeypatch, receipt
):
    """A runner predating #2799 reports no closure: with nothing else to go
    on the closure is the client's scan alone, and a matching receipt is
    what still binds it to the submitted inputs."""
    runner, path, _ = _divider(tmp_path, monkeypatch)
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    job_id = _submitted_job(runner, path, str(tmp_path / "submitted"))
    if receipt:
        shutil.move(str(tmp_path / "submitted" / sb.BATCH_RECEIPT_FILENAME), fresh)
    runner.outputs = {"report.json": _runner_report(1000, _staged(1000), closure=False)}

    report = sim.run_sim(str(path), artifacts_dir=str(fresh), attach_job_id=job_id)

    assert report["status"] == "pass"
    remote = report["environment"]["remote"]
    assert remote["runner_netlist_closure"] is None
    if receipt:
        assert report["environment"]["netlist_closure_scope"] == "staged"
        assert remote["netlist_closure_verified_by"] == "receipt"
    else:
        assert report["environment"]["netlist_closure_scope"] == "client-at-collection"
        assert "netlist_closure_verified_by" not in remote


def _legacy_receipt(written: dict, kind: str):
    if kind == "legacy":
        return {
            "job_id": written["job_id"],
            "request_sha256": written["request_sha256"],
        }
    if kind == "other job":
        return {**written, "job_id": "klt-sim-other"}
    if kind == "unreadable":
        return "{not json"
    return None  # missing


@pytest.mark.parametrize("kind", ["legacy", "other job", "unreadable", "missing"])
@pytest.mark.parametrize("worker_ohms", [900, 1000])
def test_unverified_receipts_leave_the_decision_to_the_runner_evidence(
    tmp_path, monkeypatch, kind, worker_ohms
):
    """A legacy, foreign, unreadable or missing receipt verifies nothing; the
    runner's evidence then decides between the staged inputs and a refusal."""
    runner, path, artifacts = _divider(tmp_path, monkeypatch)
    job_id = _submitted_job(runner, path, artifacts)
    receipt_path = Path(artifacts) / sb.BATCH_RECEIPT_FILENAME
    replacement = _legacy_receipt(_receipt(artifacts), kind)
    if replacement is None:
        receipt_path.unlink()
    else:
        receipt_path.write_text(json.dumps(replacement))
    (tmp_path / "load.inc").write_text("R2 out 0 900\n")
    runner.outputs = {"report.json": _runner_report(worker_ohms, _staged(worker_ohms))}

    if worker_ohms == 1000:
        # The job ran the 1 kOhm load; only the client's scan says 900 Ohm.
        with pytest.raises(SimError) as error:
            sim.run_sim(str(path), artifacts_dir=artifacts, attach_job_id=job_id)
        assert error.value.code == MISMATCH
        assert _collections(runner) == 1
    else:
        report = sim.run_sim(str(path), artifacts_dir=artifacts, attach_job_id=job_id)
        assert report["status"] == "fail"
        assert not runner.argvs_matching("launch")


# --------------------------------------------------------------------------- #
# The receipt rules themselves.
# --------------------------------------------------------------------------- #


def test_receipt_empty_closure_key_is_evidence_and_a_missing_field_is_not(
    tmp_path, monkeypatch
):
    """A deck without includes records ``[]``: an include added since is a
    mismatch, while a pre-#8400 receipt's absent field verifies nothing."""
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": _sim_report()}
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _write_body(tmp_path)
    kwargs = _receipt_job_kwargs(
        tmp_path,
        runner,
        request={"netlist": "body.spice"},
        batch_netlist=BatchNetlist.capture({}, str(tmp_path / "body.spice")),
    )
    sb._run_batch_job(**kwargs)
    artifacts = kwargs["artifacts_dir"]
    request = {"netlist": "body.spice"}
    receipt_path = Path(artifacts) / sb.BATCH_RECEIPT_FILENAME
    with_include = [{"sha256": "0" * 64}]
    units = sim_batch_receipt.units_digest(_corner_points(1))

    deck_sha = _receipt(artifacts)["netlist_sha256"]

    def resumable(closure):
        """``(job_id, closure_verified, reuse_blocker)`` of the job ``--resume``
        selects, or ``None`` when it selects none."""
        job = sim_batch_receipt.resumable_job(
            artifacts,
            request,
            1,
            True,
            deck_sha,
            units_sha256=units,
            netlist_closure=closure,
        )
        if job is None:
            return None
        return job.job_id, job.closure_verified, job.reuse_blocker

    assert _receipt(artifacts)["netlist_closure"] == []
    assert check_attach_receipt(
        artifacts, "job-1", request, deck_sha, []
    ).closure_verified
    assert resumable([]) == ("job-1", True, None)
    with pytest.raises(SimError) as error:
        check_attach_receipt(artifacts, "job-1", request, deck_sha, with_include)
    assert error.value.code == REFUSED
    assert resumable(with_include) is None

    legacy = _receipt(artifacts)
    del legacy["netlist_closure"]
    receipt_path.write_text(json.dumps(legacy))
    assert (
        check_attach_receipt(
            artifacts, "job-1", request, deck_sha, with_include
        ).closure_verified
        is False
    )
    assert resumable(with_include) == ("job-1", False, None)
