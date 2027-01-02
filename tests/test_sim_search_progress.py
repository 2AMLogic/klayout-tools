"""How far a ``search`` corner got when its engine died by a signal (#11980).

The crash itself is never real here. A fake ``subprocess.run`` writes a synthetic
ngspice log and returns a signal's negative return code or zero. The one
``real_ngspice`` test pins that a normal run leaves the lines being parsed.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from klayout_tools import sim, sim_search, sim_search_progress

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _decl(name: str) -> dict:
    return {
        "name": name,
        "search": {
            "source": "Ib",
            "lo": 0.0,
            "hi": 1e-3,
            "tol": 1e-6,
            "max_iter": 20,
            "analysis": {"kind": "op", "args": ""},
            "predicate": {"expr": "v(x) > 0.3"},
        },
    }


def _state(k: int) -> str:
    """A converged search's final print in the original unqualified format."""
    return (
        f"klt_s{k}_lo = 2.998046875000000e-04\n"
        f"klt_s{k}_hi = 3.007812500000000e-04\n"
        f"klt_s{k}_n = 1.000000000000000e+01\n"
        f"klt_s{k}_st = 0.000000000000000e+00\n"
        f"klt_s{k}_x = 3.007812500000000e-04\n"
    )


ONE = [{"name": "v", "expr": "v(x)"}, _decl("trip")]
TWO = [_decl("first"), _decl("second")]

NOT_STARTED = "; [search_not_started] "
UNFINISHED = "; [search_unfinished] "
FINISHED = "; [search_finished] "


@pytest.mark.parametrize(
    "spec, log, token, says",
    [
        (ONE, "", NOT_STARTED, "no search starting"),
        (ONE, "No. of Data Rows : 1\n", NOT_STARTED, "before the first probe"),
        (ONE, "klt_s0_begin\n", UNFINISHED, "search 'trip' started"),
        (ONE, "klt_s0_probe 0 0 0\n", UNFINISHED, "search 'trip' started"),
        # A print cut short (no `st` yet) is not a printed state.
        (ONE, "klt_s0_begin\nklt_s0_lo = 1e-4\n", UNFINISHED, "'trip' started"),
        # Nor is one cut inside a number.
        (ONE, "klt_s0_begin\nklt_s0_lo = 1e+", UNFINISHED, "'trip' started"),
        (ONE, "klt_s0_begin\n" + _state(0), FINISHED, "('trip')"),
        (
            TWO,
            "klt_s0_begin\n" + _state(0) + "klt_s1_begin\n",
            UNFINISHED,
            "search 'second' started but its final state was not printed",
        ),
        (
            TWO,
            "klt_s0_begin\n" + _state(0),
            UNFINISHED,
            "search 'second' is unfinished",
        ),
        # The first search's state was lost: the later marker still locates it.
        (TWO, "klt_s0_begin\nklt_s1_begin\n", UNFINISHED, "'second' started"),
        (TWO, _state(0) + _state(1), FINISHED, "('first', 'second')"),
    ],
)
def test_clause_states_only_what_the_output_shows(spec, log, token, says):
    clause = sim_search_progress.killed_clause(spec, log)

    assert clause.startswith(token)
    assert says in clause
    assert ("came after" in clause) is (token == FINISHED)


def test_unfinished_clause_names_the_searches_that_did_report():
    log = "klt_s0_begin\n" + _state(0) + "klt_s1_begin\n"

    clause = sim_search_progress.killed_clause(TWO, log)

    assert clause.endswith("(state printed for 'first')")


def test_final_print_must_belong_to_the_search_that_started():
    log = _state(0) + "klt_s0_begin\n" + _state(1)

    assert sim_search_progress.killed_clause(TWO, log).startswith(UNFINISHED)
    outcomes = sim_search.extract_corner_searches(TWO, log)
    assert outcomes[0].code == outcomes[1].code == "search_no_result"


STRAY = "klt_s0_probe 42 0.875 1\n"


