"""``monte_carlo.instances`` on the ``batch`` and ``remote`` backends
(issue #10175).

The gate runs once, on the orchestrating host. The gated copy of the request
netlist -- its flat ``.include`` fragment spliced in, so the fragment's
devices are selectable -- is the netlist the off-host job stages, and the
worker-bound request never carries the selection, so no worker rewrites the
deck a second time. The fakes below materialise each job's captured inputs in
a job directory and run the worker's own ``klt sim`` request there, exactly as
the job command does, so the deck ngspice is handed is the one under test.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path

import pytest

from helpers.subprocess_fakes import (
    fake_completed,
    uploaded_input_bytes,
    uploaded_request_of,
)
from klayout_tools import remote_transport, sim, sim_staging
from klayout_tools import sim_batch as sb
from test_sim import (
    _base_remote_request,
    _fake_run_fleet_success,
    _FakeRemoteLauncher,
    _job_input_bytes,
)
from test_sim_batch import (
    FAKE_BUCKET,
    _FakeRunner,
    _install_fake_batch_transport,
    _provision_script,
    _status,
)

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

LOG = "  Measurements for Transient Analysis\n\nvout                =  1.00000e+00\n"
NETLIST = remote_transport.REMOTE_NETLIST_FILENAME
REQUEST = remote_transport.REMOTE_REQUEST_FILENAME

#: ``(models.pdk, device subcircuit, wrapper switch)`` per wrapper-mode family.
FAMILIES = [
    ("sky130A", "sky130_fd_pr__nfet_01v8", "mc_mm_switch"),
    ("gf180mcuD", "nfet_01v8", "sw_stat_mismatch"),
]
IDS = [family[0] for family in FAMILIES]

BODY = '.param vdd=1.8\n.include "dut.spice"\nVdd vdd 0 DC {vdd}\n'
DUT = (
    "* two matched devices\n"
    "XM1 d g s b {model} L=0.15 W=1\n"
    "XM2 d2 g s b {model} L=0.15 W=1\n"
)
ROWS = {"XM1": True, "XM2": False}


def _write_fixture(tmp_path: Path, family) -> tuple[Path, Path, str, str]:
    _pdk, model, switch = family
    body = tmp_path / "body.spice"
    body.write_text(BODY)
    dut = tmp_path / "dut.spice"
    dut.write_text(DUT.format(model=model))
    return body, dut, model, switch


def _request(family, *, samples: int = 2, **extra) -> dict:
    request = {
        "netlist": "body.spice",
        "analysis": {"kind": "tran", "args": "1n 1u"},
        "models": {"pdk": family[0]},
        "measurements": [{"name": "vout", "spice": ".meas tran vout FIND v(d) AT=1u"}],
        "monte_carlo": {
            "n": samples,
            "seed": 1,
            "vary": "mismatch",
            "instances": {"include": ["xm1"]},
        },
    }
    request.update(extra)
    return request


def _write_request(tmp_path: Path, request: dict) -> Path:
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    return path


def _batch_request(tmp_path: Path, family, *, samples: int = 2, **batch) -> dict:
    return _request(
        family,
        samples=samples,
        backend="batch",
        batch={
            "bucket": FAKE_BUCKET,
            "region": "us-east-1",
            "provision_script_path": str(_provision_script(tmp_path)),
            "poll_interval_s": 0.0,
            **batch,
        },
    )


def _remote_request(family, **extra) -> dict:
    """The same request for the ``remote`` backend, keeping the family's PDK
    (``_base_remote_request`` names sky130A)."""
    base = _base_remote_request()
    base.pop("models")
    base.update(extra)
    return _request(family, **base)


def _capture_worker_decks(monkeypatch) -> list[str]:
    """Stub ngspice for the worker's own ``run_sim``, recording every deck."""
    decks: list[str] = []
    real_run = subprocess.run

    def fake_run(cmd, capture_output, text, timeout, cwd=None, env=None, **kw):
        if "-b" not in cmd:
            # The engine-build probe and a PDK's `git` probes are not runs.
            kw.update(capture_output=capture_output, text=text, timeout=timeout)
            return real_run(cmd, cwd=cwd, env=env, **kw)
        decks.append(Path(cmd[cmd.index("-b") + 1]).read_text())
        Path(cmd[cmd.index("-o") + 1]).write_text(LOG, encoding="utf-8")
        return fake_completed("** ngspice-99\n")

    monkeypatch.setattr(sim.subprocess, "run", fake_run)
    return decks


