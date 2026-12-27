"""A brace/quote-bearing violator row must not abort the electrical-check Tcl.

``_electrical_check_lines`` maps every ``(VIOLATED)`` row to its net with
``lindex <row> 0``, which list-parses the whole row and raises on an unbalanced
``{`` or ``"``. That loop sits outside the ``catch`` around the report capture,
so an uncaught raise would abort the emitted script and every later marker
block would read ``not_run`` (issue #9599). These tests execute the real
emitted Tcl under ``tclsh`` against a stubbed OpenSTA surface.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

from klayout_tools import post_route_sta_electrical as electrical
from klayout_tools.post_route_sta_limit_census import _empty_census

#: The OpenSTA commands the emitted Tcl calls, reduced to what the loop needs:
#: ``report_check_types`` records its flag, ``sta::redirect_string_end`` returns
#: the canned report written for that flag (``report<flag minus dashes>``), and
#: ``u1/A`` is the only pin that resolves (to net ``n1``).
_STUBS = r"""
set klt_dir [lindex $argv 0]
namespace eval sta {}
proc sta::redirect_string_begin {} {}
proc sta::redirect_string_end {} {
  set path [file join $::klt_dir report[string trimleft $::klt_flag -]]
  if {![file exists $path]} { return "" }
  set fh [open $path r]
  set data [read $fh]
  close $fh
  return $data
}
proc set_cmd_units {args} {}
proc report_check_types {args} { set ::klt_flag [lindex $args 0] }
proc get_pins {args} {
  if {[lindex $args end] eq "u1/A"} { return [list pin:u1/A] }
  return {}
}
proc get_nets {args} { return [list n1] }
proc sta::get_ports_or_pins {args} { return {} }
proc get_full_name {obj} { return $obj }
"""

_WELL_FORMED = "u1/A 0.00100 0.03000 -0.02900 (VIOLATED)"
_OTHER_CLASS_ROW = "u3/Y 0.00100 0.03000 -0.02900 (VIOLATED)"

#: The ``KLT_ELECTRICAL_*`` lines of the three classes that follow ``max_slew``:
#: one ``max_capacitance`` violator and two clean slack classes.
_LATER_CLASSES = [
    "KLT_ELECTRICAL_NET u3/Y u3/Y",
    "KLT_ELECTRICAL_OK",
    "KLT_ELECTRICAL_OK",
    "KLT_ELECTRICAL_OK",
]

needs_tclsh = pytest.mark.skipif(
    shutil.which("tclsh") is None, reason="requires a Tcl interpreter"
)


def _run_emitted_tcl(
    tmp_path: Path, max_slew_report: str
) -> subprocess.CompletedProcess:
    """Run the emitted Tcl with ``max_slew_report`` as the ``-max_slew`` table
    and one violator in the ``-max_capacitance`` table."""
    (tmp_path / "reportmax_slew").write_text(max_slew_report)
    (tmp_path / "reportmax_capacitance").write_text(_OTHER_CLASS_ROW + "\n")
    script = tmp_path / "check.tcl"
    script.write_text(_STUBS + "\n".join(electrical._electrical_check_lines()) + "\n")
    return subprocess.run(
        [shutil.which("tclsh"), str(script), str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=10,
    )


def _klt_lines(stdout: str) -> list[str]:
    return [line for line in stdout.splitlines() if line.startswith("KLT_ELECTRICAL")]


def _census(unit, population, limited, unlimited, sample, skipped) -> dict:
    """One ``limit_census`` member (issue #11278)."""
    return {
        "count_unit": unit,
        "population": population,
        "limited_count": limited,
        "unlimited_count": unlimited,
        "unlimited_sample": sample,
        "skipped_count": skipped,
    }


def test_emitted_tcl_guards_the_pin_parse():
    """Needs no ``tclsh``: the unguarded list-parse is gone from the emitted Tcl."""
    tcl = "\n".join(electrical._electrical_check_lines())
    assert "set klt_elec_pin [lindex $klt_elec_line 0]" not in tcl
    assert "catch {lindex $klt_elec_line 0} klt_elec_pin" in tcl


@needs_tclsh
@pytest.mark.parametrize(
    ("corrupt_row", "net_row"),
    [
        # Unbalanced brace / quote after the pin: the pin is still the first field.
        (_WELL_FORMED + " {x", "KLT_ELECTRICAL_NET u1/A n1"),
        (_WELL_FORMED + ' "x', "KLT_ELECTRICAL_NET u1/A n1"),
        ("  " + _WELL_FORMED + " {x", "KLT_ELECTRICAL_NET u1/A n1"),
        # Unbalanced brace / quote opening the pin: the first field is taken
        # verbatim and, matching no pin, is its own net.
        ("{" + _WELL_FORMED, "KLT_ELECTRICAL_NET {u1/A {u1/A"),
        ('"' + _WELL_FORMED, 'KLT_ELECTRICAL_NET "u1/A "u1/A'),
        # A row that is only the marker, with and without the stray brace.
        ("(VIOLATED)", "KLT_ELECTRICAL_NET (VIOLATED) (VIOLATED)"),
        ("(VIOLATED) {", "KLT_ELECTRICAL_NET (VIOLATED) (VIOLATED)"),
    ],
)
def test_corrupt_row_keeps_script_running_and_is_attributed(
    tmp_path, corrupt_row, net_row
):
    # A blank line between the rows covers the empty-line edge in every case.
    report = "\n".join([_WELL_FORMED, "", corrupt_row]) + "\n"
    result = _run_emitted_tcl(tmp_path, report)

    assert result.stderr == ""
    assert result.returncode == 0
    assert _klt_lines(result.stdout) == [
        "KLT_ELECTRICAL_NET u1/A n1",  # the well-formed row before it
        net_row,
        "KLT_ELECTRICAL_OK",
        *_LATER_CLASSES,
    ]
    # Every class still opens and closes, violators and census alike:
    # nothing after the bad row is lost.
    markers = [line for line in result.stdout.splitlines() if line.startswith("===")]
    assert markers == [
        marker
        for begin, end in (
            (
                electrical._MAX_SLEW_BEGIN,
                electrical._MAX_SLEW_END,
            ),
            (
                electrical._MAX_SLEW_CENSUS_BEGIN,
                electrical._MAX_SLEW_CENSUS_END,
            ),
            (electrical._MAX_CAP_BEGIN, electrical._MAX_CAP_END),
            (
                electrical._MAX_CAP_CENSUS_BEGIN,
                electrical._MAX_CAP_CENSUS_END,
            ),
            (electrical._MIN_PULSE_BEGIN, electrical._MIN_PULSE_END),
            (
                electrical._MIN_PULSE_CENSUS_BEGIN,
                electrical._MIN_PULSE_CENSUS_END,
            ),
            (electrical._MIN_PERIOD_BEGIN, electrical._MIN_PERIOD_END),
            (
                electrical._MIN_PERIOD_CENSUS_BEGIN,
                electrical._MIN_PERIOD_CENSUS_END,
            ),
        )
        for marker in (begin, end)
    ]
    # The later classes still parse as checked from the script's real output.
    block = electrical._electrical_checks_block(result.stdout, has_spef=False)
    assert block["max_capacitance"]["coverage"] == "checked"
    assert block["max_capacitance"]["violation_count"] == 1
    assert block["min_pulse_width"]["coverage"] == "checked"
    assert block["min_period"]["coverage"] == "checked"
    # The census blocks (issue #11278) all closed too. These canned tables
    # have no header rule, so the two maximum-limit censuses read them as
    # unreadable -- never as zero -- while the two minimum-limit censuses ran
    # over an empty report and no pins; neither touched the violator fields.
    assert result.stdout.count("KLT_LIMIT_CENSUS_UNSUPPORTED") == 2
    assert result.stdout.count("KLT_LIMIT_CENSUS_OK") == 2
    for key in ("max_transition", "max_capacitance"):
        assert block[key]["limit_census"] == _empty_census("pins"), key
    for key, unit in (("min_pulse_width", "checks"), ("min_period", "pins")):
        assert block[key]["limit_census"] == _census(unit, 0, 0, 0, [], 0), key


@needs_tclsh
def test_well_formed_rows_are_attributed_exactly_as_before(tmp_path):
    report = (
        "\n".join([_WELL_FORMED, "u2/Z 0.00100 0.03000 -0.02900 (VIOLATED)"]) + "\n"
    )
    result = _run_emitted_tcl(tmp_path, report)

    assert result.stderr == ""
    assert result.returncode == 0
    assert _klt_lines(result.stdout) == [
        "KLT_ELECTRICAL_NET u1/A n1",
        "KLT_ELECTRICAL_NET u2/Z u2/Z",
        "KLT_ELECTRICAL_OK",
        *_LATER_CLASSES,
    ]
    block = electrical._electrical_checks_block(result.stdout, has_spef=False)
    assert block["max_transition"]["coverage"] == "checked"
    assert block["max_transition"]["violation_count"] == 2
    assert block["max_transition"]["net_count"] == 2
