"""One paid job stays one paid job whichever ``--resume`` rules meet.

A launch with an unknown outcome (issues #10567 and #10665), a job that cannot
be looked up (#10605), a library only the worker reads (#10632) and a raised
host count (#10663) each have tests of their own. Here a resume that raises the
host count meets the others, against a fleet that counts paid launches. No
cloud call is made.
"""

from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import pytest

from helpers.batch_launch_fakes import PaidFleet
from helpers.subprocess_fakes import fake_completed, uploaded_request_of
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from test_sim_batch import (
    _batch_request,
    _install_fake_batch_transport,
    _sim_report,
    _write_body,
    _write_request,
)

THROTTLED = fake_completed("", returncode=254, stderr="SlowDown: reduce your rate")
TIMED_OUT = subprocess.TimeoutExpired(["launch"], 600)
RESUMES = pytest.mark.parametrize("hosts", [None, 2], ids=["one-job", "two-hosts"])


@pytest.fixture
def grid(tmp_path, monkeypatch):
    """Four units, one artifacts directory and a fleet that counts launches."""
    fleet = PaidFleet("unused")
    inner = _install_fake_batch_transport(monkeypatch, runner=fleet)
    lookups: list[object] = []
    ids: list[str] = []

    def transport(argv, timeout_s):
        captured = uploaded_request_of(argv)
        if captured is not None:
            document, job_id = captured
            points = sim._corner_points_from_wire(
                document.get("_explicit_points") or []
            )
            units = tuple(point.corner_id for point in points) or tuple(ids)
            fleet.outputs_by_job[job_id] = {
                "report.json": _sim_report(corner_ids=units)
            }
        if "head-object" in argv and lookups:
            return lookups.pop(0)
        return inner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", transport)
    _write_body(tmp_path)
    request = _batch_request(
        tmp_path,
        corners={"supply_v": {"vdd": [1.8]}, "temperature_c": [-40, 0, 27, 125]},
    )
    ids += [point.corner_id for point in sim.expand_corners(request["corners"], [])]
    path = str(_write_request(tmp_path, request))
    out = tmp_path / "out"

    def run(*, resume=False, hosts=None):
        extra = {} if hosts is None else {"hosts": hosts}
        return sim.run_sim(path, artifacts_dir=str(out), resume=resume, **extra)

    return SimpleNamespace(
        fleet=fleet, run=run, out=out, lookups=lookups, ids=ids, body=tmp_path
    )


def _collected(grid, report) -> None:
    assert [corner["corner_id"] for corner in report["corners"]] == grid.ids
    assert {corner["status"] for corner in report["corners"]} == {"pass"}
    assert len(grid.fleet.paid) == 1
    assert grid.fleet.submitted == set(grid.fleet.paid)
    assert not (grid.out / sb.BATCH_SHARDS_FILENAME).exists()


@RESUMES
@pytest.mark.parametrize("paid", [True, False], ids=["paid", "never-launched"])
def test_a_job_cut_off_in_its_launch_is_the_only_one_paid_for(grid, hosts, paid):
    cut = KeyboardInterrupt()
    grid.fleet.launch_outcomes = [("paid", cut) if paid else cut]
    with pytest.raises((KeyboardInterrupt, sim.SimError)):
        grid.run()
    receipt = json.loads((grid.out / sb.BATCH_RECEIPT_FILENAME).read_text())
    assert receipt["state"] == "launching"

    report = grid.run(resume=True, hosts=hosts)

    _collected(grid, report)
    assert grid.fleet.paid == [receipt["job_id"]]


@RESUMES
def test_a_launch_that_timed_out_unconfirmed_is_collected_by_a_resume(grid, hosts):
    grid.fleet.launch_outcomes = [("paid", TIMED_OUT)]
    grid.fleet.status_reads = [THROTTLED]
    grid.fleet.inventory_readable = False
    with pytest.raises(sim.SimError) as unknown:
        grid.run()
    assert unknown.value.code == "batch_launch_unknown"
    grid.fleet.inventory_readable = True

    _collected(grid, grid.run(resume=True, hosts=hosts))


@RESUMES
def test_a_failed_lookup_of_the_recorded_job_launches_nothing(grid, hosts):
    grid.fleet.launch_outcomes = [("paid", KeyboardInterrupt())]
    with pytest.raises((KeyboardInterrupt, sim.SimError)):
        grid.run()
    grid.lookups[:] = [THROTTLED]
    with pytest.raises(sim.SimError) as refused:
        grid.run(resume=True, hosts=hosts)
    assert refused.value.code == "batch_job_lookup_failed"
    assert grid.fleet.paid[0] in str(refused.value)
    assert len(grid.fleet.paid) == 1

    _collected(grid, grid.run(resume=True, hosts=hosts))


@RESUMES
def test_a_worker_read_library_refuses_a_receipt_still_in_launching(
    grid, hosts, monkeypatch
):
    root = grid.body / "worker-pdk"  # not on this host
    monkeypatch.setenv("PDK_ROOT", str(root))
    deck = grid.body / "body.spice"
    deck.write_text(f'{deck.read_text()}.lib "{root}/x.lib" tt\n')
    grid.fleet.launch_outcomes = [("paid", KeyboardInterrupt())]
    with pytest.raises((KeyboardInterrupt, sim.SimError)):
        grid.run()

    with pytest.raises(sim.SimError) as refused:
        grid.run(resume=True, hosts=hosts)

    assert refused.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert f"--attach {grid.fleet.paid[0]}" in str(refused.value)
    assert len(grid.fleet.paid) == 1