@pytest.mark.parametrize(
    "log",
    [
        STRAY + "klt_s0_begin\nklt_s0_probe 0 0 0\n" + _state(0) + "klt_s1_begin\n",
        "klt_s0_begin\nklt_s0_probe 0 0 0\n" + _state(0) + "klt_s1_begin\n" + STRAY,
    ],
    ids=["before-begin-marker", "under-another-search"],
)
def test_probe_must_belong_to_the_search_that_started(log):
    log += "klt_s1_probe 0 0 1\n" + _state(1)

    first, second = sim_search.extract_corner_searches(TWO, log).values()

    assert first.value is not None and second.value is not None
    assert first.probes == [{"round": 0, "input": 0, "predicate": False}]
    assert second.probes == [{"round": 0, "input": 0, "predicate": True}]


@pytest.mark.parametrize(
    "log",
    [
        "klt_s1_probe 42 0.875 1\nklt_s0_begin\n",
        "klt_s0_begin\nklt_s1_probe 42 0.875 1\n",
    ],
    ids=["before-begin-marker", "under-another-search"],
)
def test_clause_ignores_a_probe_outside_its_own_search(log):
    clause = sim_search_progress.killed_clause(TWO, log)

    assert clause.startswith(UNFINISHED)
    assert "search 'first' started" in clause


@pytest.mark.parametrize("index", ["1" * 4301, "00", "\u0661"])
def test_malformed_marker_does_not_start_a_section(index):
    stray = f"klt_s{index}_begin\n"
    log = f"{stray}v = 1\nklt_s0_begin\n{stray}klt_s0_probe 0 0 0\n" + _state(0)

    outcome = sim_search.extract_corner_searches(ONE, log)[1]

    assert outcome.value is not None
    assert outcome.probes == [{"round": 0, "input": 0, "predicate": False}]
    assert sim_search_progress.killed_clause(ONE, log).startswith(FINISHED)
    assert sim_search_progress.log_before_searches(ONE, log) == f"{stray}v = 1\n"
    # With only malformed markers there are no sections at all.
    assert sim_search_progress.search_logs(stray) == ({}, {}, {})


@pytest.mark.parametrize(
    "spec, log, before",
    [
        (TWO, "v = 1\nklt_s0_begin\nv = 2\nklt_s1_begin\nv = 3\n", "v = 1\n"),
        # A matching line printed by options.ngspice_init hides nothing.
        (ONE, "klt_s0_begin\nv = 1\nklt_s0_begin\n", "klt_s0_begin\nv = 1\n"),
        (ONE, "klt_s7_begin\nv = 1\n", "klt_s7_begin\nv = 1\n"),
        # No search declared, so no section is a search's.
        (ONE[:1], "klt_s0_begin\nv = 1\n", "klt_s0_begin\nv = 1\n"),
    ],
    ids=["two-searches", "preamble", "undeclared", "no-search"],
)
def test_ordinary_output_ends_at_the_first_search(spec, log, before):
    assert sim_search_progress.log_before_searches(spec, log) == before


def test_log_without_begin_markers_is_read_whole():
    log = "klt_s0_probe 0 0 0\n" + _state(0) + "klt_s1_probe 0 0 1\n"

    first, second = sim_search.extract_corner_searches(TWO, log).values()

    assert first.value is not None
    assert first.probes == [{"round": 0, "input": 0, "predicate": False}]
    assert second.code == "search_no_result"
    assert second.probes == [{"round": 0, "input": 0, "predicate": True}]
    clause = sim_search_progress.killed_clause(TWO, log)
    assert "search 'second' started" in clause


@pytest.mark.parametrize("value", ["3e+", "inf", "nan"])
def test_invalid_final_value_is_not_a_completed_search(value):
    state = _state(0).replace("klt_s0_", "const.klt_s0_")
    log = "klt_s0_begin\n" + state.split("_x")[0] + f"_x = {value}\n"

    assert sim_search_progress.killed_clause(ONE, log).startswith(UNFINISHED)
    assert sim_search.extract_corner_searches(ONE, log)[1].code == "search_no_result"


