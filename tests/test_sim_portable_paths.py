"""Portable report paths refer to the files that can be moved together."""

import json
import shutil
from pathlib import Path

import pytest

from helpers.subprocess_fakes import _stub_subprocess_run
from klayout_tools import _paths as paths_module
from klayout_tools import sim_set
from klayout_tools.cli import main
from klayout_tools.sim import SimError
from klayout_tools.sim_batch import BATCH_RECEIPT_FILENAME
from klayout_tools.sim_batch_worker_engine_build import portable_batch_report
from test_sim_commands import SCRIPT as _COMMAND
from test_sim_commands import _approvals
from test_sim_decks import deck_request, write_request
from test_sim_report_out import _report

_HOME_BINARY = "/home/someone/.local/bin/ngspice"
_REPORT = "report.json"


def _worker_report(path, **kwargs):
    if path == "bad.json":
        raise SimError("refused")
    report = _report(n=1)
    report["environment"] = {
        "backend": {"resolved": kwargs.get("backend") or "batch"},
        "client_ngspice_binary": "/home/example/bin/ngspice",
        "ngspice_binary": "ngspice-worker",
        "engine_build": {"binary_sha256": None},
        "client_engine_build": {"binary_sha256": "client-digest"},
    }
    report["netlist"] = path
    return report


@pytest.mark.parametrize("portable", [False, True])
@pytest.mark.parametrize("backend", ["batch", "remote", "local"])
def test_single_report_mirrors_stdout(tmp_path, monkeypatch, capsys, portable, backend):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("klayout_tools.cli.sim_cmd.run_sim", _worker_report)
    options = ["--portable-paths"] if portable else []
    rc = main(
        [
            "sim",
            "a.json",
            "--backend",
            backend,
            "--format",
            "json",
            "--report-out",
            "output.json",
            *options,
        ]
    )
    assert rc == 0
    assert Path("output.json").read_text() == capsys.readouterr().out
    env = json.loads(Path("output.json").read_text())["environment"]
    expected = _worker_report("a.json", backend=backend)["environment"]
    if portable and backend == "batch":
        expected.pop("client_ngspice_binary")
    assert env == expected


@pytest.mark.parametrize("aggregate", [None, "reports/aggregate.json"])
@pytest.mark.parametrize("outdir", [None, "members"])
def test_set_references_follow_bundle_on_relocation(
    tmp_path, monkeypatch, capsys, aggregate, outdir
):
    bundle = tmp_path / "bundle"
    bundle.mkdir()
    monkeypatch.chdir(bundle)
    Path("reports").mkdir()

    def run_set(paths, **kwargs):
        return sim_set.run_sim_set(paths, run=_worker_report, **kwargs)

    monkeypatch.setattr("klayout_tools.cli.sim_cmd.run_sim_set", run_set)
    args = [
        "sim",
        "--batch-set",
        "foo.request.json",
        "foo.json",
        "bad.json",
        "--format",
        "json",
        "--portable-paths",
    ]
    if outdir:
        args += ["-o", str(bundle / outdir)]
    if aggregate:
        args += ["--report-out", aggregate]
    assert main(args) != 0
    stdout = capsys.readouterr().out
    if aggregate:
        assert Path(aggregate).read_text() == stdout
    entries = json.loads(stdout)["requests"]
    assert entries[2]["report"] is None
    member_paths = [e["report"] for e in entries[:2]]
    assert len(set(member_paths)) == 2 and all(
        not Path(p).is_absolute() for p in member_paths
    )
    relocated = tmp_path / "relocated"
    bundle.rename(relocated)
    base = relocated / (Path(aggregate).parent if aggregate else (outdir or ".klt/sim"))
    for entry in entries[:2]:
        member = json.loads((base / entry["report"]).read_text())
        assert member["netlist"] == entry["request"]
        assert "client_ngspice_binary" not in member["environment"]
        assert member["environment"]["engine_build"] == {"binary_sha256": None}
        assert member["environment"]["client_engine_build"] == {
            "binary_sha256": "client-digest"
        }


