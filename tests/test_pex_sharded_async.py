"""`klt pex --submit-only/--attach --hosts N` (issue #5292): every leg is
sharded on submit and every leg's shard map is collected on attach. A leg
that fails, loses shards or leaves units unrun keeps every map for the next
attach (#10804) and is listed in ``unfinished[]`` when its work can still be
collected (#10811); one with only ordinary simulation errors does neither
(#10812). The withheld-results case lives in `test_pex_attach_pdk_stamp.py`."""

# ruff: noqa: F401, F811
from __future__ import annotations

import json
import os

import pytest

from helpers.subprocess_fakes import fake_completed, uploaded_request_of
from klayout_tools import pex as pex_module
from klayout_tools import sim_batch as sb
from klayout_tools.pex import run_pex
from test_pex import (
    _async_inputs,
    _fake_async_sim,
    _measurement,
    _two_corner_schematic_report,
    resistor_layout,
)
from test_sim_batch import (
    FAKE_BUCKET,
    _FakeRunner,
    _install_fake_batch_transport,
    _provision_script,
    _sim_report,
    _status,
)


def test_run_pex_hosts_shards_every_leg_on_submit_and_attach(
    tmp_path,
    resistor_layout,
    monkeypatch,
):
    calls: list = []
    _fake_async_sim(monkeypatch, calls, sharded=True)
    request = _async_inputs(tmp_path)
    outdir = tmp_path / "art"
    common = dict(artifacts_dir=str(outdir), backend="batch", hosts=3)

    submitted = run_pex(
        resistor_layout, [request], "sky130", submit_only=True, **common
    )
    assert submitted["status"] == "submitted"
    assert len(calls) == 2
    assert all(call["hosts"] == 3 and call["submit_only"] for call in calls)
    manifest = json.loads((outdir / "pex-submit.json").read_text())
    assert [
        (leg["side"], leg["sharded"], leg["attach"]) for leg in manifest["legs"]
    ] == [
        ("schematic", True, "/shards/schematic/batch-shards.json"),
        ("extracted", True, "/shards/extracted/batch-shards.json"),
    ]

    calls.clear()
    attached = run_pex(
        resistor_layout,
        [request],
        "sky130",
        attach=submitted["manifest_path"],
        **common,
    )
    # One run_sim per leg, each pointed at that leg's own shard map; `hosts`
    # is forwarded on attach too (run_sim ignores it when attaching).
    assert [call["attach_job_id"] for call in calls] == [
        "/shards/schematic/batch-shards.json",
        "/shards/extracted/batch-shards.json",
    ]
    assert all(call["hosts"] == 3 for call in calls)
    assert "delta" in attached


def test_run_pex_attach_ignores_wait_for_capacity(
    tmp_path,
    resistor_layout,
    monkeypatch,
):
    """Issue #5683: the submit command re-run verbatim with --attach works."""
    calls: list = []
    _fake_async_sim(monkeypatch, calls, sharded=True)
    request = _async_inputs(tmp_path)
    common = dict(
        artifacts_dir=str(tmp_path / "art"), backend="batch", capacity_wait_s=600
    )
    submitted = run_pex(
        resistor_layout, [request], "sky130", submit_only=True, **common
    )
    assert all(call["capacity_wait_s"] == 600 for call in calls)

    calls.clear()
    attached = run_pex(
        resistor_layout,
        [request],
        "sky130",
        attach=submitted["manifest_path"],
        **common,
    )
    assert len(calls) == 2
    assert all("capacity_wait_s" not in call for call in calls)
    assert "delta" in attached

    # A bad value is still refused on the attach command.
    calls.clear()
    with pytest.raises(Exception, match="capacity_wait_s"):
        run_pex(
            resistor_layout,
            [request],
            "sky130",
            attach=submitted["manifest_path"],
            artifacts_dir=str(tmp_path / "art"),
            backend="batch",
            capacity_wait_s=-1,
        )
    assert calls == []


