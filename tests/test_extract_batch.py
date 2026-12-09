"""Tests for `klt extract --backend batch` (issue #4613,
`src/klayout_tools/extract_batch.py`).

Hermetic like `tests/test_netlist_batch.py`: every `aws` / launch-script call
goes through a fake command runner (`sim_batch._run_subprocess` is replaced),
and the only real subprocess is `git` against a throwaway repository. The
invariant every failure test asserts: the extraction is never run on this host.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import tarfile
from pathlib import Path

import pytest

from helpers.fake_s3_batch import FakeS3BatchRunner as _FakeRunner
from helpers.subprocess_fakes import fake_completed
from klayout_tools import _provenance, extract, sim_batch
from klayout_tools import extract_batch as eb
from klayout_tools.cli import main

FAKE_BUCKET = "fake-batch-jobs-000000000000"
CLIENT_VERSION = "0.7.0"
RUNNER_TREE = "/tmp/tmp.Runner01"
NETLIST = ".SUBCKT top a b\nM1 a b a a nfet\n.ENDS\n"
SPEF = '*SPEF "IEEE 1481-1999"\n*DESIGN "top"\n*D_NET a 1.0\n*END\n'


def _status(state: str, exit_code: str = "0", detail: str = "") -> str:
    return json.dumps(
        {
            "job_id": "klt-extract-fake",
            "state": state,
            "detail": detail,
            "instance_id": "i-0fake",
            "instance_type": "c7i.large",
            "region": "us-east-1",
            "exit_code": exit_code,
            "elapsed_seconds": 41,
        }
    )


def _runner_outputs(
    *, stderr: str = "stage: extract\n", spef: bool = False
) -> dict[str, str]:
    report = {
        "schema_version": 1,
        "file": f"{RUNNER_TREE}/layout/top.gds",
        "netlist_path": f"{RUNNER_TREE}/netlist.spice",
        "netlist_sha256": hashlib.sha256(NETLIST.encode()).hexdigest(),
        "spef_path": None,
        "spef_sha256": None,
    }
    outputs = {
        "netlist.spice": NETLIST,
        "stderr.log": stderr,
        "tree_root.txt": f"{RUNNER_TREE}\n{RUNNER_TREE}\n",
        "runner_identity.json": json.dumps(
            {"runner_klt_version": CLIENT_VERSION, "client_klt_version": CLIENT_VERSION}
        ),
    }
    if spef:
        report["spef_path"] = f"{RUNNER_TREE}/{eb.BATCH_SPEF_FILENAME}"
        report["spef_sha256"] = hashlib.sha256(SPEF.encode()).hexdigest()
        outputs[eb.BATCH_SPEF_FILENAME] = SPEF
    return {"report.json": json.dumps(report), **outputs}


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path) -> Path:
    root = tmp_path / "repo"
    (root / "layout").mkdir(parents=True)
    (root / "layout" / "top.gds").write_bytes(b"GDS")
    (root / "layout" / "pins.def").write_text("DEF\n", encoding="utf-8")
    _git(root, "init", "-q")
    _git(root, "add", "layout/top.gds", "layout/pins.def")
    (root / "layout" / "scratch.gds").write_bytes(b"untracked")
    return root


@pytest.fixture
def fake(tmp_path, monkeypatch) -> _FakeRunner:
    script = tmp_path / "batch-fleet-provision.sh"
    script.write_text("#!/usr/bin/env bash\nexit 0\n")
    script.chmod(0o755)
    monkeypatch.setenv(sim_batch.PROVISION_SCRIPT_ENV, str(script))
    monkeypatch.setenv(sim_batch.BUCKET_ENV, FAKE_BUCKET)
    monkeypatch.setenv(sim_batch.REGION_ENV, "us-east-1")
    for name in (eb.BACKEND_ENV, sim_batch.PROFILE_ENV, sim_batch.MAX_JOB_SECONDS_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(_provenance, "klt_version", lambda: CLIENT_VERSION)
    keep = tmp_path / "uploads"
    keep.mkdir()
    runner = _FakeRunner(keep)
    runner.statuses = [_status("done")]
    runner.outputs = _runner_outputs()
    monkeypatch.setattr(sim_batch, "_run_subprocess", runner)
    return runner


@pytest.fixture
def no_local_extract(monkeypatch) -> list:
    called: list = []

    def _spy(*args, **kwargs):
        called.append(args)
        raise AssertionError("run_extract called on the batch path")

    monkeypatch.setattr(extract, "run_extract", _spy)
    monkeypatch.setattr("klayout_tools.cli.extract_cmd.run_extract", _spy)
    return called


def _argv(repo: Path, output: Path, *extra: str) -> list[str]:
    return [
        "extract",
        str(repo / "layout" / "top.gds"),
        "--deck",
        "sky130",
        "--pdk",
        "sky130A",
        "-o",
        str(output),
        "--format",
        "json",
        "--backend",
        "batch",
        *extra,
    ]


def _error(capsys) -> dict:
    return json.loads(capsys.readouterr().err)["error"]


def _tar_members(fake: _FakeRunner) -> dict[str, bytes]:
    with tarfile.open(fake.uploads["tree.tar.gz"]) as archive:
        return {
            m.name: archive.extractfile(m).read()
            for m in archive.getmembers()
            if m.isfile()
        }


def test_resolve_backend_precedence(monkeypatch):
    monkeypatch.delenv(eb.BACKEND_ENV, raising=False)
    assert eb.resolve_backend(None) == "local"
    monkeypatch.setenv(eb.BACKEND_ENV, "batch")
    assert eb.resolve_backend(None) == "batch"
    assert eb.resolve_backend("local") == "local"
    monkeypatch.setenv(eb.BACKEND_ENV, "bogus")
    with pytest.raises(extract.ExtractError, match=eb.BACKEND_ENV):
        eb.resolve_backend(None)


def test_sim_backend_env_does_not_reroute_extract(monkeypatch):
    monkeypatch.delenv(eb.BACKEND_ENV, raising=False)
    monkeypatch.setenv("KLT_SIM_BACKEND", "batch")
    assert eb.resolve_backend(None) == "local"


def test_batch_writes_the_netlist_and_reports_the_job(
    repo, fake, no_local_extract, tmp_path, capsys
):
    out = tmp_path / "out" / "top.spice"
    assert main(_argv(repo, out)) == 0
    assert out.read_text(encoding="utf-8") == NETLIST
    report = json.loads(capsys.readouterr().out)
    assert report["environment"]["remote"]["job_id"].startswith("klt-extract-")
    assert report["netlist_path"] == str(out)
    # Runner scratch paths are rewritten to the caller's root.
    assert report["file"] == f"{repo.resolve()}/layout/top.gds"
    assert no_local_extract == []


def _set_runner_report_key(fake: _FakeRunner, key: str, value: object) -> None:
    """Rewrite one key of the stub runner's ``report.json``; ``value`` of
    :data:`_DROP` removes the key (a runner that never emitted it)."""
    report = json.loads(fake.outputs["report.json"])
    if value is _DROP:
        report.pop(key, None)
    else:
        report[key] = value
    fake.outputs["report.json"] = json.dumps(report)


_DROP = object()


def test_missing_normalized_digest_is_reported_as_null(
    repo, fake, no_local_extract, tmp_path, capsys
):
    """Issue #9606: ``netlist_normalized_sha256`` is documented ``string | null``
    -- a runner report without it must still carry the key, as ``null``."""
    _set_runner_report_key(fake, "netlist_normalized_sha256", _DROP)
    assert "netlist_normalized_sha256" not in json.loads(fake.outputs["report.json"])
    assert main(_argv(repo, tmp_path / "o.spice")) == 0
    report = json.loads(capsys.readouterr().out)
    assert "netlist_normalized_sha256" in report
    assert report["netlist_normalized_sha256"] is None


def test_runner_normalized_digest_is_passed_through(
    repo, fake, no_local_extract, tmp_path, capsys
):
    digest = hashlib.sha256(b"normalized").hexdigest()
    _set_runner_report_key(fake, "netlist_normalized_sha256", digest)
    assert main(_argv(repo, tmp_path / "o.spice")) == 0
    assert json.loads(capsys.readouterr().out)["netlist_normalized_sha256"] == digest


def test_no_netlist_run_reports_null_normalized_digest(
    repo, fake, no_local_extract, tmp_path, capsys
):
    _set_runner_report_key(fake, "netlist_sha256", None)
    _set_runner_report_key(fake, "netlist_normalized_sha256", _DROP)
    assert main(_argv(repo, tmp_path / "o.spice", "--no-netlist")) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["netlist_sha256"] is None
    assert report["netlist_normalized_sha256"] is None


def test_job_spec_runs_extract_locally_on_the_runner(repo, fake, tmp_path):
    assert main(_argv(repo, tmp_path / "o.spice", "--timeout-s", "2700")) == 0
    job = fake.job_json
    assert job["tool"] == eb.BATCH_JOB_TOOL
    assert job["timeout_seconds"] == 2700 + int(sim_batch._BATCH_JOB_OVERHEAD_S)
    cmd = job["cmd"]
    assert (
        f"{eb.BACKEND_ENV}=local timeout --kill-after=30 2700 klt extract request.json"
        in cmd
    )
    assert "stderr.log" in cmd
    request = json.loads(_tar_members(fake)["request.json"])
    assert request["file"] == "layout/top.gds"
    assert request["output"] == "netlist.spice"
    assert request["progress"] is True
    assert request["deck"] == "sky130"


def test_only_tracked_files_are_uploaded(repo, fake, tmp_path):
    assert main(_argv(repo, tmp_path / "o.spice")) == 0
    members = _tar_members(fake)
    assert "layout/top.gds" in members
    assert "layout/scratch.gds" not in members


def test_layout_outside_git_is_refused_naming_the_layout(repo, fake, tmp_path, capsys):
    """The shared input-tree stage names the file *this* verb ships, never
    ``klt netlist``'s schematic (issue #8023)."""
    loose = tmp_path / "loose"
    loose.mkdir()
    (loose / "top.gds").write_bytes(b"GDS")
    argv = _argv(repo, tmp_path / "o.spice")
    argv[1] = str(loose / "top.gds")
    assert main(argv) == 1
    error = _error(capsys)
    assert (
        f"around the layout, but {loose / 'top.gds'} is not in a git checkout"
        in (error["message"])
    )
    assert "schematic" not in error["message"]
    assert "code" not in error
    assert fake.calls == []


