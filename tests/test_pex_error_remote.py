"""``delta[].error.remote`` on an errored ``klt pex`` row names the jobs.

Issue #9142: an errored row used to embed its blamed leg's whole
``environment.remote`` -- for a sharded batch leg, the full ``fleet[]`` list
with every shard's ``worker_environment`` -- once per errored row. The row now
carries a job reference; the full record stays once per leg at
``testbenches[].sides.<side>.environment.remote``.

Also covers the leg's ``environment.staged_model_inputs`` (issue #10713).

Split out of ``test_pex.py`` to keep that file under its size ceiling.
"""

# ruff: noqa: F811  (imported pytest fixture is used as a test argument)

from __future__ import annotations

import json

import pytest

from klayout_tools import env_provenance, sim
from klayout_tools.pex import _build_delta_rows
from klayout_tools.pex_sim_evidence import (
    project_testbench_sides,
    schematic_probe_rows,
)
from test_pex import (
    _BATCH_FAILED,
    _errored_corner,
    _measurement,
    _run_pex_with_sim_reports,
    _side_report,
    _sim_report,
    resistor_layout,  # noqa: F401  (pytest fixture)
)

_CORNER = "tt/1.800V/27C"
_ABSENT = object()
_INSTANCE_ONLY_SHARD = {
    "provider": "aws-batch-fleet",
    "region": "us-east-1",
    "instance_type": "c7i.8xlarge",
    "instance_id": "i-0b",
    "spot": True,
    "estimated_hourly_cost_usd": 1.19,
    "ami_id": "ami-0123456789abcdef0",
    "pdk_snapshot": "s3://bucket/pdk/sky130.tar.gz",
    "attempts": 2,
}
_LARGE_WORKER_ENVIRONMENT = {
    f"staged_model_inputs.models/sky130/{i}.lib.spice": f"sha256:{i:064x}"
    for i in range(400)
}
_IMAGE_PATH_WORKER_ENVIRONMENT = {
    "pdk": {"root": "/opt/pdk/sky130A"},
    "simulator": {"selected_path": "/usr/bin/ngspice", "version_banner": "x"},
    "diagnostics": ["found /usr/bin/ngspice"],
}


def _shard(job_id, **extra):
    return {
        "provider": "aws-batch-fleet",
        "job_id": job_id,
        "instance_id": "i-0a",
        "runner_compatibility": {"status": "match", "runner_klt_version": "0.9.0"},
        **extra,
    }


def _passing_corner():
    return {"corner_id": _CORNER, "measurements": [_measurement(1.0)]}


def _errored_leg(remote=_ABSENT):
    """A leg that errored on one corner under ``remote``."""
    leg = _sim_report([_errored_corner(_CORNER, [_BATCH_FAILED])])
    if remote is not _ABSENT:
        leg["environment"] = {"remote": remote}
    return leg


def _rows(schematic, extracted, **kwargs):
    return _build_delta_rows(
        spec_row_prefix=None,
        schematic_report=schematic,
        extracted_report=extracted,
        **kwargs,
    )


def _expected_error(reference, **fields):
    expected = {
        "side": "extracted",
        "stage": "execute",
        "message": _BATCH_FAILED["message"],
        "code": "batch_job_failed",
    }
    if reference is not None:
        expected["remote"] = reference
    return {**expected, **fields}


@pytest.mark.parametrize(
    ("remote", "reference"),
    [
        pytest.param(
            _shard("job-7", region="us-east-1", exit_code=1),
            {"job_id": "job-7"},
            id="single-job",
        ),
        pytest.param(
            {"fleet": [_shard("job-a"), _shard("job-b"), _shard("job-c")]},
            {"job_ids": ["job-a", "job-b", "job-c"]},
            id="fleet-every-shard-has-an-id",
        ),
        pytest.param(
            {"fleet": [_shard("job-a"), None, _shard("job-c")]},
            {"job_ids": ["job-a", None, "job-c"]},
            id="fleet-null-middle-shard",
        ),
        pytest.param(
            {"fleet": [_shard("job-a"), _INSTANCE_ONLY_SHARD, _shard("job-c")]},
            {"job_ids": ["job-a", None, "job-c"]},
            id="fleet-middle-shard-without-id",
        ),
        pytest.param({"fleet": []}, None, id="empty-fleet"),
        pytest.param(
            {"fleet": [None, _INSTANCE_ONLY_SHARD]},
            None,
            id="fleet-instance-only",
        ),
        pytest.param(_INSTANCE_ONLY_SHARD, None, id="single-record-without-id"),
        pytest.param({"job_id": ""}, None, id="single-record-empty-id"),
        pytest.param({"job_id": None}, None, id="single-record-null-id"),
        pytest.param({"job_id": 42}, None, id="single-record-non-string-id"),
        pytest.param(None, None, id="remote-null"),
        pytest.param(_ABSENT, None, id="local-run"),
    ],
)
def test_delta_row_error_remote_is_a_job_reference(remote, reference):
    (row,) = _rows(_sim_report([_passing_corner()]), _errored_leg(remote))
    assert row["status"] == "error"
    assert row["error"] == _expected_error(reference)


