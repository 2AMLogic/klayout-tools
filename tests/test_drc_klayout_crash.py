"""``klayout_crashed``: a ``--engine klayout`` run whose klayout died by
signal before writing a report is a coded failure that says the crash can be
intermittent and names the deck's thread count as a lever (issue #11340;
split from test_drc_klayout_engine.py for the file-size ratchet).

Before this the error named the signal but carried no ``error.code``, so a
caller could not tell an engine crash -- the one failure worth rerunning
unchanged -- from a deck error, a timeout or bad input without parsing prose.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools.cli import main
from klayout_tools.drc import DrcError, run_drc_klayout_engine
from klayout_tools.drc_klayout_launch import CODE_KLAYOUT_CRASHED
from test_drc_klayout_engine import (
    _stub_klayout_drc_subprocess,
    _write_deck_file,
    _write_gds,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: The stable part of the reported output (#11340): klayout's own crash
#: handler prints the signal and a backtrace, then exits ``0``. A klayout
#: killed outright reports the same death as a negative return code instead,
#: with whatever progress it had printed before dying.
_REPORTED_BACKTRACE = (
    "Executing rule m3.4\n"
    "ERROR: Signal number: 11\n"
    "Backtrace (top):\n"
    "  db::CompoundRegionLogicalBoolOperationNode::do_compute_local ...\n"
    "  db::local_processor<...>::compute_local_cell ...\n"
    "  tl::Worker::run()\n"
)

_CRASH_FORMS = [
    pytest.param(-11, "host tools ready\n", id="negative-returncode"),
    pytest.param(0, _REPORTED_BACKTRACE, id="klayout-crash-handler"),
]

_CRASH_LEAD = "klayout crashed (SIGSEGV) before producing a report file"


def _stub_run(monkeypatch, tmp_path, *, returncode, stdout, write_report=False):
    _stub_klayout_drc_subprocess(
        monkeypatch, write_report=write_report, returncode=returncode, stdout=stdout
    )
    return _write_gds(tmp_path / "test.gds"), _write_deck_file(tmp_path / "deck.lydrc")


@pytest.mark.parametrize(("returncode", "stdout"), _CRASH_FORMS)
def test_no_report_crash_is_coded_and_keeps_klayout_output(
    tmp_path, monkeypatch, returncode, stdout
):
    """Both forms of death by signal -- a negative return code, and klayout's
    own ``ERROR: Signal number: N`` line -- raise one coded error that still names
    the signal and still quotes klayout's output."""
    gds, deck_file = _stub_run(
        monkeypatch, tmp_path, returncode=returncode, stdout=stdout
    )

    with pytest.raises(DrcError) as excinfo:
        run_drc_klayout_engine(gds, deck_file)

    assert excinfo.value.code == CODE_KLAYOUT_CRASHED
    message = str(excinfo.value)
    assert _CRASH_LEAD in message
    assert stdout.strip() in message


@pytest.mark.parametrize(("returncode", "stdout"), _CRASH_FORMS)
def test_cli_crash_envelope_carries_the_code_and_exits_one(
    tmp_path, monkeypatch, capsys, returncode, stdout
):
    gds, deck_file = _stub_run(
        monkeypatch, tmp_path, returncode=returncode, stdout=stdout
    )

    exit_code = main(
        [
            "drc",
            gds,
            "--engine",
            "klayout",
            "--deck-file",
            deck_file,
            "--format",
            "json",
        ]
    )

    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["code"] == "klayout_crashed"
    assert _CRASH_LEAD in error["message"]
    assert stdout.strip() in error["message"]


def test_crash_hint_offers_a_rerun_and_the_thread_lever_without_naming_it(
    tmp_path, monkeypatch
):
    """The hint says the crash can be intermittent (so a rerun may succeed)
    and points at the deck's thread count -- but the global's name belongs to
    the deck and the cause is not confirmed, so neither is asserted."""
    gds, deck_file = _stub_run(monkeypatch, tmp_path, returncode=-11, stdout="")

    with pytest.raises(DrcError) as excinfo:
        run_drc_klayout_engine(gds, deck_file)

    message = str(excinfo.value)
    assert "can be intermittent" in message
    assert "rerun" in message
    assert "lower thread count" in message
    assert "--deck-var" in message
    assert "docs/cli/drc.md" in message
    assert "names neither the variable nor a confirmed cause" in message
    assert "does not confirm that a value took effect" in message
    # No specific variable name is offered as the one to set.
    assert "threads=1" not in message
    assert "thr=1" not in message


