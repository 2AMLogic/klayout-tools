"""Issue #11029: an off-host ``engine_version`` pin whose report carries no
version is refused under its own code, and the refusal says why.

``klt sim --backend batch --attach <job>`` on a job the runner's preflight
rejected (exit 87, error envelope not recovered) reports no
``environment.engine_version``. The submit-side check read that as
``engine_version_unmet`` -- "the batch runner's report reported no ngspice
version" -- an engine mismatch in the code when no engine had reported
anything, and the one error the caller got: the report, whose per-unit
``batch_job_failed`` diagnostics named the exit code, was discarded with
it. Now:

- a reported version the pin excludes is ``engine_version_unmet`` as before;
- the runner's own ``klt`` refusing the pin (its envelope recovered, each
  unit's ``runner_code: "engine_version_unmet"``) is ``engine_version_unmet``
  too;
- any other report with no version is ``engine_version_unreported``: the pin
  could not be checked, which still fails closed;
- and with no version reported the top-level ``error.message`` ends with the
  cause the units recorded when a job failed -- its state and the runner's
  exit code, and with a recovered envelope the runner's message and
  ``runner_code``.

Corner requests, deck lists and a ``--batch-set`` member's entry share the
one check,
:func:`klayout_tools.sim_pin_settle.check_offhost_engine_version_pin`. The
fakes are those of ``tests/test_sim_batch.py`` and
``tests/test_sim_decks_engine_pin_async.py``: no AWS, SSH or S3.
"""

from __future__ import annotations

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_pin_settle
from klayout_tools.cli import main
from test_sim_batch import (
    _batch_request,
    _envelope,
    _FakeRunner,
    _install_fake_batch_transport,
    _run_failed_job,
    _status,
    _write_body,
    _write_request,
)
from test_sim_batch_async import _stderr_json
from test_sim_decks import _FakeFleet, write_request, write_stub_engine
from test_sim_decks_engine_pin_async import RUNNER_VERSION, _cli, _install, _pinned

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

_UNVERIFIED = "pinned simulator unverified: request requires ngspice 44; "
_NO_VERSION = "the batch runner's report reported no ngspice version"


def _check(engine_version, units, pin="44"):
    """The submit-side off-host check, as ``sim.run_sim`` makes it once the
    units are collected."""
    components = sim._validate_engine_version_pin({"engine_version": pin})
    sim_pin_settle.check_offhost_engine_version_pin(
        components, "batch", "ngspice", engine_version, units
    )


def _exit_87_runner() -> _FakeRunner:
    """A job the runner preflight rejected, leaving nothing to collect."""
    runner = _FakeRunner()
    runner.default = fake_completed(
        _status("failed", exit_code="87", detail="job command exited 87")
    )
    return runner


# --------------------------------------------------------------------------- #
# Corner requests
# --------------------------------------------------------------------------- #


def test_failed_exit_87_without_an_envelope_is_engine_version_unreported(
    tmp_path, monkeypatch
):
    """The reported job: no report and no version came back. The code says
    the version went unreported, and the message is that plus exactly what
    the units recorded -- the runner's exit code and what it means."""
    corners, engine_version, _ = _run_failed_job(
        tmp_path, monkeypatch, _exit_87_runner()
    )

    with pytest.raises(sim.SimError) as exc:
        _check(engine_version, corners)

    assert engine_version is None
    assert exc.value.code == "engine_version_unreported"
    (diagnostic,) = {d["message"] for c in corners for d in c["diagnostics"]}
    assert str(exc.value) == f"{_UNVERIFIED}{_NO_VERSION}; {diagnostic}"
    assert "finished 'failed' without a usable report: job command exited 87" in (
        diagnostic
    )
    assert "[exit 87 is the runner preflight reject" in diagnostic
    assert "runner_code" not in diagnostic


