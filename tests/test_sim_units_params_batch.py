"""Batch delivery of `corners.units[].params` (issue #12441).

A runner before `0.10.11` refuses a raw `corners.units[]` record that has a
`params` key, and only after the job has launched; it has always read the
values from the explicit points a shard carries. These tests drive the
unsharded paths (blocking, `--submit-only`, a `--batch-set` member) and the
sharded one against a fake fleet whose worker parses like `0.10.10`, so a raw
key reaching any job fails the test.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from helpers.batch_status_fakes import missing_until_launched
from helpers.subprocess_fakes import (
    fake_completed,
    uploaded_input_bytes,
    uploaded_request_of,
)
from helpers.tool_probes import SKIP_NO_NGSPICE
from klayout_tools import sim, sim_remote
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from test_sim import _base_remote_request, _install_fake_remote_transport
from test_sim_batch import (
    _batch_request,
    _fake_klt,
    _FakeRunner,
    _image,
    _install_fake_batch_transport,
    _pin_client_version,
    _publish_manifest,
    _run_job_cmd_with_fake_klt,
    _status,
)
from test_sim_batch_submit_preserves_state import _serve_uploaded_contracts

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_CLIENT = "0.10.19"
_BODY = ".param rload=500\nV1 in 0 1\nR1 in 0 {rload}\n"
#: The issue's example: 1 V across 1 kohm, then 2 kohm.
_EXAMPLE = [{"params": {"rload": 1000}}, {"params": {"rload": 2000}}]
#: A parameter first appearing after unit zero, then an empty map.
_LATE = [{"temperature_c": 85}, {"params": {"rload": 2000}}, {"params": {}}]
#: Keys the `v0.10.10` unit parser accepts (`sim_corner_axes._CORNER_UNIT_KEYS`).
_V0_10_10_UNIT_KEYS = {"process", "temperature_c", "supply_v"}


def _request(
    tmp_path: Path, units=None, name="request", *, runner_version_check=None, **fields
) -> str:
    """Write the resistor example for a unit list or crossed axes."""
    (tmp_path / "body.spice").write_text(_BODY)
    if units is not None:
        fields["corners"] = {"units": units}
    request = _batch_request(
        tmp_path,
        analysis={"kind": "op", "args": ""},
        measurements=[{"name": "i1", "expr": "i(v1)", "unit": "A"}],
        **fields,
    )
    del request["models"]
    if runner_version_check:
        request["batch"]["runner_version_check"] = runner_version_check
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps(request))
    return str(path)


def _v0_10_10_points(document: dict) -> list[sim.CornerPoint]:
    """The points a `0.10.10` worker runs for ``document``: its explicit
    points, else its own expansion -- which refuses a unit's ``params`` key."""
    if "_explicit_points" in document:
        return sim._corner_points_from_wire(document["_explicit_points"])
    corners = document.get("corners") or {}
    for index, unit in enumerate(corners.get("units") or []):
        unknown = sorted(set(unit) - _V0_10_10_UNIT_KEYS)
        assert not unknown, (
            f"corners.units[{index}] has unknown key(s) {', '.join(unknown)}: "
            "a raw unit parameter reached a 0.10.10 worker"
        )
    return sim.expand_corners(corners, [])


def _echo_report(document: dict, echo: bool = True) -> str:
    """The report an old worker writes for ``document``, each corner echoing
    the values it ran with as ``i1 = -1 V / rload``. Without ``echo`` it
    reports no ``params``, as a worker that dropped them would."""
    corners = []
    for point in _v0_10_10_points(document):
        corner = {
            "corner_id": point.corner_id,
            "process": point.process,
            "supply_v": point.supply_v,
            "temperature_c": point.temperature_c,
            "status": "pass",
            "runtime_s": 0.1,
            "measurements": [
                {
                    "name": "i1",
                    "value": -1.0 / point.params.get("rload", 500),
                    "unit": "A",
                    "status": "pass",
                    "margin": None,
                }
            ],
            "diagnostics": [],
            "artifacts": {"log": None, "raw": None, "waveform": None, "deck": None},
            "monte_carlo": None,
        }
        if point.params and echo:
            corner["params"] = point.params
        corners.append(corner)
    return json.dumps(
        {
            "schema_version": 2,
            "status": "pass",
            "corner_count": len(corners),
            "passed": len(corners),
            "failed": 0,
            "errored": 0,
            "environment": {"engine": "ngspice", "engine_version": "47"},
            "measurements": [],
            "corners": corners,
        }
    )


