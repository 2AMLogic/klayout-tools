"""``klt sim`` refuses a non-finite number in the numeric request fields
listed below before anything starts (issue #10405, the follow-up to #10355).

Python's ``json`` loader takes the ``NaN``, ``Infinity`` and ``-Infinity``
literals bare and they pass ``_jsonnum.is_number``. The supply and temperature
of a corner (crossed and ``corners.units``), ``options.timeout_s``,
``options.wall_clock_budget_s``, both ``k_sigma`` fields,
``monte_carlo.injected_scale``, the deck-list and command-list timeouts and
the three numbers of the ``remote`` block accepted them: ``--dry-run``
reported ``status: "valid"``, a run echoed the bare tokens into a report a
strict parser rejects, and a ``NaN`` corner timeout escaped as a
``ValueError`` traceback. Every refusal here is checked through the CLI: exit
1, empty stdout and one strictly parseable error envelope naming the field
and the value. Other numeric fields are not this module's: see "Non-finite
numbers" in docs/cli/sim.md for the ones known to still take the literals.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from helpers.subprocess_fakes import _stub_subprocess_run
from klayout_tools import sim, sim_commands, sim_decks, sim_errors
from klayout_tools.cli import main

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

_NON_FINITE = [float("nan"), float("inf"), float("-inf")]
_NON_FINITE_IDS = ["NaN", "Infinity", "-Infinity"]

#: The body consumes the ``.param`` an injected Monte Carlo run emits for
#: ``R1``, so ``monte_carlo.injected`` resolves against it.
_BODY = ".param vdd=1.0\nVdd vdd 0 DC {vdd}\nR1 vdd out {1k*mc_inj_r1_r}\nC1 out 0 1n\n"

_INJECTED = [{"instance": "R1", "parameter": "r", "relative_sigma": 0.02}]

#: The command a command-list unit runs, and the approval that allows it.
_SCRIPT = "echo made > out.txt"


@pytest.fixture(autouse=True)
def _host_independent(monkeypatch):
    """A worker's exported backend or approvals file must not steer a test."""
    monkeypatch.delenv(sim.BACKEND_ENV, raising=False)
    monkeypatch.delenv(sim_commands.APPROVALS_ENV, raising=False)


def _refuse_constant(token: str) -> None:
    raise ValueError(f"non-standard JSON literal {token}")


def _write(path: Path, document: dict) -> str:
    """``document`` as JSON. ``json.dumps`` spells a non-finite float as the
    bare ``NaN``/``Infinity``/``-Infinity`` token the request loader accepts."""
    path.write_text(json.dumps(document), encoding="utf-8")
    return str(path)


def _refusal(capsys, argv: list[str]) -> str:
    """The ``error.message`` of a ``klt sim`` that exited 1 with nothing on
    stdout and exactly one error envelope, strictly parseable, on stderr."""
    assert main(argv) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Traceback" not in captured.err
    envelope = json.loads(captured.err, parse_constant=_refuse_constant)
    assert envelope["schema_version"] == 1
    assert envelope["error"]["command"] == "sim"
    return envelope["error"]["message"]


def _report(capsys, argv: list[str]) -> dict:
    """The report of a ``klt sim`` that exited 0, strictly parsed."""
    assert main(argv) == 0
    return json.loads(capsys.readouterr().out, parse_constant=_refuse_constant)


def _names(message: str, field: str, value: float) -> bool:
    return f"{field} must be finite (got {value!r})" in message


# --------------------------------------------------------------------------- #
# Corner requests
# --------------------------------------------------------------------------- #


def _crossed(supply_v=1.8, temperature_c=27) -> dict:
    return {"supply_v": {"vdd": [supply_v]}, "temperature_c": [temperature_c]}


def _units(supply_v=1.8, temperature_c=27) -> dict:
    unit = {"supply_v": {"vdd": supply_v}, "temperature_c": temperature_c}
    return {"units": [unit]}


def _monte_carlo(**fields) -> dict:
    return {"n": 2, "seed": 1, "vary": "mismatch", **fields}


