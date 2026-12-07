"""Tests for ``measurements[].crossings`` -- a threshold-crossing time series
from one declaration (issue #2868).

Unit tests (validation, interpolation, deck emission, grading through a
stubbed ``ngspice``) always run; the two integration tests run one real
single-corner ``ngspice -b`` each and skip when ngspice is not installed.
"""

from __future__ import annotations

import json
import math
import os
import shutil
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from klayout_tools import _paths as paths_module
from klayout_tools import sim, sim_crossings

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_DECL = {
    "name": "t_out",
    "crossings": {"signal": "v(out)", "level": 0.5, "edge": "rise"},
}


def _write_request(tmp_path: Path, request: dict) -> Path:
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    return path


def _write_body(tmp_path: Path) -> Path:
    path = tmp_path / "body.spice"
    path.write_text("V1 out 0 SIN(0.5 0.5 1e6)\nR1 out 0 1k\n")
    return path


# --------------------------------------------------------------------------- #
# find_crossings: linear interpolation, polarity, window, cap
# --------------------------------------------------------------------------- #


def _sine(freq: float, step: float, stop: float, *, offset=0.0, phase=0.0):
    count = int(round(stop / step)) + 1
    scale = [index * step for index in range(count)]
    values = [offset + math.sin(2 * math.pi * freq * t + phase) for t in scale]
    return scale, values


def test_sine_crossings_are_interpolated_far_below_the_timestep():
    """1 MHz sine sampled at 10 ns: a nearest-sample extractor would be off by
    up to 5 ns; linear interpolation of a sine near its zero crossing is off
    by well under a picosecond."""
    step = 10e-9
    scale, values = _sine(1e6, step, 10e-6, phase=0.3)
    outcome = sim_crossings.find_crossings(scale, values, 0.0, edge="rise")

    # sin(2*pi*f*t + 0.3) rises through 0 at t = (k - 0.3/(2*pi)) / f.
    expected = [(k - 0.3 / (2 * math.pi)) / 1e6 for k in range(1, 11)]
    assert outcome.total == len(expected)
    assert outcome.edges == ["rise"] * len(expected)
    worst = max(abs(a - b) for a, b in zip(outcome.times, expected, strict=True))
    assert worst < step / 1000


def test_ramp_crossing_is_exact():
    outcome = sim_crossings.find_crossings([0.0, 1.0, 2.0], [0.0, 1.0, 2.0], 0.25)
    assert outcome.times == [pytest.approx(0.25)]


def test_either_reports_both_polarities_in_time_order():
    scale = [0.0, 1.0, 2.0, 3.0, 4.0]
    values = [0.0, 1.0, 0.0, 1.0, 0.0]
    outcome = sim_crossings.find_crossings(scale, values, 0.5, edge="either")
    assert outcome.times == pytest.approx([0.5, 1.5, 2.5, 3.5])
    assert outcome.edges == ["rise", "fall", "rise", "fall"]
    fall = sim_crossings.find_crossings(scale, values, 0.5, edge="fall")
    assert fall.times == pytest.approx([1.5, 3.5])


def test_a_signal_starting_above_the_level_has_no_initial_rise():
    outcome = sim_crossings.find_crossings([0.0, 1.0, 2.0], [1.0, 0.0, 1.0], 0.5)
    assert outcome.times == pytest.approx([1.5])


def test_a_sample_exactly_on_the_level_counts_once():
    outcome = sim_crossings.find_crossings(
        [0.0, 1.0, 2.0, 3.0], [0.0, 0.5, 0.5, 1.0], 0.5
    )
    assert outcome.times == pytest.approx([1.0])


def test_level_never_reached_is_zero_crossings_not_an_error():
    outcome = sim_crossings.find_crossings([0.0, 1.0], [0.0, 0.1], 0.5)
    assert (outcome.total, outcome.times, outcome.truncated) == (0, [], False)
    assert outcome.error is None