def _real_report(document: dict, inputs: dict[str, bytes], workdir: Path) -> str:
    """Run the simulation part of the job on the uploaded inputs."""
    _v0_10_10_points(document)  # the old parser must accept what was uploaded
    for name, content in inputs.items():
        target = workdir / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    argv = [sys.executable, "-m", "klayout_tools.cli", "sim"]
    argv += [str(workdir / "request.json"), "--backend", "local-parallel"]
    argv += ["--format", "json", "--outdir", str(workdir / "artifacts")]
    done = subprocess.run(argv, capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr or done.stdout
    return done.stdout


def _install_fleet(
    tmp_path, monkeypatch, version: str | None, real: bool, echo: bool = True
) -> dict[str, dict]:
    """Publish one image (none for ``None``) and record each job's request.
    Parse like `0.10.10`, then simulate or echo the points."""
    _pin_client_version(monkeypatch, _CLIENT)
    images = [_image(klt_version=version)] if version else []
    _publish_manifest(tmp_path, monkeypatch, images)
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    uploads: dict[str, dict] = {}

    def answer(argv, timeout_s):
        captured = uploaded_request_of(argv)
        if captured is not None:
            document, job_id = captured
            uploads[job_id] = document
            if real:
                workdir = tmp_path / "worker" / job_id
                report = _real_report(document, uploaded_input_bytes(argv), workdir)
            else:
                report = _echo_report(document, echo)
            runner.outputs_by_job[job_id] = {"report.json": report}
        return runner(argv, timeout_s)

    _install_fake_batch_transport(monkeypatch, runner=runner)
    monkeypatch.setattr(sb, "_run_subprocess", missing_until_launched(answer))
    return uploads


@pytest.fixture
def fleet(tmp_path, monkeypatch, request):
    """An echoing fleet on `0.10.10`, or on the version a test parametrizes."""
    version = getattr(request, "param", "0.10.10")
    return _install_fleet(tmp_path, monkeypatch, version, real=False)


def _expected(units: list[dict]) -> list[dict]:
    return [{p.corner_id: p.params} for p in sim.expand_corners({"units": units}, [])]


def _shipped(uploads: dict[str, dict], units: list[dict]) -> list[dict]:
    """Every unit any job was sent, as ``{corner_id: params}``: each job's
    points in the order it holds them, the jobs by their place in ``units``
    (shards upload concurrently, so upload order says nothing)."""
    order = [next(iter(entry)) for entry in _expected(units)]
    jobs = [_v0_10_10_points(document) for document in uploads.values()]
    jobs.sort(key=lambda points: order.index(points[0].corner_id))
    return [{point.corner_id: point.params} for job in jobs for point in job]


def _reported(report: dict) -> list[dict]:
    return [{c["corner_id"]: c.get("params") or {}} for c in report["corners"]]


def _currents(report: dict) -> list[float]:
    return [corner["measurements"][0]["value"] for corner in report["corners"]]


# --- the rule ------------------------------------------------------------ #


@pytest.mark.parametrize(
    "units", [_EXAMPLE, _LATE, [{"temperature_c": 85}, {"params": {}}]]
)
def test_a_unit_list_with_a_params_key_is_pushed_as_its_points(units):
    points = sim.expand_corners({"units": units}, [])
    request = {"corners": {"units": units}}
    assert sim_remote._points_to_push(request, points, None) is points
    shard = points[:1]
    assert sim_remote._points_to_push(request, points, shard) is shard


@pytest.mark.parametrize(
    "corners",
    [
        {"units": [{"temperature_c": 27}, {"supply_v": {"vdd": 1.8}}]},
        {"params": {"rload": [1000, 2000]}},
        {"temperature_c": [27, 85]},
    ],
)
def test_other_corner_forms_are_still_forwarded_for_the_worker_to_expand(corners):
    points = sim.expand_corners(corners, [])
    assert sim_remote._points_to_push({"corners": corners}, points, None) is None


# --- delivery: every job, both sides of the release boundary ------------- #

_VERSIONS = pytest.mark.parametrize("fleet", ["0.10.10", "0.10.11"], indirect=True)
_UNITS = pytest.mark.parametrize("units", [_EXAMPLE, _LATE], ids=["example", "late"])


@_VERSIONS
@_UNITS
@pytest.mark.parametrize("hosts", [None, 2], ids=["unsharded", "hosts-2"])
def test_a_blocking_run_delivers_each_units_own_values(tmp_path, fleet, units, hosts):
    report = sim.run_sim(_request(tmp_path, units), hosts=hosts)

    assert len(fleet) == (hosts or 1)
    assert all("corners" not in document for document in fleet.values())
    assert _shipped(fleet, units) == _expected(units)
    assert _reported(report) == _expected(units)
    assert len({corner["corner_id"] for corner in report["corners"]}) == len(units)
    assert report["status"] == "pass"
    assert _currents(report) == pytest.approx(
        [-1.0 / unit.get("params", {}).get("rload", 500) for unit in units]
    )


@_VERSIONS
@_UNITS
def test_submit_only_stages_the_same_points_and_attach_collects_them(
    tmp_path, fleet, units, capsys
):
    path, out = _request(tmp_path, units), str(tmp_path / "out")
    assert main(["sim", path, "--submit-only", "--format", "json", "-o", out]) == 0

    receipt = json.loads(capsys.readouterr().out)
    assert list(fleet) == [receipt["job_id"]]
    assert "corners" not in fleet[receipt["job_id"]]
    assert _shipped(fleet, units) == _expected(units)
    report = sim.run_sim(path, artifacts_dir=out, attach_job_id=receipt["job_id"])
    assert _reported(report) == _expected(units)
    assert report["status"] == "pass"


def _monte_carlo(scope: str) -> dict:
    return {"n": 2, "seed": 1, "vary": "mismatch", "seed_scope": scope}


@pytest.mark.parametrize("scope", ["per_corner", "shared"])
def test_submit_only_follows_the_blocking_rule_for_monte_carlo_seeds(
    tmp_path, fleet, capsys, scope
):
    """`--submit-only` pushes what a blocking run pushes: a non-default seed
    scope ships the derived seeds, the default forwards `monte_carlo`."""
    units = [{"temperature_c": 27}, {"temperature_c": 85}]
    path = _request(tmp_path, units, monte_carlo=_monte_carlo(scope))
    argv = ["sim", path, "--submit-only", "--format", "json"]
    assert main([*argv, "-o", str(tmp_path / "out")]) == 0

    (document,) = fleet.values()
    if scope == "per_corner":
        assert document["monte_carlo"] == _monte_carlo(scope)
        assert "_explicit_points" not in document
    else:
        assert "monte_carlo" not in document and "corners" not in document
        seeds = [point["mc_seed"] for point in document["_explicit_points"]]
        assert [seed["seed_scope"] for seed in seeds] == ["shared"] * 4


@_VERSIONS
def test_unsharded_batch_set_members_each_deliver_their_units(tmp_path, fleet, capsys):
    lists = {"a": _EXAMPLE, "b": _LATE[::-1]}
    members = [_request(tmp_path, units, name) for name, units in lists.items()]
    argv = ["sim", "--batch-set", *members, "--format", "json"]
    assert main([*argv, "-o", str(tmp_path / "out")]) == 0

    aggregate = json.loads(capsys.readouterr().out)
    assert [entry["status"] for entry in aggregate["requests"]] == ["pass", "pass"]
    assert len(fleet) == 2
    for entry, units in zip(aggregate["requests"], lists.values(), strict=True):
        report = json.loads(Path(entry["report"]).read_text())
        job = fleet[report["environment"]["remote"]["job_id"]]
        assert "corners" not in job
        assert _shipped({"job": job}, units) == _expected(units) == _reported(report)


def test_the_ssh_remote_host_is_sent_the_points_too(tmp_path, monkeypatch):
    (tmp_path / "body.spice").write_text(_BODY)
    request = _base_remote_request(
        analysis={"kind": "op", "args": ""},
        measurements=[{"name": "i1", "expr": "i(v1)", "unit": "A"}],
        corners={"units": _LATE},
    )
    path = tmp_path / "remote.json"
    path.write_text(json.dumps(request))
    state = _install_fake_remote_transport(
        monkeypatch,
        remote_report_factory=lambda sent: json.loads(
            _echo_report(sent["remote_request"])
        ),
    )

    report = sim.run_sim(str(path))

    assert "corners" not in state["remote_request"]
    assert "corners.params" in state["job"].command
    assert _shipped({"host": state["remote_request"]}, _LATE) == _expected(_LATE)
    assert _reported(report) == _expected(_LATE)


@pytest.mark.parametrize("runner", ["klt 0.7.0", "klt dirty"])
@pytest.mark.parametrize(
    ("corners", "feature"),
    [
        ({"units": _LATE}, "corners.params"),
        ({"params": {"rload": [1000, 2000]}}, "corners.params"),
        ({"options": {"reltol": [1e-4, 1e-3]}}, "corners.options"),
    ],
)
def test_worker_checks_expanded_points_before_simulation(
    tmp_path, monkeypatch, capsys, runner, corners, feature
):
    """Without image metadata the uploaded command must enforce the feature."""
    fleet = _install_fleet(tmp_path, monkeypatch, None, real=False)
    contracts = _serve_uploaded_contracts(monkeypatch)
    submit_only = "units" not in corners
    extra = {"monte_carlo": _monte_carlo("shared")} if submit_only else {}
    path = _request(tmp_path, corners=corners, runner_version_check="warn", **extra)
    sim.run_sim(path, submit_only=submit_only, artifacts_dir=str(tmp_path / "client"))
    assert feature in capsys.readouterr().err
    (job,) = fleet
    assert "_explicit_points" in fleet[job] and "corners" not in fleet[job]
    spec = sb.BatchJobSpec(cmd=json.loads(contracts[job])["cmd"])
    proc, out, marker = _run_job_cmd_with_fake_klt(tmp_path, spec, _fake_klt(runner))
    assert proc.returncode == 87, proc.stderr
    assert not marker.exists()
    error = json.loads((out / "report.json").read_text())["error"]
    assert error["code"] == sb.BATCH_RUNNER_FEATURE_CODE
    assert feature in error["message"]


# --- what is unchanged ---------------------------------------------------- #


@pytest.mark.parametrize(
    "corners",
    [
        {"units": [{"temperature_c": 27}, {"temperature_c": 85}]},
        {"params": {"rload": [1000, 2000]}},
    ],
    ids=["units-without-params", "crossed-params"],
)
def test_requests_without_unit_params_still_forward_their_corners(
    tmp_path, fleet, corners
):
    report = sim.run_sim(_request(tmp_path, corners=corners))

    (document,) = fleet.values()
    assert document["corners"] == corners
    assert "_explicit_points" not in document
    assert report["status"] == "pass" and len(report["corners"]) == 2


@pytest.mark.parametrize("hosts", [None, 2], ids=["unsharded", "hosts-2"])
def test_a_worker_that_drops_the_values_is_still_refused(tmp_path, monkeypatch, hosts):
    _install_fleet(tmp_path, monkeypatch, "0.10.10", real=False, echo=False)

    with pytest.raises(sim.SimError) as refused:
        sim.run_sim(_request(tmp_path, _EXAMPLE), hosts=hosts)

    assert refused.value.code == sim.PARAMS_UNSUPPORTED_WORKER_CODE


# --- dry runs -------------------------------------------------------------- #


def test_a_configured_dry_run_agrees_with_the_submission(tmp_path, fleet, capsys):
    path = _request(tmp_path, _EXAMPLE)
    assert main(["sim", path, "--dry-run", "--format", "json"]) == 0

    plan = json.loads(capsys.readouterr().out)
    assert plan["status"] == "valid"
    assert plan["published_runner"]["status"] == "match"
    assert [i["klt_version"] for i in plan["published_runner"]["images"]] == ["0.10.10"]
    assert fleet == {}  # nothing was uploaded
    assert sim.run_sim(path)["status"] == "pass"


@pytest.mark.parametrize(
    ("policy", "code"),
    [
        ("enforce", sb.BATCH_RUNNER_MISMATCH_CODE),
        ("warn", sb.BATCH_RUNNER_FEATURE_CODE),
    ],
)
def test_a_runner_without_parameter_points_is_refused_alike_by_both(
    tmp_path, monkeypatch, capsys, policy, code
):
    """The major.minor gate runs first, then the mandatory feature gate."""
    fleet = _install_fleet(tmp_path, monkeypatch, "0.7.0", real=False)
    path = _request(tmp_path, _EXAMPLE, runner_version_check=policy)

    with pytest.raises(sim.SimError) as refused:
        sim.run_sim(path)
    assert main(["sim", path, "--dry-run", "--format", "json"]) == 1

    stderr = capsys.readouterr().err
    error = json.loads(stderr[stderr.index("{") :])["error"]
    assert error["code"] == refused.value.code == code
    assert "0.7.0" in error["message"]
    if policy == "warn":
        assert "corners.params" in error["message"]
    assert fleet == {}  # nothing was uploaded, so nothing was launched


def test_empty_maps_only_warn_about_units_on_an_old_image(
    tmp_path, monkeypatch, capsys
):
    fleet = _install_fleet(tmp_path, monkeypatch, "0.7.0", real=False)
    path = _request(tmp_path, [{"params": {}}], runner_version_check="warn")
    assert sim.run_sim(path, dry_run=True)["status"] == "valid"
    assert sim.run_sim(path)["status"] == "pass"
    stderr = capsys.readouterr().err
    assert "corners.units" in stderr and "corners.params" not in stderr
    assert len(fleet) == 1


def test_a_set_dry_run_stays_offline(tmp_path, monkeypatch, capsys):
    def no_commands(argv, timeout_s):
        raise AssertionError(f"a set dry run ran a command: {argv}")

    def no_pointer_read(*args, **kwargs):
        raise AssertionError("a set dry run read the batch image pointer")

    monkeypatch.setattr(sb, "_run_subprocess", no_commands)
    monkeypatch.setattr(
        sb.sim_batch_image, "read_batch_runner_pointer", no_pointer_read
    )
    members = [_request(tmp_path, _EXAMPLE, "a"), _request(tmp_path, _LATE, "b")]
    assert main(["sim", "--batch-set", *members, "--dry-run", "--format", "json"]) == 0

    plan = json.loads(capsys.readouterr().out)
    assert plan["status"] == "pass" and plan["refused"] == 0
    assert [entry["plan"] for entry in plan["requests"]] == [
        {"unit_count": 2, "shard_count": 1, "warnings": []},
        {"unit_count": 3, "shard_count": 1, "warnings": []},
    ]


# --- the example, simulated ----------------------------------------------- #


@SKIP_NO_NGSPICE
@pytest.mark.parametrize("hosts", [None, 2], ids=["unsharded", "hosts-2"])
def test_the_example_simulates_each_unit_at_its_own_resistance(
    tmp_path, monkeypatch, hosts
):
    """The job command runs for real on what each job was sent: 1 V across
    1 kohm, then 2 kohm, reported in request order."""
    fleet = _install_fleet(tmp_path, monkeypatch, "0.10.10", real=True)
    report = sim.run_sim(_request(tmp_path, _EXAMPLE), hosts=hosts)

    assert _currents(report) == pytest.approx([-1e-3, -0.5e-3])
    assert _reported(report) == _expected(_EXAMPLE)
    assert len(fleet) == (hosts or 1)
