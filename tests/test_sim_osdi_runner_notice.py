"""``klt sim`` says which ``options.osdi_preload`` strings the *runner* resolves
(issue #11825).

A literal ``$PDK_ROOT/<rel>`` entry, or one under ``models.pdk_root``, is
forwarded to the worker as written: it is neither staged nor checked here, even
under ``options.stage_model_inputs``. Without a notice a ``--dry-run`` reads as
complete and the job fails on an image that lacks the file.

Nothing here touches a fleet, SSH or S3: the batch configuration is removed,
every transport call fails the test, and the off-host backends are stubs.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from test_sim import _isolate_pdk_search
from test_sim_osdi_pdk_relative import ENTRY, REL, VARIANT, _install
from test_sim_osdi_settle import _capture_decks, _osdi_request, _write_osdi

pytestmark = pytest.mark.usefixtures(
    "bare_name_ngspice_resolution", "real_build_identity_git"
)

BAKED = "$PDK_ROOT/img/a.osdi"
BRACED = "${PDK_ROOT}/img/b.osdi"


@pytest.fixture(autouse=True)
def no_fleet(monkeypatch):
    for name in (sb.MAX_JOB_SECONDS_ENV, sb.PROVISION_SCRIPT_ENV, sb.BUCKET_ENV):
        monkeypatch.delenv(name, raising=False)

    def refuse(*args, **kwargs):
        raise AssertionError("no job may be submitted or launched")

    for call in ("submit_job", "launch_job", "poll_status", "collect_outputs"):
        monkeypatch.setattr(sb, call, refuse)


@pytest.fixture
def store(tmp_path, monkeypatch):
    """The client's PDK install, reached through ``$PDK_ROOT``."""
    root = tmp_path / "store"
    _install(root)
    _isolate_pdk_search(monkeypatch, [])
    monkeypatch.setenv("PDK_ROOT", str(root))
    return root


def _request(tmp_path, entries, *, stage=True, models=None):
    _write_osdi(tmp_path)
    path = _osdi_request(tmp_path, entries, models=models or {"pdk": VARIANT})
    doc = json.loads(path.read_text())
    doc["options"]["stage_model_inputs"] = stage
    path.write_text(json.dumps(doc))
    return path


def _osdi_lines(lines):
    return [line for line in lines if "osdi_preload" in line]


def _assert_names(line, index, entry):
    assert f"options.osdi_preload[{index}] {entry!r} resolves on the runner" in line
    assert "not staged or checked" in line


@pytest.mark.parametrize("backend", ["batch", "remote"])
def test_dry_run_names_only_the_runner_resolved_entries(
    tmp_path, store, capsys, backend
):
    path = _request(tmp_path, [BAKED, "psp103.osdi", ENTRY, BRACED])

    report = sim.run_sim(str(path), backend=backend, dry_run=True)

    assert report["status"] == "valid"
    notices = _osdi_lines(report["warnings"])
    assert len(notices) == 2
    _assert_names(notices[0], 0, BAKED)
    _assert_names(notices[1], 3, BRACED)
    assert all('{"pdk_relative": ' in notice for notice in notices)
    assert [f["name"] for f in report["staged_files"] if f["kind"] == "osdi"] == [
        "psp103.osdi",
        "device.osdi",
    ]
    # The report carries it: a dry run does not also print it.
    assert "osdi_preload" not in capsys.readouterr().err


@pytest.mark.parametrize("backend", ["batch", "remote"])
def test_dry_run_names_an_entry_under_models_pdk_root(tmp_path, store, backend):
    entry = "/nonexistent-runner-pdk/img/a.osdi"
    path = _request(
        tmp_path,
        ["psp103.osdi", entry],
        models={"pdk_root": "/nonexistent-runner-pdk"},
    )

    report = sim.run_sim(str(path), backend=backend, dry_run=True)

    (notice,) = _osdi_lines(report["warnings"])
    _assert_names(notice, 1, entry)