def _run_worker(job_dir: Path) -> dict:
    """``klt sim request.json --backend local-parallel`` inside a materialised
    job directory, as the job command does; returns the worker's report."""
    return sim.run_sim(str(job_dir / REQUEST))


def _batch_transport(tmp_path: Path, monkeypatch) -> dict[str, tuple[dict, dict]]:
    """A fake fleet whose job instance is this process: each job's uploaded
    inputs are materialised in a job directory and the worker request runs
    there. Records ``(worker request, uploaded bytes)`` per job id."""
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    uploads: dict[str, tuple[dict, dict]] = {}

    def _run_as_worker(argv, timeout_s):
        captured = uploaded_request_of(argv)
        if captured is not None:
            document, job_id = captured
            uploads[job_id] = (document, uploaded_input_bytes(argv))
            job_dir = tmp_path / "jobs" / job_id
            job_dir.mkdir(parents=True)
            for name, data in uploads[job_id][1].items():
                (job_dir / name).write_bytes(data)
            runner.outputs_by_job[job_id] = {
                "report.json": json.dumps(_run_worker(job_dir))
            }
        return runner(argv, timeout_s)

    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    _install_fake_batch_transport(monkeypatch, runner=runner)
    monkeypatch.setattr(sb, "_run_subprocess", _run_as_worker)
    return uploads


def _remote_transport(tmp_path: Path, monkeypatch) -> list[tuple[Path, dict]]:
    """Fake ``remote``'s SSH/SCP transport: every pushed job's inputs are
    materialised in a job directory and the worker request runs there.
    Returns ``(job directory, inputs)`` per pushed job, in push order."""
    pushed: list[tuple[Path, dict]] = []

    def fake_push_job(*, host, remote_job_dir, job, **kwargs):
        inputs = {item.remote_name: _job_input_bytes(item) for item in job.inputs}
        job_dir = tmp_path / "remote" / str(len(pushed) + 1)
        job_dir.mkdir(parents=True)
        for name, data in inputs.items():
            (job_dir / name).write_bytes(data)
        pushed.append((job_dir, inputs))

    def fake_run_remote_job(*, host, remote_job_dir, job, timeout_s, **kwargs):
        return _run_worker(pushed[-1][0])

    monkeypatch.setattr(sim, "RemoteLauncher", _FakeRemoteLauncher)
    monkeypatch.setattr(remote_transport, "wait_for_ssh", lambda *a, **k: 0.5)
    monkeypatch.setattr(remote_transport, "push_job", fake_push_job)
    monkeypatch.setattr(remote_transport, "run_remote_job", fake_run_remote_job)
    monkeypatch.setattr(remote_transport, "pull_artifacts", lambda **k: None)
    monkeypatch.setattr(remote_transport, "cleanup_job", lambda **k: None)
    return pushed


def _assert_gated_once(text: str, model: str, switch: str) -> None:
    """XM1 keeps ordinary mismatch; XM2 carries exactly one mismatch-off
    wrapper, using the family's switch."""
    assert text.count("XM1 ") == 1
    assert f"XM1 d g s b {model} L=0.15 W=1" in text
    assert text.count("XM2 d2 g s b klt_mmoff_XM2") == 1
    assert text.count(".subckt klt_mmoff_XM2 p0 p1 p2 p3") == 1
    assert text.count(f".param {switch}=0") == 1
    # the wrapped instance line, nodes and every parameter, inside the wrapper
    assert f"XM2_klt p0 p1 p2 p3 {model} L=0.15 W=1" in text
    assert "dut.spice" not in text  # the fragment is spliced in, not referenced


_INCLUDE = re.compile(r"^\s*\.inc(?:lude)?\s+\"?([^\s\"]+)\"?\s*$", re.MULTILINE)


def _decks_of(decks: list[str], job_dir: Path) -> list[str]:
    """The decks whose ``.include`` resolves inside ``job_dir``."""
    mine = str(job_dir.resolve())
    return [
        deck
        for deck in decks
        if any(
            (Path(t) if Path(t).is_absolute() else job_dir / t)
            .resolve()
            .is_relative_to(mine)
            for t in _INCLUDE.findall(deck)
        )
    ]


