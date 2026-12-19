"""``$KLT_KLAYOUT_PROBE_TIMEOUT_S`` -- the wall-clock budget of the ``klayout
-v`` version probe (issue #8383).

Its own file because ``tests/test_drc_klayout_engine.py`` sits at its
file-size-ratchet baseline (the same split as ``test_drc_klayout_binary.py``);
it reuses that module's ``_stub_versioned_klayout`` deck stub."""

from __future__ import annotations

import json
import os
import subprocess

import pytest

from klayout_tools import _warn
from klayout_tools.cli import main
from klayout_tools.drc import DrcError, run_drc_klayout_engine
from test_drc_klayout_engine import _deck_launches, _inputs, _stub_versioned_klayout

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

ENV = "KLT_KLAYOUT_PROBE_TIMEOUT_S"
DEFAULT_S = 15.0
CAP_S = 600.0
FLOOR = "0.30.9"


@pytest.fixture(autouse=True)
def _no_ambient_probe_budget(monkeypatch):
    """No test here inherits a budget set on the host running the suite."""
    monkeypatch.delenv(ENV, raising=False)


def _stub_recording_probe_budgets(monkeypatch, **kwargs):
    """``_stub_versioned_klayout`` plus the ``timeout=`` each ``-v`` probe
    was launched with, in call order (the deck launch's own budget is not
    recorded)."""
    calls = _stub_versioned_klayout(monkeypatch, **kwargs)
    stubbed = subprocess.run
    budgets: list[float | None] = []

    def recording_run(cmd, *args, **kw):
        if list(cmd)[1:] == ["-v"]:
            budgets.append(kw.get("timeout", args[2] if len(args) > 2 else None))
        return stubbed(cmd, *args, **kw)

    monkeypatch.setattr(subprocess, "run", recording_run)
    return calls, budgets


def _run(gds, deck, *, declared_floor: bool, **kwargs):
    if declared_floor:
        return run_drc_klayout_engine(gds, deck, min_klayout_version=FLOOR, **kwargs)
    return run_drc_klayout_engine(gds, deck, **kwargs)


def _timed_out():
    return subprocess.TimeoutExpired(cmd="klayout", timeout=1)


@pytest.mark.parametrize("declared_floor", [True, False])
@pytest.mark.parametrize("raw", [None, "", "   "])
def test_unset_or_blank_budget_keeps_15s_on_both_paths(
    tmp_path, monkeypatch, declared_floor, raw
):
    if raw is not None:
        monkeypatch.setenv(ENV, raw)
    calls, budgets = _stub_recording_probe_budgets(monkeypatch)
    gds, deck = _inputs(tmp_path)

    report = _run(gds, deck, declared_floor=declared_floor)

    assert budgets == [DEFAULT_S]
    assert len(_deck_launches(calls)) == 1
    assert report["provenance"]["klayout_version"] == "0.30.12"


@pytest.mark.parametrize("declared_floor", [True, False])
@pytest.mark.parametrize(
    "raw, expected", [("60", 60.0), ("600", CAP_S), ("0.5", 0.5), (" 90 ", 90.0)]
)
def test_env_budget_reaches_both_probes(
    tmp_path, monkeypatch, declared_floor, raw, expected
):
    monkeypatch.setenv(ENV, raw)
    calls, budgets = _stub_recording_probe_budgets(monkeypatch)
    gds, deck = _inputs(tmp_path)

    _run(gds, deck, declared_floor=declared_floor)

    assert budgets == [expected]
    assert len(_deck_launches(calls)) == 1


@pytest.mark.parametrize(
    "bad", ["abc", "0", "-5", "nan", "inf", "-inf", "601", "1e9", "60s", "0x10"]
)
@pytest.mark.parametrize(
    "allow_flags", [{}, {"allow_deck_errors": True, "allow_missing_host_tools": True}]
)
def test_invalid_budget_refuses_strict_path_before_klayout_starts(
    tmp_path, monkeypatch, bad, allow_flags
):
    monkeypatch.setenv(ENV, bad)
    calls, budgets = _stub_recording_probe_budgets(monkeypatch)
    gds, deck = _inputs(tmp_path)

    with pytest.raises(DrcError, match=ENV) as info:
        _run(gds, deck, declared_floor=True, **allow_flags)

    message = str(info.value)
    assert f"> 0 and <= {CAP_S:g}" in message
    assert repr(bad) in message
    assert info.value.code is None
    assert calls == [] and budgets == []


def test_strict_timeout_error_names_budget_host_load_and_override(
    tmp_path, monkeypatch
):
    monkeypatch.setenv(ENV, "60")
    monkeypatch.setattr(os, "getloadavg", lambda: (91.2, 80.0, 70.0))
    monkeypatch.setattr(os, "cpu_count", lambda: 16)
    calls, budgets = _stub_recording_probe_budgets(
        monkeypatch, probe_side_effect=_timed_out()
    )
    gds, deck = _inputs(tmp_path)

    with pytest.raises(DrcError, match="did not complete within") as info:
        _run(
            gds,
            deck,
            declared_floor=True,
            allow_deck_errors=True,
            allow_missing_host_tools=True,
        )

    message = str(info.value)
    assert message.startswith(
        f"cannot verify the minimum KLayout version ({FLOOR}): 'klayout -v' "
        "did not complete within 60s"
    )
    assert "load average 91.20" in message
    assert "16 logical CPUs" in message
    assert ENV in message and f"{CAP_S:g}" in message
    assert budgets == [60.0]
    assert _deck_launches(calls) == []
    assert info.value.code is None


