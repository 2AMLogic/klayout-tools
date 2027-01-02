"""Unsaved ngspice par() helpers on hand-written .meas cards (#12556)."""

import json

import pytest

from helpers.tool_probes import SKIP_NO_NGSPICE
from klayout_tools import sim
from klayout_tools.cli import main
from test_sim_save_mode import _write_request

_BODY = "V1 a 0 PULSE(0 1 0 1n 1n 40n 100n)\nR1 a b 1k\nC1 b 0 1p\n"
_SAVE = ".save v(a) v(b)"
_PAR = "par('v(b)*1e3')"


def _run(tmp_path, capsys, body, mode, signal=_PAR):
    (tmp_path / "body.spice").write_text(_BODY + body + "\n")
    request = _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "backend": "local",
            "analysis": {"kind": "tran", "args": "1n 200n"},
            "measurements": [
                {"name": "vb", "unit": "V", "spice": ".meas tran vb find v(b) at=20n"},
                {
                    "name": "vb_mv",
                    "unit": "mV",
                    "spice": f".meas tran vb_mv find {signal} at=20n",
                },
            ],
            "options": {} if mode is None else {"save_mode": mode},
        },
    )
    code = main(["sim", str(request), "--format", "json"])
    (corner,) = json.loads(capsys.readouterr().out)["corners"]
    return code, corner


@SKIP_NO_NGSPICE
@pytest.mark.parametrize(
    ("body", "helper"),
    [
        (_SAVE, "v(pa_00)"),
        (
            ".meas tran va_mv find par('v(a)*1e3') at=20n\n" + _SAVE + " v(pa_00)",
            "v(pa_01)",
        ),
    ],
)
def test_find_par_explains_the_unsaved_helper(tmp_path, capsys, body, helper):
    code, corner = _run(tmp_path, capsys, body, "netlist")
    assert code == 4
    vb, scaled = corner["measurements"]
    assert vb["status"] == "pass" and vb["value"] == pytest.approx(1)
    assert scaled["status"] == "error" and scaled["value"] is None
    (message,) = [
        d["message"] for d in corner["diagnostics"] if d["code"] == "measurement"
    ]
    assert "measurement 'vb_mv'" in message
    assert 'options.save_mode is "netlist"' in message
    assert "ngspice" in message and "par()" in message
    assert "helper" in message and helper in message and "unsaved" in message
    assert "B source" in message and ".save v(scaled)" in message
    assert "measure v(scaled) directly" in message
    assert "add every signal" not in message


@SKIP_NO_NGSPICE
@pytest.mark.parametrize(
    ("body", "mode", "signal"),
    [
        (_SAVE, None, _PAR),
        (_SAVE, "all", _PAR),
        ("", "netlist", _PAR),
        ("Bvbmv vbmv 0 V = 'v(b)*1e3'\n" + _SAVE + " v(vbmv)", "netlist", "v(vbmv)"),
    ],
)
def test_find_par_controls(tmp_path, capsys, body, mode, signal):
    code, corner = _run(tmp_path, capsys, body, mode, signal)
    assert code == 0
    assert corner["status"] == "pass"
    assert [m["value"] for m in corner["measurements"]] == pytest.approx([1, 1000])


@SKIP_NO_NGSPICE
def test_plain_missing_vector_keeps_its_own_advice(tmp_path, capsys):
    # The corner-level no_such_vector names v(b) alone.
    code, corner = _run(tmp_path, capsys, ".save v(a)", "netlist")
    assert code == 4
    plain, scaled = [
        d["message"] for d in corner["diagnostics"] if d["code"] == "measurement"
    ]
    assert "measurement 'vb'" in plain and "add every signal" in plain
    assert "par()" not in plain
    assert "measurement 'vb_mv'" in scaled and "par()" in scaled


@pytest.mark.parametrize(
    ("signal", "reason", "mode", "expect_hint"),
    [
        (_PAR.upper(), "no such vector as 'v(pa_12)'", "netlist", True),
        (_PAR, "no such vector as 'v(pa_12)'", "all", False),
        (_PAR, "out of interval", "netlist", False),
        (_PAR, "no such vector as 'v(pa_11)'", "netlist", False),
        ("v(pa_12) ; par('v(b)')", "no such vector as 'v(pa_12)'", "netlist", False),
    ],
)
def test_hint_requires_matching_log_and_card(signal, reason, mode, expect_hint):
    spec = {"name": "VB_mV", "spice": f".measure tran VB_mV AVG {signal}"}
    log = (
        f"Error: measure  vb_mv  avg(TRIG) : {reason}\n"
        " .measure tran vb_mv avg v(pa_12) failed!\n"
    )
    _, diagnostics, _ = sim._corner_measurement_results(
        {},
        [spec],
        analysis={"kind": "tran"},
        log_text=log,
        is_xyce=False,
        save_mode=mode,
    )
    (diagnostic,) = diagnostics
    message = diagnostic["message"]
    assert "measurement 'VB_mV'" in message and reason in message
    assert ("par() helper vector v(pa_12)" in message) is expect_hint
