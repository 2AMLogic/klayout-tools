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


@pytest.mark.parametrize(
    "hsa", [HSA, _block("request", ["set num_threads=1", "  *#set ngbehavior=hsa"])]
)
def test_a_different_ngbehavior_is_refused_as_different_draws(tmp_path, hsa):
    error = refusal(
        tmp_path, with_init(two_samples(), hsa), with_init(two_samples(), PIN)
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
        # The same home file may ``source`` another that changed.
        (HOME, HOME, (DIGEST, DIGEST)),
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
        _block("home", sha=""),
        _block("home", sha="sha256:"),
        _block("home", sha="sha256:" + "A" * 64),
        _block("home", sha="sha256:" + "0" * 63),
        _block("home", sha="0" * 64),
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
        (["set ngbehavior=hsa", "unset ngbehavior"], ""),
        (["unset ngbehavior", "set ngbehavior = 'a h'"], "a h"),
        (["set ngbehavior=hsa", "set ngbehavior=hs"], "hs"),
        # ngspice 47 reads names and values without regard to case.
        (["SET NGBEHAVIOR=HSA"], "hsa"),
        # The first assignment on one ``set`` command wins.
        (["set ngbehavior=hsa ngbehavior=ps"], "hsa"),
        (["set noaskquit ; set ngbehavior=hsa"], "hsa"),
        (["set noaskquit\nset ngbehavior=hsa"], "hsa"),
        (["* set ngbehavior=hsa"], ""),
        # On the first physical line ngspice passes indentation to the interpreter.
        (["*#set ngbehavior=hsa"], "hsa"),
        (["*# set ngbehavior=hsa"], "hsa"),
        (["  *#set ngbehavior=hsa"], None),
        (["* comment", "  *#set ngbehavior=hsa"], "hsa"),
        (["\n\t*#set ngbehavior=hsa"], "hsa"),
        (["* comment", "  *#*#set ngbehavior=hsa"], ""),
        (["*#*#set ngbehavior=hsa"], ""),
        (["*#if 0", "*#set ngbehavior=hsa", "*#end"], None),
        ([], ""),
        # Not established: the lines branch or substitute.
        (["if 0", "set ngbehavior=hsa", "end"], None),
        (["set ngbehavior=$mode"], None),
        (["source other.sp"], None),
    ],
)
def test_ngbehavior_is_read_the_way_ngspice_sets_it(lines, expected):
    block = _block("request", lines, "sha256:" + "0" * 64)

    assert settings({"environment": {"ngspice_init": block}}).ngbehavior == expected


@pytest.mark.parametrize(
    ("lines", "unpinned"),
    [
        (["set num_threads=1", "set noaskquit"], ("set noaskquit",)),
        # Only the leading line can be klt's: a later assignment is kept.
        (["set num_threads=1", "set num_threads=2"], ("set num_threads=2",)),
        (["set noaskquit", "set num_threads=2"], None),
        # Not klt's spelling.
        ([" set num_threads = 2 "], None),
        # Something after it may read the count.
        (["set num_threads=1", "if $num_threads = 2", "end"], None),
        (["set num_threads=1", "set n=$num_threads"], None),
        (["set num_threads=1", "source other.sp"], None),
        (["set num_threads=1", "*#if $num_threads = 2", "*#end"], None),
        (["set num_threads=1", "*#source other.sp"], None),
    ],
)
def test_only_an_unread_leading_pin_is_set_aside(lines, unpinned):
    read = settings({"environment": {"ngspice_init": _block("request", lines)}})

    assert read.identity == tuple(lines)
    assert read.unpinned == (tuple(lines) if unpinned is None else unpinned)


def _conditional(pin: int, *assignments: str, prefix: str = "") -> dict:
    """An init that selects ``hsa`` only when the thread count reads 2."""
    lines = [
        f"set num_threads={pin}",
        *assignments,
        f"{prefix}if $num_threads = 2",
        f"{prefix}set ngbehavior=hsa",
        f"{prefix}end",
    ]
    return _block("request", lines, "sha256:" + str(pin) * 64)