def test_request_document_is_forwarded_with_root_relative_inputs(repo, fake, tmp_path):
    (repo / "layout" / "lvs.json").write_text("{}\n", encoding="utf-8")
    doc = repo / "layout" / "run.json"
    doc.write_text(
        json.dumps(
            {
                "schema": extract.REQUEST_SCHEMA,
                "file": "top.gds",
                "deck": "sky130",
                "pdk": "sky130A",
                "def_pins": "pins.def",
                "net_names_from_lvs": "lvs.json",
                "output": str(tmp_path / "o.spice"),
            }
        ),
        encoding="utf-8",
    )
    _git(repo, "add", "layout/run.json", "layout/lvs.json")
    assert main(["extract", str(doc), "--backend", "batch", "--format", "json"]) == 0
    request = json.loads(_tar_members(fake)["request.json"])
    assert request["file"] == "layout/top.gds"
    assert request["def_pins"] == "layout/pins.def"
    assert request["net_names_from_lvs"] == "layout/lvs.json"
    assert (tmp_path / "o.spice").read_text(encoding="utf-8") == NETLIST


def test_untracked_layout_is_refused_before_any_aws_call(
    repo, fake, no_local_extract, tmp_path, capsys
):
    argv = _argv(repo, tmp_path / "o.spice")
    argv[1] = str(repo / "layout" / "scratch.gds")
    assert main(argv) == 1
    assert "not tracked by git" in _error(capsys)["message"]
    assert fake.aws_calls() == []