def test_failed_job_through_run_sim_names_the_unreported_version(tmp_path, monkeypatch):
    """The same job end to end: ``sim.run_sim`` hands the collected corners
    to the check, so the caller's one error names the runner's exit code."""
    _install_fake_batch_transport(monkeypatch, runner=_exit_87_runner())
    _write_body(tmp_path)
    path = _write_request(tmp_path, _batch_request(tmp_path, engine_version="44"))

    with pytest.raises(sim.SimError) as exc:
        sim.run_sim(str(path))

    assert exc.value.code == sim.ENGINE_VERSION_UNREPORTED_CODE
    assert "job command exited 87" in str(exc.value)


@pytest.mark.parametrize("pin", ["44", ">=44.2"])
@pytest.mark.parametrize(
    ("runner_code", "code", "lead", "quoted"),
    [
        (
            "engine_version_unmet",
            "engine_version_unmet",
            "unavailable",
            "the local engine probe found ngspice 42",
        ),
        (
            "batch_runner_version_mismatch",
            "engine_version_unreported",
            "unverified",
            "runner's klt is 0.10.0, client's is 0.9.2",
        ),
    ],
    ids=["pin-refusal", "skew-refusal"],
)
def test_a_recovered_envelope_names_its_code_in_the_pin_error(
    tmp_path, monkeypatch, runner_code, code, lead, quoted, pin
):
    """A recovered runner envelope: the top-level error carries its message
    and its ``runner_code``. Only the runner refusing *the pin* is
    ``engine_version_unmet``; a client/runner ``klt`` skew its gate refused
    (#9649) left no version for another reason, and the error says so."""
    runner = _FakeRunner()
    runner.default = fake_completed(_status("failed", exit_code="87"))
    runner.outputs = {"report.json": _envelope(quoted, code=runner_code)}
    corners, engine_version, _ = _run_failed_job(tmp_path, monkeypatch, runner)

    with pytest.raises(sim.SimError) as exc:
        _check(engine_version, corners, pin)

    message = str(exc.value)
    assert exc.value.code == code
    assert message.startswith(
        f"pinned simulator {lead}: request requires ngspice {pin}; the batch "
        "runner's report reported no ngspice version; batch job job-1 finished "
        "'failed' (job command exited 87): the job's klt reported: " + quoted
    )
    assert message.endswith(f" (runner_code: {runner_code})")


@pytest.mark.parametrize(
    "runner_code", ["engine_version_unmet", "batch_runner_version_mismatch"]
)
def test_remote_cause_is_one_text_line_and_verbatim_in_json(
    tmp_path, monkeypatch, capsys, runner_code
):
    message = "runner probe failed\nengine log follows"
    runner = _exit_87_runner()
    runner.outputs = {"report.json": _envelope(message, code=runner_code)}
    _install_fake_batch_transport(monkeypatch, runner=runner)
    _write_body(tmp_path)
    path = str(_write_request(tmp_path, _batch_request(tmp_path, engine_version="44")))

    code, _, error = _cli(capsys, path, fmt="text")
    assert code == 1
    assert r"runner probe failed\nengine log follows" in error.splitlines()[-1]

    assert main(["sim", path, "--format", "json"]) == 1
    assert message in _stderr_json(capsys)["error"]["message"]


def test_a_reported_mismatching_version_keeps_the_cause_off():
    """Control: a version that failed the pin is ``engine_version_unmet`` as
    before, and no job failure is appended -- the comparison, not the job,
    is the reason."""
    corners = [{"diagnostics": [{"code": "batch_job_failed", "message": "lost"}]}]

    with pytest.raises(sim.SimError) as exc:
        _check("42", corners)

    assert exc.value.code == "engine_version_unmet"
    assert str(exc.value) == (
        "pinned simulator unavailable: request requires ngspice 44; the batch "
        "runner's report found ngspice 42"
    )


def test_the_local_probe_without_a_version_keeps_engine_version_unmet():
    """Only the off-host check splits the missing version out: the local
    probe still fails closed as ``engine_version_unmet``."""
    with pytest.raises(sim.SimError, match="reported no ngspice version") as exc:
        sim._check_engine_version_pin((44,), None, "ngspice", where="worker")

    assert exc.value.code == "engine_version_unmet"