def test_a_row_error_without_a_diagnostic_code_still_names_its_job():
    uncoded = {"severity": "error", "message": "engine exited 137"}
    extracted = _sim_report([_errored_corner(_CORNER, [uncoded])])
    extracted["environment"] = {"remote": {"fleet": [_shard("job-a")]}}
    (row,) = _rows(_sim_report([_passing_corner()]), extracted)
    assert row["error"] == {
        "side": "extracted",
        "stage": "unknown",
        "message": "engine exited 137",
        "remote": {"job_ids": ["job-a"]},
    }


@pytest.mark.parametrize("blamed", ["schematic", "extracted"])
def test_an_errored_row_names_its_blamed_legs_shards(blamed):
    job_ids = {"schematic": ["s-a", "s-b"], "extracted": ["e-a", "e-c"]}
    reports = {
        side: _sim_report(
            [
                _passing_corner()
                if side != blamed
                else _errored_corner(_CORNER, [_BATCH_FAILED])
            ]
        )
        for side in job_ids
    }
    for side, ids in job_ids.items():
        reports[side]["environment"] = {"remote": {"fleet": [_shard(i) for i in ids]}}
    (row,) = _rows(reports["schematic"], reports["extracted"])
    assert row["error"]["side"] == blamed
    assert row["error"]["remote"] == {"job_ids": job_ids[blamed]}


def test_device_only_leg_rows_carry_the_same_job_reference():
    device_only = _errored_leg({"job_id": "job-d"})
    (row,) = _rows(
        _sim_report([_passing_corner()]),
        _errored_leg({"fleet": [_shard("job-a")]}),
        device_only_report=device_only,
        device_only_leg=True,
    )
    assert row["error"]["remote"] == {"job_ids": ["job-a"]}
    assert row["device_only_status"] == "error"


@pytest.mark.parametrize(
    ("remote", "reference"),
    [
        (
            {"fleet": [_shard("job-a"), _shard("job-b")]},
            {"job_ids": ["job-a", "job-b"]},
        ),
        (_ABSENT, None),
    ],
)
def test_schematic_probe_rows_name_the_schematic_legs_shards(remote, reference):
    (row,) = schematic_probe_rows(
        ("vout",),
        _errored_leg(remote),
        None,
        testbench="tb",
        prefix=None,
        device_only_leg=False,
    )
    assert row["status"] == "error"
    assert row["error"] == _expected_error(reference, side="schematic")


_CORNERS = ("tt/1.800V/27C", "ss/1.620V/-40C", "ff/1.980V/125C")
_MEASUREMENTS = ("vout", "iout", "pwr")


def _every_corner_errored(remote):
    """Both legs of a grid whose extracted side failed every measurement."""

    def measured(corner, value, status):
        return {
            "corner_id": corner,
            "measurements": [
                {**_measurement(value, status), "name": name} for name in _MEASUREMENTS
            ],
        }

    schematic = _sim_report([measured(c, 1.0, "pass") for c in _CORNERS])
    extracted = _sim_report(
        [
            {**_errored_corner(c, [_BATCH_FAILED]), **measured(c, None, "error")}
            for c in _CORNERS
        ]
    )
    extracted["environment"] = {"remote": remote}
    return schematic, extracted


def _errored_rows_json(schematic, extracted):
    errored = [row for row in _rows(schematic, extracted) if row["status"] == "error"]
    assert len(errored) == len(_CORNERS) * len(_MEASUREMENTS)
    return json.dumps(errored, indent=2)