@pytest.mark.parametrize(
    ("returncode", "stdout"),
    [
        pytest.param(0, "deck script raised an error\n", id="exit-zero"),
        pytest.param(1, "whatever\n", id="exit-one"),
    ],
)
def test_missing_report_without_a_signal_is_neither_coded_nor_hinted(
    tmp_path, monkeypatch, returncode, stdout
):
    """Only a death by signal gets the crash code and its hint: a deck that
    merely failed before ``report(...)`` keeps the uncoded error, with no
    rerun or thread guidance."""
    gds, deck_file = _stub_run(
        monkeypatch, tmp_path, returncode=returncode, stdout=stdout
    )

    with pytest.raises(DrcError) as excinfo:
        run_drc_klayout_engine(gds, deck_file)

    assert excinfo.value.code is None
    message = str(excinfo.value)
    assert "did not produce a report file" in message
    assert "intermittent" not in message
    assert "thread" not in message.lower()
    assert stdout.strip() in message


@pytest.mark.parametrize(
    ("returncode", "stdout"),
    [
        pytest.param(0, "deck script raised an error\n", id="exit-zero"),
        pytest.param(
            1,
            "Checking Signal number: 11\nERROR: required input layer is missing\n",
            id="incidental-progress-message",
        ),
        pytest.param(
            1, "ERROR: Signal number: 11 is unsupported\n", id="longer-error-line"
        ),
    ],
)
def test_cli_missing_report_without_a_signal_carries_no_code(
    tmp_path, monkeypatch, capsys, returncode, stdout
):
    gds, deck_file = _stub_run(
        monkeypatch, tmp_path, returncode=returncode, stdout=stdout
    )

    exit_code = main(
        [
            "drc",
            gds,
            "--engine",
            "klayout",
            "--deck-file",
            deck_file,
            "--format",
            "json",
        ]
    )

    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert "code" not in error
    assert "did not produce a report file" in error["message"]
    assert stdout.strip() in error["message"]
    assert "thread" not in error["message"].lower()


@pytest.mark.parametrize(("returncode", "stdout"), _CRASH_FORMS)
def test_cli_crosscheck_reports_native_crash_as_engine_failed(
    tmp_path, monkeypatch, capsys, returncode, stdout
):
    gds, deck_file = _stub_run(
        monkeypatch, tmp_path, returncode=returncode, stdout=stdout
    )

    exit_code = main(
        [
            "drc",
            gds,
            "--engine",
            "both",
            "--deck",
            "sky130",
            "--deck-file",
            deck_file,
            "--format",
            "json",
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 4, captured.err
    report = json.loads(captured.out)
    assert report["status"] == "not_checked"
    assert report["reports"]["native"] is None
    comparison = report["comparison"]
    assert comparison["state"] == "engine_failed"
    assert _CRASH_LEAD in comparison["error"]["message"]
    assert stdout.strip() in comparison["error"]["message"]


@pytest.mark.parametrize(("returncode", "stdout"), _CRASH_FORMS)
def test_crash_that_leaves_a_report_keeps_the_deck_abort_judgement(
    tmp_path, monkeypatch, returncode, stdout
):
    gds, deck_file = _stub_run(
        monkeypatch,
        tmp_path,
        returncode=returncode,
        stdout=stdout,
        write_report=True,
    )

    with pytest.raises(DrcError) as excinfo:
        run_drc_klayout_engine(gds, deck_file)

    assert excinfo.value.code == "klayout_deck_aborted"
    message = str(excinfo.value)
    assert f"exit status {returncode}" in message
    assert stdout.strip() in message


def test_list_rule_categories_keeps_the_crash_code(tmp_path, monkeypatch, capsys):
    """A deck that crashes on the listing's empty layout is re-framed as
    "could not list", with the original ``code`` preserved."""
    _stub_klayout_drc_subprocess(monkeypatch, write_report=False, returncode=-11)
    deck_file = _write_deck_file(tmp_path / "deck.lydrc")

    exit_code = main(
        [
            "drc",
            "--engine",
            "klayout",
            "--list-rule-categories",
            "--deck-file",
            deck_file,
            "--format",
            "json",
        ]
    )

    assert exit_code == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "klayout_crashed"
    assert _CRASH_LEAD in error["message"]


def test_negative_control_crash_is_attributed_and_keeps_the_code(
    tmp_path, monkeypatch, capsys
):
    """The fixture runs first, through the same launch: its crash is
    attributed to the control by message prefix, with the code intact."""
    _stub_klayout_drc_subprocess(monkeypatch, write_report=False, returncode=-11)
    gds = _write_gds(tmp_path / "test.gds")
    control = _write_gds(tmp_path / "control.gds")
    deck_file = _write_deck_file(tmp_path / "deck.lydrc")

    exit_code = main(
        [
            "drc",
            gds,
            "--engine",
            "klayout",
            "--deck-file",
            deck_file,
            "--negative-control",
            control,
            "--format",
            "json",
        ]
    )

    assert exit_code == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "klayout_crashed"
    assert error["message"].startswith(f"negative control '{control}': {_CRASH_LEAD}")