#: ``id -> (field named by the refusal, request fields declaring the value)``.
_CORNER_FIELDS = {
    "crossed-supply": (
        "corners.supply_v.vdd[0]",
        lambda v: {"corners": _crossed(supply_v=v)},
    ),
    "crossed-temperature": (
        "corners.temperature_c[0]",
        lambda v: {"corners": _crossed(temperature_c=v)},
    ),
    "unit-supply": (
        "corners.units[0].supply_v.vdd",
        lambda v: {"corners": _units(supply_v=v)},
    ),
    "unit-temperature": (
        "corners.units[0].temperature_c",
        lambda v: {"corners": _units(temperature_c=v)},
    ),
    "timeout": ("options.timeout_s", lambda v: {"options": {"timeout_s": v}}),
    "budget": (
        "options.wall_clock_budget_s",
        lambda v: {"options": {"wall_clock_budget_s": v}},
    ),
    "measurement-k-sigma": (
        "request.measurements['vout'].k_sigma",
        lambda v: {"measurement": {"k_sigma": v}},
    ),
    "run-wide-k-sigma": (
        "request.monte_carlo.k_sigma",
        lambda v: {"monte_carlo": _monte_carlo(k_sigma=v)},
    ),
    "injected-scale": (
        "request.monte_carlo.injected_scale",
        lambda v: {"monte_carlo": _monte_carlo(injected=_INJECTED, injected_scale=v)},
    ),
}

#: A finite value each field accepts today. Zero is a legitimate sigma
#: multiple and injected scale, so the finite rule must not turn it away.
_FINITE = {
    "crossed-supply": [1.62, 0, -1.8],
    "crossed-temperature": [-40, 0, 125.5],
    "unit-supply": [1.62, 0, -1.8],
    "unit-temperature": [-40, 0, 125.5],
    "timeout": [30, 0.5],
    "budget": [60, 0.5],
    "measurement-k-sigma": [0, 3, 4.5],
    "run-wide-k-sigma": [0, 3, 4.5],
    "injected-scale": [0, 1, 2.5],
}


def _corner_request(tmp_path: Path, case: str, value) -> str:
    """A one-corner request declaring ``value`` in the field ``case`` names."""
    (tmp_path / "body.spice").write_text(_BODY, encoding="utf-8")
    fields = _CORNER_FIELDS[case][1](value)
    measurement = {
        "name": "vout",
        "unit": "V",
        "spice": ".meas tran vout FIND v(out) AT=1u",
        **fields.pop("measurement", {}),
    }
    request = {
        "netlist": "body.spice",
        "corners": _crossed(),
        "analysis": {"kind": "tran", "args": "1n 1u"},
        "measurements": [measurement],
        **fields,
    }
    return _write(tmp_path / "request.json", request)


def _refuse_dispatch(monkeypatch) -> None:
    """No engine runs and no corner is dispatched: either would mean the
    refusal came too late."""

    def unexpected(*args, **kwargs):
        pytest.fail("a corner was dispatched")

    monkeypatch.setattr(sim, "_run_corner", unexpected)
    _stub_subprocess_run(monkeypatch)


@pytest.mark.parametrize("case", list(_CORNER_FIELDS))
@pytest.mark.parametrize("value", _NON_FINITE, ids=_NON_FINITE_IDS)
def test_corner_dry_run_refuses_a_non_finite_field(tmp_path, capsys, case, value):
    path = _corner_request(tmp_path, case, value)
    message = _refusal(capsys, ["sim", path, "--dry-run", "--format", "json"])
    assert _names(message, _CORNER_FIELDS[case][0], value)


@pytest.mark.parametrize("case", list(_CORNER_FIELDS))
@pytest.mark.parametrize("value", _NON_FINITE, ids=_NON_FINITE_IDS)
def test_corner_run_refuses_a_non_finite_field_before_any_corner_starts(
    tmp_path, capsys, monkeypatch, case, value
):
    """The ordinary invocation: a ``NaN`` ``options.timeout_s`` used to leave
    here as a ``ValueError`` traceback, which also exits 1, so only the
    envelope tells the refusal from the crash."""
    _refuse_dispatch(monkeypatch)
    path = _corner_request(tmp_path, case, value)
    message = _refusal(capsys, ["sim", path, "--backend", "local", "--format", "json"])
    assert _names(message, _CORNER_FIELDS[case][0], value)


