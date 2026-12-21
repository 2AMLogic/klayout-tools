"""Sibling ``let`` emitters on bracketed voltage nodes (issue #9243).

``step_resolution``, ``settled``, ``cycle_mean`` and ``eye`` each dump a
request-supplied signal through a generated ``let`` exactly as ``crossings``
does, so they carry the defect #9210 fixed there: ngspice's control language
reads ``v(Q[0])`` as the vector ``Q`` indexed by ``[0]``, the assignment fails
and no rawfile is written. Each ``let`` RHS now goes through
``sim_crossings_signal.let_rhs()``. These tests mirror
``test_sim_crossings_bracketed_nodes.py`` for the four sibling forms.
"""

from __future__ import annotations

import json

import pytest

from helpers.tool_probes import SKIP_NO_NGSPICE
from klayout_tools import sim
from test_sim_crossings import _stub_ngspice, _write_body, _write_request

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: One declaration per form with every signal field on a bracketed node, the
#: ``let`` lines the deck must emit, and the vectors the ``save`` card must
#: list under selective saving (lower-cased, as ngspice spells them).
BRACKETED = [
    pytest.param(
        "transition",
        {
            "signal": "v(Q[0])",
            "edge": "rise",
            "from": "2n",
            "to": "8n",
            "start_level": {"from": 0, "to": "2n"},
            "end_level": {"from": "8n", "to": "10n"},
        },
        ['let __klt_transition_0 = v("Q[0]")'],
        ["v(q[0])"],
        id="transition",
    ),
    pytest.param(
        "step_resolution",
        {"signal": "v(Q[0])", "level": 0.5, "window": "200p"},
        ['let __klt_stepres_0 = v("Q[0]")'],
        ["v(q[0])"],
        id="step_resolution",
    ),
    pytest.param(
        "settled",
        {
            "clock": "v(Q[0])",
            "level": 0.5,
            "cycles": 1,
            "mean": {"signal": "v(Q[1])", "tol_pct": 1.0},
            "peak": {"signal": "v(Q[0]) - v( qref )", "tol_pct": 5.0},
        },
        [
            'let __klt_settled_0_clk = v("Q[0]")',
            'let __klt_settled_0_mean = v("Q[1]")',
            'let __klt_settled_0_peak = v("Q[0]") - v( qref )',
        ],
        ["v(q[0])", "v(q[1])"],
        id="settled",
    ),
    pytest.param(
        "cycle_mean",
        {"signal": "v(Q[0])", "align": "v(Q[1])", "level": 0.5, "cycles": 1},
        ['let __klt_cmean_0_sig = v("Q[0]")', 'let __klt_cmean_0_ref = v("Q[1]")'],
        ["v(q[0])", "v(q[1])"],
        id="cycle_mean",
    ),
    pytest.param(
        "eye",
        {"signal": "v(Q[0])", "ui": "1n", "uis": 4},
        ['let __klt_eye_0 = v("Q[0]")'],
        ["v(q[0])"],
        id="eye",
    ),
]

#: The same forms on signals without a bracketed voltage node: every ``let``
#: is rendered exactly as written (deck byte-identical).
PLAIN = [
    pytest.param(
        "step_resolution",
        {"signal": "v(a, b) - v(b)", "level": 0.5, "window": "200p"},
        ["let __klt_stepres_0 = v(a, b) - v(b)"],
        id="step_resolution",
    ),
    pytest.param(
        "settled",
        {
            "clock": "i(vdd) + v(outp, outn)",
            "level": 0.5,
            "cycles": 1,
            "mean": {"signal": "v(outp, outn)", "tol_pct": 1.0},
            "peak": {"signal": "vdb(outp, outn) * 2", "tol_pct": 5.0},
        },
        [
            "let __klt_settled_0_clk = i(vdd) + v(outp, outn)",
            "let __klt_settled_0_mean = v(outp, outn)",
            "let __klt_settled_0_peak = vdb(outp, outn) * 2",
        ],
        id="settled",
    ),
    pytest.param(
        "cycle_mean",
        {
            "signal": "v(outp, outn) * 2",
            "align": "v(clk, ref)",
            "level": 0.5,
            "cycles": 1,
        },
        [
            "let __klt_cmean_0_sig = v(outp, outn) * 2",
            "let __klt_cmean_0_ref = v(clk, ref)",
        ],
        id="cycle_mean",
    ),
    pytest.param(
        "eye",
        {"signal": "v(outp, outn)[0] + v(rx)", "ui": "1n", "uis": 4},
        ["let __klt_eye_0 = v(outp, outn)[0] + v(rx)"],
        id="eye",
    ),
]