def test_window_and_cap_are_honoured_and_truncation_is_reported():
    scale, values = _sine(1.0, 1e-3, 10.0)
    outcome = sim_crossings.find_crossings(
        scale, values, 0.0, edge="rise", start=2.5, stop=8.5, max_count=3
    )
    # Rising zero crossings at t = 3, 4, ..., 8 (six inside the window).
    assert outcome.total == 6
    assert outcome.times == pytest.approx([3.0, 4.0, 5.0], abs=1e-9)
    assert outcome.truncated is True


# --------------------------------------------------------------------------- #
# Request validation
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("crossings", "match"),
    [
        ({"level": 0.5}, "crossings.signal is required"),
        ({"signal": "", "level": 0.5}, "crossings.signal is required"),
        ({"signal": "v(a)\nquit", "level": 0.5}, "single line"),
        ({"signal": "v(a)"}, "crossings.level is required"),
        ({"signal": "v(a)", "level": "half"}, "crossings.level"),
        ({"signal": "v(a)", "level": 0.5, "edge": "up"}, "crossings.edge"),
        ({"signal": "v(a)", "level": 0.5, "max": 0}, "crossings.max"),
        ({"signal": "v(a)", "level": 0.5, "max": True}, "crossings.max"),
        ({"signal": "v(a)", "level": 0.5, "from": "soon"}, "crossings.from"),
        ({"signal": "v(a)", "level": 0.5, "from": "2u", "to": "1u"}, "before"),
        ({"signal": "v(a)", "level": 0.5, "tmax": 1}, "unknown crossings key"),
        ("v(a)", "must be an object"),
    ],
)
def test_malformed_crossings_declarations_are_refused(crossings, match):
    with pytest.raises(sim.SimError, match=match):
        sim._validate_measurement_forms([{"name": "t", "crossings": crossings}])


@pytest.mark.parametrize(
    "other", [{"spice": ".meas tran t MAX v(a)"}, {"expr": "v(a)"}]
)
def test_crossings_combined_with_another_form_is_refused(other):
    spec = {"name": "t", "crossings": {"signal": "v(a)", "level": 0.5}, **other}
    with pytest.raises(sim.SimError, match="declare exactly one"):
        sim._validate_measurement_forms([spec])


def test_crossings_name_colliding_with_an_expr_is_refused():
    with pytest.raises(sim.SimError, match="declared more than once"):
        sim._validate_measurement_forms([_DECL, {"name": "T_OUT", "expr": "v(out)"}])


def test_crossings_window_accepts_numbers_and_spice_literals():
    sim._validate_measurement_forms(
        [
            {
                "name": "t",
                "crossings": {"signal": "v(a)", "level": 0, "from": 1e-8, "to": "5u"},
            }
        ]
    )


@pytest.mark.parametrize("kind", ["op", "ac"])
def test_crossings_requires_a_transient(tmp_path, kind):
    _write_body(tmp_path)
    request = _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "analysis": {"kind": kind, "args": ""},
            "measurements": [_DECL],
        },
    )
    with pytest.raises(sim.SimError, match='requires analysis.kind "tran"'):
        sim.run_sim(str(request))


def test_crossings_is_refused_for_xyce(tmp_path):
    _write_body(tmp_path)
    request = _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "engine": "xyce",
            "analysis": {"kind": "tran", "args": "1n 1u"},
            "measurements": [_DECL],
        },
    )
    with pytest.raises(
        sim.SimError, match="crossings is not supported for engine 'xyce'"
    ):
        sim.run_sim(str(request))


def test_crossings_is_refused_with_analysis_steps(tmp_path):
    _write_body(tmp_path)
    request = _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "analysis_steps": [
                {
                    "name": "s1",
                    "analysis": {"kind": "tran", "args": "1n 1u"},
                    "measurements": [_DECL],
                }
            ],
        },
    )
    with pytest.raises(sim.SimError, match="not supported with analysis_steps"):
        sim.run_sim(str(request))


# --------------------------------------------------------------------------- #
# Deck emission
# --------------------------------------------------------------------------- #


