"""PR #12494 review: abort lines a deck names or writes itself.

A deck's ``.title`` can be spelled like ngspice's abort report, and a deck can
``echo`` such a line with any number in it. Neither may hide a real abort or
put a value in the report that JSON cannot hold (issue #12487).

The engine and the stream constants are ``test_sim_decks_timestep_abort``'s;
the ones derived here were compared with what ngspice 47 wrote.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools import sim_decks_abort
from test_sim_decks import _resume, deck_request
from test_sim_decks_timestep_abort import (
    _CLEAN_STDOUT_47,
    _LINE,
    _PARTIAL_STDERR_47,
    _PARTIAL_STDOUT_47,
    _TITLE_ECHO_STDOUT_47,
    _abort,
)
from test_sim_decks_transient_op import _SWEEP, _rows, _write_units

#: ngspice 47's stdout for a healthy deck whose ``.title`` directive is the
#: abort line and that prints a table. A title on the deck's first line is
#: echoed lowercased; this one is echoed as written, both times on stdout.
_KEPT_TITLE_STDOUT_47 = _TITLE_ECHO_STDOUT_47.replace(_LINE.lower(), _LINE)
#: ngspice 47's stdout for the issue's ``partial.cir`` under that ``.title``.
#: Nothing is printed, so the title is there once; the aborts are on stderr.
_KEPT_TITLE_PARTIAL_STDOUT_47 = _PARTIAL_STDOUT_47.replace(
    b"Circuit: feedback", b"Circuit: " + _LINE
)


def _line(time: str, timestep: str) -> bytes:
    return _LINE.replace(b"1e-09", time.encode()).replace(
        b"1.25e-23", timestep.encode()
    )


@pytest.mark.parametrize(
    ("streams", "expected"),
    [
        ((_PARTIAL_STDERR_47, _KEPT_TITLE_PARTIAL_STDOUT_47), _abort(1)),
        ((_PARTIAL_STDERR_47 * 2, _KEPT_TITLE_PARTIAL_STDOUT_47), _abort(2)),
        # A real abort beside both echoes: the table's is not counted with it.
        ((_PARTIAL_STDERR_47, _KEPT_TITLE_STDOUT_47), _abort(1)),
        # The title and its echo alone, on whichever stream they are.
        ((b"", _KEPT_TITLE_STDOUT_47), None),
        ((_KEPT_TITLE_STDOUT_47, b""), None),
    ],
)
def test_a_title_excludes_only_its_own_streams_echo(streams, expected):
    assert sim_decks_abort.diagnostic(*streams) == expected


@pytest.mark.parametrize(
    ("time", "timestep", "time_s", "timestep_s"),
    [
        ("1e400", "1.25e-23", None, 1.25e-23),
        ("1e-09", "-1e400", 1e-9, None),
        ("-1e400", "1e400", None, None),
    ],
)
def test_a_number_no_float_holds_is_null_and_the_line_still_counts(
    time, timestep, time_s, timestep_s
):
    line = _line(time, timestep)

    found = sim_decks_abort.diagnostic(line + b"\n" + _PARTIAL_STDERR_47)

    assert found == _abort(2, line, time_s, timestep_s)
    assert json.loads(json.dumps(found, allow_nan=False)) == found


def test_report_and_record_hold_the_same_strict_json_evidence(tmp_path):
    """Passing units, first run and resumed: the title hides no real abort,
    and the overflowing line leaves the report and record strict JSON."""
    overflow = _line("1e400", "-1e400")
    units = {
        "aborted": {
            "stdout": _KEPT_TITLE_PARTIAL_STDOUT_47,
            "stderr": _PARTIAL_STDERR_47 * 2,
            **_SWEEP,
        },
        "titled": {"stdout": _KEPT_TITLE_STDOUT_47, **_SWEEP},
        "overflow": {"stdout": _CLEAN_STDOUT_47 + overflow + b"\n", **_SWEEP},
    }
    expected = {
        "aborted": [_abort(2)],
        "titled": [],
        "overflow": [_abort(1, overflow, None, None)],
    }
    request = _write_units(tmp_path, deck_request(tmp_path), units)

    for resumed in (False, True):
        report = _resume(tmp_path, request)

        json.dumps(report, allow_nan=False)
        rows = _rows(report)
        assert {name: row["diagnostics"] for name, row in rows.items()} == expected
        assert (report["status"], report["passed"]) == ("pass", len(units))
        for name, row in rows.items():
            assert row["resumed"] is resumed
            text = (tmp_path / "out" / name / "unit.json").read_text(encoding="utf-8")
            record = json.loads(text)
            json.dumps(record, allow_nan=False)
            assert record["result"]["diagnostics"] == expected[name]
