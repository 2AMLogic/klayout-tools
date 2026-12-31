"""Collect a worker's installed-PDK closure through the batch transport."""

import hashlib

import pytest

from helpers.subprocess_fakes import (
    _stub_subprocess_run,
    fake_completed,
    uploaded_request_of,
)
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_features import collected_report_env
from test_sim import _isolate_pdk_search, _make_pdk_store
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

_LIB = "libs.tech/ngspice/sky130.lib.spice"
_MODELS = {"pdk": "sky130A", "lib": _LIB}


def _install(tmp_path, name):
    store = _make_pdk_store(tmp_path, name, stamp="fixture revision")
    root = store / "sky130A" / _LIB
    root.write_text(".lib tt\n.lib devices.lib selected\n.endl\n")
    (root.parent / "devices.lib").write_text(".lib selected\n.inc leaf\n.endl\n")
    leaf = root.parent / "leaf"
    leaf.write_text(f"* installed on {name}\n")
    return store, hashlib.sha256(leaf.read_bytes()).hexdigest()


@pytest.mark.parametrize("hosts", [1, 2], ids=["one-job", "fleet"])
def test_installed_pdk_observed_on_each_worker(tmp_path, monkeypatch, hosts):
    _stub_subprocess_run(monkeypatch)
    client, client_digest = _install(tmp_path, "client")
    runner_envs = {}
    expected = {}
    for temp in [27, 85] if hosts == 2 else [27]:
        store, expected[temp] = _install(tmp_path, f"worker-{temp}")
        _isolate_pdk_search(monkeypatch, [store])
        _write_body(store)
        worker = _write_request(
            store,
            {
                "netlist": "body.spice",
                "analysis": {"kind": "tran", "args": "1n 1u"},
                "models": _MODELS,
                "corners": {"process": ["tt"], "temperature_c": [temp]},
                "options": {"threads_per_worker": 1},
            },
        )
        env = sim.run_sim(
            str(worker), backend="local-parallel", artifacts_dir=str(store / "out")
        )["environment"]
        runner_envs[temp] = {
            k: env[k] for k in ("models_lib_sha256", "model_library_closure")
        }
    assert len({client_digest, *expected.values()}) == hosts + 1

    _isolate_pdk_search(monkeypatch, [client])
    runner = _install_fake_batch_transport(monkeypatch, runner=_FakeRunner())
    runner.default = fake_completed(_status("done"))

    uploaded_points = {}

    def upload(argv, timeout_s):
        if uploaded := uploaded_request_of(argv):
            job, job_id = uploaded
            points = (
                sim._corner_points_from_wire(job["_explicit_points"])
                if "_explicit_points" in job
                else sim.expand_corners(job["corners"], [])
            )
            uploaded_points[job_id] = points
            runner.outputs_by_job[job_id] = {
                "report.json": _sim_report(
                    [p.corner_id for p in points],
                    **runner_envs[points[0].temperature_c],
                )
            }
        return runner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", upload)
    _write_body(client)
    path = _write_request(
        client,
        _batch_request(
            client,
            models=_MODELS,
            corners={
                "process": ["tt"],
                "supply_v": {"vdd": [1.8]},
                "temperature_c": [27, 85],
            },
        ),
    )
    env = sim.run_sim(str(path), hosts=hosts, artifacts_dir=str(client / "out"))[
        "environment"
    ]
    assert env["model_library_closure"] is None
    remote = env["remote"]
    jobs = remote["fleet"] if hosts == 2 else [remote]
    assert len(jobs) == hosts
    if hosts == 2:
        assert "runner_model_library_closure" not in remote
    for job in jobs:
        points = uploaded_points[job["job_id"]]
        assert job["corner_ids"] == [p.corner_id for p in points]
        temp = points[0].temperature_c
        assert job["runner_models_lib_sha256"] == env["models_lib_sha256"]
        observation = job["runner_model_library_closure"]
        assert observation == runner_envs[temp]["model_library_closure"]
        assert observation[0][0]["files"]["leaf"] == expected[temp]


@pytest.mark.parametrize(
    "observation",
    [
        None,
        {},
        [None],
        [[]],
        [[{}]],
        [
            [
                {
                    "library": "models.lib",
                    "name": "x",
                    "section": "tt",
                    "files": {"leaf": "bad"},
                }
            ]
        ],
        [
            [
                {
                    "library": "models.lib",
                    "name": "x",
                    "section": "tt",
                    "files": {"/private/leaf": "a" * 64},
                }
            ]
        ],
        [[{"library": "/private/root", "name": "x", "section": "tt", "files": {}}]],
    ],
)
def test_missing_or_malformed_worker_evidence_is_unknown(observation):
    env = {} if observation is None else {"model_library_closure": observation}
    job = collected_report_env({}, {"environment": env})
    assert job["runner_model_library_closure"] is None


def test_attach_to_legacy_job_does_not_substitute_the_client_tree(
    tmp_path, monkeypatch
):
    from test_sim_batch_attach_runner_gate import JOB_ID, _corner_world

    client, _ = _install(tmp_path, "client")
    _isolate_pdk_search(monkeypatch, [client])
    _, path = _corner_world(
        tmp_path, monkeypatch, models=_MODELS, corners={"process": ["tt"]}
    )
    report = sim.run_sim(str(path), attach_job_id=JOB_ID)
    assert report["corners"][0]["status"] == "pass"
    env = report["environment"]
    assert env["models_lib_sha256"]
    assert env["model_library_closure"] is None
    assert env["remote"]["runner_model_library_closure"] is None
