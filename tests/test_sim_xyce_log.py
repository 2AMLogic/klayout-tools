"""Direct tests of the Xyce log reader ``sim_xyce_log`` (issue #8159): the
version banner, the section-scoped ``.measure`` parse and the ordered
diagnostic classifiers, each fed the exact text shapes XyceNF 7.10.0
prints. The reader's consumers in the runner -- recovery from a singular
matrix and the ``analysis_aborted`` trailer diagnostic, both keyed on
``sim_xyce_log.SIMULATION_ABORTED_RE`` -- and the diagnostic-vocabulary
audit stay next to the other engine gates in ``tests/test_sim.py``."""

from __future__ import annotations

import pytest

from klayout_tools import sim_xyce_log


def test_extract_xyce_version_from_log():
    log = (
        "*****\n***** Welcome to the Xyce(TM) Parallel Electronic Simulator\n"
        "*****\n***** This is version XyceNF Release 7.10.0\n"
        "***** Date: Tue Sep 22 12:10:20 PDT 2026\n"
    )
    assert sim_xyce_log.extract_version(log) == "7.10.0"
    # The open-source (non-NORAD) build labels itself without the NF.
    opensource_banner = "***** This is version Xyce Release 7.9\n"
    assert sim_xyce_log.extract_version(opensource_banner) == "7.9"
    assert sim_xyce_log.extract_version("no banner here") is None


def test_parse_xyce_measurements():
    # The exact shapes XyceNF 7.10.0 prints in its "Measure Functions"
    # section: value lines with analysis-specific trailers, FAILED lines,
    # and the summary lines around the section (which must not parse).
    log = (
        "***** Netlist sensitive analysis...\n"
        "\n ***** Measure Functions ***** \n"
        "\n"
        "VMAX = 9.691320e-01 at time = 6.544640e-09\n"
        "\n"
        "VOUT_MID = 5.000000e-01 for AT = 2.500000e+00\n"
        "\n"
        "TPHL = 1.391548e-09 with targ = 3.641548e-09 and trig = 2.250000e-09\n"
        "\n"
        "TDEAD = FAILED with targ = not found and trig = not found\n"
        "\n"
        "Measure Start Time= 0.000000e+00\tMeasure End Time= 8.000000e-09\n"
        "***** Total Simulation Solvers Run Time: 0.01 seconds\n"
    )
    values = sim_xyce_log.parse_measurements(log)
    # Xyce upper-cases names; the parser lower-cases them for the
    # case-insensitive lookup `_run_corner` performs.
    assert values == {
        "vmax": pytest.approx(9.691320e-01),
        "vout_mid": pytest.approx(5.000000e-01),
        "tphl": pytest.approx(1.391548e-09),
    }
    # A failed measurement is absent, never zero-parsed into a value.
    assert "tdead" not in values
    # Section-scoped: nothing outside "Measure Functions" parses.
    assert sim_xyce_log.parse_measurements("Time= 1.0 V(a)=2.0") == {}


def test_classify_xyce_diagnostics():
    log = (
        "Netlist error in file lib at or near line 3\n"
        " Simulation aborted due to error.\n"
    )
    diagnostics = sim_xyce_log.classify_diagnostics(log)
    codes = [d["code"] for d in diagnostics]
    assert "netlist" in codes
    assert "unknown" in codes
    # All Xyce classifications start fatal; `_recovered_from_stepping` owns
    # any downgrade (same rule as the ngspice path).
    assert all(d["severity"] == "error" for d in diagnostics)
    assert sim_xyce_log.classify_diagnostics("***** End of Xyce(TM) Simulation") == []


def test_classify_xyce_diagnostics_time_step_unchanged():
    # Xyce's own `Time step too small` wording stays `nonconvergence`.
    codes = [
        d["code"]
        for d in sim_xyce_log.classify_diagnostics("Time step too small at 1e-9\n")
    ]
    assert codes == ["nonconvergence"]
