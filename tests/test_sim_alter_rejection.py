"""An ``alter`` ngspice rejects is a corner error, not a silent ``pass``
(issue #12014).

``ngspice -b`` logs ``Error: no such device or model name r2`` for an
``alter`` that addresses no device it has -- a resistor whose value
expression reads a node is a behavioural source, which ``alter`` cannot
address -- then carries on and exits ``0``. The same text also comes from
commands that are not ``alter``\\ s (``print @nosuch[i]``), so the rejection
is attributed by name against the ``alter`` targets of the corner deck's own
``.control`` block.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from klayout_tools import sim, sim_alter_rejection

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

_REJECTED = "Error: no such device or model name r2\n"

#: The corner deck of the issue's reproduction: one step whose ``alter`` the
#: engine rejects, then the ``op`` it should have changed.
_DECK = """\
* klt sim -- generated corner deck, do not edit
.include /repo/body.spice
.temp 27
.control
save all
alter R2=3000
setplot new
echo klt_step_begin 0 $curplot
op
echo klt_step_end 0 $curplot
set klt_plot_0 = $curplot
let v = v(out)
let d__v = v
print d__v
quit
.endc
.end
"""


def _codes(diagnostics):
    return [d["code"] for d in diagnostics]


def _named(diagnostic) -> str:
    """The rejected target as the diagnostic names it (the deck's spelling)."""
    return re.search(r"`alter` of ('[^']*')", diagnostic["message"]).group(1)


# --------------------------------------------------------------------------- #
# Attribution: the deck's own `alter` targets against the log
# --------------------------------------------------------------------------- #


def test_rejected_alter_is_an_error_diagnostic_naming_the_target():
    (diagnostic,) = sim_alter_rejection.rejected_alters(
        _DECK, "klt_step_begin 0\n" + _REJECTED
    )
    assert diagnostic["severity"] == "error"
    assert diagnostic["code"] == "netlist"
    assert "'R2'" in diagnostic["message"]
    assert "no such device or model name r2" in diagnostic["message"]
    assert "netlist's own value" in diagnostic["message"]


def test_log_without_a_rejection_names_nothing():
    assert sim_alter_rejection.rejected_alters(_DECK, "d__v = 7.5e-01\n") == []


def test_one_diagnostic_per_target_however_often_ngspice_repeats_itself():
    """A search probe issues the same ``alter`` once per bisection step."""
    log = _REJECTED * 40
    (diagnostic,) = sim_alter_rejection.rejected_alters(_DECK, log)
    assert "'R2'" in diagnostic["message"]


def test_several_rejected_targets_are_reported_in_log_order():
    deck = _DECK.replace("alter R2=3000\n", "alter R2=3000\nalter VDM ac = 1\n")
    log = (
        "Error: no such device or model name vdm\n"
        "Error: no such device or model name r2\n"
        "Error: no such device or model name vdm\n"
    )
    diagnostics = sim_alter_rejection.rejected_alters(deck, log)
    assert [_named(d) for d in diagnostics] == ["'VDM'", "'R2'"]
    assert _codes(diagnostics) == ["netlist", "netlist"]


def test_no_such_device_line_from_a_non_alter_command_is_not_attributed():
    """The constraint the issue names: ``print @dev[param]`` readbacks (klt's
    own ``--op-lint`` probe emits them) log the same text for a device no
    ``alter`` names -- such a run is graded as it always was."""
    log = (
        _REJECTED
        + "Error: no such device or model name nosuch\n"
        + "Warning from checkvalid: vector @nosuch[i] is not available.\n"
    )
    deck = _DECK.replace("alter R2=3000\n", "")
    assert sim_alter_rejection.rejected_alters(deck, log) == []


def test_no_such_parameter_line_is_not_attributed():
    log = "Error: no such parameter bogus.\n"
    assert sim_alter_rejection.rejected_alters(_DECK, log) == []


def test_a_deck_without_alters_never_reports():
    deck = _DECK.replace("alter R2=3000\n", "")
    assert sim_alter_rejection.rejected_alters(deck, _REJECTED) == []
    assert sim_alter_rejection.rejected_alters("", _REJECTED) == []


def test_match_is_case_insensitive_and_tolerates_trailing_punctuation():
    log = "Error: no such device or model name R2.\n"
    (diagnostic,) = sim_alter_rejection.rejected_alters(_DECK, log)
    assert "'R2'" in diagnostic["message"]


def test_hierarchical_and_at_parameter_forms_are_targets():
    deck = (
        ".control\n"
        "  alter x1.vdd = $&klt_s0_x\n"
        "  alter @VINJ[pwl] = [ 0 0 1u 1 ]\n"
        "  alter ILOAD=-1m\n"
        "quit\n"
        ".endc\n"
    )
    assert sim_alter_rejection.deck_alter_targets(deck) == {
        "x1.vdd": "x1.vdd",
        "vinj": "VINJ",
        "iload": "ILOAD",
    }
    diagnostics = sim_alter_rejection.rejected_alters(
        deck, "Error: no such device or model name x1.vdd\n"
    )
    assert len(diagnostics) == 1 and "'x1.vdd'" in diagnostics[0]["message"]


def test_alterparam_and_altermod_are_not_alter_targets():
    deck = ".control\nalterparam rp=2\naltermod dm1 level=1\nquit\n.endc\n"
    assert sim_alter_rejection.deck_alter_targets(deck) == {}


def test_only_the_control_block_is_read():
    """A netlist body is ``.include``\\ d, never inlined, and the deck's own
    dot cards cannot look like ``alter`` commands -- so an ``alter`` outside
    a ``.control`` block is not one ``klt`` wrote."""
    assert sim_alter_rejection.deck_alter_targets("alter R2=3000\n") == {}
    assert sim_alter_rejection.deck_alter_targets(".meas tran tdelay trig v(a)\n") == {}
    assert (
        sim_alter_rejection.rejected_alters(
            ".control\nquit\n.endc\nalter R2=3000\n", _REJECTED
        )
        == []
    )


def test_the_first_spelling_of_a_target_is_the_one_named():
    deck = ".control\nalter R2=3k\nalter r2 = 4k\nquit\n.endc\n"
    (diagnostic,) = sim_alter_rejection.rejected_alters(deck, _REJECTED)
    assert "`alter` of 'R2'" in diagnostic["message"]


# --------------------------------------------------------------------------- #
# Reading the written deck
# --------------------------------------------------------------------------- #


def test_corner_diagnostics_reads_the_deck_from_disk(tmp_path):
    deck = tmp_path / "corner.cir"
    deck.write_text(_DECK)
    (diagnostic,) = sim_alter_rejection.corner_diagnostics(str(deck), _REJECTED)
    assert "'R2'" in diagnostic["message"]


def test_corner_diagnostics_never_raises_on_an_unreadable_deck(tmp_path):
    missing = str(tmp_path / "gone.cir")
    assert sim_alter_rejection.corner_diagnostics(missing, _REJECTED) == []


def test_alterparam_twin_is_reexported_from_sim():
    """Issue #3035's check moved here with its `alter` twin (sim.py's size
    ratchet); `sim._alterparam_failures` keeps naming it."""
    assert sim._alterparam_failures is sim_alter_rejection.alterparam_failures


def test_corner_diagnostics_reads_a_non_utf8_deck_with_replacement(tmp_path):
    deck = tmp_path / "corner.cir"
    deck.write_bytes(_DECK.replace("do not edit", "do not \xff edit").encode("latin-1"))
    (diagnostic,) = sim_alter_rejection.corner_diagnostics(str(deck), _REJECTED)
    assert "'R2'" in diagnostic["message"]


# --------------------------------------------------------------------------- #
# The corner, through `_run_corner` (stubbed engine)
# --------------------------------------------------------------------------- #


def _stub_ngspice(monkeypatch, log_text: str) -> list[str]:
    """Stub ``subprocess.run``: write ``log_text`` as every corner's log and
    record the deck text each invocation was handed."""
    decks: list[str] = []

    def fake_run(cmd, capture_output, text, timeout, cwd=None, env=None):
        decks.append(Path(cmd[cmd.index("-b") + 1]).read_text())
        Path(cmd[cmd.index("-o") + 1]).write_text(log_text)
        return fake_completed("** ngspice-47\n")

    monkeypatch.setattr(sim.subprocess, "run", fake_run)
    return decks


def _write(tmp_path: Path, body: str, request: dict) -> Path:
    (tmp_path / "body.spice").write_text(body)
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    return path


_STEP_REQUEST = {
    "netlist": "body.spice",
    "analysis_steps": [
        {
            "name": "d",
            "alter": {"R2": 3000},
            "analysis": {"kind": "op", "args": ""},
            "measurements": [{"name": "v", "expr": "v(out)"}],
        }
    ],
}
_STEP_LOG = (
    "Circuit: * klt\n" + _REJECTED + "klt_step_begin 0 unknown1\n"
    "klt_step_end 0 op1\n"
    "d__v = 5.000000e-01\n"
)


def test_rejected_step_alter_grades_the_corner_error(tmp_path, monkeypatch):
    decks = _stub_ngspice(monkeypatch, _STEP_LOG)
    report = sim.run_sim(
        str(
            _write(tmp_path, "V1 in 0 DC 1\nR1 in out 1k\nR2 out 0 1k\n", _STEP_REQUEST)
        )
    )
    (corner,) = report["corners"]
    assert corner["status"] == "error"
    assert _codes(corner["diagnostics"]) == ["netlist"]
    assert "'R2'" in corner["diagnostics"][0]["message"]
    assert report["status"] == "error"
    assert "alter R2=3000" in decks[0]


def test_accepted_step_alter_keeps_a_clean_pass(tmp_path, monkeypatch):
    log = _STEP_LOG.replace(_REJECTED, "").replace("5.000000e-01", "7.500000e-01")
    _stub_ngspice(monkeypatch, log)
    report = sim.run_sim(
        str(
            _write(tmp_path, "V1 in 0 DC 1\nR1 in out 1k\nR2 out 0 1k\n", _STEP_REQUEST)
        )
    )
    (corner,) = report["corners"]
    assert corner["status"] == "pass"
    assert corner["diagnostics"] == []
    assert corner["measurements"][0]["value"] == pytest.approx(0.75)


#: The near-miss case of issue #9463: over an include closure this host
#: cannot resolve, a mistyped key is accepted with a report-level warning.
_NEAR_MISS_REQUEST = {
    "netlist": "body.spice",
    "analysis": {"kind": "op", "args": ""},
    "corners": {"supply_v": {"clkhi": [0.9, 1.0]}},
    "measurements": [{"name": "v", "expr": "v(clk)"}],
}
_NEAR_MISS_BODY = ".lib /nonexistent/pdk.lib tt\nVclkhi clk 0 dc 1\nR1 clk 0 1k\n"
_NEAR_MISS_LOG = (
    "Circuit: * klt\n"
    "Error: no such device or model name clkhi\n"
    "v = 1.000000e+00\n"
    "ngspice-47 done\n"
)


def test_rejected_supply_v_alter_grades_every_corner_error(tmp_path, monkeypatch):
    decks = _stub_ngspice(monkeypatch, _NEAR_MISS_LOG)
    report = sim.run_sim(str(_write(tmp_path, _NEAR_MISS_BODY, _NEAR_MISS_REQUEST)))
    assert [c["status"] for c in report["corners"]] == ["error", "error"]
    for corner in report["corners"]:
        assert _codes(corner["diagnostics"]) == ["netlist"]
        assert "'clkhi'" in corner["diagnostics"][0]["message"]
    assert "alter clkhi=0.9" in decks[0]
    # The report-level warning stands beside the corner errors.
    assert "supply_v_near_miss" in _codes(report["diagnostics"])


def test_near_miss_warning_still_reaches_the_dry_run(tmp_path, monkeypatch):
    decks = _stub_ngspice(monkeypatch, _NEAR_MISS_LOG)
    report = sim.run_sim(
        str(_write(tmp_path, _NEAR_MISS_BODY, _NEAR_MISS_REQUEST)), dry_run=True
    )
    assert report["status"] == "valid"
    assert "supply_v_near_miss" in _codes(report["diagnostics"])
    assert decks == []


def test_readback_only_rejection_leaves_the_corner_grade_as_before(
    tmp_path, monkeypatch
):
    """A non-``alter`` ``no such device`` line beside a healthy ``alter``:
    graded as it was before (the measurement's own error, nothing more)."""
    request = {
        "netlist": "body.spice",
        "analysis": {"kind": "op", "args": ""},
        "corners": {"supply_v": {"v1": [1.0]}},
        "measurements": [
            {"name": "v", "expr": "v(out)"},
            {"name": "r", "expr": "@nosuch[i]"},
        ],
    }
    body = "V1 in 0 DC 1\nR1 in out 1k\nR2 out 0 1k\n"
    log = (
        "Circuit: * klt\n"
        "v = 5.000000e-01\n"
        "Error: no such device or model name nosuch\n"
        "Warning from checkvalid: vector @nosuch[i] is not available.\n"
        "ngspice-47 done\n"
    )
    _stub_ngspice(monkeypatch, log)
    (corner,) = sim.run_sim(str(_write(tmp_path, body, request)))["corners"]
    assert _codes(corner["diagnostics"]) == ["measurement"]
    assert not any(
        "rejected the `alter`" in d["message"] for d in corner["diagnostics"]
    )


# --------------------------------------------------------------------------- #
# The real engine
# --------------------------------------------------------------------------- #


@_SKIP_NO_NGSPICE
def test_real_ngspice_rejected_alter_of_a_behavioural_resistor_is_an_error(tmp_path):
    """The issue's reproduction: ``R2 out 0 r='1k + 0*v(in)'`` is a
    behavioural source to ngspice, so ``alter R2=3000`` is rejected, the
    solve keeps the 1k (0.5 V, not 0.75 V) and ngspice exits 0."""
    report = sim.run_sim(
        str(
            _write(
                tmp_path,
                "V1 in 0 DC 1 AC 1\nR1 in out 1k\nR2 out 0 r='1k + 0*v(in)'\n",
                _STEP_REQUEST,
            )
        )
    )
    (corner,) = report["corners"]
    assert corner["status"] == "error"
    (diagnostic,) = [d for d in corner["diagnostics"] if d["code"] == "netlist"]
    assert "'R2'" in diagnostic["message"]
    assert corner["measurements"][0]["value"] == pytest.approx(0.5)


@_SKIP_NO_NGSPICE
def test_real_ngspice_rejected_ac_alter_of_a_behavioural_resistor_is_an_error(
    tmp_path,
):
    """The ``.ac`` form of issue #11994 is emitted as ``alter R2 ac = 3000``;
    a behavioural resistor rejects it the same way, so the same rule applies."""
    step = {**_STEP_REQUEST["analysis_steps"][0], "alter": {"R2.ac": 3000}}
    report = sim.run_sim(
        str(
            _write(
                tmp_path,
                "V1 in 0 DC 1 AC 1\nR1 in out 1k\nR2 out 0 r='1k + 0*v(in)'\n",
                {**_STEP_REQUEST, "analysis_steps": [step]},
            )
        )
    )
    (corner,) = report["corners"]
    assert corner["status"] == "error"
    (diagnostic,) = [d for d in corner["diagnostics"] if d["code"] == "netlist"]
    assert "'R2'" in diagnostic["message"]


@_SKIP_NO_NGSPICE
def test_real_ngspice_param_driven_resistor_expression_still_alters(tmp_path):
    """The control: an expression over a ``.param`` alone stays a resistor,
    so the same step alters it (0.75 V) and passes with no new diagnostic."""
    report = sim.run_sim(
        str(
            _write(
                tmp_path,
                "V1 in 0 DC 1 AC 1\nR1 in out 1k\n.param rp=1k\nR2 out 0 r='rp*1'\n",
                _STEP_REQUEST,
            )
        )
    )
    (corner,) = report["corners"]
    assert corner["status"] == "pass"
    assert corner["diagnostics"] == []
    assert corner["measurements"][0]["value"] == pytest.approx(0.75)


@_SKIP_NO_NGSPICE
def test_real_ngspice_hierarchical_supply_key_is_an_error_in_every_corner(tmp_path):
    """``corners.supply_v`` keyed by a hierarchical name is never refused up
    front (an unresolved declaration is never assumed absent), and ngspice's
    ``alter x1.vdd=<v>`` addresses nothing -- so every corner of the sweep
    used to report the same untouched value as a pass."""
    request = {
        "netlist": "body.spice",
        "analysis": {"kind": "op", "args": ""},
        "corners": {"supply_v": {"x1.vdd": [0.9, 1.0]}},
        "measurements": [{"name": "v", "expr": "v(in)"}],
    }
    body = ".subckt sub a\nVdd a 0 dc 1\n.ends\nX1 in sub\nR1 in 0 1k\n"
    report = sim.run_sim(str(_write(tmp_path, body, request)))
    assert report["status"] == "error"
    assert [c["status"] for c in report["corners"]] == ["error", "error"]
    for corner in report["corners"]:
        assert "'x1.vdd'" in corner["diagnostics"][0]["message"]
        assert corner["measurements"][0]["value"] == pytest.approx(1.0)


@_SKIP_NO_NGSPICE
def test_real_ngspice_plain_supply_sweep_still_passes(tmp_path):
    request = {
        "netlist": "body.spice",
        "analysis": {"kind": "op", "args": ""},
        "corners": {"supply_v": {"v1": [1.0, 1.5]}},
        "measurements": [{"name": "v", "expr": "v(out)"}],
    }
    report = sim.run_sim(
        str(_write(tmp_path, "V1 in 0 DC 1\nR1 in out 1k\nR2 out 0 1k\n", request))
    )
    assert report["status"] == "pass"
    assert [c["diagnostics"] for c in report["corners"]] == [[], []]
    assert [c["measurements"][0]["value"] for c in report["corners"]] == pytest.approx(
        [0.5, 0.75]
    )