def _deck(
    tmp_path: Path, measurements_spec, raw_path=None, save_vectors=()
) -> list[str]:
    deck_path = tmp_path / "corner.cir"
    sim._write_corner_deck(
        deck_path=str(deck_path),
        netlist_path=str(tmp_path / "body.spice"),
        models_lib=None,
        point=sim.CornerPoint(None, {}, 27),
        analysis={"kind": "tran", "args": "1n 1u"},
        measurements_spec=measurements_spec,
        raw_path=raw_path,
        save_vectors=tuple(save_vectors),
    )
    return deck_path.read_text().splitlines()


def test_deck_dumps_each_crossings_signal_after_the_analysis(tmp_path):
    lines = _deck(
        tmp_path,
        [
            {"name": "vx", "expr": "v(out) * 2"},
            _DECL,
            {"name": "t2", "crossings": {"signal": "v(a) - v(b)", "level": 0}},
        ],
    )
    tran = lines.index("tran 1n 1u")
    assert lines.index("set filetype=ascii") < tran
    let0 = lines.index("let __klt_xing_0 = v(out)")
    write0 = lines.index(f"write {tmp_path / 'crossings_0.raw'} __klt_xing_0")
    let1 = lines.index("let __klt_xing_1 = v(a) - v(b)")
    assert tran < lines.index("print vx") < let0 < write0 < let1 < lines.index("quit")
    assert "save all" in lines


def test_deck_crossings_follow_the_waveform_write(tmp_path):
    raw = str(tmp_path / "waveform.raw")
    lines = _deck(tmp_path, [_DECL], raw_path=raw)
    assert lines.index(f"write {raw}") < lines.index("let __klt_xing_0 = v(out)")
    assert lines.count("set filetype=ascii") == 1


def _xings(*signals: str, level: float = 0.5) -> list[dict]:
    return [
        {"name": f"x{k}", "crossings": {"signal": signal, "level": level}}
        for k, signal in enumerate(signals)
    ]


def test_deck_quotes_a_bracketed_voltage_node_in_the_let(tmp_path):
    """Issue #9210: `Q[0]` is a legal `.meas ... FIND v(Q[0])` node, but an
    unquoted `v(Q[0])` on a `let` RHS makes ngspice look up `q` and index it,
    so no rawfile is written. Each bracket-bearing node argument of a `v(...)`
    reference is double-quoted -- whatever the case, the arithmetic around it,
    or a differential pair -- and never quoted twice."""
    lines = _deck(
        tmp_path,
        _xings(
            "v(Q[0])",
            "v(q[0])",
            'v("Q[0]")',
            "v(Q[0]) - v(qref)",
            "v(Q[0],qref)",
            "v(qref, Q[1])",
            "v(Q[0], Q[1])",
            "vdb(Q[0])",
            "V( Q[0] )",
        ),
    )
    assert 'let __klt_xing_0 = v("Q[0]")' in lines
    assert 'let __klt_xing_1 = v("q[0]")' in lines
    assert 'let __klt_xing_2 = v("Q[0]")' in lines
    assert 'let __klt_xing_3 = v("Q[0]") - v(qref)' in lines
    assert 'let __klt_xing_4 = v("Q[0]",qref)' in lines
    assert 'let __klt_xing_5 = v(qref,"Q[1]")' in lines
    assert 'let __klt_xing_6 = v("Q[0]","Q[1]")' in lines
    assert 'let __klt_xing_7 = vdb("Q[0]")' in lines
    assert 'let __klt_xing_8 = V("Q[0]")' in lines


def test_deck_quotes_only_the_node_argument_of_a_bracketed_reference(tmp_path):
    """A vector index after the closing parenthesis indexes the vector, not
    the node: it stays outside the quotes, and it is not by itself a reason
    to quote."""
    lines = _deck(tmp_path, _xings("v(Q[0])[2]", "v(out)[2]", "v(out)[0] + v(Q[1])"))
    assert 'let __klt_xing_0 = v("Q[0]")[2]' in lines
    assert "let __klt_xing_1 = v(out)[2]" in lines
    assert 'let __klt_xing_2 = v(out)[0] + v("Q[1]")' in lines


