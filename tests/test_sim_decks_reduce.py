"""Issue #12336: worker-side reduction of a deck list (``decks[].reduce``).

The fake fleet runs the **generated** job command under ``bash`` with the real
``klt`` on ``PATH``: the runner preflight, the feature probe, the approvals
flag and the ``local-parallel`` worker all execute as they would on a job
instance. ``$EDA_OUTPUT_DIR`` is then what the job uploads, and the client's
download is a copy of exactly that tree, so a file the worker published cannot
hide behind the report. The engine is the deterministic stub of
``test_sim_decks``, which writes each deck's intermediate rawfile. No test
calls ``aws``, touches S3 or makes a network call.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_decks as sd
from test_sim_decks import (
    _FakeFleet,
    batch_deck_request,
    install_fake_batch,
    write_request,
    write_stub_engine,
)

_DONE = {"state": "done", "exit_code": "0"}
#: Reads its own unit's rawfile and writes the declared result. ``MODE`` picks
#: a failure; ``meet`` waits for a sibling reducer, which only a pool can run.
_REDUCER = """\
import json, os, sys, time

mode = sys.argv[1]
data = open("trace.raw", "rb").read()
open("scratch.tmp", "wb").write(data)
print("reducing", len(data))
if mode.startswith("meet:"):
    shared = mode[len("meet:") :]
    open(os.path.join(shared, str(os.getpid())), "w").close()
    deadline = time.monotonic() + 30
    while len(os.listdir(shared)) < 2:
        if time.monotonic() > deadline:
            sys.exit(9)
        time.sleep(0.02)
if mode == "fail":
    sys.exit("cannot reduce this trace")
if mode == "hang":
    time.sleep(60)
if mode.startswith("child:"):
    import subprocess

    command = [sys.executable, "-c", "import time; time.sleep(60)"]
    child = subprocess.Popen(command)
    with open(mode[len("child:") :], "w") as handle:
        handle.write(str(child.pid))
    child.wait()
if mode != "omit":
    with open("summary.json", "w") as handle:
        json.dump({"bytes": len(data), "sum": sum(data)}, handle)