def _included_texts(deck: str, job_dir: Path) -> list[str]:
    """The text of every file a corner deck ``.include``s, each asserted to
    resolve inside the job directory."""
    texts = []
    for target in _INCLUDE.findall(deck):
        path = Path(target)
        resolved = (path if path.is_absolute() else job_dir / path).resolve()
        assert resolved.is_relative_to(job_dir.resolve()), target
        assert resolved.is_file(), target
        texts.append(resolved.read_text())
    return texts


def _rows(report: dict) -> dict[str, bool]:
    gating = report["environment"]["monte_carlo"]["instance_mismatch"]
    return {row["instance"]: row["randomised"] for row in gating["instances"]}


def _units(worker_request: dict) -> list[tuple[str, dict]]:
    """``(corner_id, mc_seed)`` of every explicit point a shard received."""
    return [
        (point.corner_id, dict(point.mc_seed))
        for point in sim._corner_points_from_wire(worker_request["_explicit_points"])
    ]


def _expected_units(samples: int) -> list[tuple[str, dict]]:
    points, _ = sim._expand_monte_carlo(
        sim.expand_corners({}, []),
        {"n": samples, "seed": 1, "vary": "mismatch"},
    )
    return [(point.corner_id, dict(point.mc_seed)) for point in points]


# --- batch: one job --------------------------------------------------------- #


@pytest.mark.parametrize("family", FAMILIES, ids=IDS)
def test_batch_single_job_ships_the_gated_closure(tmp_path, monkeypatch, family):
    body, dut, model, switch = _write_fixture(tmp_path, family)
    original = (body.read_bytes(), dut.read_bytes())
    decks = _capture_worker_decks(monkeypatch)
    uploads = _batch_transport(tmp_path, monkeypatch)
    path = _write_request(tmp_path, _batch_request(tmp_path, family))

    report = sim.run_sim(str(path))

    assert _rows(report) == ROWS
    assert report["environment"]["backend"]["resolved"] == "batch"
    assert report["environment"]["backend"]["source"] == "request"
    (job_id, (worker_request, inputs)) = next(iter(uploads.items()))
    job_dir = tmp_path / "jobs" / job_id
    # The selection stays on the orchestrating host: the worker re-expands the
    # same samples and never gates again.
    assert worker_request["backend"] == "local-parallel"
    assert worker_request["monte_carlo"] == {"n": 2, "seed": 1, "vary": "mismatch"}
    _assert_gated_once(inputs[NETLIST].decode(), model, switch)
    assert [unit[0] for unit in _expected_units(2)] == [
        corner["corner_id"] for corner in report["corners"]
    ]
    # the worker ran that deck once per sample, with no second rewrite
    assert len(decks) == 2
    for deck in decks:
        (included,) = _included_texts(deck, job_dir)
        _assert_gated_once(included, model, switch)
    # the report cites the request's own files, never the gated copy
    digests = [hashlib.sha256(data).hexdigest() for data in original]
    assert report["environment"]["netlist_sha256"] == digests[0]
    assert [e["sha256"] for e in report["environment"]["netlist_closure"]] == digests
    assert report["provenance"]["input"]["content_hash"] == f"sha256:{digests[0]}"
    assert (body.read_bytes(), dut.read_bytes()) == original


def test_env_selected_batch_run_stays_on_batch(tmp_path, monkeypatch):
    family = FAMILIES[0]
    _body, _dut, model, switch = _write_fixture(tmp_path, family)
    decks = _capture_worker_decks(monkeypatch)
    uploads = _batch_transport(tmp_path, monkeypatch)
    request = _batch_request(tmp_path, family)
    del request["backend"]
    monkeypatch.setenv(sim.BACKEND_ENV, "batch")
    path = _write_request(tmp_path, request)

    report = sim.run_sim(str(path))

    assert report["environment"]["backend"]["resolved"] == "batch"
    assert report["environment"]["backend"]["source"] == "env"
    assert len(uploads) == 1
    assert _rows(report) == ROWS
    (job_id, (worker_request, inputs)) = next(iter(uploads.items()))
    job_dir = tmp_path / "jobs" / job_id
    assert "instances" not in worker_request["monte_carlo"]
    _assert_gated_once(inputs[NETLIST].decode(), model, switch)
    assert len(decks) == 2
    for deck in decks:
        (included,) = _included_texts(deck, job_dir)
        _assert_gated_once(included, model, switch)