# --------------------------------------------------------------------------- #
# What counts as the cause of a missing version
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "units",
    [
        None,
        [],
        [{"diagnostics": []}],
        ["not a unit"],
        [{"diagnostics": "not a list"}],
        [{"diagnostics": ["not a diagnostic"]}],
        [{"diagnostics": [{"code": []}]}],
        [{"diagnostics": [{"code": {}}]}],
        [{"diagnostics": [{"code": "batch_poll_timeout", "message": "polling"}]}],
    ],
    ids=(
        "none empty undiagnosed bad-unit bad-diagnostics bad-diagnostic "
        "list-code object-code other"
    ).split(),
)
def test_nothing_naming_a_failed_job_leaves_the_cause_off(units):
    """Only a job that ended without a report is a cause. A row that is
    malformed, undiagnosed or diagnosed with anything else contributes
    nothing, and the refusal is the bare unreported version."""
    with pytest.raises(sim.SimError) as exc:
        _check(None, units)

    assert exc.value.code == "engine_version_unreported"
    assert str(exc.value) == _UNVERIFIED + _NO_VERSION


def test_the_first_units_job_failure_is_the_cause():
    units = [
        {"diagnostics": [{"code": "timeout", "message": "the engine's timeout"}]},
        {"diagnostics": [{"code": "batch_job_timeout", "message": "job j1 timed out"}]},
        {"diagnostics": [{"code": "batch_job_failed", "message": "job j2 failed"}]},
    ]

    with pytest.raises(sim.SimError) as exc:
        _check(None, units)

    assert str(exc.value) == f"{_UNVERIFIED}{_NO_VERSION}; job j1 timed out"


def test_a_job_failure_without_a_message_names_its_code():
    units = [
        {
            "diagnostics": [
                {"code": "batch_job_failed", "runner_code": "engine_version_unmet"}
            ]
        }
    ]

    with pytest.raises(sim.SimError) as exc:
        _check(None, units)

    assert exc.value.code == "engine_version_unmet"
    assert str(exc.value).endswith(
        "batch_job_failed (runner_code: engine_version_unmet)"
    )


@pytest.mark.parametrize(
    ("pin", "backend"), [(None, "batch"), ((44,), "local"), ((44,), "local-parallel")]
)
def test_the_split_is_the_off_host_check_s_alone(pin, backend):
    """No pin, or a backend this process probes: the check has nothing to
    say, whatever the units carry."""
    _check_units = [{"diagnostics": [{"code": "batch_job_failed"}]}]
    sim_pin_settle.check_offhost_engine_version_pin(
        pin, backend, "ngspice", None, _check_units
    )


# --------------------------------------------------------------------------- #
# Deck lists
# --------------------------------------------------------------------------- #


def test_a_failed_deck_job_names_the_runner_exit(tmp_path, monkeypatch, capsys):
    """A deck-list job refused by the runner preflight (exit 87) with no
    envelope recovered reports no version. The CLI's one error says the
    version went unreported and carries the cause the units recorded."""
    write_stub_engine(tmp_path)
    fleet = _FakeFleet({"state": "failed", "exit_code": "87"})
    fleet.fail_collect = True
    _install(monkeypatch, fleet)
    path = str(write_request(tmp_path, _pinned(tmp_path)))

    code, stdout, envelope = _cli(capsys, path, "--backend", "batch")

    assert code == 1
    assert stdout is None
    assert envelope["error"]["code"] == sim.ENGINE_VERSION_UNREPORTED_CODE
    (job_id,) = fleet.specs
    message = envelope["error"]["message"]
    assert message.startswith(
        "pinned simulator unverified: request requires ngspice "
        f"{RUNNER_VERSION}; the batch runner's report reported no ngspice "
        "version; "
    )
    assert f"batch job {job_id} finished 'failed' (job command exited 87)" in message
    assert "runner_code" not in message