@pytest.mark.parametrize(
    "aggregate",
    [
        "members/amp-1/report.json",
        "members/amp-1/../amp-1/report.json",
        "archive/alias.json",
    ],
)
@pytest.mark.parametrize("dry_run", [False, True])
def test_aggregate_collision_preserves_member_before_dispatch(
    tmp_path, monkeypatch, capsys, aggregate, dry_run
):
    monkeypatch.chdir(tmp_path)
    member = Path("members/amp-1/report.json")
    member.parent.mkdir(parents=True)
    member.write_text(json.dumps({"netlist": "prior.request.json"}))
    Path("archive").mkdir()
    Path("archive/alias.json").symlink_to(Path("..") / member)
    calls = []

    def run(path, **kwargs):
        calls.append(path)
        return _worker_report(path, **kwargs)

    def run_set(paths, **kwargs):
        return sim_set.run_sim_set(paths, run=run, **kwargs)

    monkeypatch.setattr("klayout_tools.cli.sim_cmd.run_sim_set", run_set)
    rc = main(
        [
            "sim",
            "--batch-set",
            "a/amp.request.json",
            "b/amp.json",
            "--portable-paths",
            "-o",
            "members",
            "--report-out",
            aggregate,
            *(["--dry-run"] if dry_run else []),
            "--format",
            "json",
        ]
    )
    assert rc == 1
    assert "member report" in json.loads(capsys.readouterr().err)["error"]["message"]
    assert calls == []
    assert json.loads(member.read_text()) == {"netlist": "prior.request.json"}
    assert not Path("members/set-manifest.json").exists()