def test_report_closure_names_the_request_own_files(tmp_path, monkeypatch):
    family = FAMILIES[0]
    body, dut, _model, _switch = _write_fixture(tmp_path, family)
    _capture_worker_decks(monkeypatch)
    _batch_transport(tmp_path, monkeypatch)
    path = _write_request(tmp_path, _batch_request(tmp_path, family))

    report = sim.run_sim(str(path))

    entries = report["environment"]["netlist_closure"]
    # the request's body first, then its fragment -- never the gated copy
    assert len(entries) == 2
    assert [e["sha256"] for e in entries] == [
        sim_staging.sha256_file_required(str(path)) for path in (body, dut)
    ]
    assert report["environment"]["netlist_sha256"] == entries[0]["sha256"]


# --- a fleet of shards with explicit sample points -------------------------- #


@pytest.mark.parametrize("family", FAMILIES, ids=IDS)
def test_batch_fleet_shards_carry_explicit_samples_of_the_gated_closure(
    tmp_path, monkeypatch, family
):
    body, dut, model, switch = _write_fixture(tmp_path, family)
    decks = _capture_worker_decks(monkeypatch)
    uploads = _batch_transport(tmp_path, monkeypatch)
    path = _write_request(
        tmp_path,
        _batch_request(tmp_path, family, samples=4, max_units_per_job=2),
    )

    report = sim.run_sim(str(path))

    assert len(uploads) == 2
    shipped = []
    for job_id, (worker_request, inputs) in uploads.items():
        # a shard runs exactly its own points, seeds already derived
        assert "monte_carlo" not in worker_request
        assert "corners" not in worker_request
        assert len(worker_request["_explicit_points"]) == 2
        shipped.extend(_units(worker_request))
        _assert_gated_once(inputs[NETLIST].decode(), model, switch)
        job_dir = tmp_path / "jobs" / job_id
        assert len(_decks_of(decks, job_dir)) == 2
        for deck in _decks_of(decks, job_dir):
            (included,) = _included_texts(deck, job_dir)
            _assert_gated_once(included, model, switch)
    assert sorted(shipped) == sorted(_expected_units(4))
    assert _rows(report) == ROWS
    assert report["corner_count"] == 4
    assert (body.read_text(), dut.read_text()) == (BODY, DUT.format(model=model))


# --- remote: one host and a fleet ------------------------------------------ #


@pytest.mark.parametrize("family", FAMILIES, ids=IDS)
def test_remote_single_host_pushes_the_gated_closure(tmp_path, monkeypatch, family):
    _body, _dut, model, switch = _write_fixture(tmp_path, family)
    decks = _capture_worker_decks(monkeypatch)
    pushed = _remote_transport(tmp_path, monkeypatch)
    path = _write_request(tmp_path, _remote_request(family))

    report = sim.run_sim(str(path))

    assert _rows(report) == ROWS
    ((job_dir, inputs),) = pushed
    worker_request = json.loads(inputs[REQUEST])
    assert worker_request["monte_carlo"] == {"n": 2, "seed": 1, "vary": "mismatch"}
    _assert_gated_once(inputs[NETLIST].decode(), model, switch)
    assert len(decks) == 2
    for deck in decks:
        (included,) = _included_texts(deck, job_dir)
        _assert_gated_once(included, model, switch)


def test_remote_fleet_shards_carry_explicit_samples_of_the_gated_closure(
    tmp_path, monkeypatch
):
    family = FAMILIES[0]
    _body, _dut, model, switch = _write_fixture(tmp_path, family)
    decks = _capture_worker_decks(monkeypatch)
    pushed = _remote_transport(tmp_path, monkeypatch)
    _fake_run_fleet_success(monkeypatch)
    path = _write_request(tmp_path, _remote_request(family, samples=4))

    report = sim.run_sim(str(path), hosts=2)

    assert len(pushed) == 2
    shipped = []
    for job_dir, inputs in pushed:
        worker_request = json.loads(inputs[REQUEST])
        assert "monte_carlo" not in worker_request
        assert len(worker_request["_explicit_points"]) == 2
        shipped.extend(_units(worker_request))
        _assert_gated_once(inputs[NETLIST].decode(), model, switch)
        assert len(_decks_of(decks, job_dir)) == 2
        for deck in _decks_of(decks, job_dir):
            (included,) = _included_texts(deck, job_dir)
            _assert_gated_once(included, model, switch)
    assert sorted(shipped) == sorted(_expected_units(4))
    assert _rows(report) == ROWS
    assert report["corner_count"] == 4
    assert len(decks) == 4