def test_without_staging_the_notice_offers_no_staging_remedy(tmp_path, store):
    path = _request(tmp_path, [BAKED, ENTRY], stage=False)

    report = sim.run_sim(str(path), backend="batch", dry_run=True)

    # The unstaged object already asks for the runner's install: not named.
    (notice,) = _osdi_lines(report["warnings"])
    _assert_names(notice, 0, BAKED)
    assert "pdk_relative" not in notice


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_dry_run_cli_shows_the_notice(tmp_path, store, capsys, fmt):
    path = _request(tmp_path, [BAKED])

    code = main(["sim", str(path), "--backend", "batch", "--dry-run", "--format", fmt])

    out = capsys.readouterr().out
    assert code == 0
    if fmt == "json":
        (line,) = _osdi_lines(json.loads(out)["warnings"])
    else:
        (line,) = _osdi_lines(out.splitlines())
        assert line.startswith("  warning: ")
    _assert_names(line, 0, BAKED)


@pytest.mark.parametrize("dry_run", [True, False])
@pytest.mark.parametrize("backend", ["local", "local-parallel", "host-default"])
def test_no_notice_for_a_run_that_stays_on_this_host(
    tmp_path, store, monkeypatch, capsys, backend, dry_run
):
    path = _request(tmp_path, [f"$PDK_ROOT/{VARIANT}/{REL}", "psp103.osdi"])
    _capture_decks(monkeypatch)
    if backend == "host-default":
        # One corner under `$KLT_SIM_BACKEND=batch` steps back to local.
        monkeypatch.setenv(sim.BACKEND_ENV, "batch")

    report = sim.run_sim(
        str(path),
        backend=None if backend == "host-default" else backend,
        dry_run=dry_run,
    )

    assert not _osdi_lines(report.get("warnings", []))
    assert "resolves on the runner" not in capsys.readouterr().err


@pytest.mark.parametrize("backend", ["batch", "remote"])
def test_real_run_says_it_before_dispatch_even_under_format_json(
    tmp_path, store, monkeypatch, capsys, backend
):
    entries = [BAKED, "psp103.osdi"]
    path = _request(tmp_path, entries)
    at_dispatch: dict = {}

    def job_fails(*args, **kwargs):
        at_dispatch["stderr"] = capsys.readouterr().err
        at_dispatch["entries"] = kwargs["request"]["options"]["osdi_preload"]
        raise sim.SimError("the job failed")

    monkeypatch.setitem(sim._BACKENDS, backend, job_fails)

    code = main(["sim", str(path), "--backend", backend, "--format", "json"])

    assert code == 1
    (line,) = _osdi_lines(at_dispatch["stderr"].splitlines())
    assert line.startswith("klt sim: notice: ")
    _assert_names(line, 0, BAKED)
    assert at_dispatch["entries"] == entries


def test_submit_only_says_it_before_submission(tmp_path, store, monkeypatch, capsys):
    path = _request(tmp_path, [BAKED])
    at_submit: dict = {}

    def submit(**kwargs):
        at_submit["stderr"] = capsys.readouterr().err
        return {"status": "submitted"}

    monkeypatch.setattr(sim, "_submit_batch_only", submit)

    sim.run_sim(str(path), backend="batch", submit_only=True)

    (line,) = _osdi_lines(at_submit["stderr"].splitlines())
    _assert_names(line, 0, BAKED)


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_batch_set_dry_run_names_the_entry_in_the_member_plan(
    tmp_path, store, monkeypatch, capsys, fmt
):
    # The set preflight wants a configured fleet; it contacts and runs neither.
    script = tmp_path / "provision.sh"
    script.write_text("exit 1\n")
    monkeypatch.setenv(sb.PROVISION_SCRIPT_ENV, str(script))
    monkeypatch.setenv(sb.BUCKET_ENV, "no-such-bucket")
    path = _request(tmp_path, [BAKED, "psp103.osdi"])

    code = main(["sim", "--batch-set", str(path), "--dry-run", "--format", fmt])

    captured = capsys.readouterr()
    assert code == 0
    if fmt == "json":
        (member,) = json.loads(captured.out)["requests"]
        (line,) = _osdi_lines(member["plan"]["warnings"])
    else:
        (line,) = _osdi_lines(captured.out.splitlines())
        assert line.startswith("    warning: ")
    _assert_names(line, 0, BAKED)
    assert "osdi_preload" not in captured.err
