"""A direct attach compares every per-unit field a corner report writes (#11633)."""

import json
import shutil

import pytest

from helpers.sim_reports import sim_report
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch_attach_scope as scope
from klayout_tools.sim_corner_point import CornerPoint
from klayout_tools.sim_corner_report import UNIT_FIELDS
from klayout_tools.sim_remote import _lost_shard_corner
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _status,
    _write_body,
    _write_request,
)

_needs_ngspice = pytest.mark.skipif(
    shutil.which("ngspice") is None, reason="ngspice required"
)

#: A non-empty value for each field that leaves the PVT triple unchanged.
_FIELDS = {
    "params": {"rload": 500},
    "nodeset": {"out": 0.5},
    "initial_conditions": {"out": 0.5},
    "analysis_args": "10n 5u",
    "options": {"reltol": 0.01},
    "supply_waveforms": ("vdd",),
}


def _point(**fields):
    return CornerPoint("tt", {"vdd": 1.8}, 27.0, **fields)


def _collects(row, point):
    with scope.direct_attach_scope(lambda points, environment: None):
        return scope.report_scope_problem("job-1", [row], [point]) is None


def test_fake_worker_requires_the_point_for_a_request_id():
    # A single-rail ID omits the rail name. The same ID could refer to avdd.
    point = CornerPoint(None, {"avdd": 1.8}, 16)
    with pytest.raises(ValueError, match="pass points="):
        sim_report([point.corner_id])
    (row,) = json.loads(sim_report(points=[point]))["corners"]
    assert (row["process"], row["supply_v"], row["temperature_c"]) == (
        None,
        {"avdd": 1.8},
        16,
    )


@pytest.mark.parametrize("label", ["exact", "respelled"])
@pytest.mark.parametrize("field", _FIELDS)
def test_attach_compares_each_unit_field(field, label):
    plain = _point()
    carrying = _point(**{field: _FIELDS[field]})

    def row(measured, requested):
        result = json.loads(sim_report(points=[measured]))["corners"][0]
        # One ID for both, so only the coordinates tell the rows apart.
        result["corner_id"] = requested.corner_id if label == "exact" else "worker-0"
        return result

    for requested, other in ((plain, carrying), (carrying, plain)):
        assert not _collects(row(other, requested), requested)
        assert _collects(row(requested, requested), requested)


@pytest.mark.parametrize("label", ["exact", "respelled"])
def test_attach_reads_the_row_of_a_unit_that_never_ran(label):
    point = _point(
        **_FIELDS,
        sample_index=0,
        mc_seed={
            "rndseed": 1,
            "process_seed": 2,
            "mismatch_seed": 3,
            "mismatch_scale": 0.5,
        },
        mc_injected=[{"instance": "r1", "param": "p", "scale": 1.0, "value": 1.1}],
    )
    row = _lost_shard_corner(point, [], "gone")
    if label == "respelled":
        row["corner_id"] = "worker-0"

    assert _collects(row, point)


def test_every_corner_point_field_is_accounted_for():
    """A new ``CornerPoint`` attribute must be classified here before a direct
    attach can ignore it."""
    compared = {
        "process",
        "supply_v",
        "temperature_c",
        "variant",
        "supply_waveforms",
        "sample_index",
        "mc_seed",
        "mc_injected",
        *UNIT_FIELDS,
    }
    checked_elsewhere = {
        # Against the submitted job, by sim_batch_attach_process.
        "process_sections",
        "process_section_libs",
        "process_section_libs_resolved",
        # Request-wide ``models.param_file``; never serialised.
        "param_file",
    }
    assert set(CornerPoint.__slots__) == compared | checked_elsewhere


@_needs_ngspice
@pytest.mark.parametrize(
    "hint",
    [
        {"options": {"nodeset": [{"match": {}, "values": {"out": 0.5}}]}},
        {"options": {"initial_conditions": [{"match": {}, "values": {"out": 0.5}}]}},
        {"analysis_overrides": [{"match": {"temperature_c": 27}, "args": "10n 2u"}]},
    ],
    ids=["nodeset", "initial_conditions", "analysis_args"],
)
def test_attach_tells_a_hinted_run_from_a_plain_one(tmp_path, monkeypatch, hint):
    _write_body(tmp_path)
    request = _batch_request(tmp_path, models={})

    def write(extra):
        return str(_write_request(tmp_path, {**request, **extra}))

    reports = [
        sim.run_sim(write(extra), backend="local", artifacts_dir=str(tmp_path / name))
        for extra, name in (({}, "plain"), (hint, "hinted"))
    ]
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    _install_fake_batch_transport(monkeypatch, runner=runner)

    for requested, extra in enumerate(({}, hint)):
        attach = {"attach_job_id": "job-1", "artifacts_dir": str(tmp_path / "fresh")}
        path = write(extra)
        runner.outputs = {"report.json": json.dumps(reports[1 - requested])}
        with pytest.raises(sim.SimError) as error:
            sim.run_sim(path, **attach)
        assert error.value.code == "batch_report_invalid"
        runner.outputs = {"report.json": json.dumps(reports[requested])}
        collected = sim.run_sim(path, **attach)
        assert collected["status"] == reports[requested]["status"]
    assert not runner.argvs_matching("launch")


@_needs_ngspice
def test_attach_reads_the_supply_waveform_rails_a_real_run_reports(tmp_path):
    (tmp_path / "body.spice").write_text(
        "Vdd vdd 0 PWL(0 0 10n 1.8)\nR1 vdd out 1k\nC1 out 0 1n\n"
    )
    corners = {"supply_v": {"vdd": [1.62]}, "supply_waveforms": ["vdd"]}
    path = _write_request(
        tmp_path, _batch_request(tmp_path, models={}, corners=corners)
    )
    row = sim.run_sim(str(path), backend="local")["corners"][0]
    [point] = sim.expand_corners(corners, [])

    assert row["status"] == "pass"
    assert _collects(row, point)