@pytest.mark.parametrize(
    "signal",
    [
        "v(out)",
        "v(outp) - v(outn)",
        "v(outp,outn)",
        "v(out) * 2",
        "vdb(out)",
        "i(vdd)",
    ],
)
def test_deck_renders_a_crossings_signal_without_a_bracketed_voltage_node_as_written(
    tmp_path, signal
):
    lines = _deck(tmp_path, _xings(signal))
    assert f"let __klt_xing_0 = {signal}" in lines


def test_deck_keeps_a_bracketed_signal_spelling_in_the_save_card(tmp_path):
    """The quoting is for the `let` only. Selective saving still discovers
    the node from the request's own spelling, and the `save` card takes it
    unquoted -- a quoted `v("q[0]")` there would not match the saved vector."""
    lines = _deck(
        tmp_path,
        _xings("v(Q[0]) - v(qref)"),
        save_vectors=["v(vdd)"],
    )
    assert "save v(vdd) v(q[0]) v(qref)" in lines
    assert 'let __klt_xing_0 = v("Q[0]") - v(qref)' in lines


def test_deck_without_crossings_is_unchanged(tmp_path):
    lines = _deck(tmp_path, [{"name": "v", "spice": ".meas tran v MAX v(out)"}])
    assert not any("__klt_xing" in line or "filetype" in line for line in lines)


# --------------------------------------------------------------------------- #
# run_sim with ngspice stubbed: grading and the response shape
# --------------------------------------------------------------------------- #


def _rawfile(points: list[tuple[float, float]]) -> str:
    lines = [
        "Title: stub",
        "Plotname: Transient Analysis",
        "Flags: real",
        "No. Variables: 2",
        f"No. Points: {len(points)}",
        "Variables:",
        "\t0\ttime\ttime",
        "\t1\tv(__klt_xing_0)\tvoltage",
        "Values:",
    ]
    for index, (t, v) in enumerate(points):
        lines.append(f" {index}\t{t!r}")
        lines.append(f"\t{v!r}")
    return "\n".join(lines) + "\n"


def _stub_ngspice(monkeypatch, *, raw: str | None, index: int = 0):
    """Stand in for `ngspice -b`: write the log, and the crossings rawfile the
    deck's `write` would have produced (for measurement ``index``). Binary
    resolution is stubbed to the bare name so no real ngspice is needed
    (cf. tests/test_sim.py)."""
    real_which = shutil.which
    monkeypatch.setattr(
        paths_module.shutil,
        "which",
        lambda cmd, *a, **k: cmd if cmd == "ngspice" else real_which(cmd, *a, **k),
    )

    def fake_run(cmd, capture_output, text, timeout, cwd=None):
        log_path = cmd[cmd.index("-o") + 1]
        with open(log_path, "w", encoding="utf-8") as handle:
            handle.write("No. of Data Rows : 5\n")
        if raw is not None:
            path = os.path.join(cwd, f"crossings_{index}.raw")
            with open(path, "w", encoding="utf-8") as h:
                h.write(raw)
        return fake_completed("** ngspice-99\n")

    monkeypatch.setattr(sim.subprocess, "run", fake_run)


_TRIANGLE = [(0.0, 0.0), (1e-9, 1.0), (2e-9, 0.0), (3e-9, 1.0), (4e-9, 0.0)]


def test_crossings_only_request_is_checked_and_carries_the_series(
    tmp_path, monkeypatch
):
    """A request whose only measurement is `crossings` is graded `pass` and
    counted as checked -- not `not_checked` / exit 4 (cf. #3158)."""
    _write_body(tmp_path)
    request = _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "analysis": {"kind": "tran", "args": "1n 4n"},
            "measurements": [
                {
                    "name": "t_out",
                    "crossings": {
                        "signal": "v(out)",
                        "level": 0.5,
                        "edge": "either",
                        "max": 3,
                    },
                }
            ],
            "options": {"keep_artifacts": False},
        },
    )
    _stub_ngspice(monkeypatch, raw=_rawfile(_TRIANGLE))

    report = sim.run_sim(str(request))

    assert report["status"] == "pass"
    assert report["coverage"]["nothing_checked"] is False
    (corner,) = report["corners"]
    (measurement,) = corner["measurements"]
    assert measurement["value"] == 4
    assert measurement["status"] == "pass"
    assert measurement["crossings"]["times"] == pytest.approx([0.5e-9, 1.5e-9, 2.5e-9])
    assert measurement["crossings"]["edges"] == ["rise", "fall", "rise"]
    assert measurement["crossings"]["truncated"] is True
    assert corner["diagnostics"] == []
    # keep_artifacts: false -- the corner's scratch directory is gone, and the
    # report still carries the whole series.
    assert corner["artifacts"]["raw"] is None