def _deck(tmp_path, measurements, save_vectors=()) -> list[str]:
    deck = tmp_path / "corner.cir"
    sim._write_corner_deck(
        deck_path=str(deck),
        netlist_path=str(tmp_path / "body.spice"),
        models_lib=None,
        point=sim.CornerPoint(None, {}, 27),
        analysis={"kind": "tran", "args": "10p 10n"},
        measurements_spec=measurements,
        raw_path=None,
        save_vectors=tuple(save_vectors),
    )
    return deck.read_text().splitlines()


def _request(tmp_path, measurements, **extra) -> object:
    _write_body(tmp_path)
    return _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "analysis": {"kind": "tran", "args": "10p 10n"},
            "measurements": measurements,
            **extra,
        },
    )


def _missing_nodes(body: dict) -> dict:
    """The body with every bracketed node renamed to one the netlist lacks."""
    text = json.dumps(body).replace("Q[0]", "Q[9]").replace("Q[1]", "Q[8]")
    return json.loads(text)


# --------------------------------------------------------------------------- #
# Deck: the `let` quotes, the `save` card and a plain signal do not change
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(("form", "body", "lets", "saved"), BRACKETED)
def test_deck_quotes_each_bracketed_node_in_the_let(tmp_path, form, body, lets, saved):
    """Issue #9243: every request-supplied signal of the four sibling forms
    (the `settled` clock and the `cycle_mean` reference included) is quoted
    on its `let` RHS exactly as `crossings.signal` is."""
    lines = _deck(tmp_path, [{"name": "m", form: body}])
    for let in lets:
        assert let in lines
    unquoted = [
        line for line in lines if line.startswith("let __klt_") and "Q[" in line
    ]
    assert all('"Q[' in line for line in unquoted)


@pytest.mark.parametrize(("form", "body", "lets", "saved"), BRACKETED)
def test_save_card_keeps_the_request_spelling(tmp_path, form, body, lets, saved):
    """The quoting is for the `let` only. Selective saving still discovers
    every node from the request's own spelling and the `save` card lists it
    unquoted -- a quoted `v("q[0]")` there would not match the saved vector."""
    lines = _deck(tmp_path, [{"name": "m", form: body}], save_vectors=["v(qref)"])
    (save,) = [
        line for line in lines if line.startswith("save ") and line != "save all"
    ]
    assert save == "save " + " ".join(["v(qref)", *saved])
    for let in lets:
        assert let in lines


@pytest.mark.parametrize(("form", "body", "lets"), PLAIN)
def test_let_is_unchanged_without_a_bracketed_voltage_node(tmp_path, form, body, lets):
    """A vector index after the closing parenthesis, a differential pair, a
    branch current and arithmetic around the reference all render as
    written: the deck of a signal without a bracketed voltage node is
    byte-identical."""
    lines = _deck(tmp_path, [{"name": "m", form: body}])
    for let in lets:
        assert let in lines
    assert not any(line.startswith("let __klt_") and '"' in line for line in lines)


# --------------------------------------------------------------------------- #
# run_sim with ngspice stubbed: dry-run and the diagnostics spelling
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(("form", "body", "lets", "saved"), BRACKETED)
def test_dry_run_accepts_a_bracketed_node(tmp_path, form, body, lets, saved):
    request = _request(tmp_path, [{"name": "m", form: body}])

    report = sim.run_sim(str(request), dry_run=True, backend="local")

    assert report["dry_run"] is True
    assert report["status"] == "valid"
    assert report["warnings"] == []
    assert report["unit_count"] == 1


@pytest.mark.parametrize(("form", "body", "lets", "saved"), BRACKETED)
def test_unresolved_bracketed_signal_is_reported_by_its_request_spelling(
    tmp_path, monkeypatch, form, body, lets, saved
):
    """The `let`-only quoting never reaches the report: a bracketed node that
    genuinely does not exist is still that form's `measurement` diagnostic,
    naming every signal exactly as the request spelled it."""
    missing = _missing_nodes(body)
    request = _request(tmp_path, [{"name": "m", form: missing}])
    _stub_ngspice(monkeypatch, raw=None)

    report = sim.run_sim(str(request))

    (corner,) = report["corners"]
    (measurement,) = corner["measurements"]
    assert measurement["status"] == "error"
    assert measurement["value"] is None
    assert form not in measurement
    (diagnostic,) = corner["diagnostics"]
    assert diagnostic["code"] == "measurement"
    assert diagnostic["message"].startswith(f"[{form}_vector_missing]")
    for text in _spellings(missing):
        assert f"'{text}'" in diagnostic["message"]
    assert '"' not in diagnostic["message"]


def _spellings(body: dict) -> list[str]:
    """Every signal text in a form body, in declaration order."""
    texts = []
    for key in ("signal", "align", "clock"):
        if isinstance(body.get(key), str):
            texts.append(body[key])
    for key in ("mean", "peak"):
        if isinstance(body.get(key), dict):
            texts.append(body[key]["signal"])
    return texts