@pytest.mark.parametrize(
    ("case", "value"),
    [(case, value) for case, values in _FINITE.items() for value in values],
)
def test_corner_dry_run_keeps_accepting_a_finite_field(tmp_path, capsys, case, value):
    path = _corner_request(tmp_path, case, value)
    report = _report(capsys, ["sim", path, "--dry-run", "--format", "json"])
    assert report["status"] == "valid"
    assert report["dry_run"] is True


@pytest.mark.parametrize(
    ("case", "value", "refusal"),
    [
        ("budget", 0, "options.wall_clock_budget_s must be a positive number"),
        ("budget", "60", "options.wall_clock_budget_s must be a positive number"),
        ("measurement-k-sigma", -1, "k_sigma must be a non-negative number (got -1)"),
        ("run-wide-k-sigma", True, "k_sigma must be a non-negative number (got True)"),
        (
            "injected-scale",
            -0.5,
            "injected_scale must be a non-negative number (got -0.5)",
        ),
        ("unit-supply", "1.8", "supply_v.vdd must be a scalar number"),
        ("unit-temperature", "27", "temperature_c must be a number"),
    ],
)
def test_corner_refusals_that_predate_the_finite_rule_keep_their_wording(
    tmp_path, capsys, case, value, refusal
):
    path = _corner_request(tmp_path, case, value)
    message = _refusal(capsys, ["sim", path, "--dry-run", "--format", "json"])
    assert refusal in message
    assert "must be finite" not in message


def test_a_crossed_axis_that_is_not_an_array_keeps_the_refusal_that_follows_it():
    """The finite rule judges the entries of an array. A scalar axis is not
    its to judge, so the check after it still refuses the request by name."""
    with pytest.raises(sim.SimError, match="corners.variants must be a non-empty"):
        sim.expand_corners({"temperature_c": 27, "variants": []}, [])


# --------------------------------------------------------------------------- #
# Deck-list requests
# --------------------------------------------------------------------------- #

_DECK_FIELDS = {
    "default": ("request.options.timeout_s", lambda v: {"options": {"timeout_s": v}}),
    "override": ("request.decks[0].timeout_s", lambda v: {"deck": {"timeout_s": v}}),
}


def _deck_request(tmp_path: Path, case: str | None = None, value=None) -> str:
    (tmp_path / "deck.spice").write_text("* caller-composed deck\n", encoding="utf-8")
    fields = _DECK_FIELDS[case][1](value) if case else {}
    deck = {"id": "tt_27c", "deck": "deck.spice", **fields.pop("deck", {})}
    return _write(tmp_path / "request.json", {"decks": [deck], **fields})


@pytest.mark.parametrize("case", list(_DECK_FIELDS))
@pytest.mark.parametrize("value", _NON_FINITE, ids=_NON_FINITE_IDS)
def test_deck_dry_run_refuses_a_non_finite_timeout(tmp_path, capsys, case, value):
    path = _deck_request(tmp_path, case, value)
    message = _refusal(capsys, ["sim", path, "--dry-run", "--format", "json"])
    assert _names(message, _DECK_FIELDS[case][0], value)


def _planned_deck_timeout(path: str):
    """The timeout the planner gives the unit (a dry-run report omits it)."""
    request = json.loads(Path(path).read_text(encoding="utf-8"))
    units = sim_decks.plan_deck_units(request, request_dir=str(Path(path).parent))
    return units[0]["timeout_s"]


@pytest.mark.parametrize("case", list(_DECK_FIELDS))
@pytest.mark.parametrize("value", [30, 0.5])
def test_deck_dry_run_keeps_accepting_a_finite_timeout(tmp_path, capsys, case, value):
    path = _deck_request(tmp_path, case, value)
    report = _report(capsys, ["sim", path, "--dry-run", "--format", "json"])
    assert report["status"] == "valid"
    assert report["mode"] == "decks"
    assert report["unit_count"] == 1
    planned = _planned_deck_timeout(path)
    assert planned == value
    assert isinstance(planned, float)


