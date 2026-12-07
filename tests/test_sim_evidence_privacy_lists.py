"""`klt sim` deck-list and command-list reports carry no submitting-side
absolute path in `outdir` (issue #9226, the list-mode half of #9187's
operator ruling of 2026-12-06).

`test_sim_evidence_privacy.py` walks the corner, `remote`, batch and
`--job-status` payloads; this module points the same walk at the two list
modes, whose reports used to carry the client's absolute artifacts
directory. The field is the `{path, scope}` object through `sim.run_sim`,
CLI JSON stdout and the saved report copy, on every backend -- local, fake
`remote`, the fake batch fleet, single-job attach, a split run and a split
attach -- for completed and failed runs, and for a worker report that
still carries the absolute string. The walk is scoped to the `outdir`
value: a list report's other paths (the engine binary, diagnostic text)
have their own contracts.

Nothing here reaches AWS: the batch runs go through `test_sim_decks`'s
fake fleet, which executes the real worker locally, and the `remote` runs
through its fake transport.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_decks as sd
from klayout_tools.cli import main
from test_sim_commands import _approvals, _request, _unit_outputs, _write
from test_sim_commands import fake as fake
from test_sim_commands import no_local_run as no_local_run
from test_sim_decks import (
    TestBatchAsync,
    _FakeFleet,
    batch_deck_request,
    deck_request,
    install_fake_batch,
    install_fake_remote,
    remote_deck_request,
    run_local,
    write_request,
)
from test_sim_decks_batch_split import _install_and_fleet
from test_sim_decks_batch_split import _request as _split_request
from test_sim_decks_batch_split import _run as _run_split
from test_sim_evidence_privacy import (
    _assert_clean,
    _batch_repo,
    _client_roots,
    _fake_s3_batch,
    _status_document,
    offenders,
)

_REPO_OUT = {"path": "out", "scope": "repo"}
_REPO_DEFAULT = {"path": ".klt/sim", "scope": "repo"}
_EXTERNAL = {"path": None, "scope": "external"}
_WORKER_OUTDIR = "/home/eda-runner/eda-output/artifacts"
_BANNER = b"ngspice-46 stub banner\n"


def _checkout(tmp_path: Path) -> Path:
    (tmp_path / ".git").mkdir()
    return tmp_path


def _assert_scoped(report: dict, expected: dict, *client_roots: object) -> None:
    assert report["outdir"] == expected
    assert offenders(report["outdir"], *_client_roots(*client_roots)) == []


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _failing_deck(tmp_path: Path) -> dict:
    request = deck_request(tmp_path, decks=[{"id": "u0", "deck": "deck.spice"}])
    (tmp_path / "deck.spice").write_text(
        "* stub-exit: 3\n* stub-emit-stderr: 5\n", encoding="utf-8"
    )
    return request


def _commands(tmp_path: Path) -> tuple[str, str]:
    """The command-list request and approvals, inside a checkout."""
    _checkout(tmp_path)
    return _request(tmp_path), _approvals(tmp_path)


class _RecordingFleet(_FakeFleet):
    """A fake fleet that keeps the worker's `report.json`, optionally
    rewritten as an older runner would have written it: `schema_version` 3
    and its own absolute `outdir`."""

    def __init__(self, status: dict, *, legacy_worker: bool = False):
        super().__init__(status)
        self.legacy_worker = legacy_worker
        self.worker_report: dict | None = None

    def collect(self, config, job_id, local_dir, **kwargs):
        super().collect(config, job_id, local_dir, **kwargs)
        path = os.path.join(local_dir, sb.BATCH_REPORT_FILENAME)
        with open(path, encoding="utf-8") as handle:
            worker_report = json.load(handle)
        if self.legacy_worker:
            worker_report["schema_version"] = 3
            worker_report["outdir"] = _WORKER_OUTDIR
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(worker_report, handle)
        self.worker_report = worker_report


# --------------------------------------------------------------------------- #
# deck list
# --------------------------------------------------------------------------- #


def test_the_walk_flags_the_absolute_string_the_field_used_to_carry(tmp_path):
    roots = _client_roots(tmp_path)
    assert [f.split(": ")[-1] for f in offenders(str(tmp_path / "out"), *roots)] == [
        "client absolute path"
    ]
    assert offenders(_REPO_OUT, *roots) == []


def test_deck_local_report_scopes_outdir_to_the_checkout(tmp_path):
    _checkout(tmp_path)
    report = run_local(tmp_path, deck_request(tmp_path))
    assert report["schema_version"] == 4
    _assert_scoped(report, _REPO_OUT, tmp_path)
    outdir, unit = tmp_path / "out", report["units"][0]
    assert (outdir / unit["stdout"]).read_bytes() == _BANNER
    assert (outdir / unit["stderr"]).read_bytes() == bytes(7)
    assert unit["deck_sha256"] == _sha256(outdir / "tt_27c" / "deck.spice")


def test_deck_default_outdir_is_relative_to_the_checkout_not_the_request(tmp_path):
    _checkout(tmp_path)
    runs = tmp_path / "runs"
    runs.mkdir()
    write_request(runs, deck_request(runs))
    report = sim.run_sim(str(runs / "request.json"), backend="local")
    assert report["outdir"] == {"path": "runs/.klt/sim", "scope": "repo"}
    assert (tmp_path / report["outdir"]["path"] / "tt_27c" / "stdout.bin").is_file()


@pytest.mark.parametrize("where", ["path", "symlink", "no-checkout"])
def test_deck_outdir_outside_the_checkout_is_null(tmp_path, tmp_path_factory, where):
    """An explicit directory outside the checkout, a symlink that resolves
    outside it, and a request with no checkout at all."""
    if where != "no-checkout":
        _checkout(tmp_path)
    outside = tmp_path_factory.mktemp("outside") / "run"
    given = outside
    if where == "symlink":
        outside.mkdir()
        given = tmp_path / "linked-out"
        given.symlink_to(outside, target_is_directory=True)
    write_request(tmp_path, deck_request(tmp_path))
    report = sim.run_sim(
        str(tmp_path / "request.json"), backend="local", artifacts_dir=str(given)
    )
    _assert_scoped(report, _EXTERNAL, tmp_path)
    assert (outside / "tt_27c" / "stdout.bin").is_file()


def test_deck_failure_report_is_scoped_like_a_pass(tmp_path):
    _checkout(tmp_path)
    report = run_local(tmp_path, _failing_deck(tmp_path))
    assert report["status"] == "error"
    assert report["units"][0]["exit_code"] == 3
    _assert_scoped(report, _REPO_OUT, tmp_path)
    assert (tmp_path / "out" / "u0" / "stderr.bin").read_bytes() == bytes(5)


def test_deck_remote_collection_reports_the_client_collection_directory(
    tmp_path, monkeypatch
):
    _checkout(tmp_path)
    install_fake_remote(monkeypatch, tmp_path)
    report = run_local(tmp_path, remote_deck_request(tmp_path))
    assert report["status"] == "pass"
    assert report["backend"] == "remote"
    _assert_scoped(report, _REPO_OUT, tmp_path)
    assert (tmp_path / "out" / report["units"][0]["stdout"]).read_bytes() == _BANNER


def test_deck_report_from_an_older_remote_worker_is_normalized(tmp_path, monkeypatch):
    _checkout(tmp_path)
    worker_outdir = "/home/eda-runner/job/.klt/sim"
    older = {
        **run_local(tmp_path, deck_request(tmp_path)),
        "schema_version": 3,
        "outdir": worker_outdir,
    }
    worker_units = json.loads(json.dumps(older["units"]))
    install_fake_remote(monkeypatch, tmp_path, report_override=older)
    monkeypatch.setattr(sd.remote_transport, "pull_artifacts", lambda **kwargs: None)
    report = run_local(tmp_path, remote_deck_request(tmp_path))
    assert report["schema_version"] == sim.SCHEMA_VERSION == 4
    _assert_scoped(report, _REPO_OUT, tmp_path)
    assert report["units"] == worker_units
    assert worker_outdir not in json.dumps(report)


def test_deck_batch_collection_reports_the_client_collection_directory(
    tmp_path, monkeypatch
):
    _checkout(tmp_path)
    fleet = install_fake_batch(
        monkeypatch, _RecordingFleet({"state": "done", "exit_code": "0"})
    )
    report = run_local(tmp_path, batch_deck_request(tmp_path))
    assert report["status"] == "pass"
    assert report["backend"] == "batch"
    assert os.path.isabs(fleet.worker_report["outdir"])
    assert not fleet.worker_report["outdir"].startswith(str(tmp_path))
    _assert_scoped(report, _REPO_OUT, tmp_path)
    outdir, unit = tmp_path / "out", report["units"][0]
    assert (outdir / unit["stdout"]).read_bytes() == _BANNER
    assert unit["deck_sha256"] == _sha256(outdir / unit["id"] / "deck.spice")
    assert report["environment"]["remote"]["job_id"].startswith("klt-sim-")


def test_deck_batch_report_from_an_older_worker_is_normalized(tmp_path, monkeypatch):
    _checkout(tmp_path)
    fleet = install_fake_batch(
        monkeypatch,
        _RecordingFleet({"state": "done", "exit_code": "0"}, legacy_worker=True),
    )
    report = run_local(tmp_path, batch_deck_request(tmp_path))
    assert fleet.worker_report["schema_version"] == 3
    assert fleet.worker_report["outdir"] == _WORKER_OUTDIR
    assert report["schema_version"] == 4
    _assert_scoped(report, _REPO_OUT, tmp_path)
    assert _WORKER_OUTDIR not in json.dumps(report)


def test_deck_batch_failure_report_is_scoped(tmp_path, monkeypatch):
    _checkout(tmp_path)
    fleet = _RecordingFleet({"state": "failed", "exit_code": "1", "detail": "boom"})
    fleet.fail_collect = True
    install_fake_batch(monkeypatch, fleet)
    report = run_local(tmp_path, batch_deck_request(tmp_path))
    assert report["status"] == "error"
    assert report["units"][0]["diagnostics"][0]["code"] == "batch_job_failed"
    _assert_scoped(report, _REPO_OUT, tmp_path)


def test_deck_single_job_attach_is_scoped(tmp_path, monkeypatch):
    _checkout(tmp_path)
    TestBatchAsync.install(monkeypatch, _FakeFleet({"state": "done", "exit_code": "0"}))
    request = batch_deck_request(tmp_path)
    submitted = TestBatchAsync.run(
        tmp_path, request, submit_only=True, artifacts_dir=str(tmp_path / "out")
    )
    report = TestBatchAsync.run(
        tmp_path,
        request,
        attach_job_id=submitted["job_id"],
        artifacts_dir=str(tmp_path / "out"),
    )
    assert report["status"] == "pass"
    _assert_scoped(report, _REPO_OUT, tmp_path)
    assert (tmp_path / "out" / report["units"][0]["stdout"]).read_bytes() == _BANNER


def test_deck_split_run_and_split_attach_are_scoped(tmp_path, monkeypatch):
    _checkout(tmp_path)
    _install_and_fleet(monkeypatch)
    report = _run_split(tmp_path, _split_request(tmp_path), max_units_per_job=2)
    assert report["environment"]["remote"]["split"] is True
    _assert_scoped(report, _REPO_OUT, tmp_path)
    attached = sim.run_sim(
        str(tmp_path / "request.json"),
        backend="batch",
        artifacts_dir=str(tmp_path / "out"),
        attach_job_id=str(tmp_path / "out" / sb.BATCH_SHARDS_FILENAME),
        max_units_per_job=2,
    )
    assert [unit["id"] for unit in attached["units"]] == [f"d{i}" for i in range(5)]
    _assert_scoped(attached, _REPO_OUT, tmp_path)


def test_deck_dry_run_and_submit_only_receipt_carry_no_outdir(tmp_path, monkeypatch):
    _checkout(tmp_path)
    write_request(tmp_path, deck_request(tmp_path))
    dry_run = sim.run_sim(str(tmp_path / "request.json"), backend="local", dry_run=True)
    TestBatchAsync.install(monkeypatch, _FakeFleet({"state": "done"}))
    receipt = TestBatchAsync.run(
        tmp_path,
        batch_deck_request(tmp_path),
        submit_only=True,
        artifacts_dir=str(tmp_path / "out"),
    )
    assert dry_run["dry_run"] is True
    assert "outdir" not in dry_run
    assert receipt["status"] == "submitted"
    assert receipt["schema_version"] == 1
    assert "outdir" not in receipt


# --------------------------------------------------------------------------- #
# command list
# --------------------------------------------------------------------------- #


def test_commands_local_outdir_is_scoped(tmp_path):
    request, approvals = _commands(tmp_path)
    report = sim.run_sim(request, backend="local", command_approvals=approvals)
    assert report["schema_version"] == 4
    assert report["status"] == "pass"
    assert report["outdir"] == _REPO_DEFAULT
    assert (tmp_path / ".klt" / "sim" / "u1" / "out.txt").read_text() == "made\n"


def test_commands_local_failure_report_is_scoped(tmp_path):
    _checkout(tmp_path)
    request = _write(
        tmp_path / "req.json",
        {"commands": [{"id": "u1", "argv": ["sh", "-c", "exit 3"]}]},
    )
    approvals = _write(
        tmp_path / "ap.json",
        {
            "schema_version": 1,
            "approvals": [
                {
                    "id": "a",
                    "interpreter": "sh",
                    "allowed_arguments": [["-c", "exit 3"]],
                }
            ],
        },
    )
    report = sim.run_sim(
        request,
        backend="local",
        command_approvals=approvals,
        artifacts_dir=str(tmp_path / "out"),
    )
    assert report["status"] == "error"
    assert report["units"][0]["exit_code"] == 3
    _assert_scoped(report, _REPO_OUT, tmp_path)


def test_commands_batch_outdir_is_scoped(tmp_path, fake, no_local_run):
    request, approvals = _commands(tmp_path)
    fake.outputs = _unit_outputs()
    report = sim.run_sim(
        request,
        backend="batch",
        command_approvals=approvals,
        artifacts_dir=str(tmp_path / "out"),
    )
    assert report["status"] == "pass"
    assert report["backend"] == "batch"
    _assert_scoped(report, _REPO_OUT, tmp_path)
    assert (tmp_path / "out" / "u1" / "out.txt").read_text() == "made\n"
    assert report["environment"]["remote"]["job_id"].startswith("klt-commands-")


@pytest.mark.parametrize("failure", ["unit", "submit"])
def test_commands_batch_failure_report_is_scoped(tmp_path, fake, no_local_run, failure):
    request, approvals = _commands(tmp_path)
    if failure == "unit":
        fake.outputs = _unit_outputs(rc=2)
    else:
        fake.failures["job.json"] = fake_completed(returncode=1, stderr="AccessDenied")
    report = sim.run_sim(
        request,
        backend="batch",
        command_approvals=approvals,
        artifacts_dir=str(tmp_path / "out"),
    )
    assert report["status"] == "error"
    _assert_scoped(report, _REPO_OUT, tmp_path)


# --------------------------------------------------------------------------- #
# the CLI: JSON stdout, the saved copy and the text rendering
# --------------------------------------------------------------------------- #


def _deck_argv(tmp_path: Path) -> list[str]:
    _checkout(tmp_path)
    write_request(tmp_path, deck_request(tmp_path))
    return ["sim", str(tmp_path / "request.json"), "--backend", "local"]


def _commands_argv(tmp_path: Path) -> list[str]:
    request, approvals = _commands(tmp_path)
    return ["sim", request, "--backend", "local", "--command-approvals", approvals]


@pytest.mark.parametrize("mode", ["decks", "commands"])
def test_cli_json_stdout_and_saved_report_carry_the_scoped_outdir(
    tmp_path, capsys, mode
):
    argv = (_commands_argv if mode == "commands" else _deck_argv)(tmp_path)
    out = tmp_path / "out"
    assert main([*argv, "--format", "json", "--outdir", str(out)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["mode"] == mode
    assert report == json.loads((out / "report.json").read_text(encoding="utf-8"))
    _assert_scoped(report, _REPO_OUT, tmp_path)


def test_cli_text_prints_the_real_directory_for_repo_and_external_outdirs(
    tmp_path, tmp_path_factory, capsys
):
    argv = _deck_argv(tmp_path)
    assert main([*argv, "--format", "text"]) == 0
    assert f"outdir: {tmp_path / '.klt' / 'sim'}" in capsys.readouterr().out
    outside = tmp_path_factory.mktemp("outside") / "run"
    assert main([*argv, "--format", "text", "--outdir", str(outside)]) == 0
    assert f"outdir: {outside}" in capsys.readouterr().out
    saved = json.loads((outside / "report.json").read_text(encoding="utf-8"))
    assert saved["outdir"] == _EXTERNAL


def test_cli_exit_codes_are_unchanged(tmp_path, capsys):
    _checkout(tmp_path)
    write_request(tmp_path, _failing_deck(tmp_path))
    argv = ["sim", str(tmp_path / "request.json"), "--backend", "local"]
    assert main([*argv, "--format", "json"]) == 4
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "error"
    assert report["units"][0]["exit_code"] == 3
    _assert_scoped(report, _REPO_DEFAULT, tmp_path)
    assert main([*argv, "--format", "text", "--outdir", str(tmp_path / "again")]) == 4


def test_corner_report_moves_to_version_4_with_its_own_fields_unchanged(
    tmp_path, monkeypatch
):
    _, request_path, _ = _batch_repo(tmp_path)
    _fake_s3_batch(tmp_path, monkeypatch, _status_document())
    report = sim.run_sim(str(request_path))
    assert report["schema_version"] == 4
    assert report["netlist"] == {"path": "body.spice", "scope": "repo"}
    assert "outdir" not in report
    _assert_clean(report, *_client_roots(tmp_path))