def _lost_shard_report(shard_map):
    """A collected leg with one shard gone, as ``klt sim --attach`` reports
    it (issue #5282): the corner the lost shard ran is an error carrying a
    ``lost_shard`` diagnostic, and ``environment.remote`` names the map."""
    report = _two_corner_schematic_report()
    report["corners"][1] = {
        "corner_id": "ss/1.620V/-40C",
        "measurements": [{**_measurement(None), "status": "error"}],
        "diagnostics": [
            {"severity": "error", "code": "lost_shard", "message": "lost_shard"}
        ],
    }
    report["environment"] = {
        "remote": {
            "resumable": True,
            "shard_map": shard_map,
            "unfinished_shards": [{"index": 1, "job_id": "job-1", "state": "gone"}],
        }
    }
    return report


def _engine_error_report():
    """A collected leg with one corner that ran and failed in the engine: an
    ordinary simulation error, neither an unrun unit nor a withheld result."""
    report = _two_corner_schematic_report()
    report["corners"][1] = {
        "corner_id": "ss/1.620V/-40C",
        "measurements": [{**_measurement(None), "status": "error"}],
        "diagnostics": [
            {"severity": "error", "code": "engine_aborted", "message": "aborted"}
        ],
    }
    return report


def _sharded_sim(monkeypatch, tmp_path, calls, fail):
    """A sharded ``run_sim`` for every leg, told apart by the side its
    ``artifacts_dir`` names. A submit writes a real ``batch-shards.json``
    under ``<tmp>/shards/<side>/`` (as the fleet run leaves it) and records
    its path; an attach collects through it. While ``fail["side"]`` names a
    side, that leg's attach raises a ``SimError``, returns a report with a
    lost shard or one with an ordinary engine error (``fail["outcome"]``).
    The map paths, by side."""
    import klayout_tools.pex as pex_module
    from klayout_tools.sim import SimError

    maps = {}

    def _fake_run_sim(request_path, **kwargs):
        side = os.path.basename(kwargs["artifacts_dir"])
        calls.append((side, kwargs))
        if kwargs.get("submit_only"):
            maps[side] = tmp_path / "shards" / side / "batch-shards.json"
            maps[side].parent.mkdir(parents=True)
            maps[side].write_text("{}")
            return {
                "status": "submitted",
                "sharded": True,
                "manifest_path": str(maps[side]),
                "unit_count": 2,
            }
        if side == fail.get("side"):
            if fail["outcome"] == "raises":
                raise SimError(f"{side} leg failed", code="batch_failed")
            if fail["outcome"] == "engine_error":
                return _engine_error_report()
            return _lost_shard_report(str(maps[side]))
        return _two_corner_schematic_report()

    monkeypatch.setattr(pex_module, "run_sim", _fake_run_sim)
    return maps


