"""Setup/hold probe decks whose operating point needs help stay readable
(issue #11627).

Most probes of a bracket deck never capture, so ``klt sim`` grades its corner
``error`` with ``measurement`` diagnostics and ``klt characterize`` reads that
as "no capture". A sequential cell whose storage nodes float at t=0 adds
ngspice's recovered DC-homotopy note (``info`` ``dc_homotopy_recovery``) to
every deck and, on a big enough deck, recovered stepping narration
(``singular_matrix`` / ``nonconvergence``) -- which used to fail the deck
before a single bisection step, although the transient ran to its stop time.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import characterize, characterize_leg, liberty_writer, sim
from klayout_tools import characterize_bisect as bisect
from klayout_tools import characterize_constraints as cc
from klayout_tools.characterize_arcs import derive_arcs, derive_sequential_arc

_MISS = {
    "severity": "error",
    "code": "measurement",
    "message": "c0_d: ngspice reported: out of interval",
}
_HOMOTOPY = {
    "severity": "info",
    "code": "dc_homotopy_recovery",
    "message": "DC operating point recovered via dynamic_gmin stepping",
}
_RECOVERED_STEPPING = {
    "severity": "warning",
    "code": "singular_matrix",
    "message": "Warning: singular matrix: check node x.q",
}
_TIMEOUT = {"severity": "error", "code": "timeout", "message": "timed out"}
_ABORTED = {"severity": "error", "code": "analysis_aborted", "message": "aborted"}


_NO_VALUE = ({"name": "c0_d", "value": None},)


def _corner(status="error", diagnostics=(), measurements=_NO_VALUE):
    return {
        "corner_id": "tt/1.800V/25C",
        "status": status,
        "diagnostics": list(diagnostics),
        "measurements": list(measurements),
    }


def _extract(corner, allow_missing=True):
    return characterize._extract_measurements(
        {"corners": [corner]}, "sim-report.json", allow_missing=allow_missing
    )


# --- hand-built reports: what the extractor and `--resume` accept -------------


def test_an_info_note_beside_probe_misses_is_accepted():
    values = _extract(_corner(diagnostics=[_MISS, _HOMOTOPY]))
    assert values == {"c0_d": None}


def test_warning_severity_stepping_narration_is_accepted():
    values = _extract(
        _corner(
            measurements=[
                {"name": "c0_d", "value": None},
                {"name": "c1_d", "value": 1e-10},
            ],
            diagnostics=[_MISS, _RECOVERED_STEPPING, _HOMOTOPY],
        )
    )
    assert values == {"c0_d": None, "c1_d": 1e-10}


@pytest.mark.parametrize(
    "blocker",
    [
        _TIMEOUT,
        _ABORTED,
        {"severity": "error", "code": "netlist", "message": "x"},
        {"severity": "error", "code": "ngspice_fatal", "message": "x"},
        {"severity": "error", "code": "singular_matrix", "message": "unrecovered"},
    ],
)
def test_any_other_error_diagnostic_still_raises_and_is_named(blocker):
    misses = [dict(_MISS, message=f"probe {k}: out of interval") for k in range(4)]
    with pytest.raises(characterize.CharacterizeError) as excinfo:
        _extract(
            _corner(
                diagnostics=[_HOMOTOPY, *misses, blocker],
                measurements=[{"name": f"c{k}_d", "value": None} for k in range(4)],
            )
        )
    message = str(excinfo.value)
    assert f"({blocker['code']}: " in message  # the blocker leads the detail
    assert "(measurement: " not in message.split(blocker["code"])[0]


@pytest.mark.parametrize("status", ["fail", "inconclusive"])
def test_a_corner_that_did_not_error_but_did_not_pass_still_raises(status):
    marker = {"severity": "warning", "code": "inconclusive", "message": "graded"}
    with pytest.raises(
        characterize.CharacterizeError, match=f"reported status '{status}'"
    ):
        _extract(_corner(status, [marker]))


def test_main_sweep_is_unchanged():
    info_only = _corner(
        "pass", [_HOMOTOPY], [{"name": "a0s0l0_cell_rise", "value": 1e-10}]
    )
    assert _extract(info_only, allow_missing=False) == {"a0s0l0_cell_rise": 1e-10}
    # a missing grid measurement still raises, whatever rides beside it
    with pytest.raises(characterize.CharacterizeError, match="produced no value"):
        _extract(_corner("pass", [_HOMOTOPY]), allow_missing=False)
    # and so does the probe-shaped error corner without the probe opt-in
    with pytest.raises(characterize.CharacterizeError, match="reported status 'error'"):
        _extract(_corner(diagnostics=[_MISS, _HOMOTOPY]), allow_missing=False)


def test_report_collected_follows_the_extractor():
    assert characterize_leg.report_collected(
        {"corners": [_corner(diagnostics=[_MISS, _HOMOTOPY])]}
    )
    assert characterize_leg.report_collected(
        {"corners": [_corner("pass", [_HOMOTOPY])]}
    )


@pytest.mark.parametrize(
    "diagnostics",
    [
        [_MISS, _TIMEOUT],
        [_MISS, _ABORTED],
        [_MISS, {"code": "lost_shard"}],
        [_MISS, dict(_RECOVERED_STEPPING, severity="error")],
    ],
)
def test_report_collected_rejects_a_corner_that_did_not_run(diagnostics):
    assert not characterize_leg.report_collected(
        {"corners": [_corner(diagnostics=diagnostics)]}
    )
    assert not characterize_leg.report_collected(
        {"corners": [_corner("pass"), _corner(diagnostics=diagnostics)]}
    )


# --- `--resume` reuses what the extractor accepts, re-simulates the rest -------


def _leg(tmp_path, calls, monkeypatch, cached=None, **overrides):
    def fake_run_sim(path, **kwargs):
        calls.append(kwargs)
        return {
            "corners": [
                _corner("pass", [_HOMOTOPY], [{"name": "c0_d", "value": 1e-10}])
            ]
        }

    monkeypatch.setattr(sim, "run_sim", fake_run_sim)
    kwargs = dict(
        testbench_path=str(tmp_path / "bracket" / "testbench.spice"),
        testbench_text="* deck\n",
        sim_request={"netlist": "tb.spice"},
        sim_request_path=str(tmp_path / "bracket" / "sim-request.json"),
        sim_report_path=str(tmp_path / "bracket" / "sim-report.json"),
        sim_dir=str(tmp_path / "bracket" / "sim"),
        backend="local",
        resume=True,
    )
    kwargs.update(overrides)
    characterize_leg.run_sim_leg(**kwargs)
    if cached is not None:
        (tmp_path / "bracket" / "sim-report.json").write_text(
            json.dumps({"corners": [cached]})
        )
    calls.clear()
    report = characterize_leg.run_sim_leg(**kwargs)
    return report, calls


def test_resume_reuses_a_probe_leg_report_the_extractor_accepts(tmp_path, monkeypatch):
    calls: list = []
    report, calls = _leg(
        tmp_path, calls, monkeypatch, cached=_corner(diagnostics=[_MISS, _HOMOTOPY])
    )
    assert len(calls) == 0
    assert _extract(report["corners"][0]) == {"c0_d": None}


def test_resume_re_simulates_a_probe_leg_report_it_rejects(tmp_path, monkeypatch):
    calls: list = []
    _, calls = _leg(
        tmp_path, calls, monkeypatch, cached=_corner(diagnostics=[_MISS, _TIMEOUT])
    )
    assert len(calls) == 1


# --- through `klt sim`'s own grading of the engine log ------------------------


def _cell():
    return {
        "name": "dff",
        "clock_pin": "CLK",
        "clock_edge": "rising",
        "input_pins": ("CLK", "D"),
        "constrained_pins": ("D",),
        "netlist_path": "dff.spice",
        "subckt": "dff",
        "terminals": ("Q", "CLK", "D", "VDD", "VSS"),
        "output_pins": ("Q",),
    }


def _deck(*, latch=False):
    cell = _cell()
    if latch:
        cell = {
            **cell,
            "name": "dlat",
            "clock_pin": "E",
            "latch": True,
            "input_pins": ("E", "D"),
            "terminals": ("Q", "E", "D", "VDD", "VSS"),
        }
        # the two arcs a latch carries: enable->Q, then the transparent D->Q
        arcs = (
            derive_sequential_arc(
                output_pin="Q",
                next_state="D",
                data_pins=("D",),
                clock_pin="E",
                clock_edge="rising",
            ),
            derive_arcs(output_pin="Q", function="D", input_pins=("D",))[0],
        )
    else:
        arcs = (
            derive_sequential_arc(
                output_pin="Q",
                next_state="D",
                data_pins=("D",),
                clock_pin="CLK",
                clock_edge="rising",
            ),
        )
    cases = cc.derive_cases(cell, arcs)
    setup = next(
        i for i, c in enumerate(cases) if (c.edge, c.kind) == ("rise", "setup")
    )
    _, measurements, _ = bisect.build_deck(
        cell=cell,
        cases=cases,
        probes=[(setup, 0, 0, 0.5), (setup, 0, 0, 0.4)],
        rail_nodes={"VDD": "vdd", "VSS": "0"},
        vdd=1.8,
        thresholds=liberty_writer.Thresholds(),
        ramps_ns=(0.1,),
        settle_ns=2.0,
        window_ns=(-1.0, 2.0),
        load_pf=0.005,
        edge="rising",
        latch=latch,
    )
    return measurements


def test_deck_delay_cards_opt_their_miss_in_as_not_reached():
    (flop,) = [m for m in _deck() if m["name"] == "c0_d"]
    assert flop["on_unreached"] == "null"
    latch = {m["name"]: m for m in _deck(latch=True)}
    assert latch["c0_d"]["on_unreached"] == "null"  # the transparent-delay card
    assert "on_unreached" not in latch["c0_h"]  # FIND always answers


#: ngspice-47's log of a bracket deck whose operating point needed source
#: stepping after dynamic and true gmin stepping both failed (issue #11627),
#: then a transient that ran to its stop time: one probe captured nothing,
#: the other measured its delay.
_RECOVERED_LOG = (
    "Doing analysis at TEMP = 27.000000 and TNOM = 27.000000\n"
    "Using SPARSE 1.3 as Direct Linear Solver\n"
    "Warning: singular matrix:  check nodes xc80._6 and vkc80#branch\n"
    "Note: Starting dynamic gmin stepping\n"
    "Warning: singular matrix:  check nodes xc110._6 and vkc110#branch\n"
    "Warning: Dynamic gmin stepping failed\n"
    "Note: Starting true gmin stepping\n"
    "Warning: singular matrix:  check nodes n.xc19.n_15#t and vkc19#branch\n"
    "Warning: singular matrix:  check node n.xc102.n_6#t\n"
    "Warning: singular matrix:  check nodes xc80.n_11#t and vkc80#branch\n"
    "Warning: singular matrix:  check nodes xc21.n_11#di and vkc21#branch\n"
    "Warning: True gmin stepping failed\n"
    "Note: Starting source stepping\n"
    "Note: Source stepping completed\n"
    "No. of Data Rows : 2032\n"
    "Error: measure  c0_d  trig(TARG) : out of interval\n"
    " .meas tran c0_d trig v(ck_c0) val=0.9 rise=1 td=12n "
    "targ v(o_c0_Q) val=0.9 rise=1 td=12n failed!\n"
    "c1_d          =  1.234560e-10\n"
)
_ABORT_TRAILER = "tran simulation(s) aborted\n"


def _grade(
    tmp_path: Path, monkeypatch, log_text: str, measurements: list[dict]
) -> dict:
    """Run one deck's measurements through `klt sim` against a fake engine
    that writes ``log_text``; return the corner."""
    (tmp_path / "body.spice").write_text("V1 ck 0 0\n")
    request = tmp_path / "sim-request.json"
    request.write_text(
        json.dumps(
            {
                "netlist": "body.spice",
                "analysis": {"kind": "tran", "args": "0.01n 40n"},
                "measurements": measurements,
            }
        )
    )

    def fake_run(cmd, capture_output, text, timeout, cwd=None, env=None):
        if "--version" in cmd:
            return fake_completed("** ngspice-47\n")
        with open(cmd[cmd.index("-o") + 1], "w", encoding="utf-8") as handle:
            handle.write(log_text)
        return fake_completed("** ngspice-47\n")

    monkeypatch.setattr(sim.subprocess, "run", fake_run)
    return sim.run_sim(str(request))["corners"][0]


def _codes(corner: dict) -> list[tuple[str, str]]:
    return [(d["severity"], d["code"]) for d in corner["diagnostics"]]


@pytest.mark.usefixtures("real_build_identity_git", "bare_name_ngspice_resolution")
class TestSimGrading:
    def test_recovered_stepping_beside_a_miss_grades_pass(self, tmp_path, monkeypatch):
        corner = _grade(tmp_path, monkeypatch, _RECOVERED_LOG, _deck())
        assert corner["status"] == "pass"
        assert {m["name"]: m["value"] for m in corner["measurements"]} == {
            "c0_d": None,
            "c1_d": 1.23456e-10,
        }
        assert {m["name"]: m["status"] for m in corner["measurements"]} == {
            "c0_d": "not_reached",
            "c1_d": "pass",
        }
        codes = _codes(corner)
        assert not any(sev == "error" for sev, _ in codes)
        # the narration is downgraded, one entry per code, once the miss is
        # no longer an errored measurement
        assert ("warning", "singular_matrix") in codes
        assert ("warning", "nonconvergence") in codes
        assert ("info", "measurement_not_reached") in codes
        assert ("info", "dc_homotopy_recovery") in codes
        report = {"corners": [corner]}
        assert characterize._extract_measurements(
            report, "r.json", allow_missing=True
        ) == {
            "c0_d": None,
            "c1_d": 1.23456e-10,
        }

    def test_the_same_deck_without_the_opt_in_still_errors(self, tmp_path, monkeypatch):
        measurements = [
            {k: v for k, v in m.items() if k != "on_unreached"} for m in _deck()
        ]
        corner = _grade(tmp_path, monkeypatch, _RECOVERED_LOG, measurements)
        assert corner["status"] == "error"
        assert ("error", "singular_matrix") in _codes(corner)
        with pytest.raises(characterize.CharacterizeError, match="singular_matrix: "):
            _extract(corner)

    def test_the_abort_trailer_still_raises(self, tmp_path, monkeypatch):
        corner = _grade(tmp_path, monkeypatch, _RECOVERED_LOG + _ABORT_TRAILER, _deck())
        assert corner["status"] == "error"
        assert ("error", "analysis_aborted") in _codes(corner)
        assert corner["measurements"][0]["status"] == "error"
        with pytest.raises(characterize.CharacterizeError) as excinfo:
            _extract(corner)
        # both unrecovered stepping and the abort trailer are named
        assert "singular_matrix: " in str(excinfo.value)
        assert "analysis_aborted: " in str(excinfo.value)

    def test_a_miss_that_is_not_out_of_interval_still_raises(
        self, tmp_path, monkeypatch
    ):
        log = _RECOVERED_LOG.replace(" : out of interval\n", " : no such vector\n")
        corner = _grade(tmp_path, monkeypatch, log, _deck())
        assert corner["status"] == "error"
        assert ("error", "singular_matrix") in _codes(corner)
        with pytest.raises(characterize.CharacterizeError):
            _extract(corner)