def test_crossings_count_is_graded_against_limits(tmp_path, monkeypatch):
    _write_body(tmp_path)
    request = _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "analysis": {"kind": "tran", "args": "1n 4n"},
            "measurements": [{**_DECL, "limits": {"min": 5}}],
        },
    )
    _stub_ngspice(monkeypatch, raw=_rawfile(_TRIANGLE))

    report = sim.run_sim(str(request))

    (measurement,) = report["corners"][0]["measurements"]
    assert (measurement["value"], measurement["status"], measurement["margin"]) == (
        2,
        "fail",
        -3,
    )
    assert measurement["crossings"]["times"] == pytest.approx([0.5e-9, 2.5e-9])
    assert report["status"] == "fail"


def test_unresolved_signal_is_a_measurement_error_without_a_series(
    tmp_path, monkeypatch
):
    _write_body(tmp_path)
    request = _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "analysis": {"kind": "tran", "args": "1n 4n"},
            "measurements": [_DECL],
        },
    )
    _stub_ngspice(monkeypatch, raw=None)

    report = sim.run_sim(str(request))

    (corner,) = report["corners"]
    (measurement,) = corner["measurements"]
    assert measurement["status"] == "error"
    assert measurement["value"] is None
    assert "crossings" not in measurement
    (diagnostic,) = corner["diagnostics"]
    assert diagnostic["code"] == "measurement"
    assert "did not resolve" in diagnostic["message"]


def test_unresolved_bracketed_signal_is_reported_by_its_request_spelling(
    tmp_path, monkeypatch
):
    """The `let`-only quoting never reaches the report: a bracketed node that
    genuinely does not exist is still a measurement diagnostic, naming the
    signal exactly as the request spelled it."""
    _write_body(tmp_path)
    request = _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "analysis": {"kind": "tran", "args": "1n 4n"},
            "measurements": [
                {"name": "q9", "crossings": {"signal": "v(Q[9])", "level": 0.5}},
                {"name": "t_out", "crossings": {"signal": "v(out)", "level": 0.5}},
            ],
        },
    )
    _stub_ngspice(monkeypatch, raw=_rawfile(_TRIANGLE), index=1)

    report = sim.run_sim(str(request))

    by_name = {m["name"]: m for m in report["corners"][0]["measurements"]}
    assert by_name["q9"]["status"] == "error"
    assert "crossings" not in by_name["q9"]
    (diagnostic,) = report["corners"][0]["diagnostics"]
    assert diagnostic["code"] == "measurement"
    assert "'v(Q[9])'" in diagnostic["message"]
    assert '\\"' not in diagnostic["message"]
    # The other measurement is extracted from its own rawfile as usual.
    assert by_name["t_out"]["status"] == "pass"
    assert by_name["t_out"]["crossings"]["times"] == pytest.approx([0.5e-9, 2.5e-9])


# --------------------------------------------------------------------------- #
# Integration: one real single-corner ngspice run each
# --------------------------------------------------------------------------- #