def test_pdk_is_required(repo, fake, no_local_extract, tmp_path, capsys):
    argv = _argv(repo, tmp_path / "o.spice")
    del argv[argv.index("--pdk") : argv.index("--pdk") + 2]
    assert main(argv) == 1
    assert "requires --pdk" in _error(capsys)["message"]
    assert fake.aws_calls() == []


def test_unforwardable_argv_flag_is_refused(repo, fake, tmp_path, capsys):
    assert main(_argv(repo, tmp_path / "o.spice", "--mom-net", "x")) == 1
    assert "--mom-net" in _error(capsys)["message"]
    assert fake.aws_calls() == []


def _request_doc(repo: Path, tmp_path: Path, **fields) -> Path:
    """A request document asking for a SPEF (so ``parasitics`` is on), with
    every default overridable by ``fields``. ``spef`` is relative, so it
    resolves against this document's directory: ``tmp_path / "out" / "o.spef"``.
    """
    doc = tmp_path / "run.json"
    body = {
        "schema": extract.REQUEST_SCHEMA,
        "file": str(repo / "layout" / "top.gds"),
        "deck": "sky130",
        "pdk": "sky130A",
        "parasitics": True,
        "output": str(tmp_path / "o.spice"),
        "spef": "out/o.spef",
        **fields,
    }
    doc.write_text(json.dumps(body), encoding="utf-8")
    return doc


def _run_doc(doc: Path) -> int:
    return main(["extract", str(doc), "--backend", "batch", "--format", "json"])