def test_deck_dry_run_applies_the_default_timeout_when_none_is_declared(
    tmp_path, capsys
):
    """Left exactly as the constant: the shared validator must not turn the
    undeclared default into a float."""
    path = _deck_request(tmp_path)
    report = _report(capsys, ["sim", path, "--dry-run", "--format", "json"])
    assert report["status"] == "valid"
    planned = _planned_deck_timeout(path)
    assert planned == sim.DEFAULT_TIMEOUT_S
    assert type(planned) is type(sim.DEFAULT_TIMEOUT_S)


@pytest.mark.parametrize("case", list(_DECK_FIELDS))
@pytest.mark.parametrize("value", [0, -5, "30", True])
def test_deck_timeout_refusals_keep_their_wording(tmp_path, capsys, case, value):
    path = _deck_request(tmp_path, case, value)
    message = _refusal(capsys, ["sim", path, "--dry-run", "--format", "json"])
    field = _DECK_FIELDS[case][0]
    assert f"{field} must be a positive number of seconds" in message


# --------------------------------------------------------------------------- #
# Command-list requests
# --------------------------------------------------------------------------- #

_COMMAND_FIELDS = {
    "default": ("request.options.timeout_s", lambda v: {"options": {"timeout_s": v}}),
    "override": ("request.commands[0].timeout_s", lambda v: {"unit": {"timeout_s": v}}),
}


def _command_argv(tmp_path: Path, case: str | None = None, value=None) -> list[str]:
    """The ordinary local invocation of a one-unit command list under a valid
    approval (``--dry-run`` does not apply to a command-list request)."""
    fields = _COMMAND_FIELDS[case][1](value) if case else {}
    unit = {
        "id": "u1",
        "argv": ["sh", "-c", _SCRIPT],
        "outputs": ["out.txt"],
        **fields.pop("unit", {}),
    }
    approval = {"id": "sh", "interpreter": "sh", "allowed_arguments": [["-c", _SCRIPT]]}
    approvals = _write(
        tmp_path / "approvals.json", {"schema_version": 1, "approvals": [approval]}
    )
    request = _write(tmp_path / "request.json", {"commands": [unit], **fields})
    return [
        *("sim", request, "--backend", "local", "--format", "json"),
        *("--command-approvals", approvals, "-o", str(tmp_path / "out")),
    ]


@pytest.mark.parametrize("case", list(_COMMAND_FIELDS))
@pytest.mark.parametrize("value", _NON_FINITE, ids=_NON_FINITE_IDS)
def test_command_list_refuses_a_non_finite_timeout_before_the_first_command(
    tmp_path, capsys, monkeypatch, case, value
):
    def unexpected(*args, **kwargs):
        pytest.fail("a command was started")

    monkeypatch.setattr(sim_commands.subprocess, "run", unexpected)
    monkeypatch.setattr(sim_commands.subprocess, "Popen", unexpected)
    message = _refusal(capsys, _command_argv(tmp_path, case, value))
    assert _names(message, _COMMAND_FIELDS[case][0], value)
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    ("case", "value", "expected"),
    [
        ("default", 30, 30),
        ("override", 0.5, 0.5),
        (None, None, sim.DEFAULT_TIMEOUT_S),
    ],
)
def test_command_list_keeps_running_under_a_finite_timeout(
    tmp_path, capsys, monkeypatch, case, value, expected
):
    """The step really runs, bounded by the declared (or default) timeout."""
    real_run = subprocess.run
    timeouts = []

    def recording_run(argv, *args, **kwargs):
        if list(argv[:1]) == ["sh"]:
            timeouts.append(kwargs["timeout"])
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(sim_commands.subprocess, "run", recording_run)
    report = _report(capsys, _command_argv(tmp_path, case, value))
    assert report["mode"] == "commands"
    assert report["status"] == "pass"
    assert report["units"][0]["exit_code"] == 0
    assert (tmp_path / "out" / "u1" / "out.txt").read_text().strip() == "made"
    assert timeouts == [expected]
    assert isinstance(timeouts[0], float)


@pytest.mark.parametrize("case", list(_COMMAND_FIELDS))
@pytest.mark.parametrize("value", [0, -5, "30", True])
def test_command_timeout_refusals_keep_their_wording(tmp_path, capsys, case, value):
    message = _refusal(capsys, _command_argv(tmp_path, case, value))
    field = _COMMAND_FIELDS[case][0]
    assert f"{field} must be a positive number of seconds" in message
    assert not (tmp_path / "out").exists()