@_SKIP_NO_NGSPICE
def test_integration_one_declaration_matches_per_edge_meas_cards(tmp_path):
    """The whole point: one `crossings` declaration reproduces what a stack
    of `.meas ... WHEN v(x)=<thr> RISE=<k>` cards measures, edge by edge."""
    body = tmp_path / "osc.spice"
    body.write_text("V1 a 0 SIN(0.9 0.9 1e6)\nR1 a b 1k\nC1 b 0 100f\n")
    edges = 4
    cards = [
        {"name": f"r{k}", "spice": f".meas tran r{k} WHEN v(b)=0.9 RISE={k}"}
        for k in range(1, edges + 1)
    ]
    request = _write_request(
        tmp_path,
        {
            "netlist": "osc.spice",
            "analysis": {"kind": "tran", "args": "5n 4.6u"},
            "measurements": [
                {"name": "t_b", "crossings": {"signal": "v(b)", "level": 0.9}},
                *cards,
            ],
            "options": {"keep_artifacts": False},
        },
    )

    report = sim.run_sim(str(request))

    (corner,) = report["corners"]
    assert corner["diagnostics"] == []
    by_name = {m["name"]: m for m in corner["measurements"]}
    series = by_name["t_b"]["crossings"]["times"]
    assert by_name["t_b"]["value"] == len(series) == edges
    for k in range(1, edges + 1):
        assert series[k - 1] == pytest.approx(by_name[f"r{k}"]["value"], abs=1e-12)


@_SKIP_NO_NGSPICE
def test_integration_unresolved_signal_does_not_starve_a_later_one(tmp_path):
    body = tmp_path / "osc.spice"
    body.write_text("V1 a 0 SIN(0.9 0.9 1e6)\nR1 a 0 1k\n")
    request = _write_request(
        tmp_path,
        {
            "netlist": "osc.spice",
            "analysis": {"kind": "tran", "args": "5n 3u"},
            "measurements": [
                {"name": "bad", "crossings": {"signal": "v(nope)", "level": 0.9}},
                {
                    "name": "good",
                    "crossings": {"signal": "v(a)", "level": 0.9, "edge": "fall"},
                },
            ],
        },
    )

    report = sim.run_sim(str(request))

    by_name = {m["name"]: m for m in report["corners"][0]["measurements"]}
    assert by_name["bad"]["status"] == "error"
    assert by_name["good"]["value"] == 3
    assert by_name["good"]["crossings"]["times"] == pytest.approx(
        [0.5e-6, 1.5e-6, 2.5e-6], abs=1e-12
    )


@_SKIP_NO_NGSPICE
def test_integration_bracketed_node_resolves_like_a_meas_card(tmp_path):
    """Issue #9210: `Q[0]` passes a `.meas ... FIND v(Q[0])` card while the
    crossings series on the same node used to come back as an unresolvable
    signal. Now both resolve, for a bare reference, an arithmetic expression
    and a differential pair -- and under selective saving, where `Q[1]` is
    named by no `save_vectors` entry and no `.meas` card, so only the scan
    of `crossings.signal` keeps it."""
    body = tmp_path / "bus.spice"
    body.write_text(
        "Vq Q[0] 0 PWL(0 0 1n 1 2n 0)\nVh Q[1] 0 PWL(0 1 1n 0 2n 1)\nVr qref 0 0.25\n"
    )
    request = _write_request(
        tmp_path,
        {
            "netlist": "bus.spice",
            "analysis": {"kind": "tran", "args": "10p 2n"},
            "measurements": [
                {"name": "q0_find", "spice": ".meas tran q0_find FIND v(Q[0]) AT=1n"},
                {
                    "name": "q0_x",
                    "crossings": {"signal": "v(Q[0])", "level": 0.5, "edge": "either"},
                },
                {
                    "name": "q0_arith",
                    "crossings": {
                        "signal": "v(Q[0]) - v(qref)",
                        "level": 0.25,
                        "edge": "either",
                    },
                },
                {
                    "name": "q0_diff",
                    "crossings": {
                        "signal": "v(Q[0],qref)",
                        "level": 0.25,
                        "edge": "either",
                    },
                },
                {
                    "name": "q1_x",
                    "crossings": {"signal": "v(Q[1])", "level": 0.5, "edge": "either"},
                },
            ],
            "options": {"save_vectors": ["v(qref)"], "keep_artifacts": False},
        },
    )

    report = sim.run_sim(str(request))

    (corner,) = report["corners"]
    assert corner["diagnostics"] == []
    by_name = {m["name"]: m for m in corner["measurements"]}
    assert by_name["q0_find"]["value"] == pytest.approx(1.0, abs=1e-9)
    for name, edges in (
        ("q0_x", ["rise", "fall"]),
        ("q0_arith", ["rise", "fall"]),
        ("q0_diff", ["rise", "fall"]),
        ("q1_x", ["fall", "rise"]),
    ):
        assert by_name[name]["status"] == "pass"
        assert by_name[name]["value"] == 2
        assert by_name[name]["crossings"]["times"] == pytest.approx(
            [0.5e-9, 1.5e-9], abs=1e-12
        )
        assert by_name[name]["crossings"]["edges"] == edges
        assert by_name[name]["crossings"]["truncated"] is False