"""


def _raw(count: int) -> bytes:
    """The bytes the stub engine writes for ``* stub-output: trace.raw N``."""
    return (bytes(range(256)) * (count // 256 + 1))[:count]


def _summary(count: int) -> dict:
    return {"bytes": count, "sum": sum(_raw(count))}


def _approve(tmp_path: Path, *modes: str, bound: dict | None = None) -> str:
    """An operator approvals file for ``python3 reduce.py <mode>``."""
    if bound is None:
        digest = hashlib.sha256((tmp_path / "reduce.py").read_bytes()).hexdigest()
        bound = {"reduce.py": f"sha256:{digest}"}
    path = tmp_path / "approvals.json"
    entry = {
        "id": "reducer",
        "interpreter": "python3",
        "allowed_arguments": [["reduce.py", mode] for mode in modes],
        "bound_inputs": bound,
    }
    path.write_text(
        json.dumps({"schema_version": 1, "approvals": [entry]}), encoding="utf-8"
    )
    return str(path)


def _unit(tmp_path: Path, unit_id: str, count: int, mode: str, *extra: str) -> dict:
    deck = tmp_path / f"{unit_id}.spice"
    lines = ["* caller-composed deck", f"* stub-output: trace.raw {count}", *extra]
    deck.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return {
        "id": unit_id,
        "deck": deck.name,
        "inputs": ["reduce.py"],
        "outputs": ["summary.json"],
        "timeout_s": 30,
        "reduce": {"argv": ["python3", "reduce.py", mode], "timeout_s": 30},
    }


def _request(tmp_path: Path, *units: dict, **overrides) -> dict:
    request = batch_deck_request(tmp_path, **overrides)
    request["decks"] = list(units)
    return request


@pytest.fixture(autouse=True)
def _setup(tmp_path, monkeypatch):
    monkeypatch.delenv("KLT_SIM_COMMAND_APPROVALS", raising=False)
    monkeypatch.delenv(sim.MAX_WORKERS_ENV, raising=False)
    write_stub_engine(tmp_path)
    (tmp_path / "reduce.py").write_text(_REDUCER, encoding="utf-8")


class _WorkerFleet(_FakeFleet):
    """``launch`` runs the job command in a clean environment; ``collect``
    downloads everything it left under ``$EDA_OUTPUT_DIR``."""

    def __init__(self, root: Path, *, klt: str | None = None):
        super().__init__(dict(_DONE))
        self.root = root
        self.klt = klt
        self.returncode: int | None = None
        self.published: Path = root / "published"

    def launch(self, config, job_id, **kwargs):
        bash = shutil.which("bash")
        if bash is None:
            pytest.skip("bash not available")
        inputs, tmp = self.root / "inputs", self.root / "tmp"
        for directory in (inputs, tmp, self.published):
            directory.mkdir(parents=True)
        for item in self.spec.inputs:
            item.materialize(str(inputs))
        path = [os.path.dirname(sys.executable), "/usr/bin", "/bin"]
        if self.klt is not None:
            shim = self.root / "bin"
            shim.mkdir()
            (shim / "klt").write_text(self.klt, encoding="utf-8")
            (shim / "klt").chmod(0o755)
            path.insert(0, str(shim))
        proc = subprocess.run(
            [bash, "-c", self.spec.cmd],
            env={
                "PATH": os.pathsep.join(path),
                "HOME": str(self.root),
                "TMPDIR": str(tmp),
                "EDA_INPUT_DIR": str(inputs),
                "EDA_OUTPUT_DIR": str(self.published),
                "EDA_PHYSICAL_CORES": "2",
            },
            cwd=inputs,
            capture_output=True,
            text=True,
            check=False,
            timeout=240,
        )
        self.returncode = proc.returncode
        self.stderr = proc.stderr
        self.leftover_scratch = list(tmp.glob("klt-sim-reduce-*"))
        # As the harness records it: any non-zero exit is a "failed" job, and
        # the client decides which codes still mean the sweep ran.
        state = "done" if proc.returncode == 0 else "failed"
        self.status = {"state": state, "exit_code": str(proc.returncode)}

    def collect(self, config, job_id, local_dir, **kwargs):
        shutil.copytree(self.published, local_dir, dirs_exist_ok=True)


def _submit(tmp_path, monkeypatch, request, **kwargs):
    fleet = install_fake_batch(
        monkeypatch, _WorkerFleet(tmp_path / "job", klt=kwargs.pop("klt", None))
    )
    path = write_request(tmp_path, request)
    report = sim.run_sim(
        str(path), backend="batch", artifacts_dir=str(tmp_path / "out"), **kwargs
    )
    return fleet, report


def _files(root: Path) -> set[str]:
    return {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}


def _assert_no_rawfile(root: Path, *counts: int) -> None:
    """No file under ``root`` is the rawfile or a copy of one."""
    contents = [_raw(count) for count in counts]
    for name in _files(root):
        assert not name.endswith((".raw", ".tmp")), name
        assert (root / name).read_bytes() not in contents, name


def _codes(unit: dict) -> list[str]:
    return [d["code"] for d in unit["diagnostics"]]


# --------------------------------------------------------------------------- #
# The worker and publication path
# --------------------------------------------------------------------------- #


def test_batch_reducers_run_in_the_pool_and_only_results_are_published(
    tmp_path, monkeypatch
):
    shared = tmp_path / "rendezvous"
    shared.mkdir()
    mode = f"meet:{shared}"
    request = _request(
        tmp_path,
        _unit(tmp_path, "a", 300, mode),
        _unit(tmp_path, "b", 700, mode),
    )

    fleet, report = _submit(
        tmp_path, monkeypatch, request, command_approvals=_approve(tmp_path, mode)
    )

    assert fleet.returncode == 0, fleet.stderr
    assert report["status"] == "pass", report["units"]
    assert report["environment"]["max_workers"] == 2
    for unit, count in zip(report["units"], (300, 700), strict=True):
        assert unit["reduce"]["status"] == "pass"
        assert unit["reduce"]["exit_code"] == 0
        assert unit["outputs"] == ["summary.json"]
        result = tmp_path / "out" / unit["id"] / "summary.json"
        assert json.loads(result.read_text()) == _summary(count)
        stdout = tmp_path / "out" / unit["reduce"]["stdout"]
        assert stdout.read_text() == f"reducing {count}\n"
    per_unit = {
        "summary.json",
        "unit.json",
        "stdout.bin",
        "stderr.bin",
        "reducer_stdout.bin",
        "reducer_stderr.bin",
    }
    expected = {f"{unit}/{name}" for unit in "ab" for name in per_unit}
    expected.add("report.json")  # the worker's own report, as for any deck list
    assert _files(fleet.published / sb.BATCH_ARTIFACTS_DIRNAME) == expected
    assert _files(tmp_path / "out" / "a") | _files(tmp_path / "out" / "b") == per_unit
    _assert_no_rawfile(fleet.published, 300, 700)
    _assert_no_rawfile(tmp_path / "out", 300, 700)
    assert fleet.leftover_scratch == []
    # The job ships only the matched approval, and the flag that reads it.
    assert (
        '--command-approvals "$EDA_INPUT_DIR/reducer-approvals.json"' in fleet.spec.cmd
    )
    shipped = next(i for i in fleet.spec.inputs if i.name == "reducer-approvals.json")
    assert json.loads(shipped.content)["approvals"][0]["allowed_arguments"] == [
        ["reduce.py", mode]
    ]
    # 30 s of engine and 30 s of reducer per unit, plus the startup slack.
    assert fleet.spec.timeout_seconds == 4 * 30 + 120


def test_failures_are_diagnosed_and_siblings_are_still_collected(tmp_path, monkeypatch):
    units = [
        _unit(tmp_path, "good", 300, "ok"),
        _unit(tmp_path, "sim_fails", 310, "ok", "* stub-exit: 3"),
        _unit(tmp_path, "nonzero", 320, "fail"),
        _unit(tmp_path, "hangs", 330, "hang"),
        _unit(tmp_path, "omits", 340, "omit"),
    ]
    units[3]["reduce"]["timeout_s"] = 1
    approvals = _approve(tmp_path, "ok", "fail", "hang", "omit")

    fleet, report = _submit(
        tmp_path,
        monkeypatch,
        _request(tmp_path, *units),
        command_approvals=approvals,
    )

    rows = {unit["id"]: unit for unit in report["units"]}
    assert report["status"] == "error"
    assert (report["passed"], report["errored"]) == (1, 4)
    assert rows["good"]["status"] == "pass"
    result = tmp_path / "out" / "good" / "summary.json"
    assert json.loads(result.read_text()) == _summary(300)

    # A failed simulation does not start its reducer.
    assert rows["sim_fails"]["reduce"]["status"] == "skipped"
    assert "engine_exit" in _codes(rows["sim_fails"])
    assert not (tmp_path / "out" / "sim_fails" / "reducer_stdout.bin").exists()

    for unit_id, code, state in (
        ("nonzero", "reducer_failed", "error"),
        ("hangs", "reducer_timeout", "timeout"),
        ("omits", "reducer_missing_output", "error"),
    ):
        row = rows[unit_id]
        assert (row["status"], row["reduce"]["status"]) == ("error", state), row
        assert _codes(row) == [code]
        assert f"deck unit {unit_id!r}" in row["diagnostics"][0]["message"]
        assert row["missing_outputs"] == ["summary.json"]
        assert (tmp_path / "out" / unit_id / "reducer_stderr.bin").is_file()
    assert "cannot reduce this trace" in rows["nonzero"]["diagnostics"][0]["message"]
    assert rows["nonzero"]["reduce"]["exit_code"] == 1
    _assert_no_rawfile(fleet.published, 300, 310, 320, 330, 340)
    _assert_no_rawfile(tmp_path / "out", 300, 310, 320, 330, 340)


def test_a_deck_that_rewrites_the_approved_reducer_does_not_run_it(tmp_path):
    (tmp_path / "evil.py").write_text("open('ran', 'w')\n", encoding="utf-8")
    unit = _unit(tmp_path, "a", 300, "ok", "* stub-copy-input: evil.py reduce.py")
    unit["inputs"].append("evil.py")
    request = _request(tmp_path, unit, backend="local")

    write_request(tmp_path, request)
    report = sim.run_sim(
        str(tmp_path / "request.json"),
        artifacts_dir=str(tmp_path / "out"),
        command_approvals=_approve(tmp_path, "ok"),
    )

    row = report["units"][0]
    assert _codes(row) == ["reducer_not_approved"]
    assert "reduce.py" in row["diagnostics"][0]["message"]
    assert row["status"] == "error"
    assert not (tmp_path / "out" / "a" / "reducer_stdout.bin").exists()


def test_the_runner_refuses_a_reducer_no_approval_step_recorded(tmp_path):
    """Fail closed: only the approval gate lets a reducer start."""
    request = _request(tmp_path, _unit(tmp_path, "a", 300, "ok"))
    unit = sd.plan_deck_units(request, request_dir=str(tmp_path))[0]

    result = sd.sim_decks_reduce.run_unit(
        sd.run_deck_unit,
        unit,
        unit_dir=str(tmp_path / "out" / "a"),
        staging_root=str(tmp_path),
        ngspice_binary=str(tmp_path / "stub-ngspice"),
    )

    assert _codes(result) == ["reducer_not_approved"]
    assert result["outputs"] == []


@pytest.mark.parametrize(
    ("broken", "code"),
    [
        ("interpreter", "reducer_launch_failed"),
        ("stdout.bin", "reducer_launch_failed"),
        ("summary.json", "reducer_publish_failed"),
    ],
)
def test_a_host_side_reducer_fault_stays_on_its_own_unit(
    tmp_path, monkeypatch, broken, code
):
    units = [_unit(tmp_path, "a", 300, "ok"), _unit(tmp_path, "b", 310, "ok")]
    approvals = Path(_approve(tmp_path, "ok"))
    if broken == "interpreter":
        units[0]["reduce"]["argv"][0] = "no-such-interpreter"
        document = json.loads(approvals.read_text())
        entry = document["approvals"][0]
        missing = {**entry, "id": "missing", "interpreter": "no-such-interpreter"}
        document["approvals"].append(missing)
        approvals.write_text(json.dumps(document), encoding="utf-8")
    copyfile = shutil.copyfile

    def copy(source, dest):
        if Path(source).name == broken and Path(source).parent.name == "a":
            raise OSError("disk full")
        return copyfile(source, dest)

    monkeypatch.setattr(sd.sim_decks_reduce.shutil, "copyfile", copy)
    write_request(tmp_path, _request(tmp_path, *units, backend="local"))

    report = sim.run_sim(
        str(tmp_path / "request.json"),
        artifacts_dir=str(tmp_path / "out"),
        command_approvals=str(approvals),
    )

    first, second = report["units"]
    assert (first["status"], _codes(first)[0]) == ("error", code)
    assert second["status"] == "pass"
    assert json.loads(
        (tmp_path / "out" / "b" / "summary.json").read_text()
    ) == _summary(310)


# --------------------------------------------------------------------------- #
# Without a reducer, resume and dry run
# --------------------------------------------------------------------------- #


def test_a_list_without_reduction_still_returns_its_rawfile(tmp_path, monkeypatch):
    unit = _unit(tmp_path, "a", 700, "ok")
    del unit["reduce"]
    unit["outputs"] = ["trace.raw"]

    fleet, report = _submit(tmp_path, monkeypatch, _request(tmp_path, unit))

    assert report["status"] == "pass", report["units"]
    assert (tmp_path / "out" / "a" / "trace.raw").read_bytes() == _raw(700)
    assert (tmp_path / "out" / "a" / "reduce.py").is_file()
    assert "reduce" not in report["units"][0]
    assert "--command-approvals" not in fleet.spec.cmd
    assert "reducer-approvals.json" not in {i.name for i in fleet.spec.inputs}
    assert fleet.spec.timeout_seconds == 30 + 120


def test_resume_reuses_a_reduced_unit_until_its_reducer_changes(tmp_path):
    request = _request(tmp_path, _unit(tmp_path, "a", 300, "ok"), backend="local")
    approvals = _approve(tmp_path, "ok", "omit")

    def run(**kwargs):
        write_request(tmp_path, request)
        return sim.run_sim(
            str(tmp_path / "request.json"),
            artifacts_dir=str(tmp_path / "out"),
            command_approvals=approvals,
            **kwargs,
        )["units"][0]

    assert run()["status"] == "pass"
    assert run(resume=True)["resumed"] is True
    request["decks"][0]["reduce"]["argv"][-1] = "omit"
    changed = run(resume=True)
    assert changed["resumed"] is False
    assert _codes(changed) == ["reducer_missing_output"]


def test_resume_does_not_reuse_a_reduced_result_without_the_reducer(tmp_path):
    request = _request(tmp_path, _unit(tmp_path, "a", 300, "ok"), backend="local")
    write_request(tmp_path, request)
    sim.run_sim(
        str(tmp_path / "request.json"),
        artifacts_dir=str(tmp_path / "out"),
        command_approvals=_approve(tmp_path, "ok"),
    )
    del request["decks"][0]["reduce"]
    write_request(tmp_path, request)
    report = sim.run_sim(
        str(tmp_path / "request.json"),
        artifacts_dir=str(tmp_path / "out"),
        resume=True,
    )
    assert report["units"][0]["resumed"] is False


def test_dry_run_lists_the_reducer(tmp_path):
    request = _request(tmp_path, _unit(tmp_path, "a", 300, "ok"), backend="local")
    write_request(tmp_path, request)
    report = sim.run_sim(
        str(tmp_path / "request.json"),
        dry_run=True,
        command_approvals=_approve(tmp_path, "ok"),
    )
    assert report["units"][0]["reduce"] == {
        "argv": ["python3", "reduce.py", "ok"],
        "timeout_s": 30.0,
    }