def test_portable_set_rechecks_the_aggregate_after_member_collection(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    Path(".git").mkdir()
    aggregate = Path("aggregate.json")
    receipt = {"job_id": "j1"}

    def run(path, *, artifacts_dir, **kwargs):
        member_dir = Path(artifacts_dir)
        member_dir.mkdir(parents=True, exist_ok=True)
        record = member_dir / BATCH_RECEIPT_FILENAME
        record.write_text(json.dumps(receipt))
        aggregate.hardlink_to(record)
        return _worker_report(path, **kwargs)

    def run_set(paths, **kwargs):
        return sim_set.run_sim_set(paths, run=run, **kwargs)

    monkeypatch.setattr("klayout_tools.cli.sim_cmd.run_sim_set", run_set)
    rc = main(
        [
            "sim",
            "--batch-set",
            "amp.json",
            "-o",
            "members",
            "--portable-paths",
            "--report-out",
            str(aggregate),
            "--format",
            "json",
        ]
    )

    captured = capsys.readouterr()
    assert rc == 1 and captured.out == ""
    assert (
        json.loads(captured.err)["error"]["code"] == "batch_shard_manifest_report_out"
    )
    member_dir = Path("members/amp")
    assert aggregate.samefile(member_dir / BATCH_RECEIPT_FILENAME)
    assert json.loads(aggregate.read_text()) == receipt
    member = json.loads((member_dir / sim_set.REPORT_FILENAME).read_text())
    assert member["outdir"] == {"path": "members/amp", "scope": "repo"}


_LOCAL = {"engine_host": "local", "ngspice_binary": _HOME_BINARY}


@pytest.mark.parametrize(
    ("environment", "enabled", "expected"),
    [
        pytest.param(_LOCAL, True, "ngspice", id="local"),
        pytest.param(_LOCAL, False, _HOME_BINARY, id="flag-off"),
        pytest.param({**_LOCAL, "ngspice_binary": None}, True, None, id="xyce-null"),
        pytest.param(
            {**_LOCAL, "engine_host": "worker"}, True, _HOME_BINARY, id="off-host"
        ),
        pytest.param(
            {"ngspice_binary": _HOME_BINARY}, True, _HOME_BINARY, id="no-engine-host"
        ),
        pytest.param(
            {**_LOCAL, "ngspice_binary": "ngspice"}, True, "ngspice", id="already-bare"
        ),
    ],
)
def test_only_a_flagged_local_binary_path_is_reduced_to_its_basename(
    environment, enabled, expected
):
    report = {**_report(n=1), "environment": environment}

    portable = portable_batch_report(report, enabled=enabled, backend="local")

    assert portable["environment"] == {**environment, "ngspice_binary": expected}
    assert report["environment"]["ngspice_binary"] == environment["ngspice_binary"]


_PASSING_LOG = (
    "  Measurements for Transient Analysis\n\nvout                =  1.00000e+00\n"
)
_CORNER_REQUEST = {
    "netlist": "body.spice",
    "analysis": {"kind": "tran", "args": "1n 1u"},
    "measurements": [
        {
            "name": "vout",
            "spice": ".meas tran vout FIND v(out) AT=1u",
            "limits": {"min": 0.5},
        }
    ],
}


def _checkout(tmp_path: Path, monkeypatch, source: str) -> Path:
    """A one-corner request inside a checkout of its own (``.git`` marks the
    root, so the report's own paths are repo-relative), with ``ngspice``
    resolving to ``_HOME_BINARY`` the way ``source`` names it."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".git").mkdir()
    (tmp_path / "body.spice").write_text(
        ".param vdd=1.0\nVdd vdd 0 DC {vdd}\nR1 vdd out 1k\nC1 out 0 1n\n"
    )
    options = (
        {"ngspice_binary": _HOME_BINARY} if source == "options.ngspice_binary" else {}
    )
    if source == "$KLT_NGSPICE_BINARY":
        monkeypatch.setenv("KLT_NGSPICE_BINARY", _HOME_BINARY)
    request = tmp_path / "request.json"
    request.write_text(json.dumps({**_CORNER_REQUEST, "options": options}))
    real_which = shutil.which

    def which(cmd, *args, **kwargs):
        return (
            _HOME_BINARY
            if cmd in ("ngspice", _HOME_BINARY)
            else real_which(cmd, *args, **kwargs)
        )

    monkeypatch.setattr(paths_module.shutil, "which", which)
    _stub_subprocess_run(monkeypatch, log_text=_PASSING_LOG)
    return request


def _run(capsys, request: Path, *flags: str, backend: str = "local") -> dict:
    """``klt sim`` with ``--report-out``: stdout and the file copy must be
    byte-identical, so the one envelope parsed from stdout stands for both."""
    report = request.parent / _REPORT
    argv = [
        "sim",
        str(request),
        "--backend",
        backend,
        "--format",
        "json",
        "--report-out",
        str(report),
        *flags,
    ]
    assert main(argv) == 0
    stdout = capsys.readouterr().out
    assert report.read_text() == stdout
    return json.loads(stdout)


@pytest.mark.parametrize("backend", ["local", "local-parallel"])
@pytest.mark.parametrize(
    "source", ["PATH", "$KLT_NGSPICE_BINARY", "options.ngspice_binary"]
)
def test_local_report_names_the_engine_by_its_basename(
    tmp_path, monkeypatch, capsys, backend, source
):
    request = _checkout(tmp_path, monkeypatch, source)

    plain = _run(capsys, request, backend=backend)
    portable = _run(capsys, request, "--portable-paths", backend=backend)

    assert plain["environment"]["ngspice_binary"] == _HOME_BINARY
    assert portable["environment"]["engine_host"] == "local"
    assert portable["environment"] == {
        **plain["environment"],
        "ngspice_binary": "ngspice",
    }


def _scan(capsys, report: Path) -> tuple[int, dict]:
    code = main(["env-provenance", "scan", "--format", "json", str(report)])
    return code, json.loads(capsys.readouterr().out)


def test_flagged_local_report_scans_clean_with_the_engine_under_a_home_directory(
    tmp_path, monkeypatch, capsys
):
    request = _checkout(tmp_path, monkeypatch, "options.ngspice_binary")
    report = request.parent / _REPORT

    _run(capsys, request, "--portable-paths")
    code, scan = _scan(capsys, report)
    assert (code, scan["status"], scan["leak_count"]) == (0, "clean", 0)
    code = main(["env-provenance", "lint-envelope", "--format", "json", str(report)])
    lint = json.loads(capsys.readouterr().out)
    assert (code, lint["status"], lint["finding_count"]) == (0, "clean", 0)

    _run(capsys, request)
    code, scan = _scan(capsys, report)
    (leak,) = scan["files"][0]["leaks"]

    assert code == 3
    assert leak["kind"] == "home-path"
    assert leak["match"].startswith(_HOME_BINARY)


@pytest.mark.parametrize("backend", ["local", "local-parallel"])
def test_deck_list_report_names_the_engine_by_its_basename(
    tmp_path, monkeypatch, capsys, backend
):
    monkeypatch.chdir(tmp_path)
    request = write_request(tmp_path, deck_request(tmp_path))
    stub = str(tmp_path / "stub-ngspice")

    plain = _run(capsys, request, backend=backend)
    portable = _run(capsys, request, "--portable-paths", backend=backend)

    assert plain["mode"] == "decks" and plain["status"] == "pass"
    assert plain["environment"]["ngspice_binary"] == stub
    assert portable["environment"] == {
        **plain["environment"],
        "ngspice_binary": "stub-ngspice",
    }


def test_command_list_report_names_no_engine_path_to_rewrite(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "commands": [
                    {"id": "u1", "argv": ["sh", "-c", _COMMAND], "outputs": ["out.txt"]}
                ]
            }
        )
    )
    flags = ("--command-approvals", _approvals(tmp_path))

    plain = _run(capsys, request, *flags)
    portable = _run(capsys, request, *flags, "--portable-paths")

    assert plain["mode"] == "commands" and plain["status"] == "pass"
    assert "ngspice_binary" not in plain["environment"]
    assert portable["environment"] == plain["environment"]
