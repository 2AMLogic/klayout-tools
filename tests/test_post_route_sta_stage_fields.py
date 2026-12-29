"""The ``-fields`` columns of ``klt sta``'s stage tables (issue #11198):
``fanout``, ``cap_pf`` and ``slew_ns`` read by header position, scaled to pF
and ns through the session's unit scales, and never guessed. The tables and
their gates are in ``test_post_route_sta_stages.py``."""

from __future__ import annotations

import pytest

from klayout_tools.post_route_sta_stage_fields import STAGE_FIELDS, parse_stage_units
from klayout_tools.post_route_sta_stages import (
    _PATH_STAGES_BEGIN,
    _PATH_STAGES_END,
    _attach_worst_path_stages,
    _worst_path_stage_lines,
)
from test_post_route_sta import _path_block
from test_post_route_sta_stages import (
    _BOUNDARY_STDOUT,
    _NO_FIELDS,
    _REG2REG_MAX_REGION,
    _REG2REG_STDOUT,
    _ok_record,
    _region,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: A real `report_checks -fields {fanout capacitance slew}` table (OpenROAD
#: 26Q3-1510, sky130A tt_025C_1v80, netlist estimate): fanout and cap on the
#: driver rows only, slew on every row, a port-launched startpoint.
_FIELDS_HEADER = "Fanout         Cap        Slew       Delay        Time   Description"


def _fields_row(
    fanout: str, cap: str, slew: str, incr: str, path: str, desc: str
) -> str:
    """One ``-fields`` data row, laid out as the engine prints it: each
    numeric column right-aligned to the end of its header word."""
    return f"{fanout:>6}{cap:>12}{slew:>12}{incr:>12}{path:>12} {desc}"


#: Pin names and cells as the engine prints them (`<edge> <pin> (<cell>)`).
_CLK = "^ ff0/CLK (sky130_fd_sc_hd__dfrtp_1)"
_Q = "v ff0/Q (sky130_fd_sc_hd__dfrtp_1)"
_INV = "v u_inv/Y (sky130_fd_sc_hd__inv_1)"
_D = "v ff3/D (sky130_fd_sc_hd__dfrtp_1)"


#: The table's arrival/required summary rows the two gates read.
_SUMMARY = (
    "                                              0.436843   data arrival time",
    "                                 -0.142667    1.857333   library setup time",
    "                                              1.857333   data required time",
)


def _fields_max_region(cap: str = "0.013320", inv_cap: str = "0.001949") -> str:
    """A real `report_checks -fields {fanout capacitance slew}` table
    (OpenROAD 26Q3-1510, sky130A tt_025C_1v80, netlist estimate): fanout and
    cap on the driver rows only, slew on every row."""
    return "\n".join(
        [
            "Path Group: clk",
            "Path Type: max",
            _FIELDS_HEADER,
            "-" * 93,
            _fields_row(
                "", "", "0.000000", "0.000000", "0.000000", "clock clk (rise edge)"
            ),
            _fields_row(
                "",
                "",
                "0.000000",
                "0.000000",
                "0.000000",
                "clock network delay (ideal)",
            ),
            _fields_row("", "", "0.000000", "0.000000", "0.000000", _CLK),
            _fields_row("6", cap, "0.086369", "0.389014", "0.389014", _Q),
            _fields_row("1", inv_cap, "0.035104", "0.047829", "0.436843", _INV),
            _fields_row("", "", "0.035104", "0.000000", "0.436843", _D),
            *_SUMMARY,
        ]
    )


_PF = "UNITS\t9.999999960041972e-13\t9.999999717180685e-10"
_FIELDS_STDOUT = "\n".join(
    [
        _path_block("PATH\tmax\tsetup\t1.4204895000000001e-9\tff0/Q\tff3/D"),
        _PATH_STAGES_BEGIN,
        _PF,
        _region("max", _fields_max_region()),
        _PATH_STAGES_END,
    ]
)


def test_fields_columns_are_read_by_position_and_scaled_to_pf_and_ns():
    setup, _ = _attach_worst_path_stages(
        _FIELDS_STDOUT,
        _ok_record("max", startpoint="ff0/Q", endpoint="ff3/D", slack_ns=1.42049),
        _ok_record("min"),
    )
    assert setup["stages"]["status"] == "ok", setup["stages"]
    assert setup["stages"]["stages"] == [
        {
            "pin": "ff0/Q",
            "cell": "sky130_fd_sc_hd__dfrtp_1",
            "incr_ns": 0.389014,
            "path_ns": 0.389014,
            "fanout": 6,
            "cap_pf": 0.01332,
            "slew_ns": 0.086369,
        },
        {
            "pin": "u_inv/Y",
            "cell": "sky130_fd_sc_hd__inv_1",
            "incr_ns": 0.047829,
            "path_ns": 0.436843,
            "fanout": 1,
            "cap_pf": 0.001949,
            "slew_ns": 0.035104,
        },
        # the endpoint row: the engine leaves fanout and cap blank -> null
        {
            "pin": "ff3/D",
            "cell": "sky130_fd_sc_hd__dfrtp_1",
            "incr_ns": 0.0,
            "path_ns": 0.436843,
            "fanout": None,
            "cap_pf": None,
            "slew_ns": 0.035104,
        },
    ]


def test_fields_without_a_unit_scale_are_never_guessed():
    """The scale row missing or blank: `cap_pf` is null (the engine's column
    is in its Liberty's unit, which is unknown); `slew_ns` is read as ns
    exactly as `incr_ns` / `path_ns` are."""
    for units in ("", "UNITS\t\t", "UNITS\t0\t-1", "UNITS\tnan\tinf"):
        stdout = _FIELDS_STDOUT.replace(_PF, units)
        setup, _ = _attach_worst_path_stages(
            stdout,
            _ok_record("max", startpoint="ff0/Q", endpoint="ff3/D", slack_ns=1.42049),
            _ok_record("min"),
        )
        (driver, _, end) = setup["stages"]["stages"]
        assert driver["cap_pf"] is None and driver["slew_ns"] == pytest.approx(0.086369)
        assert end["cap_pf"] is end["fanout"] is None


def test_fields_scale_follows_the_liberty_capacitance_unit():
    """A Liberty in fF prints the same 13.32 fF as `13.320`; the scale turns
    it into the same pF figure."""
    stdout = "\n".join(
        [
            _path_block("PATH\tmax\tsetup\t1.4204895000000001e-9\tff0/Q\tff3/D"),
            _PATH_STAGES_BEGIN,
            "UNITS\t9.999999960041972e-16\t9.999999717180685e-10",
            _region("max", _fields_max_region(cap="13.32000", inv_cap="1.94900")),
            _PATH_STAGES_END,
        ]
    )
    setup, _ = _attach_worst_path_stages(
        stdout,
        _ok_record("max", startpoint="ff0/Q", endpoint="ff3/D", slack_ns=1.42049),
        _ok_record("min"),
    )
    (driver, inverter, _) = setup["stages"]["stages"]
    assert driver["fanout"] == 6 and driver["cap_pf"] == pytest.approx(0.01332)
    assert inverter["cap_pf"] == pytest.approx(0.001949)


def test_a_table_without_fields_header_keeps_the_three_fields_null():
    """An engine that ignored `-fields` still yields the stage table; the
    three fields are present and null, never 0."""
    setup, _ = _attach_worst_path_stages(
        _REG2REG_STDOUT,
        _ok_record("max", startpoint="ff_in/Q", endpoint="ff_out/D", slack_ns=0.22174),
        _ok_record("min"),
    )
    assert "Fanout" not in _REG2REG_MAX_REGION
    assert all(row["fanout"] is None for row in setup["stages"]["stages"])


def test_stage_units_parsing():
    assert parse_stage_units(_PF) == (pytest.approx(1e-12), pytest.approx(1e-9))
    assert parse_stage_units("") == (None, None)
    assert parse_stage_units("UNITS\t\t") == (None, None)
    assert parse_stage_units("UNITS\t0\tx") == (None, None)


def test_stage_query_asks_for_the_fields_and_the_units():
    lines = _worst_path_stage_lines(True)
    script = "\n".join(lines)
    assert f"-fields {{{STAGE_FIELDS}}}" in script
    assert (
        "::sta::unit_scale capacitance" in script and "::sta::unit_scale time" in script
    )
    assert 'puts "UNITS\\t$klt_cap_scale\\t$klt_time_scale"' in script
    # the request without the flag still emits nothing
    assert _worst_path_stage_lines(False) == []


# -- parser: ok cases on real captures --------------------------------------- #


def test_boundary_setup_and_hold_stages_ok():
    setup, hold = _attach_worst_path_stages(
        _BOUNDARY_STDOUT, _ok_record("max"), _ok_record("min")
    )
    assert setup["stages"] == {
        "status": "ok",
        "reason": None,
        "stages": [
            {"pin": "b_in", "cell": "in", "incr_ns": 0.0, "path_ns": 1.2, **_NO_FIELDS},
            {
                "pin": "ff_b/D",
                "cell": "sky130_fd_sc_hd__dfxtp_1",
                "incr_ns": 0.0,
                "path_ns": 1.2,
                **_NO_FIELDS,
            },
        ],
    }
    assert hold["stages"] == {
        "status": "ok",
        "reason": None,
        "stages": [
            {
                "pin": "rst_n",
                "cell": "in",
                "incr_ns": 0.0,
                "path_ns": 0.0,
                **_NO_FIELDS,
            },
            {
                "pin": "ff_a/RESET_B",
                "cell": "sky130_fd_sc_hd__dfrtp_1",
                "incr_ns": 0.0,
                "path_ns": 0.0,
                **_NO_FIELDS,
            },
        ],
    }


def test_reg2reg_stages_ok_with_real_increments():
    """A flop-to-flop path's stage table; hold required time is negative."""
    setup = _ok_record(
        "max", startpoint="ff_in/Q", endpoint="ff_out/D", slack_ns=0.22174
    )
    hold = _ok_record("min", startpoint="d_in", endpoint="ff_in/D", slack_ns=0.02772)
    setup, hold = _attach_worst_path_stages(_REG2REG_STDOUT, setup, hold)
    assert setup["stages"]["stages"] == [
        {
            "pin": "ff_in/Q",
            "cell": "sky130_fd_sc_hd__dfxtp_1",
            "incr_ns": 0.268646,
            "path_ns": 0.268646,
            **_NO_FIELDS,
        },
        {
            "pin": "b1/X",
            "cell": "sky130_fd_sc_hd__buf_2",
            "incr_ns": 0.099703,
            "path_ns": 0.368349,
            **_NO_FIELDS,
        },
        {
            "pin": "b2/X",
            "cell": "sky130_fd_sc_hd__buf_2",
            "incr_ns": 0.099311,
            "path_ns": 0.46766,
            **_NO_FIELDS,
        },
        {
            "pin": "ff_out/D",
            "cell": "sky130_fd_sc_hd__dfxtp_1",
            "incr_ns": 0.0,
            "path_ns": 0.46766,
            **_NO_FIELDS,
        },
    ]
    assert hold["stages"]["stages"] == [
        {"pin": "d_in", "cell": "in", "incr_ns": 0.0, "path_ns": 0.0, **_NO_FIELDS},
        {
            "pin": "ff_in/D",
            "cell": "sky130_fd_sc_hd__dfxtp_1",
            "incr_ns": 0.0,
            "path_ns": 0.0,
            **_NO_FIELDS,
        },
    ]