@pytest.mark.parametrize(
    ("field", "value"),
    [("pdk_root", "pdk"), ("subcircuit_output", "sub.spice")],
)
def test_host_path_outputs_that_do_not_come_back_are_refused(
    repo, fake, tmp_path, capsys, field, value
):
    """The request also carries a SPEF, which is accepted: the refusal names
    only the field whose content never comes back."""
    doc = _request_doc(repo, tmp_path, **{field: str(tmp_path / value)})
    assert _run_doc(doc) == 1
    message = _error(capsys)["message"]
    assert message.startswith(f"{field} cannot apply to --backend batch")
    assert fake.aws_calls() == []


def test_check_with_explicit_batch_is_refused(tmp_path, capsys):
    report = tmp_path / "r.json"
    report.write_text("{}", encoding="utf-8")
    assert main(["extract", "--check", str(report), "--backend", "batch"]) == 1


def test_timeout_above_ceiling_warns_by_default_and_is_not_capped(
    repo, fake, tmp_path, capsys
):
    assert main(_argv(repo, tmp_path / "o.spice", "--timeout-s", "5000")) == 0
    err = capsys.readouterr().err
    assert "exceeds the fleet's whole-job ceiling" in err
    assert sim_batch.MAX_JOB_SECONDS_ENV in err
    assert fake.job_json["timeout_seconds"] == 5000 + int(
        sim_batch._BATCH_JOB_OVERHEAD_S
    )


def test_timeout_above_ceiling_is_refused_when_enforced(
    repo, fake, no_local_extract, monkeypatch, tmp_path, capsys
):
    monkeypatch.setattr(sim_batch, "_resolve_job_ceiling_check", lambda spec: "enforce")
    assert main(_argv(repo, tmp_path / "o.spice", "--timeout-s", "5000")) == 1
    error = _error(capsys)
    assert error["code"] == sim_batch.BATCH_JOB_CEILING_CODE
    assert sim_batch.MAX_JOB_SECONDS_ENV in error["message"]
    assert fake.aws_calls() == []


def test_raised_ceiling_admits_a_longer_timeout_silently(
    repo, fake, monkeypatch, tmp_path, capsys
):
    monkeypatch.setenv(sim_batch.MAX_JOB_SECONDS_ENV, "7200")
    assert main(_argv(repo, tmp_path / "o.spice", "--timeout-s", "5000")) == 0
    assert "ceiling" not in capsys.readouterr().err


def test_failed_job_surfaces_the_stderr_tail(
    repo, fake, no_local_extract, tmp_path, capsys
):
    fake.statuses = [_status("failed", exit_code="124")]
    fake.outputs = {"stderr.log": "stage: extract\nheartbeat: 40m\n"}
    out = tmp_path / "o.spice"
    assert main(_argv(repo, out)) == 1
    error = _error(capsys)
    assert "heartbeat: 40m" in error["message"]
    assert error["code"] == "batch_job_failed"
    assert "no local fallback" in error["message"]
    assert not out.exists()


def test_launch_failure_is_a_contract_error_not_a_fallback(
    repo, fake, no_local_extract, tmp_path, capsys, monkeypatch
):
    def _fail(argv, timeout_s):
        if argv and "provision" in argv[0]:
            return fake_completed(returncode=1, stderr="boom")
        return fake(argv, timeout_s)

    monkeypatch.setattr(sim_batch, "_run_subprocess", _fail)
    assert main(_argv(repo, tmp_path / "o.spice")) == 1
    assert "no local fallback" in _error(capsys)["message"]
    assert no_local_extract == []


def test_mismatched_netlist_hash_is_an_error(repo, fake, tmp_path, capsys):
    fake.outputs["netlist.spice"] = "tampered\n"
    assert main(_argv(repo, tmp_path / "o.spice")) == 1
    assert "netlist_sha256" in _error(capsys)["message"]


def test_no_netlist_run_ships_no_output(repo, fake, tmp_path):
    assert main(_argv(repo, tmp_path / "o.spice", "--no-netlist")) == 0
    assert "output" not in json.loads(_tar_members(fake)["request.json"])
    assert not (tmp_path / "o.spice").exists()


# --------------------------------------------------------------------------- #
# SPEF comes back (issue #9587)
# --------------------------------------------------------------------------- #


