"""The limit census of ``klt sta``'s ``electrical_checks`` (issue #11278).

An empty ``report_check_types -violators`` table read as ``coverage:
"checked"``, ``violation_count: 0`` whether every pin was inside its limit
or the Liberty declared no limit of that class anywhere. Each class now also
carries ``limit_census``: how many pins or checks the engine compared, how
many had no limit, and how many it skipped. The census is read from its own
marker block, so a census that cannot run leaves the violator fields alone.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import post_route_sta as sta
from klayout_tools import post_route_sta_electrical as electrical
from klayout_tools import post_route_sta_limit_census as census
from klayout_tools.post_route_sta import run_sta
from test_post_route_sta import (
    _LIVE_ONLY,
    _MULTI_CORNER_METRICS,
    _setup_multi_corner_env,
    _write,
    _write_request,
)

_FIXTURE = Path(__file__).parent / "fixtures" / "sta_electrical_checks"

#: One census block per class: ``(class, begin, end, unit)``.
_CLASSES = {
    "max_transition": (
        census._MAX_SLEW_CENSUS_BEGIN,
        census._MAX_SLEW_CENSUS_END,
        "pins",
    ),
    "max_capacitance": (
        census._MAX_CAP_CENSUS_BEGIN,
        census._MAX_CAP_CENSUS_END,
        "pins",
    ),
    "min_pulse_width": (
        census._MIN_PULSE_CENSUS_BEGIN,
        census._MIN_PULSE_CENSUS_END,
        "checks",
    ),
    "min_period": (
        census._MIN_PERIOD_CENSUS_BEGIN,
        census._MIN_PERIOD_CENSUS_END,
        "pins",
    ),
}


def _census_block(key, summary, *sample, ok=True):
    """One census block as the session prints it: the summary row, the
    sample rows, then the sentinel (or the unsupported line)."""
    begin, end, _ = _CLASSES[key]
    lines = [begin]
    if summary is not None:
        fields = dict(
            zip(("population", "limited", "unlimited", "skipped"), summary, strict=True)
        )
        lines.append(
            "KLT_LIMIT_CENSUS "
            + " ".join(f"{name}={value}" for name, value in fields.items())
        )
        lines += [
            f"KLT_LIMIT_UNLIMITED {name}"
            for name in sample[: census._UNLIMITED_SAMPLE_SIZE]
        ]
        lines.append("KLT_LIMIT_CENSUS_OK" if ok else "KLT_LIMIT_CENSUS_UNSUPPORTED")
    else:
        lines.append("KLT_LIMIT_CENSUS_UNSUPPORTED")
    return "\n".join([*lines, end])


def _census(unit, population, limited, unlimited, sample, skipped):
    return {
        "count_unit": unit,
        "population": population,
        "limited_count": limited,
        "unlimited_count": unlimited,
        "unlimited_sample": sample,
        "skipped_count": skipped,
    }


def _parse(key, text):
    begin, end, unit = _CLASSES[key]
    return census._parse_limit_census(text, begin, end, unit)


@pytest.mark.parametrize("key", _CLASSES)
def test_all_compared(key):
    """Every member of the population had a limit: nothing unlimited, an
    empty sample (not ``null``)."""
    unit = _CLASSES[key][2]
    assert _parse(key, _census_block(key, (4, 4, 0, 0))) == _census(
        unit, 4, 4, 0, [], 0
    )


@pytest.mark.parametrize("key", _CLASSES)
def test_no_limit_anywhere_is_distinguishable(key):
    """The issue's case: a Liberty with no limit of the class. The class is
    ``checked`` with zero violations next to a census that says the engine
    compared nothing."""
    unit = _CLASSES[key][2]
    text = "\n".join(
        [_census_block(key, (3, 0, 3, 0), "a", "b", "c"), "KLT_ELECTRICAL_OK"]
    )
    assert _parse(key, text) == _census(unit, 3, 0, 3, ["a", "b", "c"], 0)


@pytest.mark.parametrize("key", _CLASSES)
def test_mixed_population_with_skipped_members(key):
    unit = _CLASSES[key][2]
    text = _census_block(key, (10, 4, 3, 3), "x", "y", "z")
    assert _parse(key, text) == _census(unit, 10, 4, 3, ["x", "y", "z"], 3)


@pytest.mark.parametrize("key", _CLASSES)
def test_sample_is_bounded_and_truncated(key):
    """More unlimited members than the sample holds: the count is exact, the
    sample is the first five in print order, and an over-long member is cut
    to 200 characters."""
    names = [f"u_{i}_/A" for i in range(8)]
    names[0] = "x" * 1000
    result = _parse(key, _census_block(key, (8, 0, 8, 0), *names))
    assert result["unlimited_count"] == 8
    assert result["unlimited_sample"][1:] == names[1:5]
    assert result["unlimited_sample"][0] == "x" * census._CENSUS_MEMBER_CHARS
    assert len(result["unlimited_sample"]) == census._UNLIMITED_SAMPLE_SIZE == 5


#: Census text that must read as *unknown*, never as zero.
_UNAVAILABLE = {
    "no_block": "nothing here",
    "no_markers": "KLT_LIMIT_CENSUS population=3 limited=3 unlimited=0 skipped=0\n"
    "KLT_LIMIT_CENSUS_OK",
    "raised": None,
    "raised_after_summary": ((3, 0, 3, 0), ("a", "b", "c"), False),
    "no_sentinel": ((3, 0, 3, 0), ("a", "b", "c"), "strip"),
}


@pytest.mark.parametrize("key", _CLASSES)
@pytest.mark.parametrize("case", _UNAVAILABLE)
def test_unavailable_census_is_null_never_zero(key, case):
    unit = _CLASSES[key][2]
    spec = _UNAVAILABLE[case]
    if spec is None:
        text = _census_block(key, None)
    elif isinstance(spec, tuple):
        summary, sample, ok = spec
        text = _census_block(key, summary, *sample, ok=ok)
        if ok == "strip":
            text = text.replace("KLT_LIMIT_CENSUS_OK\n", "")
    else:
        text = spec
    assert _parse(key, text) == census._empty_census(unit), case


@pytest.mark.parametrize(
    "summary",
    [
        "population=3 limited=three unlimited=0 skipped=0",
        "population=3 limited=3 unlimited=0",
        "population=3 limited=3 unlimited=0 skipped=0 extra=1",
        "population=3 limited=3 unlimited=0 skipped=-1",
        "population=3 limited=2 unlimited=0 skipped=0",
        "population=0 limited=0 unlimited=1 skipped=0",
    ],
)
def test_malformed_or_inconsistent_summary_is_unknown(summary):
    begin, end, _ = _CLASSES["max_transition"]
    text = "\n".join([begin, f"KLT_LIMIT_CENSUS {summary}", "KLT_LIMIT_CENSUS_OK", end])
    assert _parse("max_transition", text) == census._empty_census("pins")


def test_sample_must_match_the_unlimited_count():
    """A sample shorter or longer than ``min(unlimited, 5)`` rows is a census
    that was cut or padded on its way out, not a count to trust."""
    for text in (
        _census_block("max_transition", (4, 1, 3, 0), "a", "b"),
        _census_block("max_transition", (4, 1, 1, 0), "a", "b"),
    ):
        assert _parse("max_transition", text) == census._empty_census("pins")


def test_raised_census_leaves_the_violator_fields_untouched():
    """Issue #11278 acceptance: a census that cannot run changes no existing
    field -- the class is still ``checked`` with its violators and worst
    pin, and only ``limit_census`` is null."""
    stdout = "\n".join(
        [
            electrical._MAX_SLEW_BEGIN,
            "u1/Y 0.00100 0.03000 -0.02900 (VIOLATED)",
            "KLT_ELECTRICAL_NET u1/Y n1",
            "KLT_ELECTRICAL_OK",
            electrical._MAX_SLEW_END,
            _census_block("max_transition", None),
        ]
    )
    result = electrical._electrical_checks_block(stdout, has_spef=True)
    slew = result["max_transition"]
    assert slew["coverage"] == "checked"
    assert slew["violation_count"] == 1
    assert slew["net_count"] == 1
    assert (slew["worst_pin"], slew["worst_excess"]) == ("u1/Y", 0.029)
    assert slew["limit_census"] == census._empty_census("pins")


def test_census_is_read_independently_of_a_torn_violator_table():
    """An ``unsupported`` violator table (unreadable rows) beside a complete
    census keeps both readings: the class stays unsupported with null
    counts, and the census is reported."""
    stdout = "\n".join(
        [
            electrical._MAX_SLEW_BEGIN,
            "u2/A broken (VIOLATED)",
            "KLT_ELECTRICAL_OK",
            electrical._MAX_SLEW_END,
            _census_block("max_transition", (3, 3, 0, 0)),
        ]
    )
    slew = electrical._electrical_checks_block(stdout, has_spef=True)["max_transition"]
    assert slew["coverage"] == "unsupported"
    assert slew["violation_count"] is None
    assert slew["limit_census"] == _census("pins", 3, 3, 0, [], 0)


def test_census_absent_everywhere_reads_as_unknown_on_all_classes():
    block = electrical._electrical_checks_block("nothing here", has_spef=False)
    for key, (_, _, unit) in _CLASSES.items():
        assert block[key]["limit_census"] == census._empty_census(unit), key


# -- the emitted Tcl -------------------------------------------------------- #


def test_each_violator_block_is_followed_by_its_own_census_block():
    """The census markers follow the violator block's end marker, so the two
    are read independently, and each census asks the engine for every check
    (``-max_count``, never ``-violators``) on one row per line."""
    lines = electrical._electrical_check_lines()
    order = [line for line in lines if line.startswith('puts "===')]
    assert order == [
        f'puts "{marker}"'
        for key, (begin, end, _) in _CLASSES.items()
        for marker in (
            _violators(key)[0],
            _violators(key)[1],
            begin,
            end,
        )
    ]
    tcl = "\n".join(lines)
    assert tcl.count(f"-max_count {census._CENSUS_MAX_COUNT} -no_line_splits") == 4
    for flag in ("-max_slew", "-max_capacitance", "-min_pulse_width", "-min_period"):
        assert f"report_check_types {flag} -max_count" in tcl
    assert "puts $klt_census_rep" not in tcl
    assert tcl.count("catch {sta::redirect_string_end}") == 8


def _violators(key):
    return {
        "max_transition": (electrical._MAX_SLEW_BEGIN, electrical._MAX_SLEW_END),
        "max_capacitance": (electrical._MAX_CAP_BEGIN, electrical._MAX_CAP_END),
        "min_pulse_width": (electrical._MIN_PULSE_BEGIN, electrical._MIN_PULSE_END),
        "min_period": (electrical._MIN_PERIOD_BEGIN, electrical._MIN_PERIOD_END),
    }[key]


def test_census_counts_the_populations_the_engine_evaluates():
    """The pin classes skip the ideal-clock fanout; the register classes
    count register clock pins with a clock and skip unclocked ones; the
    pulse-width class counts each edge as its own check."""
    pins, periods, edges = (
        "\n".join(census._limit_census_lines("b", "e", flag, population))
        for flag, population in (
            ("-max_slew", "pins"),
            ("-min_period", "register_pins"),
            ("-min_pulse_width", "register_edges"),
        )
    )
    assert "::sta::is_ideal_clock $klt_pin" in pins
    assert "[::sta::get_ports_or_pins *]" in pins
    assert "is_register_clock" not in pins
    for text in (periods, edges):
        assert "get_property $klt_pin is_register_clock" in text
        assert "get_property $klt_pin clocks" in text
        assert "is_ideal_clock" not in text
    assert "foreach klt_edge {low high}" in edges
    assert 'eq "(low)"' in edges and 'eq "(high)"' in edges
    assert "(low)" not in periods
    assert 'error "limit census does not add up' in pins


# -- the emitted Tcl under tclsh, against a stubbed OpenSTA surface ---------- #

#: The OpenSTA surface the census calls, over one fixed little design:
#: ``::klt_inst_pins`` are the instance pins, ``::klt_ports`` the ports,
#: ``::klt_ideal`` the ideal-clock fanout, ``::klt_registers`` the register
#: clock pins and ``::klt_clocked`` those a clock reaches. A pin object is
#: ``pin:<name>`` and ``report_check_types`` tables come from files.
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
proc get_pins {args} { return $::klt_inst_pins }
proc get_nets {args} { return {} }
proc sta::get_ports_or_pins {args} { return $::klt_ports }
proc sta::is_ideal_clock {pin} {
  return [expr {[lsearch -exact $::klt_ideal $pin] >= 0}]
}
proc get_full_name {obj} { return [string range $obj 4 end] }
proc get_property {pin prop} {
  if {$prop eq "is_register_clock"} {
    return [expr {[lsearch -exact $::klt_registers $pin] >= 0}]
  }
  if {[lsearch -exact $::klt_clocked $pin] >= 0} { return [list clk] }
  return {}
}
set klt_inst_pins [list pin:u1/A pin:u1/Y pin:ff1/CLK pin:ff1/D \
  pin:ff1/Q pin:lat1/GATE pin:ff9/CLK]
set klt_ports {pin:clk pin:din pin:dout}
set klt_ideal {pin:clk pin:ff1/CLK}
set klt_registers {pin:ff1/CLK pin:lat1/GATE pin:ff9/CLK}
set klt_clocked {pin:ff1/CLK pin:lat1/GATE}
"""