@pytest.mark.parametrize(
    ("device_only_leg", "side", "outcome"),
    [
        (False, "extracted", "raises"),
        (False, "extracted", "lost_shard"),
        (True, "device-only", "raises"),
        (True, "device-only", "lost_shard"),
        (True, "extracted", "raises"),
    ],
    ids=[
        "extracted-raises",
        "extracted-lost-shard",
        "device-only-raises",
        "device-only-lost-shard",
        "device-only-skipped",
    ],
)
def test_attach_keeps_every_shard_map_until_every_leg_collects_clean(
    tmp_path, resistor_layout, monkeypatch, device_only_leg, side, outcome
):
    """Issue #10804: an attach in which a leg raises, loses shards or is
    skipped (the device-only leg behind an extracted leg that raised) keeps
    *every* leg's ``batch-shards.json`` -- all or nothing, because a repeated
    ``--attach`` runs every leg again and cannot read a missing map -- though
    the report still records the failure (``backend_failure``) or names the
    failing leg's map as the way to continue (``unfinished[].shard_map``).
    With the failure gone, the next attach collects every leg and removes the
    maps."""
    calls: list = []
    fail = {"side": side, "outcome": outcome}
    maps = _sharded_sim(monkeypatch, tmp_path, calls, fail)
    request = _async_inputs(tmp_path)
    common = dict(
        artifacts_dir=str(tmp_path / "art"),
        backend="batch",
        hosts=3,
        device_only_leg=device_only_leg,
    )
    submitted = run_pex(
        resistor_layout, [request], "sky130", submit_only=True, **common
    )
    common["attach"] = submitted["manifest_path"]
    legs = list(maps)

    calls.clear()
    report = run_pex(resistor_layout, [request], "sky130", **common)

    assert [called for called, _ in calls] == legs[: legs.index(side) + 1]
    if side == "extracted":
        if outcome == "raises":
            assert (
                report["backend_failure"]["side"],
                report["backend_failure"]["code"],
            ) == ("extracted", "batch_failed")
        else:
            (leg,) = [entry for entry in report["unfinished"] if entry["side"] == side]
            assert (leg["resumable"], leg["shard_map"]) == (True, str(maps[side]))
    assert all(path.exists() for path in maps.values())

    fail["side"] = None
    calls.clear()
    report = run_pex(resistor_layout, [request], "sky130", **common)
    assert [called for called, _ in calls] == legs
    assert [kwargs["attach_job_id"] for _, kwargs in calls] == [
        str(maps[called]) for called in legs
    ]
    assert "delta" in report
    assert not any(path.exists() for path in maps.values())


def test_attach_removes_shard_maps_after_a_leg_with_ordinary_errors(
    tmp_path, resistor_layout, monkeypatch
):
    """A corner that ran and failed in the engine is a collected result, not
    a withheld one (#10812): the attach spent the maps, as a clean one does,
    while the report still carries the errors."""
    calls: list = []
    maps = _sharded_sim(
        monkeypatch,
        tmp_path,
        calls,
        fail={"side": "extracted", "outcome": "engine_error"},
    )
    request = _async_inputs(tmp_path)
    common = dict(artifacts_dir=str(tmp_path / "art"), backend="batch", hosts=3)
    submitted = run_pex(
        resistor_layout, [request], "sky130", submit_only=True, **common
    )
    common["attach"] = submitted["manifest_path"]

    calls.clear()
    report = run_pex(resistor_layout, [request], "sky130", **common)

    assert [called for called, _ in calls] == list(maps)
    assert report["status"] == "error"
    assert report["unfinished"] == []
    assert report["backend_failure"] is None
    assert not any(path.exists() for path in maps.values())


def _fleet_request(tmp_path, **batch):
    """``_async_inputs`` as a two-unit ``batch`` request on the fake fleet of
    ``test_sim_batch``, so the real ``run_sim`` shards each leg in two."""
    path = _async_inputs(tmp_path)
    with open(path, encoding="utf-8") as handle:
        document = json.load(handle)
    document["corners"] = {"temperature_c": [0, 1]}
    document["models"] = {"pdk": "sky130A"}
    document["batch"] = {
        "bucket": FAKE_BUCKET,
        "region": "us-east-1",
        "provision_script_path": str(_provision_script(tmp_path)),
        "poll_interval_s": 0.0,
        **batch,
    }
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(document, handle)
    return path


