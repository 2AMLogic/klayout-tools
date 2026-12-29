"""``klt sim-replay`` and the ngspice init settings behind the seeds (#11959).

Equal seeds draw equal samples only under equal ngspice init settings, so
pairing also reads ``environment.ngspice_init`` (its ``observed`` block on a
batch report). Settings known to differ refuse the comparison; settings a
report does not record are ``unknown``, never a match.
"""

from __future__ import annotations

import json

import pytest

from helpers.sim_replay_reports import (
    ABSENT,
    cli,
    compare,
    run_cli,
    two_samples,
    with_init,
    write,
)
from klayout_tools.sim_replay import INIT_SETTINGS_DIFFER, SimReplayError
from klayout_tools.sim_replay_init import (
    DIGEST,
    LINES,
    NONE,
    UNRECORDED,
    settings,
)


def _block(source: str, lines=None, sha: str | None = None) -> dict:
    return {"source": source, "lines": lines, "sha256": sha}


HSA = _block(
    "request", ["set num_threads=1", "set ngbehavior=hsa"], "sha256:" + "1" * 64
)
HSA_OTHER_PIN = _block(
    "request", ["set num_threads=4", "set ngbehavior=hsa"], "sha256:" + "2" * 64
)
NO_FILE = _block("none")
PIN = _block("thread_pin", ["set num_threads=1"], "sha256:" + "3" * 64)
OTHER_PIN = _block("thread_pin", ["set num_threads=8"], "sha256:" + "4" * 64)
NOASKQUIT = _block("request", ["set noaskquit"], "sha256:" + "5" * 64)
HOME = _block("home", None, "sha256:" + "6" * 64)
OTHER_HOME = _block("home", None, "sha256:" + "7" * 64)
RUNNER = _block("runner")


def runner(observed) -> dict:
    """A corner-mode batch report's block: ``runner`` plus what its worker saw."""
    return {**RUNNER, "observed": observed}


def refusal(tmp_path, a: dict, b: dict) -> SimReplayError:
    with pytest.raises(SimReplayError) as excinfo:
        compare(tmp_path, a, b)
    return excinfo.value


# --------------------------------------------------------------------------- #
# Settings known to differ refuse the replay
# --------------------------------------------------------------------------- #


def test_a_different_ngbehavior_is_refused_as_different_draws(tmp_path):
    error = refusal(
        tmp_path, with_init(two_samples(), HSA), with_init(two_samples(), PIN)
    )

    assert error.code == INIT_SETTINGS_DIFFER
    message = str(error)
    assert "different draws" in message
    assert "report A's ngspice init sets ngbehavior=hsa" in message
    assert "report B's sets no ngbehavior" in message


def test_a_different_ngbehavior_exits_1_with_a_code(tmp_path, capsys):
    code, out, err = run_cli(
        tmp_path,
        capsys,
        with_init(two_samples(), HSA),
        with_init(two_samples(), NO_FILE),
        "--tolerance",
        "0",
    )

    assert (code, out) == (1, "")
    error = json.loads(err)["error"]
    assert error["command"] == "sim-replay"
    assert error["code"] == INIT_SETTINGS_DIFFER
    assert "ngbehavior=hsa" in error["message"]


def test_a_batch_report_is_judged_by_what_its_workers_observed(tmp_path):
    observed_hsa = runner(
        _block("request", ["set num_threads=2", "set ngbehavior=hsa"])
    )
    error = refusal(
        tmp_path,
        with_init(two_samples(), observed_hsa),
        with_init(two_samples(), runner(NO_FILE)),
    )

    assert error.code == INIT_SETTINGS_DIFFER
    assert "different draws" in str(error)


def test_another_init_difference_is_refused_with_the_draws_unknown(tmp_path):
    error = refusal(
        tmp_path, with_init(two_samples(), NOASKQUIT), with_init(two_samples(), PIN)
    )

    assert error.code == INIT_SETTINGS_DIFFER
    message = str(error)
    assert "different ngspice init settings" in message
    assert "'set noaskquit' where report B's has no such line" in message
    assert "is not known" in message


def test_different_home_init_files_are_refused(tmp_path):
    error = refusal(
        tmp_path, with_init(two_samples(), HOME), with_init(two_samples(), OTHER_HOME)
    )

    assert error.code == INIT_SETTINGS_DIFFER
    message = str(error)
    assert HOME["sha256"] in message and OTHER_HOME["sha256"] in message
    assert "is not known" in message


def test_a_value_difference_under_differing_settings_is_still_a_refusal(
    tmp_path, capsys
):
    a = with_init(two_samples(), HSA)
    b = with_init(two_samples(vout=(1.0, 1.35)), NO_FILE)

    code, out, _ = run_cli(tmp_path, capsys, a, b, "--tolerance", "0.001")

    assert (code, out) == (1, "")


def test_a_different_seed_list_still_comes_first(tmp_path):
    a = with_init(two_samples(), HSA)
    b = with_init(two_samples(vout=(1.0, 1.35)), NO_FILE)
    b["corners"][1]["monte_carlo"]["seed"] = 999

    error = refusal(tmp_path, a, b)

    assert error.code is None
    assert "different seed list" in str(error)