# --------------------------------------------------------------------------- #
# run_sim with a real ngspice
# --------------------------------------------------------------------------- #


@SKIP_NO_NGSPICE
def test_integration_step_resolution_and_crossings_resolve_the_same_node(tmp_path):
    """The reproduction from the issue: `step_resolution` and `crossings` on
    one bracketed node in a single request. `crossings` passed since #9210
    while `step_resolution` came back `[step_resolution_vector_missing]`;
    both resolve now."""
    (tmp_path / "bus.spice").write_text(
        "Vq Q[0] 0 PWL(0 0 1n 1 2n 0)\nVr qref 0 0.25\n"
    )
    request = _write_request(
        tmp_path,
        {
            "netlist": "bus.spice",
            "analysis": {"kind": "tran", "args": "10p 2n"},
            "measurements": [
                {
                    "name": "q0_step",
                    "step_resolution": {
                        "signal": "v(Q[0])",
                        "level": 0.5,
                        "window": "200p",
                    },
                },
                {
                    "name": "q0_x",
                    "crossings": {"signal": "v(Q[0])", "level": 0.5, "edge": "either"},
                },
            ],
        },
    )

    report = sim.run_sim(str(request), backend="local")

    (corner,) = report["corners"]
    assert corner["diagnostics"] == []
    by_name = {m["name"]: m for m in corner["measurements"]}
    assert by_name["q0_step"]["status"] == "pass"
    assert by_name["q0_step"]["value"] > 0
    assert by_name["q0_step"]["step_resolution"]["count"] == 2
    assert by_name["q0_x"]["status"] == "pass"
    assert by_name["q0_x"]["value"] == 2


@SKIP_NO_NGSPICE
def test_integration_each_sibling_form_resolves_a_bracketed_node(tmp_path):
    """All four sibling forms on bus-indexed nodes in one request, under
    selective saving: `Q[1]` is named by no `save_vectors` entry and no
    `.meas` card, so only the scan of the request's own signal texts keeps
    it saved for the `let` to read."""
    (tmp_path / "bus.spice").write_text(
        "Vq Q[0] 0 PULSE(0 1 0 10p 10p 990p 2n)\n"
        "Vh Q[1] 0 PULSE(0 1 1n 10p 10p 990p 2n)\n"
        "Vr qref 0 0.25\n"
    )
    request = _write_request(
        tmp_path,
        {
            "netlist": "bus.spice",
            "analysis": {"kind": "tran", "args": "10p 10n"},
            "measurements": [
                {
                    "name": "q0_step",
                    "step_resolution": {
                        "signal": "v(Q[0])",
                        "level": 0.5,
                        "window": "200p",
                    },
                },
                {
                    "name": "q_settled",
                    "settled": {
                        "clock": "v(Q[1])",
                        "level": 0.5,
                        "cycles": 1,
                        "mean": {"signal": "v(Q[0])", "tol_pct": 1.0},
                        "peak": {"signal": "v(Q[0]) - v(qref)", "tol_pct": 5.0},
                    },
                },
                {
                    "name": "q_avg",
                    "cycle_mean": {
                        "signal": "v(Q[0])",
                        "align": "v(Q[1])",
                        "level": 0.5,
                        "cycles": 3,
                    },
                },
                {"name": "q_eye", "eye": {"signal": "v(Q[0])", "ui": "1n", "uis": 8}},
            ],
            "options": {"save_vectors": ["v(qref)"], "keep_artifacts": False},
        },
    )

    report = sim.run_sim(str(request), backend="local")

    (corner,) = report["corners"]
    assert corner["diagnostics"] == []
    by_name = {m["name"]: m for m in corner["measurements"]}
    for name in ("q0_step", "q_settled", "q_avg", "q_eye"):
        assert by_name[name]["status"] == "pass"
    # A 2 ns period with 10 ps edges crosses 0.5 V ten times in 10 ns.
    assert by_name["q0_step"]["step_resolution"]["count"] == 10
    assert by_name["q0_step"]["value"] == pytest.approx(10e-12, rel=0.05)
    assert by_name["q_settled"]["value"] == 1.0
    assert by_name["q_settled"]["settled"]["settled"] is True
    assert by_name["q_settled"]["settled"]["windows_total"] == 4
    # Three periods of a 50 % duty square wave, aligned on Q[1]'s rising edges.
    assert by_name["q_avg"]["value"] == pytest.approx(0.5, abs=1e-6)
    assert by_name["q_avg"]["cycle_mean"]["cycles_used"] == 3
    # An alternating 1010... pattern folded on its 1 ns unit interval: full height.
    assert by_name["q_eye"]["value"] == pytest.approx(1.0, abs=1e-6)
