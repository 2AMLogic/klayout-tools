"""Issue #9181: a deck-list request that pins ``engine_version``, under
``--submit-only`` and ``--dry-run``.

The deck dispatcher passed every document :func:`sim_decks.run_deck_request`
returns to the same off-host pin comparison, whose input is the collected
report's ``environment.engine_version``. A submit receipt and a dry-run plan
carry none, so ``--submit-only`` launched the job and *then* exited
``engine_version_unmet`` (after the spend, with the job id on stderr only),
and a pinned deck request could not be dry-run at all. The comparison is now
made only where an execution report was collected: a blocking run and
``--attach``. Both still fail closed on a missing or mismatching version
(issue #3625), and the preflight refusals a submit or a dry run can make --
a malformed pin, a staging failure, a pin every published image excludes --
are unchanged.

Lives beside ``tests/test_sim_decks.py``: that module sits at its file-size
ratchet ceiling. The fake fleet and the async call log are the same ones
(``test_sim_decks._FakeFleet``, ``test_sim_decks.TestBatchAsync.install``): no
test here touches AWS, SSH or S3. ``RUNNER_VERSION`` is the stub engine's
major (``ngspice-46 stub banner``): the ``environment.engine_version`` of a
report the fake fleet collects, unless a test's fleet says otherwise.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

import test_sim_decks
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from klayout_tools.cli.parser import create_parser
from test_sim_decks import (
    _FakeFleet,
    batch_deck_request,
    remote_deck_request,
    write_request,
    write_stub_engine,
)

RUNNER_VERSION = "46"
_DONE = {"state": "done", "exit_code": "0"}
_RECEIPT_KEYS = {
    "schema_version",
    "status",
    "job_id",
    "bucket",
    "region",
    "jobs_prefix",
    "job_uri",
    "launched_at",
    "request_sha256",
    "unit_count",
    "job_ceiling",
}
_FLAGS = [["--dry-run"], ["--submit-only"]]


def _pinned(tmp_path: Path, **overrides) -> dict:
    return batch_deck_request(tmp_path, engine_version=RUNNER_VERSION, **overrides)


def _install(monkeypatch, fleet: _FakeFleet) -> list[str]:
    """The async-flow fake fleet and its transport call log (``submit``,
    ``launch``, ``poll``, ``collect``, in order)."""
    return test_sim_decks.TestBatchAsync.install(monkeypatch, fleet)


def _fleet_reporting(version: str | None) -> _FakeFleet:
    """A fake fleet whose collected report names the runner's ngspice
    ``version`` -- ``None`` leaves the report with no ``engine_version``, as a
    runner too old to know the field reports."""
    fleet = _FakeFleet(dict(_DONE))
    collect = fleet.collect

    def collect_naming_version(config, job_id, local_dir, **kwargs):
        collect(config, job_id, local_dir, **kwargs)
        path = Path(local_dir, sb.BATCH_REPORT_FILENAME)
        report = json.loads(path.read_text(encoding="utf-8"))
        if version is None:
            report["environment"].pop("engine_version", None)
        else:
            report["environment"]["engine_version"] = version
        path.write_text(json.dumps(report), encoding="utf-8")

    fleet.collect = collect_naming_version
    return fleet


def _publish_images(monkeypatch, *ngspice_versions: str) -> None:
    """A published AMI manifest whose every image runs this client's own klt
    (so the version and feature gates stay out of the way) and the given
    ngspice versions."""
    client = sb._provenance.klt_version()
    images = [
        dict(
            pdk="sky130A",
            region="r",
            ami_id=str(n),
            klt_version=client,
            klt_ref=None,
            ngspice_version=version,
        )
        for n, version in enumerate(ngspice_versions)
    ]
    monkeypatch.setattr(sb.BatchConfig, "runner_identities", lambda *a: images)


def _cli(capsys, *argv: str, fmt: str = "json") -> tuple[int, Any, Any]:
    """``klt sim <argv> --format <fmt>`` in-process: the exit code, the stdout
    payload (parsed under ``json``) and the stderr payload (the error envelope
    under ``json``, else the text). ``None`` for an empty stream."""
    code = main(["sim", *argv, "--format", fmt])
    captured = capsys.readouterr()

    def payload(text: str) -> Any:
        if not text.strip():
            return None
        if fmt != "json":
            return text
        try:
            return json.loads(text)
        except json.JSONDecodeError:  # stderr advice beside a clean stdout
            return text

    return code, payload(captured.out), payload(captured.err)


def _submit(tmp_path: Path, capsys, request: dict) -> dict:
    """``--submit-only`` the already-written ``request`` path; its receipt."""
    path = str(write_request(tmp_path, request))
    code, receipt, _ = _cli(capsys, path, "--backend", "batch", "--submit-only")
    assert code == 0
    assert receipt["status"] == "submitted"
    return receipt


def test_submit_only_prints_the_usual_receipt_and_launches_once(
    tmp_path, monkeypatch, capsys
):
    write_stub_engine(tmp_path)
    calls = _install(monkeypatch, _FakeFleet(dict(_DONE)))
    path = str(write_request(tmp_path, _pinned(tmp_path)))

    code, receipt, stderr = _cli(capsys, path, "--backend", "batch", "--submit-only")

    assert code == 0
    assert stderr is None
    assert receipt["status"] == "submitted"
    assert receipt["job_id"].startswith("klt-sim-")
    assert receipt["unit_count"] == 2
    assert receipt["bucket"] == "fake-bucket"
    assert set(receipt) == _RECEIPT_KEYS
    assert calls == ["submit", "launch"]

    control = tmp_path / "control.json"
    control.write_text(json.dumps(batch_deck_request(tmp_path)), encoding="utf-8")
    code, unpinned, _ = _cli(
        capsys, str(control), "--backend", "batch", "--submit-only"
    )
    assert code == 0
    assert set(unpinned) == set(receipt)
    assert calls == ["submit", "launch"] * 2


def test_submit_only_text_mode_prints_the_job_id(tmp_path, monkeypatch, capsys):
    """The text receipt puts the job id on stdout, where a caller reads it."""
    write_stub_engine(tmp_path)
    _install(monkeypatch, _FakeFleet(dict(_DONE)))
    path = str(write_request(tmp_path, _pinned(tmp_path)))

    code, text, _ = _cli(
        capsys, path, "--backend", "batch", "--submit-only", fmt="text"
    )

    assert code == 0
    first, _, poll_with = text.strip().splitlines()
    job_id = first.split()[1]
    assert job_id.startswith("klt-sim-")
    assert first == f"submitted: {job_id}  units: 2"
    assert poll_with == f"poll with: klt sim <request> --job-status {job_id}"


def test_attach_collects_the_submitted_job_and_passes_the_pin(
    tmp_path, monkeypatch, capsys
):
    """The receipt's ``job_id`` is usable: attaching collects the job the
    submit launched -- no second submission -- and the collected report's
    version settles the pin."""
    write_stub_engine(tmp_path)
    calls = _install(monkeypatch, _FakeFleet(dict(_DONE)))
    path = str(write_request(tmp_path, _pinned(tmp_path)))

    _, receipt, _ = _cli(capsys, path, "--backend", "batch", "--submit-only")
    calls.clear()
    code, report, _ = _cli(
        capsys,
        path,
        "--backend",
        "batch",
        "--attach",
        receipt["job_id"],
        "-o",
        str(tmp_path / "attached"),
    )

    assert code == 0
    assert report["mode"] == "decks"
    assert report["status"] == "pass"
    assert report["environment"]["engine_version"] == RUNNER_VERSION
    assert calls == ["poll", "collect"]


def _collect_pinned(
    tmp_path, monkeypatch, capsys, *, reported: str | None, attach: bool
) -> tuple[int, Any, list[str]]:
    """Blocking-run or ``--attach``-collect a pinned deck job whose collected
    report names ``reported``; the exit code, the payload and the transport
    calls the collection made (the submit behind an attach is not logged)."""
    write_stub_engine(tmp_path)
    calls = _install(monkeypatch, _fleet_reporting(reported))
    request = _pinned(tmp_path)
    path = str(write_request(tmp_path, request))
    argv = [path, "--backend", "batch"]
    if attach:
        submitted = _submit(tmp_path, capsys, request)
        calls.clear()
        argv += ["--attach", submitted["job_id"]]
    code, payload, stderr = _cli(capsys, *argv, "-o", str(tmp_path / "collected"))
    return code, payload if code == 0 else stderr, calls


@pytest.mark.parametrize("attach", [False, True], ids=["blocking", "attach"])
def test_a_matching_collected_version_passes_the_pin(
    tmp_path, monkeypatch, capsys, attach
):
    code, report, calls = _collect_pinned(
        tmp_path, monkeypatch, capsys, reported=RUNNER_VERSION, attach=attach
    )

    assert code == 0
    assert report["status"] == "pass"
    assert report["environment"]["engine_version"] == RUNNER_VERSION
    assert calls == (
        ["poll", "collect"] if attach else ["submit", "launch", "poll", "collect"]
    )


@pytest.mark.parametrize("attach", [False, True], ids=["blocking", "attach"])
@pytest.mark.parametrize(
    ("reported", "detail"),
    [("42", "found ngspice 42"), (None, "reported no ngspice version")],
    ids=["mismatch", "missing"],
)
def test_a_missing_or_mismatching_collected_version_fails_closed(
    tmp_path, monkeypatch, capsys, attach, reported, detail
):
    """Issue #3625: a collected report is still compared; no version
    (#11029) or a mismatching one fails closed."""
    code, envelope, calls = _collect_pinned(
        tmp_path, monkeypatch, capsys, reported=reported, attach=attach
    )

    expected = "engine_version_" + ("unmet" if reported else "unreported")
    assert (code, envelope["error"]["code"]) == (1, expected)
    assert f"request requires ngspice {RUNNER_VERSION}" in envelope["error"]["message"]
    assert detail in envelope["error"]["message"]
    assert calls[-2:] == ["poll", "collect"]


def test_an_unpinned_run_does_not_compare_the_collected_version(
    tmp_path, monkeypatch, capsys
):
    """Control: without a pin the same missing version is nobody's refusal."""
    write_stub_engine(tmp_path)
    calls = _install(monkeypatch, _fleet_reporting(None))
    path = str(write_request(tmp_path, batch_deck_request(tmp_path)))

    code, report, _ = _cli(
        capsys, path, "--backend", "batch", "-o", str(tmp_path / "collected")
    )

    assert code == 0
    assert report["status"] == "pass"
    assert "engine_version" not in report["environment"]
    assert calls == ["submit", "launch", "poll", "collect"]


@pytest.mark.parametrize(
    ("backend", "collector"),
    [("batch", "a blocking run or --attach"), ("remote", "the blocking run")],
    ids=["batch", "remote"],
)
def test_dry_run_is_valid_and_says_when_the_pin_is_checked(
    tmp_path, monkeypatch, capsys, backend, collector
):
    """An off-host plan is valid and defers the pin to whoever collects the
    job; ``--attach`` exists on ``batch`` only."""
    write_stub_engine(tmp_path)
    calls = _install(monkeypatch, _FakeFleet(dict(_DONE)))
    fixture = batch_deck_request if backend == "batch" else remote_deck_request
    path = str(
        write_request(tmp_path, fixture(tmp_path, engine_version=RUNNER_VERSION))
    )

    code, plan, stderr = _cli(capsys, path, "--backend", backend, "--dry-run")

    assert code == 0
    assert stderr is None
    assert plan["dry_run"] is True
    assert plan["status"] == "valid"
    assert plan["mode"] == "decks"
    assert plan["backend"] == backend
    assert plan["unit_count"] == 2
    assert [u["id"] for u in plan["units"]] == ["tt_27c", "ss_125c"]
    assert plan["staged_files"]
    (warning,) = plan["warnings"]
    assert f"engine_version pin {RUNNER_VERSION}" in warning
    assert "collected" in warning
    assert f"{backend} runner" in warning
    assert collector in warning
    assert ("--attach" in warning) is (backend == "batch")
    assert calls == []
    assert not (tmp_path / ".klt").exists()


def test_unpinned_dry_run_is_unchanged(tmp_path, monkeypatch, capsys):
    """Control: an unpinned plan keeps its exact shape, ``warnings`` empty."""
    write_stub_engine(tmp_path)
    calls = _install(monkeypatch, _FakeFleet(dict(_DONE)))
    path = str(write_request(tmp_path, batch_deck_request(tmp_path)))

    code, plan, _ = _cli(capsys, path, "--backend", "batch", "--dry-run")

    assert code == 0
    assert plan["status"] == "valid"
    assert plan["warnings"] == []
    assert calls == []


def test_dry_run_text_mode_prints_the_deferred_pin(tmp_path, monkeypatch, capsys):
    write_stub_engine(tmp_path)
    calls = _install(monkeypatch, _FakeFleet(dict(_DONE)))
    path = str(write_request(tmp_path, _pinned(tmp_path)))

    code, text, _ = _cli(capsys, path, "--backend", "batch", "--dry-run", fmt="text")

    assert code == 0
    assert "klt sim --dry-run: valid (2 unit(s), engine=ngspice, backend=batch)" in text
    (line,) = [ln for ln in text.splitlines() if ln.startswith("  warning: ")]
    assert f"engine_version pin {RUNNER_VERSION}" in line
    assert "collected" in line
    assert calls == []


@pytest.mark.parametrize("found", [RUNNER_VERSION, "42"])
def test_local_dry_run_still_probes_the_pin(tmp_path, monkeypatch, capsys, found):
    """Only an off-host plan defers: a local backend's engine is probed here
    before the plan, so nothing is left for a collection to check."""
    write_stub_engine(tmp_path)
    monkeypatch.setattr(sim, "_probe_engine_version", lambda *_: found)
    path = str(write_request(tmp_path, _pinned(tmp_path)))

    code, payload, stderr = _cli(capsys, path, "--backend", "local", "--dry-run")

    if found == RUNNER_VERSION:
        assert code == 0
        assert payload["status"] == "valid"
        assert payload["warnings"] == []
        return
    assert code == 1
    assert stderr["error"]["code"] == sim.ENGINE_VERSION_UNMET_CODE
    assert f"found ngspice {found}" in stderr["error"]["message"]


@pytest.mark.parametrize("flags", _FLAGS, ids=lambda f: f[0])
def test_a_pin_every_published_image_excludes_is_refused_before_any_transport_call(
    tmp_path, monkeypatch, capsys, flags
):
    """The pre-submit manifest check (issue #5851) still gates both flags."""
    write_stub_engine(tmp_path)
    _publish_images(monkeypatch, "42", "45.2")
    calls = _install(monkeypatch, _FakeFleet(dict(_DONE)))
    path = str(write_request(tmp_path, _pinned(tmp_path)))

    code, stdout, envelope = _cli(capsys, path, "--backend", "batch", *flags)

    assert code == 1
    assert stdout is None
    assert envelope["error"]["code"] == sim.ENGINE_VERSION_UNMET_CODE
    assert f"request requires ngspice {RUNNER_VERSION}" in envelope["error"]["message"]
    assert "the request was not submitted" in envelope["error"]["message"]
    assert calls == []


@pytest.mark.parametrize("flags", _FLAGS, ids=lambda f: f[0])
@pytest.mark.parametrize("bad", [44, "v46", "46.2.1", ""])
def test_a_malformed_pin_still_fails_in_preflight(
    tmp_path, monkeypatch, capsys, flags, bad
):
    write_stub_engine(tmp_path)
    calls = _install(monkeypatch, _FakeFleet(dict(_DONE)))
    path = str(
        write_request(tmp_path, batch_deck_request(tmp_path, engine_version=bad))
    )

    code, stdout, envelope = _cli(capsys, path, "--backend", "batch", *flags)

    assert code == 1
    assert stdout is None
    assert "MAJOR" in envelope["error"]["message"]
    assert calls == []


@pytest.mark.parametrize("flags", _FLAGS, ids=lambda f: f[0])
def test_a_staging_failure_still_fails_in_preflight(
    tmp_path, monkeypatch, capsys, flags
):
    request = _pinned(tmp_path)
    (tmp_path / "deck.spice").unlink()
    calls = _install(monkeypatch, _FakeFleet(dict(_DONE)))
    path = str(write_request(tmp_path, request))

    code, stdout, envelope = _cli(capsys, path, "--backend", "batch", *flags)

    assert code == 1
    assert stdout is None
    assert "deck.spice" in envelope["error"]["message"]
    assert calls == []


def _sim_parser() -> argparse.ArgumentParser:
    parser = create_parser()
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return action.choices["sim"]
    raise AssertionError("klt registers its verbs through add_subparsers")


def test_submit_only_help_names_the_batch_set_refusal():
    """The rendered entry is pinned by ``tests/data/cli_help/sim.txt``
    (``test_cli_help_snapshot.py``); this reads the flag's own text."""
    flag = next(
        action
        for action in _sim_parser()._actions
        if "--submit-only" in action.option_strings
    )
    assert (
        "Refused with --batch-set, --resume, --plot, or a non-batch backend"
        in flag.help
    )


def test_batch_set_refuses_submit_only(tmp_path, capsys):
    """The refusal the help names is the behaviour."""
    path = str(write_request(tmp_path, _pinned(tmp_path)))

    code, stdout, envelope = _cli(
        capsys, "--batch-set", path, "--submit-only", "--max-in-flight", "1"
    )

    assert code == 2
    assert stdout is None
    assert envelope["error"]["message"] == (
        "--batch-set cannot be combined with --submit-only"
    )