def test_errored_row_bytes_ignore_worker_metadata_and_the_leg_keeps_the_record():
    lean = {"fleet": [_shard("job-a"), None, _shard("job-c")]}
    bulky = {
        "fleet": [
            _shard("job-a", worker_environment=_LARGE_WORKER_ENVIRONMENT),
            None,
            _shard("job-c", worker_environment=_LARGE_WORKER_ENVIRONMENT),
        ]
    }
    lean_bytes = _errored_rows_json(*_every_corner_errored(lean))
    bulky_bytes = _errored_rows_json(*_every_corner_errored(bulky))
    assert lean_bytes == bulky_bytes
    reference = {"job_ids": ["job-a", None, "job-c"]}
    rows = json.loads(lean_bytes)
    assert [row["error"]["remote"] for row in rows] == [reference] * len(rows)
    for remote in (lean, bulky):
        sides = project_testbench_sides(*_every_corner_errored(remote))["sides"]
        assert sides["extracted"]["environment"]["remote"] == remote


def test_report_row_is_compact_while_the_leg_keeps_the_whole_record(
    tmp_path, resistor_layout, monkeypatch
):
    """The lint's worker-observation exemption is path-scoped to the leg, so
    every copy of ``worker_environment`` on a row was its own finding."""
    worker = {**_LARGE_WORKER_ENVIRONMENT, **_IMAGE_PATH_WORKER_ENVIRONMENT}
    remote = {
        "fleet": [
            _shard("job-a", worker_environment=worker),
            None,
            _shard("job-c", worker_environment=worker),
        ]
    }
    report = _run_pex_with_sim_reports(
        tmp_path,
        resistor_layout,
        monkeypatch,
        [
            _side_report([(_CORNER, 1.4, [])]),
            _side_report([(_CORNER, None, [_BATCH_FAILED])], remote=remote),
        ],
    )
    (row,) = report["delta"]
    assert row["status"] == "error"
    assert row["error"]["remote"] == {"job_ids": ["job-a", None, "job-c"]}
    side = report["testbenches"][0]["sides"]["extracted"]
    assert side["environment"]["remote"] == remote
    assert "worker_environment" not in json.dumps(report["delta"])
    assert env_provenance.find_absolute_path_fields(report["delta"]) == []


def _staged_environment(root, *, enabled=True):
    """What `klt sim` adds to a batch run's ``environment`` for a library that
    includes a file from a subdirectory, so staging has to rewrite it."""
    (root / "sub").mkdir(parents=True)
    (root / "sub" / "dep.spice").write_text(f"* {root.name}\n.param vth=0.4\n")
    (root / "models.lib").write_text(
        f'* {root.name}\n.lib tt\n.include "sub/dep.spice"\n.endl tt\n'
    )
    netlist = root / "tb.spice"
    netlist.write_text("R1 a 0 1k\n")
    return sim._preflight_staged_model_inputs(
        {
            "models": {"lib": "models.lib"},
            "corners": {"process": ["tt"]},
            "options": {"stage_model_inputs": enabled},
        },
        str(netlist),
        request_dir=str(root),
        backend="batch",
        enabled=enabled,
    )


def test_each_side_carries_its_own_staged_model_inputs(
    tmp_path, resistor_layout, monkeypatch
):
    """Issue #10713: ``remote.runner_model_inputs`` has only the digest of the
    rewritten library; ``source_sha256`` ties it back to the source file."""
    staged = {
        side: _staged_environment(tmp_path / side)["staged_model_inputs"]
        for side in ("schematic", "extracted")
    }
    assert staged["schematic"] != staged["extracted"]
    for entries in staged.values():
        (library,) = [e for e in entries if e["kind"] == "library"]
        assert library["rewritten"] is True
        assert library["source_sha256"] != library["sha256"]

    report = _run_pex_with_sim_reports(
        tmp_path,
        resistor_layout,
        monkeypatch,
        [
            _side_report(
                [(_CORNER, 1.0, [])],
                remote=_shard(f"job-{side}"),
                extra_env={"staged_model_inputs": staged[side]},
            )
            for side in ("schematic", "extracted")
        ],
    )

    sides = report["testbenches"][0]["sides"]
    for side, entries in staged.items():
        assert sides[side]["environment"]["staged_model_inputs"] == entries
    assert env_provenance.find_absolute_path_fields(sides) == []


def test_a_side_without_staging_has_no_staged_model_inputs_key(tmp_path):
    extra_env = _staged_environment(tmp_path / "off", enabled=False)
    unstaged = _side_report([(_CORNER, 1.0, [])], extra_env=extra_env)
    sides = project_testbench_sides(unstaged, unstaged)["sides"]
    for side in ("schematic", "extracted"):
        assert "staged_model_inputs" not in sides[side]["environment"]
