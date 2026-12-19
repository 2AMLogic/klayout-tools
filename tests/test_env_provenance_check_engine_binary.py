"""``klt env-provenance check-engine`` on binary-backed reports (issue
#8511): selecting and probing the standalone KLayout application the way
``klt drc --engine klayout`` does (``drc_klayout_app.py``, issues #4950 and
#5660), and never needing an application for a wheel-backed batch.

The probe and the resolution order live once, in the ``shared-core`` module
``klayout_app.py`` (issue #8726), imported by ``drc_klayout_app.py``,
``env_provenance_check_engine.py`` and ``runset_launch.py`` without any
cross-verb edge; the tests here pin that all three answer identically,
``$KLT_KLAYOUT_PROBE_TIMEOUT_S`` included.
"""

from __future__ import annotations

import json
import subprocess

import pytest

from helpers.env_provenance_check_engine import (
    RECORDED_APP,
    RECORDED_WHEEL,
    binary_report,
    fake_klayout,
    run_json,
    set_app,
    set_reinstallable,
    set_wheel,
    wheel_report,
)
from klayout_tools import drc_klayout_app, runset_launch
from klayout_tools import env_provenance_check_engine as ce
from klayout_tools.cli import main


@pytest.fixture(autouse=True)
def no_binary_override(monkeypatch):
    monkeypatch.delenv("KLT_KLAYOUT_BINARY", raising=False)


@pytest.fixture
def wheel(monkeypatch):
    """Make the running pip wheel report ``version``."""

    def set_(version):
        set_wheel(monkeypatch, version)

    return set_


@pytest.fixture
def app(monkeypatch):
    """Make the selected application's ``-v`` probe report ``version``;
    ``app.calls`` lists every probed executable."""

    def set_(version, at="/usr/bin/klayout"):
        set_.calls = set_app(monkeypatch, version, at=at)

    set_.calls = []
    return set_


@pytest.fixture
def reinstallable(monkeypatch):
    set_reinstallable(monkeypatch)


def test_wheel_backed_batch_never_probes_the_application(
    tmp_path, capsys, wheel, monkeypatch, reinstallable
):
    """No ``klayout`` install is needed to check a wheel-backed report, so
    none is looked for. The running wheel is pinned, so the check does not
    depend on the installed patch version."""
    wheel("0.30.13")

    def forbidden(binary):
        raise AssertionError(f"probed {binary} for a wheel-backed batch")

    monkeypatch.setattr(ce, "_klayout_app_version", forbidden)
    good = wheel_report(tmp_path / "a.json", "0.30.13")
    bad = wheel_report(tmp_path / "b.json", "0.0.0")
    _, payload = run_json(capsys, good, bad)
    assert payload["status"] == "mismatch"
    assert payload["environment"] == {
        "klayout_wheel_version": "0.30.13",
        "klayout_binary": None,
        "klayout_binary_version": None,
    }


def test_flag_then_env_then_path_select_the_application(
    tmp_path, capsys, wheel, app, monkeypatch, reinstallable
):
    """The same order ``--engine klayout`` resolves in: the explicit flag,
    then ``$KLT_KLAYOUT_BINARY`` (empty is ignored), then ``PATH``."""
    wheel(RECORDED_WHEEL)
    flag_exe = fake_klayout(tmp_path / "flag-klayout", "x")
    env_exe = fake_klayout(tmp_path / "env-klayout", "x")
    path = binary_report(tmp_path / "drc.json")
    app(RECORDED_APP, at="/opt/klayout/bin/klayout")
    monkeypatch.setenv("KLT_KLAYOUT_BINARY", env_exe)

    _, payload = run_json(capsys, path, "--klayout-binary", flag_exe)
    assert app.calls == [flag_exe]
    assert payload["environment"]["klayout_binary"] == flag_exe

    app.calls.clear()
    _, payload = run_json(capsys, path)
    assert app.calls == [env_exe]
    assert payload["environment"]["klayout_binary"] == env_exe

    app.calls.clear()
    monkeypatch.setenv("KLT_KLAYOUT_BINARY", "")
    _, payload = run_json(capsys, path)
    assert app.calls == ["klayout"]
    assert payload["environment"]["klayout_binary"] == "/opt/klayout/bin/klayout"


@pytest.mark.parametrize("via", ["flag", "env"])
def test_unrunnable_override_is_an_error_naming_its_source(
    tmp_path, capsys, wheel, monkeypatch, via
):
    """An override believed to be in force but not runnable never falls back
    to ``PATH`` -- the same contract as ``--engine klayout``."""
    wheel(RECORDED_WHEEL)
    path = binary_report(tmp_path / "drc.json")
    missing = str(tmp_path / "nope")
    argv = []
    if via == "flag":
        argv = ["--klayout-binary", missing]
    else:
        monkeypatch.setenv("KLT_KLAYOUT_BINARY", missing)
    code = main(["env-provenance", "check-engine", path, *argv, "--format", "json"])
    captured = capsys.readouterr()
    assert code == 1
    assert not captured.out
    message = json.loads(captured.err)["error"]["message"]
    source = "--klayout-binary" if via == "flag" else "$KLT_KLAYOUT_BINARY"
    assert message.startswith(f"{source} does not name a runnable klayout binary")


