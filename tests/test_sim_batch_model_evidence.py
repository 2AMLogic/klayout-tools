"""Collect batch model evidence from legacy and current runner reports."""

import json

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch_corner_recovery as recovery
from klayout_tools.sim_batch_model_evidence import collected_model_evidence
from test_sim import _isolate_pdk_search
from test_sim_batch import _identity, _pin_client_version, _sim_report, _write_request
from test_sim_batch_attach_runner_gate import JOB_ID, _corner_world
from test_sim_batch_corner_recovery import setup_job
from test_sim_batch_model_closure import _MODELS, _install

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

_BUNDLE = {"name": "tt", "sections": ["mos", "res"]}
_SECTIONS = "process_sections"
_DIGESTS = "process_section_lib_sha256"
_CODE = "batch_process_sections_unconfirmed"


def _world(tmp_path, monkeypatch, temperatures):
    client, _ = _install(tmp_path, "client")
    _isolate_pdk_search(monkeypatch, [client])
    _pin_client_version(monkeypatch, "0.10.17")
    return _corner_world(
        tmp_path,
        monkeypatch,
        runner="0.10.9",
        models=_MODELS,
        corners={"process": [_BUNDLE], "temperature_c": temperatures},
    )


def _warnings(report):
    return [d for d in report.get("diagnostics", []) if d["code"] == _CODE]


@pytest.mark.parametrize("attach", [False, True], ids=["submit", "attach"])
def test_matching_legacy_runner_omits_bundle_evidence(tmp_path, monkeypatch, attach):
    _, path = _world(tmp_path, monkeypatch, [27])
    report = sim.run_sim(str(path), attach_job_id=JOB_ID if attach else None)

    (corner,) = report["corners"]
    assert corner["status"] == "pass"
    assert (
        "process_sections" not in corner and "process_section_lib_sha256" not in corner
    )
    remote = report["environment"]["remote"]
    assert remote["runner_compatibility"] == "match"
    assert remote["runner_model_library_closure"] is None
    assert remote["runner_model_library_closure_status"] == "unreported"
    (warning,) = _warnings(report)
    assert warning["severity"] == "warning"
    assert warning["jobs"] == [
        {
            "job_id": remote["job_id"],
            "runner_klt_version": "0.10.9",
            "missing_fields": [_SECTIONS, _DIGESTS],
        }
    ]


def test_current_runner_explicit_unknown_closure_is_quiet(tmp_path, monkeypatch):
    transport, path = _world(tmp_path, monkeypatch, [27])
    inner = json.loads(_sim_report(model_library_closure=None))
    # Worker observations stay authoritative even when they differ from this host.
    inner["corners"][0].update(
        process_sections=["runner_mos", "res"],
        process_section_lib_sha256=["a" * 64] * 2,
    )
    transport.outputs = {
        "report.json": json.dumps(inner),
        "runner_identity.json": _identity("0.10.17"),
    }
    report = sim.run_sim(str(path))
    assert _warnings(report) == []
    (corner,) = report["corners"]
    assert corner["process_sections"] == ["runner_mos", "res"]
    assert corner["process_section_lib_sha256"] == ["a" * 64] * 2
    remote = report["environment"]["remote"]
    assert remote["runner_model_library_closure"] is None
    assert remote["runner_model_library_closure_status"] == "unconfirmed"


@pytest.mark.parametrize(
    "runner_version, sections",
    [
        pytest.param("0.10.14", {}, id="legacy"),
        pytest.param(
            "0.10.17",
            {_SECTIONS: ["mos", "res"], _DIGESTS: ["a" * 64] * 2},
            id="current",
        ),
    ],
)
def test_timeout_attach_checks_recovered_bundle_evidence(
    tmp_path, monkeypatch, runner_version, sections
):
    client, _ = _install(tmp_path, "client")
    _isolate_pdk_search(monkeypatch, [client])
    _pin_client_version(monkeypatch, "0.10.17")
    fleet, path = setup_job(tmp_path, monkeypatch, temps=(27, 28), backend="local")
    request = json.loads(path.read_bytes())
    request["corners"]["process"] = [_BUNDLE]
    request["models"] = _MODELS
    _write_request(tmp_path, request)
    fleet.interrupt_at = 28
    publish = recovery.publish

    def publish_with_runner_evidence(identity, point, result, *args):
        result = {
            key: value
            for key, value in result.items()
            if key not in (_SECTIONS, _DIGESTS)
        }
        publish(identity, point, {**result, **sections}, *args)

    monkeypatch.setattr(recovery, "publish", publish_with_runner_evidence)
    job = sim.run_sim(str(path), submit_only=True)["job_id"]
    outputs = fleet.root / job / "outputs"
    (outputs / "report.json").unlink()
    (outputs / "runner_identity.json").write_text(_identity(runner_version))

    report = sim.run_sim(str(path), attach_job_id=job)

    finished, unrun = report["corners"]
    assert finished["status"] == "pass"
    assert unrun["diagnostics"][0]["code"] == "batch_job_timeout"
    assert {
        key: finished[key] for key in (_SECTIONS, _DIGESTS) if key in finished
    } == sections
    remote = report["environment"]["remote"]
    assert remote["state"] == "timeout"
    assert remote["recovered_corners"] == 1
    assert remote["runner_compatibility"] == "match"
    if sections:
        assert _warnings(report) == []
    else:
        (warning,) = _warnings(report)
        assert warning["jobs"] == [
            {
                "job_id": job,
                "runner_klt_version": runner_version,
                "missing_fields": [_SECTIONS, _DIGESTS],
            }
        ]
    assert remote["runner_model_library_closure"] is None
    assert remote["runner_model_library_closure_status"] == "unreported"


def test_shard_map_attach_combines_only_affected_jobs(tmp_path, monkeypatch):
    runner, path = _world(tmp_path, monkeypatch, [10, 20, 30])
    submitted = sim.run_sim(str(path), hosts=3, submit_only=True)
    for i, shard in enumerate(submitted["shards"]):
        inner = json.loads(
            _sim_report([f"tt/novdd/{10 * (i + 1)}C"], model_library_closure=None)
        )
        corner = inner["corners"][0]
        if i != 0:
            corner["process_sections"] = _BUNDLE["sections"]
        if i != 1:
            corner["process_section_lib_sha256"] = ["a" * 64] * 2
        runner.outputs_by_job[shard["job_id"]] = {
            "report.json": json.dumps(inner),
            "runner_identity.json": _identity([None, "0.10.9", "0.10.17"][i]),
        }
    report = sim.run_sim(str(path), attach_job_id=submitted["manifest_path"])
    (warning,) = _warnings(report)
    assert warning["jobs"] == [
        {
            "job_id": submitted["shards"][0]["job_id"],
            "runner_klt_version": None,
            "missing_fields": [_SECTIONS],
        },
        {
            "job_id": submitted["shards"][1]["job_id"],
            "runner_klt_version": "0.10.9",
            "missing_fields": [_DIGESTS],
        },
    ]


def test_ordinary_and_skipped_corners_do_not_require_bundle_fields():
    points = sim.expand_corners({"process": ["ff", _BUNDLE]}, [])
    inner = json.loads(
        _sim_report([p.corner_id for p in points], model_library_closure=[])
    )
    inner["corners"][1]["diagnostics"] = [{"code": "budget_exceeded"}]
    assert collected_model_evidence(inner, points, inner["corners"]) == {
        "runner_model_library_closure": [],
        "runner_model_library_closure_status": "observed",
    }