def test_strict_timeout_error_defaults_to_15s_when_budget_unset(tmp_path, monkeypatch):
    calls, budgets = _stub_recording_probe_budgets(
        monkeypatch, probe_side_effect=_timed_out()
    )
    gds, deck = _inputs(tmp_path)

    with pytest.raises(DrcError, match=f"did not complete within {DEFAULT_S:g}s"):
        _run(gds, deck, declared_floor=True)

    assert budgets == [DEFAULT_S]
    assert _deck_launches(calls) == []


@pytest.mark.parametrize("unavailable", ["oserror", "attributeerror"])
def test_strict_timeout_error_tolerates_unavailable_host_load(
    tmp_path, monkeypatch, unavailable
):
    def raises():
        raise OSError("load average unavailable")

    if unavailable == "oserror":
        monkeypatch.setattr(os, "getloadavg", raises)
    else:
        monkeypatch.delattr(os, "getloadavg")
    monkeypatch.setattr(os, "cpu_count", lambda: None)
    calls, _ = _stub_recording_probe_budgets(
        monkeypatch, probe_side_effect=_timed_out()
    )
    gds, deck = _inputs(tmp_path)

    with pytest.raises(DrcError, match="did not complete within") as info:
        _run(gds, deck, declared_floor=True)

    message = str(info.value)
    assert "load average" not in message and "logical CPUs" not in message
    assert ENV in message
    assert _deck_launches(calls) == []


def test_strict_timeout_error_omits_cpu_count_when_unknown(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "getloadavg", lambda: (2.5, 1.0, 0.5))
    monkeypatch.setattr(os, "cpu_count", lambda: None)
    _stub_recording_probe_budgets(monkeypatch, probe_side_effect=_timed_out())
    gds, deck = _inputs(tmp_path)

    with pytest.raises(DrcError, match="did not complete within") as info:
        _run(gds, deck, declared_floor=True)

    message = str(info.value)
    assert "load average 2.50" in message
    assert "logical CPUs" not in message


def test_soft_path_times_out_under_the_env_budget_and_records_null(
    tmp_path, monkeypatch
):
    monkeypatch.setenv(ENV, "60")
    calls, budgets = _stub_recording_probe_budgets(
        monkeypatch, probe_side_effect=_timed_out()
    )
    gds, deck = _inputs(tmp_path)

    report = _run(gds, deck, declared_floor=False)

    assert budgets == [60.0]
    assert report["provenance"]["klayout_version"] is None
    assert len(_deck_launches(calls)) == 1


def test_soft_path_invalid_budget_falls_back_to_default_with_warning(
    tmp_path, monkeypatch
):
    monkeypatch.setenv(ENV, "abc")
    calls, budgets = _stub_recording_probe_budgets(monkeypatch)
    warned: list[str] = []
    monkeypatch.setattr(_warn, "warn", warned.append)
    gds, deck = _inputs(tmp_path)

    report = _run(gds, deck, declared_floor=False)

    assert budgets == [DEFAULT_S]
    assert report["provenance"]["klayout_version"] == "0.30.12"
    assert len(_deck_launches(calls)) == 1
    fallback = [line for line in warned if ENV in line]
    assert len(fallback) == 1
    assert fallback[0].startswith("klt: warning: ")
    assert "'abc'" in fallback[0] and f"{DEFAULT_S:g}" in fallback[0]


@pytest.mark.parametrize(
    "env, probe_kwargs, needle",
    [
        ("abc", {}, ENV),
        (None, {"probe_side_effect": _timed_out}, "did not complete within"),
        ("60", {"probe_side_effect": _timed_out}, "within 60s"),
    ],
)
def test_cli_strict_probe_budget_errors_in_text_and_json(
    tmp_path, monkeypatch, capsys, env, probe_kwargs, needle
):
    if env is not None:
        monkeypatch.setenv(ENV, env)
    probe_kwargs = {k: (v() if callable(v) else v) for k, v in probe_kwargs.items()}
    calls, _ = _stub_recording_probe_budgets(monkeypatch, **probe_kwargs)
    gds, deck = _inputs(tmp_path)
    argv = ["drc", gds, "--engine", "klayout", "--deck-file", deck,
            "--min-klayout-version", FLOOR]  # fmt: skip

    assert main(argv) == 1
    captured = capsys.readouterr()
    assert needle in captured.err
    assert not captured.out

    assert main([*argv, "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert not captured.out
    payload = json.loads(captured.err)
    assert set(payload) == {"schema_version", "error"}
    assert set(payload["error"]) == {"command", "message"}
    assert payload["error"]["command"] == "drc"
    assert needle in payload["error"]["message"]
    assert _deck_launches(calls) == []


def test_cli_soft_path_invalid_budget_warns_but_reports(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv(ENV, "abc")
    _stub_recording_probe_budgets(monkeypatch)
    gds, deck = _inputs(tmp_path)

    main(["drc", gds, "--engine", "klayout", "--deck-file", deck, "--format", "json"])

    captured = capsys.readouterr()
    assert json.loads(captured.out)["provenance"]["klayout_version"] == "0.30.12"
    assert [line for line in captured.err.splitlines() if ENV in line]
