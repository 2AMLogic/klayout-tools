"""The two ``klt sim`` paths that read a request without going through
``run_sim`` refuse a non-finite number too (issue #10405).

The ``--batch-set`` preflight checks every member before any is submitted, so a
member execution would refuse must be refused there, with nothing dispatched
for its valid siblings. ``--op-lint`` reads the engine timeout on its own path,
where a ``NaN`` or ``Infinity`` escaped as a traceback from ``subprocess.run``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import op_sanity, sim_commands, sim_set
from klayout_tools.cli import main
from test_op_sanity import (
    _GOOD_NETLIST,
    _SATURATED_NMOS,
    _SATURATED_PMOS,
    _install_fake_ngspice,
)
from test_op_sanity import _write_request as _write_lint_request
from test_sim_batch import _batch_request, _fake_report, _write_body
from test_sim_batch_set_forwarding import _patch_set_run
from test_sim_decks import batch_deck_request

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_NON_FINITE = [float("nan"), float("inf"), float("-inf")]
_NON_FINITE_IDS = ["NaN", "Infinity", "-Infinity"]


def _refuse_constant(token: str) -> None:
    raise ValueError(f"non-standard JSON literal {token}")


def _error(capsys, argv: list[str]) -> dict:
    """The ``error`` object of a ``klt sim`` that exited 1 with nothing on
    stdout and one strictly parseable envelope on stderr."""
    assert main(argv) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Traceback" not in captured.err
    envelope = json.loads(captured.err, parse_constant=_refuse_constant)
    assert envelope["error"]["command"] == "sim"
    return envelope["error"]


# --------------------------------------------------------------------------- #
# ``--batch-set``
# --------------------------------------------------------------------------- #


def _corner_member(directory: Path) -> dict:
    _write_body(directory)
    (directory / "corner.lib").write_text("* lib\n", encoding="utf-8")
    request = _batch_request(directory)
    request["models"] = {"lib": "corner.lib"}
    request["corners"] = {"process": ["TYP"]}
    return request


def _deck_member(directory: Path) -> dict:
    return batch_deck_request(directory)


def _command_member(directory: Path) -> dict:
    return {"backend": "batch", "commands": [{"id": "u1", "argv": ["sh"]}]}


_MEMBERS = {
    "corners": _corner_member,
    "decks": _deck_member,
    "commands": _command_member,
}


def _remote(request: dict, value) -> None:
    request["remote"] = {"max_hourly_cost_usd": value}


def _default_timeout(request: dict, value) -> None:
    request["options"] = {"timeout_s": value}


def _unit_timeout(request: dict, value) -> None:
    request["commands"][0]["timeout_s"] = value


#: ``(member kind, field named by the refusal, how to declare the value)``.
_SET_CASES = [
    ("corners", "remote.max_hourly_cost_usd", _remote),
    ("decks", "remote.max_hourly_cost_usd", _remote),
    ("commands", "remote.max_hourly_cost_usd", _remote),
    ("commands", "request.options.timeout_s", _default_timeout),
    ("commands", "request.commands[0].timeout_s", _unit_timeout),
]
_SET_CASE_IDS = [f"{kind}-{field}" for kind, field, _ in _SET_CASES]


def _mixed_set(tmp_path: Path, kind: str, declare, value) -> list[str]:
    """A valid corner member beside a ``kind`` member declaring ``value``."""
    paths = []
    for name, build, apply in (
        ("ok", _corner_member, None),
        ("probe", _MEMBERS[kind], declare),
    ):
        directory = tmp_path / name
        directory.mkdir()
        request = build(directory)
        if apply is not None:
            apply(request, value)
        path = directory / f"{name}.json"
        path.write_text(json.dumps(request), encoding="utf-8")
        paths.append(str(path))
    return paths


def _record_dispatch(monkeypatch) -> list[str]:
    """Every member the set hands to the run, which is stubbed."""
    dispatched: list[str] = []
    monkeypatch.delenv(sim_commands.APPROVALS_ENV, raising=False)
    _patch_set_run(
        monkeypatch, lambda path, **kw: dispatched.append(path) or _fake_report()
    )
    # A replaced ``run`` turns the default preflight off; keep the real one.
    monkeypatch.setitem(
        sim_set.run_sim_set.__kwdefaults__,
        "preflight",
        sim_set.preflight_batch_request,
    )
    return dispatched


def _set_argv(paths: list[str], tmp_path: Path, *extra: str) -> list[str]:
    out = str(tmp_path / "out")
    return ["sim", "--batch-set", *paths, "-o", out, "--format", "json", *extra]


@pytest.mark.parametrize(("kind", "field", "declare"), _SET_CASES, ids=_SET_CASE_IDS)
@pytest.mark.parametrize("value", _NON_FINITE, ids=_NON_FINITE_IDS)
@pytest.mark.parametrize("extra", [(), ("--dry-run",)], ids=["run", "dry-run"])
def test_batch_set_refuses_a_non_finite_member_before_any_dispatch(
    tmp_path, capsys, monkeypatch, kind, field, declare, value, extra
):
    dispatched = _record_dispatch(monkeypatch)
    paths = _mixed_set(tmp_path, kind, declare, value)

    error = _error(capsys, _set_argv(paths, tmp_path, *extra))

    assert error["code"] == sim_set.SET_PREFLIGHT_CODE
    assert f"{field} must be finite (got {value!r})" in error["message"]
    assert "probe.json" in error["message"]
    assert "ok.json" not in error["message"]
    assert dispatched == []
    assert not (tmp_path / "out" / sim_set.MANIFEST_FILENAME).exists()


@pytest.mark.parametrize(("kind", "field", "declare"), _SET_CASES, ids=_SET_CASE_IDS)
def test_batch_set_dispatches_every_member_of_a_finite_mixed_set(
    tmp_path, capsys, monkeypatch, kind, field, declare
):
    dispatched = _record_dispatch(monkeypatch)
    paths = _mixed_set(tmp_path, kind, declare, 30)

    assert main(_set_argv(paths, tmp_path)) == 0

    report = json.loads(capsys.readouterr().out, parse_constant=_refuse_constant)
    assert report["status"] == "pass"
    assert sorted(dispatched) == sorted(paths)


@pytest.mark.parametrize("commands", [None, "u1", [None, "u1", {}]])
def test_batch_set_preflight_leaves_other_command_shapes_to_the_planner(
    tmp_path, commands
):
    path = tmp_path / "c.json"
    path.write_text(
        json.dumps({"backend": "batch", "commands": commands}), encoding="utf-8"
    )
    assert sim_set.preflight_batch_request(str(path)) == {}


# --------------------------------------------------------------------------- #
# ``--op-lint``
# --------------------------------------------------------------------------- #

_LINT_FIELDS = {
    "options.timeout_s": lambda v: {"options": {"timeout_s": v}},
    "op_lint.timeout_s": lambda v: {"op_lint": {"timeout_s": v}},
}


def _lint_argv(tmp_path: Path, monkeypatch, fields: dict) -> list[str]:
    _install_fake_ngspice(monkeypatch, {"XM1": _SATURATED_NMOS, "XM2": _SATURATED_PMOS})
    request = _write_lint_request(tmp_path, _GOOD_NETLIST, **fields)
    return ["sim", str(request), "--op-lint", "--format", "json"]


@pytest.mark.parametrize("field", list(_LINT_FIELDS))
@pytest.mark.parametrize(
    "value", [*_NON_FINITE, 10**400], ids=[*_NON_FINITE_IDS, "huge-int"]
)
def test_op_lint_refuses_a_non_finite_timeout_before_the_engine_starts(
    tmp_path, capsys, monkeypatch, field, value
):
    argv = _lint_argv(tmp_path, monkeypatch, _LINT_FIELDS[field](value))

    def unexpected(*args, **kwargs):
        pytest.fail("ngspice was started")

    monkeypatch.setattr(op_sanity.subprocess, "run", unexpected)

    error = _error(capsys, argv)

    assert error["message"] == f"{field} must be finite (got {value!r})"


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({}, op_sanity.DEFAULT_TIMEOUT_S),
        ({"options": {"timeout_s": 30}}, 30),
        ({"op_lint": {"timeout_s": 7}, "options": {"timeout_s": 30}}, 7),
        # Only the timeout that takes effect is judged.
        ({"op_lint": {"timeout_s": 7}, "options": {"timeout_s": float("nan")}}, 7),
    ],
    ids=["default", "options", "override", "override-of-a-non-finite-value"],
)
def test_op_lint_runs_under_the_effective_finite_timeout(
    tmp_path, capsys, monkeypatch, fields, expected
):
    argv = _lint_argv(tmp_path, monkeypatch, fields)
    fake_run = op_sanity.subprocess.run
    timeouts = []

    def recording_run(*args, **kwargs):
        timeouts.append(kwargs["timeout"])
        return fake_run(*args, **kwargs)

    monkeypatch.setattr(op_sanity.subprocess, "run", recording_run)

    assert main(argv) == 0

    report = json.loads(capsys.readouterr().out, parse_constant=_refuse_constant)
    assert report["status"] == "clean"
    assert timeouts == [expected]