#: The engine tables: ten pins, two of them in the ideal-clock fanout. The
#: slew table holds a violator too -- a violator was compared, so it counts.
_TABLES = {
    "-max_slew": "\n".join(
        [
            "Pin                    Limit    Slew    Slack",
            "------------------------------------------------",
            "u1/Y                   1.50000  0.10000  1.40000 (MET)",
            "",
            "ff1/D                  1.50000  0.00000  1.50000 (MET)",
            "ff1/Q                  1.50000  1.90000 -0.40000 (VIOLATED)",
        ]
    ),
    "-max_capacitance": "u1/Y 0.10000 0.01000 0.09000 (MET)",
    "-min_pulse_width": "\n".join(
        [
            "ff1/CLK (low)          0.20000  1.00000  0.80000 (MET)",
            "lat1/GATE (high)       0.16000  1.00000  0.84000 (MET)",
            "ff1/CLK (high)         0.14000  1.00000  0.86000 (MET)",
        ]
    ),
    "-min_period": "Pin    Min     Period    Slack\n",
}

needs_tclsh = pytest.mark.skipif(
    shutil.which("tclsh") is None, reason="requires a Tcl interpreter"
)


def _run_census_tcl(
    tmp_path, *, tables=_TABLES, stubs=_STUBS
) -> subprocess.CompletedProcess:
    for flag, table in tables.items():
        (tmp_path / f"report{flag.lstrip('-')}").write_text(table + "\n")
    script = tmp_path / "census.tcl"
    script.write_text(stubs + "\n".join(electrical._electrical_check_lines()) + "\n")
    return subprocess.run(
        [shutil.which("tclsh"), str(script), str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=10,
    )


@needs_tclsh
def test_emitted_tcl_censuses_the_stubbed_design(tmp_path):
    """Ten pins: ``clk`` and ``ff1/CLK`` are ideal-clock fanout (skipped for
    the maximum-limit classes, clocked registers for the minimum ones),
    ``ff9/CLK`` is a register clock pin no clock reaches (skipped twice for
    pulse width), ``lat1/GATE`` declares no low pulse-width limit."""
    result = _run_census_tcl(tmp_path)

    assert (result.returncode, result.stderr) == (0, "")
    block = electrical._electrical_checks_block(result.stdout, has_spef=False)
    assert block["max_transition"]["limit_census"] == _census(
        "pins", 10, 3, 5, ["u1/A", "lat1/GATE", "ff9/CLK", "din", "dout"], 2
    )
    assert block["max_capacitance"]["limit_census"] == _census(
        "pins", 10, 1, 7, ["u1/A", "ff1/D", "ff1/Q", "lat1/GATE", "ff9/CLK"], 2
    )
    assert block["min_pulse_width"]["limit_census"] == _census(
        "checks", 6, 3, 1, ["lat1/GATE (low)"], 2
    )
    assert block["min_period"]["limit_census"] == _census(
        "pins", 3, 0, 2, ["ff1/CLK", "lat1/GATE"], 1
    )
    # The violator fields are exactly what the tables say.
    assert block["max_transition"]["violation_count"] == 1
    assert block["max_transition"]["worst_pin"] == "ff1/Q"
    assert block["max_capacitance"]["violation_count"] == 0
    assert block["min_pulse_width"]["coverage"] == "checked"
    assert block["min_period"]["coverage"] == "checked"


@needs_tclsh
def test_emitted_tcl_reports_unknown_when_a_census_query_raises(tmp_path):
    """An engine build without ``sta::is_ideal_clock`` (or a session with no
    linked design) must not take the violator tables or the other classes
    with it: the two pin censuses print the unsupported line, every block
    still closes, and the register censuses, which never call the missing
    query, are still reported."""
    broken = _STUBS.replace(
        "proc sta::is_ideal_clock {pin} {", "proc sta::no_such_command {pin} {"
    ).replace("::sta::is_ideal_clock $klt_pin", "::sta::no_such_command $klt_pin")
    tables = {**_TABLES, "-max_slew": "ff1/Q 1.50000 1.90000 -0.40000 (VIOLATED)"}
    result = _run_census_tcl(tmp_path, tables=tables, stubs=broken)

    assert (result.returncode, result.stderr) == (0, "")
    assert result.stdout.count("KLT_LIMIT_CENSUS_UNSUPPORTED") == 2
    assert result.stdout.count("KLT_LIMIT_CENSUS_OK") == 2
    assert result.stdout.count("===KLT_STA_") == 16
    block = electrical._electrical_checks_block(result.stdout, has_spef=False)
    assert (
        block["max_transition"]["violation_count"],
        block["max_transition"]["worst_pin"],
    ) == (1, "ff1/Q")
    for key in ("max_transition", "max_capacitance"):
        assert block[key]["limit_census"] == census._empty_census("pins"), key
    assert block["min_pulse_width"]["limit_census"] == _census(
        "checks", 6, 3, 1, ["lat1/GATE (low)"], 2
    )
    assert block["min_period"]["limit_census"] == _census(
        "pins", 3, 0, 2, ["ff1/CLK", "lat1/GATE"], 1
    )


@needs_tclsh
def test_emitted_tcl_reports_unknown_when_a_pin_name_does_not_match(tmp_path):
    """A reported pin the population does not know (an escaping difference)
    fails the add-up check instead of inflating ``limited_count`` over a
    population that does not hold it."""
    tables = {
        **_TABLES,
        "-max_capacitance": "u1/Y 0.10000 0.01000 0.09000 (MET)\n"
        "ghost/Z 0.10000 0.01000 0.09000 (MET)",
    }
    result = _run_census_tcl(tmp_path, tables=tables)

    assert result.stdout.count("KLT_LIMIT_CENSUS_UNSUPPORTED") == 1
    block = electrical._electrical_checks_block(result.stdout, has_spef=False)
    assert block["max_capacitance"]["limit_census"] == census._empty_census("pins")
    assert block["max_transition"]["limit_census"]["limited_count"] == 3


# -- captured real-engine output -------------------------------------------- #


def test_captured_def_session_replays_to_the_recorded_census():
    """Real OpenROAD ``26Q3-1510-g6cb3f2b704`` output on the fixture DEF +
    SPEF (sky130_fd_sc_hd ``ff_n40C_1v95``): six clock-buffer/flop pins and
    the ``clk`` port are ideal-clock fanout (11 of 22 pins skipped for the
    maximum-limit classes), the flops' ``RESET_B`` and input pins carry no
    ``max_capacitance``, and sky130 declares no ``min_period`` anywhere."""
    capture = json.loads((_FIXTURE / "limit_census_capture.json").read_text())
    block = electrical._electrical_checks_block(
        capture["electrical_region"], has_spef=True
    )
    for key, expected in capture["expected"].items():
        assert block[key]["limit_census"] == expected, key
    assert block["max_transition"]["limit_census"] == _census(
        "pins", 22, 6, 5, ["d1", "d2", "q1", "q2", "rst_n"], 11
    )
    assert block["max_capacitance"]["limit_census"] == _census(
        "pins", 22, 2, 9, ["ff1/D", "ff1/RESET_B", "ff2/D", "ff2/RESET_B", "d1"], 11
    )
    assert block["min_period"]["limit_census"] == _census(
        "pins", 2, 0, 2, ["ff1/CLK", "ff2/CLK"], 0
    )
    # The one deliberate violator per maximum-limit class is still reported.
    assert block["max_transition"]["violation_count"] == 1
    assert block["max_capacitance"]["violation_count"] == 1


# -- through ``run_sta`` ---------------------------------------------------- #


def _session_stdout(census_by_class: dict[str, str], **violators: str) -> str:
    """The electrical region of one stubbed corner session: every class's
    violator markers around ``violators[class]`` (a clean sentinel by
    default), each followed by that class's census block."""
    return "\n".join(
        line
        for key in _CLASSES
        for line in (
            _violators(key)[0],
            violators.get(key, ""),
            "KLT_ELECTRICAL_OK",
            _violators(key)[1],
            census_by_class.get(key, ""),
        )
    )


def _stub_openroad_census(monkeypatch, sessions_by_corner: dict[str, str]) -> None:
    """One ``openroad`` run per corner, each printing its own electrical
    region after the violation blocks, as ``_stub_openroad_multi_corner``
    stands it in."""

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return fake_completed(stdout="26Q3-1510-g6cb3f2b704 \n")
        metrics_path, script_path = cmd[4], cmd[5]
        script_text = Path(script_path).read_text(encoding="utf-8")
        corner = next(
            name for name in sessions_by_corner if f"__{name}.lib" in script_text
        )
        with open(metrics_path, "w", encoding="utf-8") as handle:
            json.dump(_MULTI_CORNER_METRICS[corner], handle)
        stdout_lines = [
            sta._SETUP_VIOLATIONS_BEGIN,
            sta._SETUP_VIOLATIONS_END,
            sta._HOLD_VIOLATIONS_BEGIN,
            sta._HOLD_VIOLATIONS_END,
            sessions_by_corner[corner],
        ]
        return fake_completed(returncode=0, stdout="\n".join(stdout_lines))

    patch_openroad_run(monkeypatch, fake_run)


@pytest.mark.usefixtures("real_build_identity_git")
def test_each_corner_carries_its_own_census_and_keeps_its_timing(tmp_path, monkeypatch):
    """Each ``corners[]`` entry reports its own session's census -- the two
    stubbed decks disagree about ``min_period`` and ``max_transition`` --
    beside unchanged timing metrics and violator fields."""
    typical, slow = "tt_025C_1v80", "ss_100C_1v60"
    request_path = _setup_multi_corner_env(
        tmp_path, monkeypatch, corners=(typical, slow)
    )
    _stub_openroad_census(
        monkeypatch,
        {
            typical: _session_stdout(
                {
                    "min_period": _census_block("min_period", (2, 2, 0, 0)),
                    "max_transition": _census_block("max_transition", (9, 9, 0, 0)),
                }
            ),
            slow: _session_stdout(
                {
                    "min_period": _census_block(
                        "min_period", (2, 0, 2, 0), "ff1/CLK", "ff2/CLK"
                    ),
                    "max_transition": _census_block(
                        "max_transition", (9, 4, 5, 0), "a", "b", "c", "d", "e"
                    ),
                },
                max_transition="u1/Y 0.00100 0.03000 -0.02900 (VIOLATED)",
            ),
        },
    )

    report = run_sta(request_path)

    assert report["status"] == "ok"
    first, second = report["corners"]
    assert [entry["corner"] for entry in (first, second)] == [typical, slow]
    for entry, (slack, fmax) in zip(
        (first, second), ((-0.15, 500.0), (-0.42, 300.0)), strict=True
    ):
        assert (entry["worst_slack_ns"], entry["fmax_mhz"]) == (slack, fmax)
    typical_period = first["electrical_checks"]["min_period"]
    assert (typical_period["coverage"], typical_period["violation_count"]) == (
        "checked",
        0,
    )
    assert typical_period["limit_census"] == _census("pins", 2, 2, 0, [], 0)
    assert first["electrical_checks"]["max_transition"]["limit_census"] == _census(
        "pins", 9, 9, 0, [], 0
    )
    slow_slew = second["electrical_checks"]["max_transition"]
    assert (slow_slew["violation_count"], slow_slew["worst_pin"]) == (1, "u1/Y")
    assert slow_slew["limit_census"] == _census(
        "pins", 9, 4, 5, ["a", "b", "c", "d", "e"], 0
    )
    slow_period = second["electrical_checks"]["min_period"]
    assert (slow_period["coverage"], slow_period["violation_count"]) == ("checked", 0)
    assert slow_period["limit_census"] == _census(
        "pins", 2, 0, 2, ["ff1/CLK", "ff2/CLK"], 0
    )


# -- live engine (openroad on PATH + PDK_ROOT with sky130A) ------------------ #


#: Flops, a latch and a clock-gate on ``sky130_fd_sc_hd``: 13 instance pins
#: and 8 ports. Ideal clocks keep the ``clk`` net's pins and the gated clock
#: net's pins out of the maximum-limit checks (``clk``, ``u_icg/CLK``,
#: ``u_icg/GCLK``, ``ff1/CLK``, ``ff2/CLK``, ``lat/GATE``); the latch's
#: ``GATE`` declares a high pulse-width limit only; sky130 declares no
#: ``min_period`` anywhere.
_CENSUS_NETLIST = """module top (clk, en, d1, d2, rst_n, q1, q2, ql);
  input clk, en, d1, d2, rst_n;
  output q1, q2, ql;
  sky130_fd_sc_hd__dlclkp_1 u_icg (.CLK(clk), .GATE(en), .GCLK(gclk));
  sky130_fd_sc_hd__dfrtp_1 ff1 (.CLK(gclk), .D(d1), .RESET_B(rst_n), .Q(q1));
  sky130_fd_sc_hd__dfxtp_1 ff2 (.CLK(clk), .D(d2), .Q(q2));
  sky130_fd_sc_hd__dlxtp_1 lat (.D(d2), .GATE(gclk), .Q(ql));
endmodule
"""
_PORTS = {"clk", "en", "d1", "d2", "rst_n", "q1", "q2", "ql"}
#: Instance pins the sky130 deck gives no ``max_capacitance``: its inputs.
_NO_CAP_LIMIT = {
    "ff1/D",
    "ff1/RESET_B",
    "ff2/D",
    "lat/D",
    "u_icg/GATE",
    *_PORTS,
}


def _census_request(tmp_path: Path, **pdk: object) -> str:
    _write(tmp_path / "top.v", _CENSUS_NETLIST)
    return _write_request(
        tmp_path / "request.json",
        {
            "verilog": "top.v",
            "hdl_toplevel": "top",
            "pdk": {"cell_library": "sky130_fd_sc_hd", **pdk},
            "constraints": {"clock_port": "clk", "clock_period_ns": 2.0},
        },
    )


@_LIVE_ONLY
def test_live_engine_limit_census_verilog_multi_corner(tmp_path):
    """A real ``verilog`` session at two corners: the census of each class
    matches the design, pin for pin, and ``min_period`` -- a class sky130
    never declares -- reads ``checked`` / ``violation_count: 0`` next to
    ``limited_count: 0``."""
    request_path = _census_request(tmp_path, corners=["tt_025C_1v80", "ss_100C_1v60"])

    report = run_sta(request_path, pdk_variant="sky130A")

    assert report["status"] == "ok"
    assert len(report["corners"]) == 2
    for corner in report["corners"]:
        checks = corner["electrical_checks"]
        slew = checks["max_transition"]
        assert (slew["coverage"], slew["violation_count"]) == ("checked", 0)
        assert slew["limit_census"] == {
            **_census("pins", 21, 8, 7, None, 6),
            "unlimited_sample": slew["limit_census"]["unlimited_sample"],
        }
        assert len(slew["limit_census"]["unlimited_sample"]) == 5
        assert set(slew["limit_census"]["unlimited_sample"]) <= _PORTS
        cap = checks["max_capacitance"]
        assert (cap["coverage"], cap["violation_count"]) == ("checked", 0)
        assert cap["limit_census"] == {
            **_census("pins", 21, 3, 12, None, 6),
            "unlimited_sample": cap["limit_census"]["unlimited_sample"],
        }
        assert len(cap["limit_census"]["unlimited_sample"]) == 5
        assert set(cap["limit_census"]["unlimited_sample"]) <= _NO_CAP_LIMIT
        assert checks["min_pulse_width"]["limit_census"] == _census(
            "checks", 6, 5, 1, ["lat/GATE (low)"], 0
        )
        period = checks["min_period"]
        assert (period["coverage"], period["violation_count"]) == ("checked", 0)
        assert period["limit_census"] == _census(
            "pins", 3, 0, 3, ["ff1/CLK", "ff2/CLK", "lat/GATE"], 0
        )


@_LIVE_ONLY
def test_live_engine_limit_census_def_mode_with_spef(tmp_path):
    """The same census from a routed DEF + SPEF session (the fixture of
    issue #3621), with its deliberate ``max_transition`` / ``max_capacitance``
    violator still counted."""
    for name in ("top.def", "top.spef", "request.json"):
        _write(tmp_path / name, (_FIXTURE / name).read_text(encoding="utf-8"))

    report = run_sta(str(tmp_path / "request.json"), pdk_variant="sky130A")

    checks = report["electrical_checks"]
    assert checks["parasitics_source"] == "spef"
    assert checks["max_transition"]["violation_count"] == 1
    assert checks["max_transition"]["limit_census"] == _census(
        "pins", 22, 6, 5, ["d1", "d2", "q1", "q2", "rst_n"], 11
    )
    assert checks["max_capacitance"]["violation_count"] == 1
    assert checks["max_capacitance"]["limit_census"] == _census(
        "pins", 22, 2, 9, ["ff1/D", "ff1/RESET_B", "ff2/D", "ff2/RESET_B", "d1"], 11
    )
    assert checks["min_pulse_width"]["limit_census"] == _census(
        "checks", 4, 4, 0, [], 0
    )
    assert checks["min_period"]["limit_census"] == _census(
        "pins", 2, 0, 2, ["ff1/CLK", "ff2/CLK"], 0
    )


def _strip_limits(liberty_text: str) -> str:
    """The same deck with every ``max_transition`` / ``max_capacitance``
    attribute (the library default included) and every ``min_pulse_width``
    timing group removed: a Liberty that declares no limit of three of the
    four classes anywhere. With only the per-pin attributes gone the library
    default ``default_max_transition`` still limits the three output pins the
    clock does not reach (measured on the real engine)."""
    kept: list[str] = []
    group: list[str] | None = None
    depth = 0
    for line in liberty_text.splitlines(keepends=True):
        stripped = line.strip()
        if group is not None:
            group.append(line)
            depth += line.count("{") - line.count("}")
            if depth == 0:
                if 'timing_type : "min_pulse_width"' not in "".join(group):
                    kept.extend(group)
                group = None
            continue
        if stripped.startswith("timing") and stripped.rstrip().endswith("{"):
            group = [line]
            depth = line.count("{") - line.count("}")
            continue
        if stripped.startswith(
            ("max_transition :", "max_capacitance :", "default_max_transition :")
        ):
            continue
        kept.append(line)
    return "".join(kept)


def test_strip_limits_removes_every_declaration_of_the_three_classes():
    stripped = _strip_limits(
        "library (x) {\n"
        "  default_max_transition : 1.5;\n"
        "  cell (a) {\n"
        "    pin (CLK) {\n"
        "      max_transition : 1.5;\n"
        "      timing () {\n"
        '        timing_type : "min_pulse_width";\n'
        "        rise_constraint (c) { values (1.0); }\n"
        "      }\n"
        "      timing () {\n"
        '        timing_type : "setup_rising";\n'
        "      }\n"
        "    }\n"
        "    pin (Q) {\n"
        "      max_capacitance : 0.2;\n"
        "    }\n"
        "  }\n"
        "}\n"
    )
    assert stripped == (
        "library (x) {\n"
        "  cell (a) {\n"
        "    pin (CLK) {\n"
        "      timing () {\n"
        '        timing_type : "setup_rising";\n'
        "      }\n"
        "    }\n"
        "    pin (Q) {\n"
        "    }\n"
        "  }\n"
        "}\n"
    )


@_LIVE_ONLY
def test_live_engine_limit_census_liberty_without_limits(tmp_path, monkeypatch):
    """The issue's case on the real engine: the sky130 deck with every
    ``max_transition``, ``max_capacitance`` and ``min_pulse_width``
    declaration removed. The three classes still read ``checked`` /
    ``violation_count: 0`` -- and now say the engine compared nothing,
    against the pins it could have."""
    from klayout_tools import post_route_sta

    liberty_path, _, _ = post_route_sta._resolve_liberty(
        "sky130_fd_sc_hd", "tt_025C_1v80", variant="sky130A"
    )
    stripped = tmp_path / "sky130_fd_sc_hd__tt_025C_1v80.lib"
    stripped.write_text(_strip_limits(Path(liberty_path).read_text()))
    real_resolve = post_route_sta._resolve_liberty
    monkeypatch.setattr(
        post_route_sta,
        "_resolve_liberty",
        lambda cell_library, corner, **kwargs: (
            str(stripped),
            *real_resolve(cell_library, corner, **kwargs)[1:],
        ),
    )
    request_path = _census_request(tmp_path, corner="tt_025C_1v80")

    report = run_sta(request_path, pdk_variant="sky130A")

    assert report["status"] == "ok"
    checks = report["electrical_checks"]
    for name in ("max_transition", "max_capacitance"):
        assert (checks[name]["coverage"], checks[name]["violation_count"]) == (
            "checked",
            0,
        )
        assert checks[name]["limit_census"] == {
            **_census("pins", 21, 0, 15, None, 6),
            "unlimited_sample": checks[name]["limit_census"]["unlimited_sample"],
        }
        assert len(checks[name]["limit_census"]["unlimited_sample"]) == 5
    assert checks["min_pulse_width"]["violation_count"] == 0
    assert checks["min_pulse_width"]["limit_census"] == _census(
        "checks",
        6,
        0,
        6,
        [
            "ff1/CLK (low)",
            "ff1/CLK (high)",
            "ff2/CLK (low)",
            "ff2/CLK (high)",
            "lat/GATE (low)",
        ],
        0,
    )
    # The class the stripped deck still leaves alone is unchanged.
    assert checks["min_period"]["limit_census"] == _census(
        "pins", 3, 0, 3, ["ff1/CLK", "ff2/CLK", "lat/GATE"], 0
    )
