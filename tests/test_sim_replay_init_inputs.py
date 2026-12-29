"""``klt sim-replay``: equal init records that do not fix the settings (#11959).

The report records the init file's lines, not what they read. When equal lines
pull in another file, or ask the shell or the environment, the two runs may
still have drawn under different settings: ``unknown``, never a match.
"""

from __future__ import annotations

import json

import pytest

from helpers.sim_replay_reports import compare, run_cli, two_samples, with_init


def _request(*lines: str) -> dict:
    return {"source": "request", "lines": list(lines), "sha256": "sha256:" + "8" * 64}


@pytest.mark.parametrize(
    "line",
    [
        "source other.spiceinit",
        "*#source other.spiceinit",
        "*#if 1\n  *#source other.spiceinit\n*#end",
        "\t*#set ngbehavior=$MODE",
        "set noaskquit ; source other.spiceinit",
        ".include other.spiceinit",
        # A script named as a command.
        "other.spiceinit",
        # The shell and the environment are not recorded either.
        "set ngbehavior=`cat mode`",
        "set ngbehavior=$MODE",
    ],
)
def test_equal_lines_reading_unrecorded_input_are_unknown(tmp_path, capsys, line):
    block = _request("set num_threads=1", line)
    a = with_init(two_samples(), block)

    code, out, err = run_cli(tmp_path, capsys, a, a, "--tolerance", "0")

    assert (code, err) == (0, "")
    assert json.loads(out)["status"] == "pass"
    assert json.loads(out)["init_settings"] == {
        "status": "unknown",
        "a": "lines",
        "b": "lines",
    }
    # The values still decide the verdict.
    b = with_init(two_samples(vout=(1.0, 1.35)), block)
    code, out, _ = run_cli(tmp_path, capsys, a, b, "--tolerance", "0.001")
    assert (code, json.loads(out)["status"]) == (3, "fail")


def test_a_branch_over_recorded_lines_is_still_confirmed(tmp_path):
    block = _request(
        "set num_threads=2", "if $num_threads = 2", "set ngbehavior=hsa", "end"
    )
    a = with_init(two_samples(), block)

    assert compare(tmp_path, a, a)["init_settings"]["status"] == "match"


def test_a_thread_count_no_recorded_line_sets_is_not_confirmed(tmp_path):
    block = _request("if $num_threads = 2", "set ngbehavior=hsa", "end")
    a = with_init(two_samples(), block)

    assert compare(tmp_path, a, a)["init_settings"]["status"] == "unknown"


@pytest.mark.parametrize("preamble", ["", "set num_threads=1"])
def test_moving_an_indented_command_off_the_first_line_changes_replay(
    tmp_path, capsys, preamble
):
    line = "  *#set ngbehavior=hsa"
    a = with_init(two_samples(), _request(line))
    b = with_init(two_samples(), _request(preamble + "\n" + line))

    code, out, err = run_cli(tmp_path, capsys, a, b, "--tolerance", "0")

    assert (code, out) == (1, "")
    error = json.loads(err)["error"]
    assert error["code"] == "init_settings_differ"
    assert "first" in error["message"]


def test_leading_blank_and_pin_both_allow_indented_command(tmp_path):
    line = "  *#set ngbehavior=hsa"
    a = with_init(two_samples(), _request("\n" + line))
    b = with_init(two_samples(), _request("set num_threads=1", line))

    assert compare(tmp_path, a, b)["init_settings"]["status"] == "match"