# --------------------------------------------------------------------------- #
# The ``remote`` block, in every request mode
# --------------------------------------------------------------------------- #

_REMOTE_FIELDS = ["max_hourly_cost_usd", "ssh_ready_timeout_s", "ssh_timeout_s"]


def _remote_argv(tmp_path: Path, mode: str, remote: dict) -> list[str]:
    """An otherwise valid ``mode`` request that also declares ``remote``: the
    dry run of a corner or deck request, the local run of a command list."""
    if mode == "commands":
        argv = _command_argv(tmp_path)
    elif mode == "decks":
        argv = ["sim", _deck_request(tmp_path), "--dry-run", "--format", "json"]
    else:
        path = _corner_request(tmp_path, "timeout", 30)
        argv = ["sim", path, "--dry-run", "--format", "json"]
    request = json.loads(Path(argv[1]).read_text(encoding="utf-8"))
    _write(Path(argv[1]), {**request, "remote": remote})
    return argv


@pytest.mark.parametrize("mode", ["corners", "decks", "commands"])
@pytest.mark.parametrize("field", _REMOTE_FIELDS)
@pytest.mark.parametrize("value", _NON_FINITE, ids=_NON_FINITE_IDS)
def test_every_request_mode_refuses_a_non_finite_remote_number(
    tmp_path, capsys, mode, field, value
):
    """Whichever backend would run it: a ``NaN`` hourly ceiling compares false
    against every estimate, so the launch spend guard never refused, and a
    ``NaN`` readiness timeout gave the SSH wait a deadline it never reached."""
    message = _refusal(capsys, _remote_argv(tmp_path, mode, {field: value}))
    assert _names(message, f"remote.{field}", value)
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("mode", ["corners", "decks", "commands"])
def test_every_request_mode_keeps_accepting_finite_remote_numbers(
    tmp_path, capsys, mode
):
    remote = dict(zip(_REMOTE_FIELDS, [2.5, 900, 3600], strict=True))
    report = _report(capsys, _remote_argv(tmp_path, mode, remote))
    assert report["status"] == ("pass" if mode == "commands" else "valid")


@pytest.mark.parametrize("remote", [None, [], "aws", {}, {"ssh_timeout_s": "nan"}])
def test_refuse_non_finite_remote_leaves_every_other_shape_to_its_own_rule(remote):
    assert sim_errors.refuse_non_finite_remote({"remote": remote}) is None
    assert sim_errors.refuse_non_finite_remote({}) is None


# --------------------------------------------------------------------------- #
# The shared guards
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "value", [*_NON_FINITE, 10**400], ids=[*_NON_FINITE_IDS, "huge-int"]
)
def test_refuse_non_finite_names_the_field_and_the_value(value):
    """An integer too large for a ``float`` is refused like the literals: it
    would otherwise escape later as an ``OverflowError`` traceback."""
    with pytest.raises(sim_errors.SimError) as excinfo:
        sim_errors.refuse_non_finite(value, "options.timeout_s")
    assert str(excinfo.value) == f"options.timeout_s must be finite (got {value!r})"


@pytest.mark.parametrize("value", [0, -1, 2.5, 10**30, "nan", True, None, [1.0]])
def test_refuse_non_finite_leaves_every_other_value_to_the_caller(value):
    """Type and range stay each field's own rule, with its own wording."""
    assert sim_errors.refuse_non_finite(value, "field") is None


def test_positive_seconds_returns_a_float_or_the_default():
    assert sim_errors.positive_seconds(30, "f") == 30.0
    assert isinstance(sim_errors.positive_seconds(30, "f"), float)
    assert sim_errors.positive_seconds(None, "f", 120) == 120.0
    assert isinstance(sim_errors.positive_seconds(None, "f", 120), float)
    with pytest.raises(sim_errors.SimError, match="f must be a positive number"):
        sim_errors.positive_seconds(None, "f")
    with pytest.raises(sim_errors.SimError, match=r"f must be finite \(got inf\)"):
        sim_errors.positive_seconds(float("inf"), "f", 120)
