"""`klt pex` ``unfinished[]`` (issue #5282): sim legs that lost shards, and
legs whose batch job may still be running (issue #10811).

Split out of ``test_pex.py`` to keep that file under its size ceiling.
"""

# ruff: noqa: F811  (imported pytest fixture is used as a test argument)

from __future__ import annotations

import pytest

from klayout_tools.pex import run_pex
from klayout_tools.pex_sim_evidence import unfinished_legs
from test_pex import (
    _measurement,
    _two_corner_schematic_report,
    _write_request,
    _write_schematic_dut,
    _write_testbench,
    resistor_layout,  # noqa: F401  (pytest fixture)
)


@pytest.mark.parametrize(
    ("code", "shards", "stage"),
    [
        ("lost_shard", [{"index": 1, "job_id": "j2", "state": "pending"}], "collect"),
        ("batch_launch_credentials", [], "submit"),
        ("batch_poll_timeout", [], "execute"),
        ("batch_job_interrupted", [], "execute"),
    ],
)
def test_run_pex_reports_unfinished_shards_and_keeps_finished_corners(
    tmp_path, resistor_layout, monkeypatch, code, shards, stage
):
    """An unrun extracted corner stays resumable even without a remote job;
    one whose job may still be running (issue #10811) is listed the same way."""
    import klayout_tools.pex as pex_module

    unrun_corner = {
        "corner_id": "ss/1.620V/-40C",
        "status": "error",
        "measurements": [{**_measurement(None), "status": "error"}],
        "diagnostics": [{"severity": "error", "code": code, "message": code}],
    }
    partial = _two_corner_schematic_report()
    partial["corners"] = [
        {"corner_id": "tt/1.800V/27C", "measurements": [_measurement(1.4)]},
        unrun_corner,
    ]
    partial["environment"] = {
        "remote": {
            "resumable": True,
            "shard_map": "/tmp/art/batch-shards.json",
        }
    }
    if shards:
        partial["environment"]["remote"]["unfinished_shards"] = shards
    calls = {"n": 0}

    def _fake_run_sim(*_args, **_kwargs):
        calls["n"] += 1
        return _two_corner_schematic_report() if calls["n"] == 1 else partial

    monkeypatch.setattr(pex_module, "run_sim", _fake_run_sim)
    dut = _write_schematic_dut(tmp_path / "schematic_dut.spice")
    tb = _write_testbench(tmp_path / "testbench.spice", dut)
    request = _write_request(tmp_path / "request.json", tb)

    report = run_pex(resistor_layout, [str(request)], "sky130")

    by_corner = {row["corner_id"]: row for row in report["delta"]}
    assert by_corner["tt/1.800V/27C"]["extracted_value"] == 1.4
    assert by_corner["tt/1.800V/27C"]["status"] != "error"
    assert by_corner["ss/1.620V/-40C"]["status"] == "error"
    assert by_corner["ss/1.620V/-40C"]["error"]["stage"] == stage
    (leg,) = report["unfinished"]
    assert leg["side"] == "extracted"
    assert leg["corner_ids"] == ["ss/1.620V/-40C"]
    assert leg["unfinished_shards"] == shards
    assert leg["resumable"] is True
    assert leg["shard_map"] == "/tmp/art/batch-shards.json"


def test_run_pex_unfinished_is_empty_when_every_shard_finished(
    tmp_path, resistor_layout, monkeypatch
):
    import klayout_tools.pex as pex_module

    monkeypatch.setattr(
        pex_module, "run_sim", lambda *_a, **_k: _two_corner_schematic_report()
    )
    dut = _write_schematic_dut(tmp_path / "schematic_dut.spice")
    tb = _write_testbench(tmp_path / "testbench.spice", dut)
    request = _write_request(tmp_path / "request.json", tb)
    assert run_pex(resistor_layout, [str(request)], "sky130")["unfinished"] == []


def test_unfinished_legs_unit_cases():
    lost = {
        "corners": [
            {
                "corner_id": "c1",
                "diagnostics": [{"code": "lost_shard"}],
            },
            {"corner_id": "c2", "diagnostics": None},
        ],
        "environment": {"resumable": True, "shard_map": "m.json"},
    }
    assert unfinished_legs("tb", None, None) == []
    assert unfinished_legs("tb", {"corners": []}, {"corners": []}) == []
    (leg,) = unfinished_legs("tb", {"corners": []}, lost)
    assert leg == {
        "testbench": "tb",
        "side": "extracted",
        "corner_ids": ["c1"],
        "unfinished_shards": [],
        "resumable": True,
        "shard_map": "m.json",
    }
    (leg,) = unfinished_legs("tb", {"corners": []}, None, lost)
    assert (leg["testbench"], leg["side"], leg["corner_ids"]) == (
        "tb",
        "device-only",
        ["c1"],
    )