def test_unrunnable_override_is_an_error_even_for_a_wheel_only_batch(
    tmp_path, capsys, wheel, monkeypatch
):
    """A named override is a claim about the environment: a typo fails fast
    rather than being ignored because no file needed it."""
    wheel("0.30.13")
    monkeypatch.setenv("KLT_KLAYOUT_BINARY", str(tmp_path / "nope"))
    path = wheel_report(tmp_path / "drc.json", "0.30.13")
    assert main(["env-provenance", "check-engine", path, "--format", "json"]) == 1


def _probes():
    """Every ``klayout -v`` probe entry point, keyed by its verb."""
    return {
        "drc": drc_klayout_app._klayout_app_version,
        "check-engine": ce._klayout_app_version,
        "runset": runset_launch.application_version,
    }


def _script(path, body):
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)
    return str(path)


@pytest.mark.parametrize(
    "body, expected",
    [
        ("echo 'KLayout 0.30.14, some build info'", "0.30.14"),
        ("echo 'KLayout 0.30.14.1'", "0.30.14.1"),  # no 4th-component truncation
        ("echo '0.30'", "0.30"),
        ("echo 'KLayout 0.30.14' >&2", "0.30.14"),  # stderr is scanned too
        ("echo 'KLayout 0.30.14'; exit 2", None),  # non-zero exit is rejected
        ("echo 'no version here'", None),
        (r"printf '\377' >&2; exit 2", None),
        (r"echo 'KLayout 0.30.12'; printf '\377' >&2", "0.30.12"),
        (r"printf '\377' >&2", None),
    ],
)
def test_every_probe_answers_what_engine_klayout_records(
    tmp_path, monkeypatch, body, expected
):
    """``--engine klayout``, ``check-engine`` and the runset launcher share
    one probe (issue #8726): same streams, exit handling and regex."""
    monkeypatch.delenv("KLT_KLAYOUT_PROBE_TIMEOUT_S", raising=False)
    exe = _script(tmp_path / "klayout", body)
    assert {verb: probe(exe) for verb, probe in _probes().items()} == {
        verb: expected for verb in _probes()
    }


def _record_probe_budgets(monkeypatch):
    budgets: list[float | None] = []
    real_run = subprocess.run

    def recording_run(cmd, *args, **kwargs):
        if list(cmd)[1:] == ["-v"]:
            budgets.append(kwargs.get("timeout"))
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", recording_run)
    return budgets


@pytest.mark.parametrize("raw, budget", [(None, 15.0), ("60", 60.0), ("abc", 15.0)])
def test_every_probe_honours_the_probe_timeout_budget(
    tmp_path, monkeypatch, raw, budget
):
    """``$KLT_KLAYOUT_PROBE_TIMEOUT_S`` (issue #8383) budgets every probe,
    not only ``--engine klayout``'s; an invalid value falls back to the
    default on the soft path."""
    if raw is None:
        monkeypatch.delenv("KLT_KLAYOUT_PROBE_TIMEOUT_S", raising=False)
    else:
        monkeypatch.setenv("KLT_KLAYOUT_PROBE_TIMEOUT_S", raw)
    exe = fake_klayout(tmp_path / "klayout", "KLayout 0.30.14")
    budgets = _record_probe_budgets(monkeypatch)
    for probe in _probes().values():
        assert probe(exe) == "0.30.14"
    assert budgets == [budget] * len(_probes())


def test_check_engine_probe_honours_the_probe_timeout_budget(
    tmp_path, capsys, wheel, monkeypatch, reinstallable
):
    """End to end: a loaded host's raised budget reaches ``check-engine``."""
    wheel(RECORDED_WHEEL)
    monkeypatch.setenv("KLT_KLAYOUT_PROBE_TIMEOUT_S", "120")
    exe = fake_klayout(tmp_path / "klayout", f"KLayout {RECORDED_APP}")
    path = binary_report(tmp_path / "drc.json")
    budgets = _record_probe_budgets(monkeypatch)
    code, payload = run_json(capsys, path, "--klayout-binary", exe)
    assert budgets == [120.0]
    assert payload["environment"]["klayout_binary_version"] == RECORDED_APP
    assert code == 0


def test_probe_failure_never_raises(tmp_path):
    (tmp_path / "klayout").write_text("#!/bin/sh\nexit 3\n", encoding="utf-8")
    (tmp_path / "klayout").chmod(0o755)
    assert ce._klayout_app_version(str(tmp_path / "klayout")) is None
    assert ce._klayout_app_version(str(tmp_path)) is None  # a directory