# --------------------------------------------------------------------------- #
# The same recorded settings keep the verdict
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("block_a", "block_b", "kinds"),
    [
        (HSA, HSA_OTHER_PIN, (LINES, LINES)),
        (HSA, runner(HSA), (LINES, LINES)),
        (PIN, OTHER_PIN, (LINES, LINES)),
        (PIN, NO_FILE, (LINES, NONE)),
        (NO_FILE, NO_FILE, (NONE, NONE)),
        (NO_FILE, runner(NO_FILE), (NONE, NONE)),
        (HOME, HOME, (DIGEST, DIGEST)),
    ],
)
def test_the_same_recorded_settings_match(tmp_path, block_a, block_b, kinds):
    result = compare(
        tmp_path, with_init(two_samples(), block_a), with_init(two_samples(), block_b)
    )

    assert result["status"] == "pass"
    assert result["init_settings"] == {
        "status": "match",
        "a": kinds[0],
        "b": kinds[1],
    }


@pytest.mark.parametrize(
    ("edit", "code", "status"),
    [
        (lambda r: None, 0, "pass"),
        (lambda r: r["corners"][1]["measurements"][0].update(value=1.35), 3, "fail"),
        (lambda r: r["corners"][1].update(status="error"), 4, "inconclusive"),
    ],
)
def test_the_verdicts_and_exit_codes_do_not_move_under_equal_settings(
    tmp_path, capsys, edit, code, status
):
    a = with_init(two_samples(), HSA)
    b = with_init(two_samples(), HSA_OTHER_PIN)
    edit(b)

    code_out, out, err = run_cli(tmp_path, capsys, a, b, "--tolerance", "0.001")

    assert (code_out, err) == (code, "")
    assert json.loads(out)["status"] == status
    assert json.loads(out)["init_settings"]["status"] == "match"


# --------------------------------------------------------------------------- #
# Settings a report does not record are unknown, never a match
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("block_a", "block_b", "kinds"),
    [
        (ABSENT, HSA, (UNRECORDED, LINES)),
        (None, NO_FILE, (UNRECORDED, NONE)),
        (RUNNER, NO_FILE, (UNRECORDED, NONE)),
        (runner(None), NO_FILE, (UNRECORDED, NONE)),
        (HOME, PIN, (DIGEST, LINES)),
        (HOME, NO_FILE, (DIGEST, NONE)),
    ],
)
def test_unrecorded_settings_are_unknown_and_never_a_match(
    tmp_path, capsys, block_a, block_b, kinds
):
    code, out, err = run_cli(
        tmp_path,
        capsys,
        with_init(two_samples(), block_a),
        with_init(two_samples(), block_b),
        "--tolerance",
        "0",
    )

    assert (code, err) == (0, "")
    assert json.loads(out)["init_settings"] == {
        "status": "unknown",
        "a": kinds[0],
        "b": kinds[1],
    }


@pytest.mark.parametrize(
    "block",
    [
        _block("request", None),
        _block("request", ["set ngbehavior=hsa", 3]),
        _block("thread_pin", "set num_threads=1"),
        _block("home"),
        _block("runner"),
        _block("spiceinit"),
        "set ngbehavior=hsa",
    ],
)
def test_a_block_that_cannot_be_read_is_unrecorded(block):
    assert settings({"environment": {"ngspice_init": block}}).kind == UNRECORDED


def test_a_report_without_an_environment_records_nothing():
    assert settings({}).kind == UNRECORDED


# --------------------------------------------------------------------------- #
# Reading the variable
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("lines", "expected"),
    [
        (["set ngbehavior=hsa"], "hsa"),
        (['set ngbehavior = "hsa"'], "hsa"),
        (["set num_threads=1 ngbehavior=hsa numdgt=12"], "hsa"),
        (["set ngbehavior=hsa", "unset ngbehavior"], None),
        (["unset ngbehavior", "set ngbehavior = 'a h'"], "a h"),
        (["set ngbehavior=hsa", "set ngbehavior=hs"], "hs"),
        (["set NGBEHAVIOR=hsa"], None),
        (["* set ngbehavior=hsa"], None),
        ([], None),
    ],
)
def test_ngbehavior_is_the_last_assignment_among_the_lines(lines, expected):
    block = _block("request", lines, "sha256:" + "0" * 64)

    assert settings({"environment": {"ngspice_init": block}}).ngbehavior == expected


def test_klts_thread_pin_is_not_part_of_the_settings():
    block = _block(
        "request", ["set num_threads=1", " set num_threads = 2 ", "set ngbehavior=hsa"]
    )

    assert settings({"environment": {"ngspice_init": block}}).identity == (
        "set ngbehavior=hsa",
    )


# --------------------------------------------------------------------------- #
# Text output
# --------------------------------------------------------------------------- #


def test_text_output_names_the_init_settings(tmp_path, capsys):
    code, out, err = cli(
        capsys,
        write(tmp_path, "a.json", with_init(two_samples(), HOME)),
        write(tmp_path, "b.json", with_init(two_samples(), PIN)),
        "--tolerance",
        "0",
        "--format",
        "text",
    )

    assert (code, err) == (0, "")
    assert "init settings: unknown  A: digest  B: lines" in out