def test_rejection_must_match_both_the_search_and_the_source():
    log = (
        "klt_s0_begin\nError: no such device or model name IB.\n"
        "klt_s0_probe 0 0 0\n"
        "klt_s1_begin\nError: no such device or model name other\n"
        "klt_s1_probe 0 0 0\n"
    ) + _state(1)

    outcomes = sim_search.extract_corner_searches(TWO, log)

    assert outcomes[0].code == "search_probe_failed"
    assert not outcomes[0].probes
    assert outcomes[1].value is not None
    assert outcomes[1].probes == [{"round": 0, "input": 0, "predicate": False}]


def test_no_search_entry_has_no_clause_and_no_marker():
    spec = [{"name": "v", "expr": "v(x)"}]

    assert sim_search_progress.killed_clause(spec, "klt_s0_begin\n") == ""
    assert sim_search.control_lines(spec) == []


def test_each_search_is_marked_once_ahead_of_its_first_probe():
    lines = [line.strip() for line in sim_search.control_lines(TWO)]

    first, second = (lines.index(f"echo klt_s{k}_begin") for k in (0, 1))
    assert lines.count("echo klt_s0_begin") == lines.count("echo klt_s1_begin") == 1
    assert first < lines.index("op") < second
    assert second < lines.index("op", second)


def test_only_complete_probe_records_are_observations():
    log = (
        "klt_s0_probe 0 0 0\n"
        "klt_s0_probe 0 1e+ 1\n"
        "klt_s0_probe 0 inf 1\n"
        "klt_s0_probe 1 0.5\n1\n"
        "klt_s0_probe 1 0.5 2\n"
        "klt_s1_probe 0 -1e-4 -1\n"
        "klt_s1_probe 0 1e-4"
    )
    assert sim_search_progress.parse_probes(log) == {
        0: [{"round": 0, "input": 0.0, "predicate": False}],
        1: [{"round": 0, "input": -1e-4, "predicate": None}],
    }


# -- wired into run_sim ------------------------------------------------------ #


def _request(tmp_path: Path, measurements: list[dict], **options) -> str:
    (tmp_path / "body.spice").write_text("V1 in 0 1\nIb 0 x 0\nR1 x 0 1k\n")
    path = tmp_path / "request.json"
    path.write_text(
        json.dumps(
            {
                "netlist": "body.spice",
                "backend": "local",
                "analysis": {"kind": "op", "args": ""},
                "measurements": measurements,
                "options": {"keep_artifacts": False, **options},
            }
        )
    )
    return str(path)


def _run_with_log(tmp_path, monkeypatch, measurements, log, returncode):
    """``run_sim`` over one corner with a synthetic engine log and exit status."""
    real_run = sim.subprocess.run

    def fake_run(cmd, *args, **kwargs):
        if "-o" not in cmd:
            return real_run(cmd, *args, **kwargs)
        Path(cmd[cmd.index("-o") + 1]).write_text(log)
        return fake_completed("** ngspice-99\n", returncode=returncode)

    monkeypatch.setattr(sim.subprocess, "run", fake_run)
    (corner,) = sim.run_sim(_request(tmp_path, measurements))["corners"]
    return corner


def _killed(tmp_path, monkeypatch, measurements, log, returncode=-11):
    corner = _run_with_log(tmp_path, monkeypatch, measurements, log, returncode)
    (diagnostic,) = [d for d in corner["diagnostics"] if d["code"] == "engine_killed"]
    return corner, diagnostic["message"]


@pytest.mark.parametrize(
    "log, token",
    [
        ("", NOT_STARTED),
        ("klt_s0_begin\n", UNFINISHED),
        ("klt_s0_begin\n" + _state(0), FINISHED),
    ],
)
def test_run_sim_reports_the_phase(tmp_path, monkeypatch, log, token):
    corner, message = _killed(tmp_path, monkeypatch, [_decl("trip")], log)

    assert message.startswith("ngspice was killed by SIGSEGV")
    assert token in message
    assert corner["status"] == "error"


