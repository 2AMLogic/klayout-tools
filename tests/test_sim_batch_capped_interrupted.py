"""A shard of a ``max_concurrent_jobs``-capped run that stays ``interrupted``
releases the member's slot after a grace far shorter than 1800 s, and the
shard map shows the interruption (issue #8518, a recurrence of #5010 on the
resume path); modelled on test_sim_batch_resume_interrupted.py."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta

import pytest

from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_reattach as reattach
from test_sim_batch import (
    FAKE_BUCKET,
    _launches,
    _provision_script,
    _shard_resume_fixture,
)

#: Short enough that a run whose grace never fires ends by poll budget, not
#: by the 1800 s default -- so a missing fix reads as the wrong code rather
#: than a hang.
POLL_TIMEOUT_S = 0.5
#: The shortened grace the tests patch in, well inside ``POLL_TIMEOUT_S``.
CAPPED_GRACE_S = 0.05


def _capped_fleet_fixture(tmp_path, monkeypatch, **batch):
    """``_shard_resume_fixture`` (4 units over 2 hosts, one fake job per
    shard) with ``batch`` knobs merged into the request, so a run can be
    capped; ``run(**overrides)`` forwards to ``_run_batch_fleet``."""
    runner, fleet, manifest_path = _shard_resume_fixture(tmp_path, monkeypatch)
    request = {
        "netlist": "body.spice",
        "batch": {
            "bucket": FAKE_BUCKET,
            "provision_script_path": str(_provision_script(tmp_path)),
            "poll_interval_s": 0.0,
            "poll_timeout_s": POLL_TIMEOUT_S,
            **batch,
        },
    }

    def run(**overrides):
        return fleet(request=request, **overrides)

    return runner, run, manifest_path


def _stick_first_polled_job(monkeypatch):
    """``_read_status`` reports ``interrupted`` for the first job it is ever
    asked about and the real status for every other one. Under
    ``max_concurrent_jobs=1`` that first job is shard 0's, the only one in
    flight until the client gives up on it. Returns the ``{"stuck": job_id,
    "active": bool}`` recorder -- clear ``active`` to let the stuck job read
    its real (``done``) status again."""
    real = sb._read_status
    seen = {"stuck": None, "active": True}

    def fake(config, job_id, run):
        if not seen["active"]:
            return real(config, job_id, run)
        if seen["stuck"] is None:
            seen["stuck"] = job_id
        if job_id == seen["stuck"]:
            return {"state": "interrupted"}
        return real(config, job_id, run)

    monkeypatch.setattr(sb, "_read_status", fake)
    return seen


def _spy_poll_graces(monkeypatch):
    """Record ``(job_id, interrupted_grace_s)`` of every poll loop rather
    than timing the call: wall clock also counts fixture I/O (issue #6321)."""
    graces: list[tuple[str, float]] = []
    real_poll = sb._poll_status_interruptibly

    def spy(config, job_id, **kwargs):
        graces.append((job_id, config.interrupted_grace_s))
        return real_poll(config, job_id, **kwargs)

    monkeypatch.setattr(sb, "_poll_status_interruptibly", spy)
    return graces


def _codes(corners):
    return {d["code"] for c in corners for d in c.get("diagnostics") or []}


def _entries(manifest_path):
    return {
        entry["index"]: entry
        for entry in json.loads(manifest_path.read_text())["shards"]
    }


def _is_iso_utc(stamp):
    parsed = None if stamp is None else datetime.fromisoformat(stamp)
    return parsed is not None and parsed.utcoffset() == timedelta(0)


def _config(**fields):
    """A ``BatchConfig`` with the fields ``test_sim_batch._config`` sets,
    without touching the disk."""
    return sb.BatchConfig(
        provision_script="/nonexistent/batch-fleet-provision.sh",
        bucket=FAKE_BUCKET,
        jobs_prefix="jobs",
        profile=sb.DEFAULT_BATCH_PROFILE,
        region="us-east-1",
        poll_interval_s=0.0,
        poll_timeout_s=60.0,
        **fields,
    )


@pytest.mark.parametrize(
    ("capped", "batch", "attach_only", "expected"),
    [
        (1, {}, False, 300.0),
        (1, {"interrupted_grace_s": 7}, False, 900.0),
        (1, {"interrupted_grace_s": 0}, False, 900.0),
        (1, {}, True, 900.0),
        (None, {}, False, 900.0),
    ],
    ids=[
        "capped-default",
        "explicit-value",
        "explicit-zero",
        "attach-only",
        "uncapped",
    ],
)
def test_capped_config_lowers_only_the_default(capped, batch, attach_only, expected):
    """The decision table behind issue #8518, checked on the config itself:
    only a capped, dispatching run whose request left the key unset gets
    ``_CAPPED_INTERRUPTED_GRACE_S``; otherwise the resolved value -- whatever
    the request made it, here 900 -- is preserved, field for field."""
    request = {"netlist": "body.spice", "batch": batch}
    base = _config(max_concurrent_jobs=capped, interrupted_grace_s=900.0)

    out = reattach._capped_config(base, request, attach_only)

    assert out.interrupted_grace_s == expected
    assert replace(out, interrupted_grace_s=900.0) == base


# --------------------------------------------------------------------------- #
# The capped default
# --------------------------------------------------------------------------- #


def test_capped_run_gives_up_on_an_interrupted_shard_and_starts_the_next(
    tmp_path, monkeypatch, capsys
):
    """Issue #8518: with ``max_concurrent_jobs=1``, a shard whose job stays
    ``interrupted`` is reported after the short capped grace -- not 1800 s --
    and the member's only slot goes to its next outstanding shard in the same
    session. The abandoned shard keeps the ``batch_job_interrupted``
    diagnostic and its recovery message."""
    monkeypatch.setattr(reattach, "_CAPPED_INTERRUPTED_GRACE_S", CAPPED_GRACE_S)
    runner, run, manifest_path = _capped_fleet_fixture(
        tmp_path, monkeypatch, max_concurrent_jobs=1
    )
    seen = _stick_first_polled_job(monkeypatch)
    graces = _spy_poll_graces(monkeypatch)

    corners, _, environment = run()

    stuck = seen["stuck"]
    assert stuck is not None
    entries = _entries(manifest_path)
    jobs = [entry["job_id"] for entry in entries.values()]
    assert stuck in jobs and len(jobs) == 2
    # Both shards ran a job of their own: the second only once the first
    # released the slot, so the cap held and nothing was left undispatched.
    assert {argv[3] for argv in _launches(runner)} == set(jobs)
    assert {e["job_id"] for e in environment["fleet"]} == set(jobs)
    assert environment["max_concurrent_jobs"] == 1
    # Every shard's poll carried the capped grace, not the 1800 s default.
    assert len(graces) == 2
    assert dict(graces) == {job: CAPPED_GRACE_S for job in jobs}
    # The abandoned shard's units: the existing diagnostic, with the
    # recovery command in its message; the next shard's units collected.
    stuck_entry = next(e for e in entries.values() if e["job_id"] == stuck)
    stuck_units = set(stuck_entry["units"])
    abandoned = [c for c in corners if c["corner_id"] in stuck_units]
    collected = [c for c in corners if c["corner_id"] not in stuck_units]
    assert len(abandoned) == 2 and len(collected) == 2
    assert {d["code"] for c in abandoned for d in c["diagnostics"]} == {
        "batch_job_interrupted"
    }
    assert all("--resume" in d["message"] for c in abandoned for d in c["diagnostics"])
    assert not any(c.get("diagnostics") for c in collected)
    assert f"batch job {stuck}: interrupted" in capsys.readouterr().err


def test_capped_run_stamps_interrupted_at_without_advancing_state(
    tmp_path, monkeypatch
):
    """Issue #8518: the shard map shows the stall -- ``interrupted_at`` on the
    entry observed ``interrupted`` -- while ``state`` keeps its launch
    lifecycle (``launched`` until outputs collect) and ``job_id`` is
    unchanged, so a later ``--resume`` harvests it by id as before."""
    monkeypatch.setattr(reattach, "_CAPPED_INTERRUPTED_GRACE_S", CAPPED_GRACE_S)
    _, run, manifest_path = _capped_fleet_fixture(
        tmp_path, monkeypatch, max_concurrent_jobs=1
    )
    seen = _stick_first_polled_job(monkeypatch)

    run()

    document = json.loads(manifest_path.read_text())
    assert document["schema_version"] == 1
    stuck = next(
        e for e in _entries(manifest_path).values() if e["job_id"] == seen["stuck"]
    )
    other = next(
        e for e in _entries(manifest_path).values() if e["job_id"] != seen["stuck"]
    )
    assert stuck["state"] == "launched"
    assert stuck["collected_at"] is None
    assert _is_iso_utc(stuck["interrupted_at"])
    assert other["state"] == "collected"
    assert other["interrupted_at"] is None


@pytest.mark.parametrize("explicit", [7.0, 0], ids=["a-value", "zero-disables"])
def test_capped_run_keeps_an_explicit_interrupted_grace(
    tmp_path, monkeypatch, explicit
):
    """Issue #8518: only the *default* is lowered. A request that sets
    ``batch.interrupted_grace_s`` -- including ``0``, which disables the
    fail-fast -- keeps exactly that value, so the poll budget is what ends
    the wait and the units read ``batch_poll_timeout``, not
    ``batch_job_interrupted``."""
    monkeypatch.setattr(reattach, "_CAPPED_INTERRUPTED_GRACE_S", CAPPED_GRACE_S)
    _, run, _ = _capped_fleet_fixture(
        tmp_path, monkeypatch, max_concurrent_jobs=1, interrupted_grace_s=explicit
    )
    _stick_first_polled_job(monkeypatch)
    graces = _spy_poll_graces(monkeypatch)

    corners, _, _ = run()

    assert len(graces) == 2
    assert {grace for _, grace in graces} == {float(explicit)}
    assert _codes(corners) == {"batch_poll_timeout"}


def test_uncapped_sharded_run_keeps_the_default_grace(tmp_path, monkeypatch):
    """Issue #8518: the 1800 s default was sized for a job with nothing else
    waiting on it; a sharded run with no ``max_concurrent_jobs`` is unchanged."""
    monkeypatch.setattr(reattach, "_CAPPED_INTERRUPTED_GRACE_S", CAPPED_GRACE_S)
    _, run, _ = _capped_fleet_fixture(tmp_path, monkeypatch)
    _stick_first_polled_job(monkeypatch)
    graces = _spy_poll_graces(monkeypatch)

    corners, _, _ = run()

    assert len(graces) == 2
    assert {grace for _, grace in graces} == {sb.DEFAULT_INTERRUPTED_GRACE_S}
    assert _codes(corners) == {"batch_poll_timeout"}


def test_attach_only_keeps_the_request_grace(tmp_path, monkeypatch):
    """Issue #8518: ``--attach <batch-shards.json>`` dispatches nothing, so
    no shard waits on the slot -- the capped default does not apply to it,
    cap or no cap in the request."""
    monkeypatch.setattr(reattach, "_CAPPED_INTERRUPTED_GRACE_S", CAPPED_GRACE_S)
    _, run, _ = _capped_fleet_fixture(tmp_path, monkeypatch, max_concurrent_jobs=1)
    run()
    _stick_first_polled_job(monkeypatch)
    graces = _spy_poll_graces(monkeypatch)

    # How `--attach <batch-shards.json>` reaches the fleet: the retained map
    # is reopened, nothing is staged or recorded, every shard re-attached.
    corners, _, environment = run(resume=True, attach_only=True)

    assert len(graces) == 2
    assert {grace for _, grace in graces} == {sb.DEFAULT_INTERRUPTED_GRACE_S}
    assert _codes(corners) == {"batch_poll_timeout"}
    assert [e["resumed"] for e in environment["fleet"]] == [True, True]


def test_a_run_without_interruption_leaves_interrupted_at_null(tmp_path, monkeypatch):
    """The field is additive: every fresh entry carries it, ``null`` until
    the poller observes ``interrupted``."""
    _, run, manifest_path = _capped_fleet_fixture(
        tmp_path, monkeypatch, max_concurrent_jobs=1
    )

    run()

    entries = _entries(manifest_path)
    assert [entries[i]["state"] for i in entries] == ["collected", "collected"]
    assert [entries[i]["interrupted_at"] for i in entries] == [None, None]


# --------------------------------------------------------------------------- #
# Recovery: the abandoned shard is harvested by id on --resume
# --------------------------------------------------------------------------- #


def test_resume_harvests_the_abandoned_shard_by_its_kept_job_id(tmp_path, monkeypatch):
    """Issue #8518: the fleet's own relaunch of the abandoned job is what a
    later ``--resume`` collects -- by the ``job_id`` the shard map kept, with
    no second launch and the ``interrupted_at`` stamp preserved."""
    monkeypatch.setattr(reattach, "_CAPPED_INTERRUPTED_GRACE_S", CAPPED_GRACE_S)
    runner, run, manifest_path = _capped_fleet_fixture(
        tmp_path, monkeypatch, max_concurrent_jobs=1
    )
    seen = _stick_first_polled_job(monkeypatch)
    run()
    stuck = seen["stuck"]
    assert stuck is not None
    launches_before = len(_launches(runner))

    # The fleet's reconcile finished the job; the rerun reads it ``done``.
    seen["active"] = False

    corners, _, environment = run(resume=True)

    assert len(_launches(runner)) == launches_before
    assert [e["resumed"] for e in environment["fleet"]] == [True, True]
    assert not _codes(corners)
    entry = _entries(manifest_path)[0]
    assert entry["job_id"] == stuck
    assert entry["state"] == "collected"
    assert _is_iso_utc(entry["interrupted_at"])