def test_spef_is_collected_written_and_reported(
    repo, fake, no_local_extract, tmp_path, capsys
):
    fake.outputs = _runner_outputs(spef=True)
    spef = tmp_path / "out" / "o.spef"
    assert _run_doc(_request_doc(repo, tmp_path)) == 0
    assert spef.read_text(encoding="utf-8") == SPEF
    assert (tmp_path / "o.spice").read_text(encoding="utf-8") == NETLIST
    report = json.loads(capsys.readouterr().out)
    # The caller's own path, not the runner's scratch path.
    assert report["spef_path"] == str(spef)
    assert report["spef_sha256"] == hashlib.sha256(SPEF.encode()).hexdigest()
    # The runner writes a fixed name; the caller's path is never sent.
    request = json.loads(_tar_members(fake)["request.json"])
    assert request["spef"] == eb.BATCH_SPEF_FILENAME
    assert request["parasitics"] is True
    assert str(tmp_path) not in json.dumps(request)
    cmd = fake.job_json["cmd"]
    assert (
        f'cp {eb.BATCH_SPEF_FILENAME} "$EDA_OUTPUT_DIR/{eb.BATCH_SPEF_FILENAME}"' in cmd
    )
    assert no_local_extract == []


def test_job_without_spef_neither_asks_for_nor_copies_one(repo, fake, tmp_path, capsys):
    assert main(_argv(repo, tmp_path / "o.spice")) == 0
    assert eb.BATCH_SPEF_FILENAME not in fake.job_json["cmd"]
    assert "spef" not in json.loads(_tar_members(fake)["request.json"])
    report = json.loads(capsys.readouterr().out)
    assert report["spef_path"] is None
    assert report["spef_sha256"] is None
    assert not (tmp_path / "out").exists()


def test_no_netlist_run_still_collects_the_spef(repo, fake, tmp_path, capsys):
    outputs = _runner_outputs(spef=True)
    del outputs["netlist.spice"]
    report = json.loads(outputs["report.json"])
    report.update(netlist_path=None, netlist_sha256=None)
    fake.outputs = {**outputs, "report.json": json.dumps(report)}
    doc = _request_doc(repo, tmp_path, output=None, no_netlist=True)
    assert _run_doc(doc) == 0
    assert (tmp_path / "out" / "o.spef").read_text(encoding="utf-8") == SPEF
    assert not (tmp_path / "o.spice").exists()
    request = json.loads(_tar_members(fake)["request.json"])
    assert "output" not in request
    assert request["spef"] == eb.BATCH_SPEF_FILENAME
    cmd = fake.job_json["cmd"]
    assert eb.BATCH_SPEF_FILENAME in cmd
    assert f"cp {eb.BATCH_NETLIST_FILENAME}" not in cmd
    result = json.loads(capsys.readouterr().out)
    assert result["netlist_path"] is None
    assert result["spef_path"] == str(tmp_path / "out" / "o.spef")


@pytest.mark.parametrize("content", ["tampered\n", None], ids=["mismatched", "missing"])
def test_bad_collected_spef_fails_the_run_and_writes_nothing(
    repo, fake, tmp_path, capsys, content
):
    """Like a bad netlist, and the (good) netlist is not left behind either."""
    fake.outputs = _runner_outputs(spef=True)
    if content is None:
        del fake.outputs[eb.BATCH_SPEF_FILENAME]
    else:
        fake.outputs[eb.BATCH_SPEF_FILENAME] = content
    assert _run_doc(_request_doc(repo, tmp_path)) == 1
    error = _error(capsys)
    assert error["code"] == "batch_job_failed"
    assert "spef_sha256" in error["message"]
    assert "no local fallback" in error["message"]
    assert not (tmp_path / "out").exists()
    assert not (tmp_path / "o.spice").exists()


def test_spef_without_parasitics_is_refused_before_any_aws_call(
    repo, fake, no_local_extract, tmp_path, capsys
):
    assert _run_doc(_request_doc(repo, tmp_path, parasitics=False)) == 1
    assert "--spef requires --parasitics" in _error(capsys)["message"]
    assert fake.aws_calls() == []


def test_unwritable_spef_destination_is_refused_before_any_aws_call(
    repo, fake, no_local_extract, tmp_path, capsys
):
    """The run is long and its scratch copy of the SPEF is gone once the call
    returns, so a destination that cannot be written fails up front."""
    blocker = tmp_path / "blocker"
    blocker.write_text("a file, not a directory\n", encoding="utf-8")
    doc = _request_doc(repo, tmp_path, spef=str(blocker / "o.spef"))
    assert _run_doc(doc) == 1
    assert "cannot write SPEF" in _error(capsys)["message"]
    assert fake.aws_calls() == []


def test_spef_flag_stays_a_request_document_field(repo, fake, tmp_path, capsys):
    argv = _argv(repo, tmp_path / "o.spice", "--parasitics")
    assert main([*argv, "--spef", str(tmp_path / "o.spef")]) == 1
    assert "--spef" in _error(capsys)["message"]
    assert fake.aws_calls() == []