@pytest.mark.parametrize("code", ["batch_poll_timeout", "batch_job_interrupted"])
def test_unfinished_legs_list_a_leg_whose_job_may_still_be_running(code):
    """Issue #10811: the two codes select ``corner_ids`` like a lost shard
    does, on every side. A single-job leg carries no shard map, so the entry
    reads ``resumable: false`` / ``shard_map: null`` although the job, named
    in the side's evidence, can still be collected."""
    waiting = {
        "corners": [
            {"corner_id": "c1", "diagnostics": [{"code": code}]},
            {"corner_id": "c2", "diagnostics": [{"code": "engine_aborted"}]},
            {"corner_id": "c3", "diagnostics": None},
        ],
        "environment": {"remote": {"job_id": "job-1", "state": "running"}},
    }
    expected = {
        "testbench": "tb",
        "corner_ids": ["c1"],
        "unfinished_shards": [],
        "resumable": False,
        "shard_map": None,
    }
    assert unfinished_legs("tb", waiting, {"corners": []}) == [
        {**expected, "side": "schematic"}
    ]
    assert unfinished_legs("tb", {"corners": []}, waiting) == [
        {**expected, "side": "extracted"}
    ]
    assert unfinished_legs("tb", {"corners": []}, None, waiting) == [
        {**expected, "side": "device-only"}
    ]
    assert unfinished_legs("tb", None, None, None) == []


@pytest.mark.parametrize("code", ["batch_job_failed", "batch_job_timeout"])
def test_unfinished_legs_omit_a_leg_whose_job_is_terminal(code):
    """Issue #10811: a failed or timed-out job leaves nothing to collect, so
    its corners get no entry -- not even beside ``klt sim``'s own
    ``resumable`` flag, and on no side."""
    terminal = {
        "corners": [{"corner_id": "c1", "diagnostics": [{"code": code}]}],
        "environment": {"remote": {"resumable": True, "shard_map": "m.json"}},
    }
    assert unfinished_legs("tb", terminal, terminal, terminal) == []
    lost = {
        "corners": [
            {"corner_id": "c1", "diagnostics": [{"code": code}]},
            {"corner_id": "c2", "diagnostics": [{"code": "lost_shard"}]},
        ],
        "environment": {"remote": {"resumable": True, "shard_map": "m.json"}},
    }
    (leg,) = unfinished_legs("tb", lost, {"corners": []})
    assert leg["corner_ids"] == ["c2"]


def test_blocking_run_lists_a_single_job_leg_that_hit_the_poll_timeout(
    tmp_path, resistor_layout, monkeypatch
):
    """Issue #10811: an unsharded leg (one job) whose poll gave up is listed
    too, in a blocking run. `klt sim` records no shard map for it, so the
    entry reads ``resumable: false`` / ``shard_map: null``; the job id to
    collect with ``klt sim --attach`` is in the side's evidence."""
    from helpers.subprocess_fakes import fake_completed
    from klayout_tools import sim_batch as sb
    from test_pex_sharded_async import _fleet_request
    from test_sim_batch import (
        _FakeRunner,
        _install_fake_batch_transport,
        _status,
    )

    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    _install_fake_batch_transport(monkeypatch, runner=runner)
    inner = sb._run_subprocess

    def _running(argv, timeout_s):
        if any(part.endswith("/status.json") for part in argv):
            return fake_completed(_status("running"))
        return inner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", _running)
    request = _fleet_request(tmp_path, poll_timeout_s=0.0)
    report = run_pex(
        resistor_layout,
        [request],
        "sky130",
        artifacts_dir=str(tmp_path / "art"),
        backend="batch",
    )

    corners = ["default/novdd/0C", "default/novdd/1C"]
    assert [(leg["side"], leg["corner_ids"]) for leg in report["unfinished"]] == [
        ("schematic", corners),
        ("extracted", corners),
    ]
    (sides,) = [tb["sides"] for tb in report["testbenches"]]
    job_ids = {}
    for leg in report["unfinished"]:
        assert (leg["resumable"], leg["shard_map"]) == (False, None)
        remote = sides[leg["side"]]["environment"]["remote"]
        assert remote["state"] == "running"
        job_ids[leg["side"]] = remote["job_id"]
    assert len(set(job_ids.values())) == 2
    assert {row["error"]["code"] for row in report["delta"]} == {"batch_poll_timeout"}
    assert {row["error"]["remote"]["job_id"] for row in report["delta"]} == {
        job_ids["schematic"]
    }
    assert report["status"] == "error"