@pytest.mark.parametrize(
    ("block_a", "block_b"),
    [
        # The request's own assignment, behind klt's pin, picks the mode.
        (
            _conditional(1, "set num_threads=1"),
            _conditional(1, "set num_threads=2"),
        ),
        # So does the pin itself when nothing overrides it.
        (_conditional(1), _conditional(2)),
        # ngspice executes ``*#`` lines, so they read the pin too.
        (_conditional(1, prefix="*#"), _conditional(2, prefix="*#")),
        (_conditional(1, prefix="  *#"), _conditional(2, prefix="  *#")),
        # An explicit assignment is part of the request even when unread.
        (
            _block("request", ["set num_threads=1", "set num_threads=2"]),
            _block("request", ["set num_threads=1", "set num_threads=4"]),
        ),
    ],
)
def test_a_thread_count_the_request_sets_or_reads_is_compared(
    tmp_path, capsys, block_a, block_b
):
    code, out, err = run_cli(
        tmp_path,
        capsys,
        with_init(two_samples(), block_a),
        with_init(two_samples(), block_b),
        "--tolerance",
        "0.00001",
    )

    assert (code, out) == (1, "")
    error = json.loads(err)["error"]
    assert error["code"] == INIT_SETTINGS_DIFFER
    assert "set num_threads=" in error["message"]
    assert "is not known" in error["message"]


@pytest.mark.parametrize(
    ("lines_a", "lines_b"),
    [
        # One entry holding two lines writes the file two entries write.
        (
            ["set noaskquit\nset ngbehavior=hsa"],
            ["set noaskquit", "set ngbehavior=hsa"],
        ),
        (["set ngbehavior=hsa\n"], ["set ngbehavior=hsa"]),
        (
            ["set num_threads=1\nset ngbehavior=hsa"],
            ["set num_threads=8", "set ngbehavior=hsa"],
        ),
        # The request's own count, on a pinned host and on an unpinned one.
        (
            ["set num_threads=1", "set num_threads=2", "set noaskquit"],
            ["set num_threads=2", "set noaskquit"],
        ),
    ],
)
def test_inits_ngspice_reads_alike_match(tmp_path, capsys, lines_a, lines_b):
    code, out, err = run_cli(
        tmp_path,
        capsys,
        with_init(two_samples(), _block("request", lines_a)),
        with_init(two_samples(), _block("request", lines_b)),
        "--tolerance",
        "0",
    )

    assert (code, err) == (0, "")
    assert json.loads(out)["init_settings"]["status"] == "match"


@pytest.mark.parametrize("sha", ["", "sha256:", "not a digest"])
def test_a_malformed_digest_confirms_nothing(tmp_path, capsys, sha):
    block = _block("home", sha=sha)

    code, out, err = run_cli(
        tmp_path,
        capsys,
        with_init(two_samples(), block),
        with_init(two_samples(), block),
        "--tolerance",
        "0",
    )

    assert (code, err) == (0, "")
    assert json.loads(out)["init_settings"] == {
        "status": "unknown",
        "a": UNRECORDED,
        "b": UNRECORDED,
    }


@pytest.mark.parametrize(
    "lines_a",
    [
        # ngspice takes ``hsa`` here, the same mode as report B.
        ["set ngbehavior=hsa ngbehavior=ps"],
        # Which mode this leaves depends on a variable.
        ["if $x = 1", "set ngbehavior=ps", "end"],
    ],
)
def test_different_draws_are_claimed_only_for_an_established_mode(tmp_path, lines_a):
    error = refusal(
        tmp_path,
        with_init(two_samples(), _block("request", lines_a)),
        with_init(two_samples(), _block("request", ["set ngbehavior=hsa"])),
    )

    assert error.code == INIT_SETTINGS_DIFFER
    assert "different draws" not in str(error)
    assert "is not known" in str(error)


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