# --------------------------------------------------------------------------- #
# Supply-relative level (issue #3918)
# --------------------------------------------------------------------------- #


def _frac_decl(fraction=0.5, rail="vdd"):
    return {"signal": "v(a)", "level": {"frac_of": rail, "fraction": fraction}}


def test_fraction_level_is_a_valid_declaration():
    sim._validate_measurement_forms([{"name": "t", "crossings": _frac_decl()}])


@pytest.mark.parametrize(
    "level",
    [
        {"frac_of": "vdd", "fraction": -1},
        {"frac_of": "vdd", "fraction": float("nan")},
        {"frac_of": "vdd", "fraction": True},
        {"frac_of": "", "fraction": 0.5},
        {"fraction": 0.5},
        {"frac_of": "vdd", "fraction": 0.5, "extra": 1},
    ],
)
def test_malformed_fraction_level_is_refused(level):
    with pytest.raises(sim.SimError, match="crossings.level"):
        sim._validate_measurement_forms(
            [{"name": "t", "crossings": {"signal": "v(a)", "level": level}}]
        )


def test_unknown_or_missing_supply_key_is_refused_before_a_run():
    spec = [{"name": "t", "crossings": _frac_decl(rail="vcc")}]
    with pytest.raises(sim.SimError, match="not a corners.supply_v key"):
        sim_crossings.validate_supply_relative_levels(spec, [{"vdd": 1.8}])
    with pytest.raises(sim.SimError, match="no corners.supply_v"):
        sim_crossings.validate_supply_relative_levels(spec, [{}])
    ok = [{"name": "t", "crossings": _frac_decl()}]
    sim_crossings.validate_supply_relative_levels(ok, [{"vdd": 1.8}, {"vdd": 1.6}])


def _write_ramp_raw(path):
    # A 0 -> 2 V ramp over 2 s, sampled every second.
    path.write_text(
        "Title: t\nPlotname: Transient Analysis\nFlags: real\n"
        "No. Variables: 2\nNo. Points: 3\nVariables:\n"
        "\t0\ttime\ttime\n\t1\tv(a)\tvoltage\nValues:\n"
        " 0\t0\n\t0\n 1\t1\n\t1\n 2\t2\n\t2\n"
    )


@pytest.mark.parametrize(("supply", "expected"), [(1.0, 0.5), (1.6, 0.8), (2.0, 1.0)])
def test_fraction_level_resolves_against_each_corners_supply(
    tmp_path, supply, expected
):
    _write_ramp_raw(tmp_path / "crossings_0.raw")
    spec = [{"name": "t", "crossings": _frac_decl()}]
    outcome = sim_crossings.extract_corner_crossings(
        spec, str(tmp_path), {"vdd": supply}
    )[0]
    assert outcome.error is None
    assert outcome.times == pytest.approx([expected])
    assert outcome.report()["level"] == pytest.approx(expected)


def test_literal_level_report_has_no_level_member(tmp_path):
    _write_ramp_raw(tmp_path / "crossings_0.raw")
    spec = [{"name": "t", "crossings": {"signal": "v(a)", "level": 0.5}}]
    outcome = sim_crossings.extract_corner_crossings(spec, str(tmp_path), {"vdd": 1.8})[
        0
    ]
    assert set(outcome.report()) == {"times", "edges", "truncated"}