def _fake_fleet(monkeypatch, state_of, *, worker_environment=None):
    """The fake transport under the real ``run_sim``: each job's report covers
    its own shard's units, and ``status.json`` reports ``state_of[job id]``
    (``done`` for a job not named). ``worker_environment``, when given, is
    the ``worker_environment.json`` every job's worker leaves beside its
    report. The runner and the job ids, in the order they were uploaded."""
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    _install_fake_batch_transport(monkeypatch, runner=runner)
    job_ids: list[str] = []

    def _run(argv, timeout_s):
        captured = uploaded_request_of(argv)
        if captured is not None:
            document, job_id = captured
            job_ids.append(job_id)
            report = json.loads(
                _sim_report(
                    corner_ids=tuple(
                        f"default/novdd/{int(point['temperature_c'])}C"
                        for point in document["_explicit_points"]
                    )
                )
            )
            for corner in report["corners"]:
                corner["measurements"] = [_measurement(1.4)]
            runner.outputs_by_job[job_id] = {
                "report.json": json.dumps(report),
                **(
                    {"worker_environment.json": worker_environment}
                    if worker_environment is not None
                    else {}
                ),
            }
        for job_id, state in state_of.items():
            if any(argv_part.endswith(f"/{job_id}/status.json") for argv_part in argv):
                return fake_completed(_status(state))
        return runner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", _run)
    return runner, job_ids


@pytest.mark.parametrize(
    ("device_only_leg", "unfinished_job", "state", "batch", "code", "side"),
    [
        (
            False,
            2,
            "running",
            {"poll_timeout_s": 0.0},
            "batch_poll_timeout",
            "extracted",
        ),
        (
            False,
            2,
            "interrupted",
            {"interrupted_grace_s": 1e-9},
            "batch_job_interrupted",
            "extracted",
        ),
        (
            True,
            4,
            "running",
            {"poll_timeout_s": 0.0},
            "batch_poll_timeout",
            "device-only",
        ),
    ],
    ids=["extracted-poll-timeout", "extracted-interrupted", "device-only-poll-timeout"],
)
def test_attach_keeps_shard_maps_when_a_shard_is_still_unfinished(
    tmp_path,
    resistor_layout,
    monkeypatch,
    device_only_leg,
    unfinished_job,
    state,
    batch,
    code,
    side,
):
    """Issue #10804: a sharded leg whose shard is still running at the poll
    timeout, or stuck after a Spot interruption, does not raise and reports no
    lost shard -- the real ``run_sim`` returns error corners for it. Every map
    is kept, and the next attach collects without submitting again. Issue
    #10811: the leg is listed in ``unfinished[]`` with exactly the corners
    that job still holds."""
    state_of: dict[str, str] = {}
    runner, job_ids = _fake_fleet(monkeypatch, state_of)
    codes: list[str] = []
    coded: list[str] = []
    real_run_sim = pex_module.run_sim

    def _spy(*args, **kwargs):
        report = real_run_sim(*args, **kwargs)
        for corner in report.get("corners", []):
            for item in corner["diagnostics"]:
                codes.append(item["code"])
                coded.append(corner["corner_id"])
        return report

    monkeypatch.setattr(pex_module, "run_sim", _spy)
    request = _fleet_request(tmp_path, **batch)
    common = dict(
        artifacts_dir=str(tmp_path / "art"),
        backend="batch",
        hosts=2,
        device_only_leg=device_only_leg,
    )
    submitted = run_pex(
        resistor_layout, [request], "sky130", submit_only=True, **common
    )
    common["attach"] = submitted["manifest_path"]
    maps = [leg["attach"] for leg in submitted["legs"]]
    launches = len(runner.argvs_matching("launch", "--apply"))
    assert launches == len(job_ids) == 2 * len(maps)

    state_of[job_ids[unfinished_job]] = state
    report = run_pex(resistor_layout, [request], "sky130", **common)

    assert codes == [code]
    (leg,) = report["unfinished"]
    assert leg["side"] == side
    assert leg["corner_ids"] == coded
    assert (leg["resumable"], leg["shard_map"]) == (
        True,
        next(entry["attach"] for entry in submitted["legs"] if entry["side"] == side),
    )
    assert report["backend_failure"] is None
    assert all(os.path.exists(path) for path in maps)

    state_of.clear()
    report = run_pex(resistor_layout, [request], "sky130", **common)

    assert report["unfinished"] == []
    assert all(row["status"] != "error" for row in report["delta"])
    assert len(runner.argvs_matching("launch", "--apply")) == launches
    assert not any(os.path.exists(path) for path in maps)