def test_converged_bracket_on_a_killed_corner_stays_an_error(tmp_path, monkeypatch):
    log = "klt_s0_begin\n" + _state(0)

    corner, message = _killed(
        tmp_path, monkeypatch, [_decl("trip")], log, returncode=-6
    )

    assert corner["engine_killed_by_signal"] == "SIGABRT"
    assert corner["status"] == "error"
    assert corner["measurements"][0]["search"]["converged"] is True
    # The clause precedes the quoted output, which stays last.
    assert message.index(FINISHED) < message.index("; last output:")


@pytest.mark.parametrize("returncode", [-11, 0], ids=["sigsegv", "zero-exit"])
@pytest.mark.parametrize(
    "prefix, tail",
    [
        ("", "klt_s0_probe 2 0.00025"),
        ("", _state(0).split("_x")[0]),
        ("", _state(0).split("_x")[0] + "_x = 3"),
        (
            "klt_expr_begin klt_s0_x\nklt_s0_x = 0.000000e+00\nklt_expr_end\n",
            _state(0).split("klt_s0_x")[0],
        ),
    ],
    ids=["partial-probe", "partial-label", "numeric-prefix", "earlier-scalar"],
)
def test_interruption_retains_probes_without_grading_a_bracket(
    tmp_path, monkeypatch, prefix, tail, returncode
):
    log = (
        f"{prefix}klt_s0_begin\n"
        "klt_s0_probe 0 0 0\n"
        "klt_s0_probe 0 0.001 1\n"
        "klt_s0_probe 1 0.0005 1\n"
        f"{tail}"
    )
    spec = [_decl("trip")]
    if prefix:
        spec.insert(0, {"name": "klt_s0_x", "expr": "v(x)"})

    corner = _run_with_log(tmp_path, monkeypatch, spec, log, returncode)

    messages = [d["message"] for d in corner["diagnostics"]]
    if returncode:
        # Engine aborts suppress the per-measurement diagnostic.
        assert any(UNFINISHED in message for message in messages)
    else:
        assert any(message.startswith("[search_no_result]") for message in messages)
    outcome = sim_search.extract_corner_searches(spec, log)[len(spec) - 1]
    assert outcome.code == "search_no_result"
    trip = corner["measurements"][-1]
    assert corner["status"] == trip["status"] == "error"
    assert trip["value"] is None
    search = trip["search"]
    assert search["converged"] is False
    assert search["iterations"] is search["lo"] is search["hi"] is None
    assert search["probes"] == [
        {"round": 0, "input": 0, "predicate": False},
        {"round": 0, "input": 0.001, "predicate": True},
        {"round": 1, "input": 0.0005, "predicate": True},
    ]


def test_message_without_a_search_is_unchanged(tmp_path, monkeypatch):
    spec = [{"name": "vx", "expr": "v(x)"}]

    _, message = _killed(tmp_path, monkeypatch, spec, "klt_s0_begin\n")

    assert "[search_" not in message
    assert message.startswith(
        "ngspice was killed by SIGSEGV (not by the harness timeout) -- e.g. the "
        "OOM killer, a host reaper, or a reclaimed worker; pool width 1"
    )


@_SKIP_NO_NGSPICE
def test_real_ngspice_log_carries_the_lines_the_clause_reads(tmp_path):
    spec = [_decl("first"), {"name": "klt_s0_x", "expr": "v(x)"}, _decl("second")]
    request = _request(tmp_path, spec, keep_artifacts=True)

    (corner,) = sim.run_sim(request, artifacts_dir=str(tmp_path / "out"))["corners"]

    assert corner["status"] == "pass", corner["diagnostics"]
    log = Path(corner["artifacts"]["log"]).read_text()
    assert (
        log.index("klt_s0_begin") < log.index("klt_s0_st") < log.index("klt_s1_begin")
    )
    assert sim_search_progress.killed_clause(spec, log).startswith(FINISHED)
    # The search's last input must not overwrite an ordinary expression.
    assert corner["measurements"][1]["value"] == 0
    # The echoed input has the precision of alter, even though the final
    # bracket is printed with more significant digits.
    first = corner["measurements"][0]["search"]
    assert first["lo"] == 0.0002998046875
    assert first["probes"][-1]["input"] == 0.000299805
