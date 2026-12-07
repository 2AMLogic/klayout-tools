"""Crossings deck and run behavior on bracketed voltage nodes (issue #9210)."""

import pytest

from helpers.tool_probes import SKIP_NO_NGSPICE
from klayout_tools import sim
from test_sim_crossings import (
    _TRIANGLE,
    _deck,
    _rawfile,
    _stub_ngspice,
    _write_body,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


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


@SKIP_NO_NGSPICE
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
