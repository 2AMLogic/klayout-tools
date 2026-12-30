"""The limit census of ``klt sta``'s ``electrical_checks`` (issue #11278).

An empty ``report_check_types -violators`` table read as ``coverage:
"checked"``, ``violation_count: 0`` whether every pin was inside its limit
or the Liberty declared no limit of that class anywhere. Each class now also
carries ``limit_census``: how many pins or checks the engine compared, how
many had no limit, and how many it skipped. The census is read from its own
marker block, so a census that cannot run leaves the violator fields alone.
"""

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import post_route_sta as sta
from klayout_tools import post_route_sta_electrical as electrical
from klayout_tools import post_route_sta_limit_census as census
from klayout_tools.post_route_sta import run_sta
from test_post_route_sta import (
    _MULTI_CORNER_METRICS,
    _setup_multi_corner_env,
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


def _census_block(key, summary, *sample, margin=None, ok=True):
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
        if margin is not None:
            slack, pin = margin
            lines.append(f"KLT_LIMIT_MIN_SLACK {slack} {pin}")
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
    return census._limit_report_fields(text, begin, end, unit)["limit_census"]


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
    """Each class applies the engine's own skips: ideal clocks for both
    maximum-limit classes, non-drivers and constants for capacitance alone,
    and clock ends for the two minimum-limit classes, the pulse-width one
    counting each edge as its own check."""
    slew, cap, periods, edges = (
        "\n".join(census._limit_census_lines("b", "e", flag, population))
        for flag, population in (
            ("-max_slew", "slew_pins"),
            ("-max_capacitance", "cap_pins"),
            ("-min_period", "clock_end_pins"),
            ("-min_pulse_width", "clock_end_edges"),
        )
    )
    for text in (slew, cap, periods, edges):
        assert "[::sta::get_ports_or_pins *]" in text
        assert 'error "limit census does not add up' in text
    for text in (slew, cap):
        assert "::sta::is_ideal_clock $klt_pin" in text
        assert "is_register_clock" not in text
    assert "is_driver" in cap and "pin_sim_logic_value" in cap
    assert "is_driver" not in slew and "pin_sim_logic_value" not in slew
    for text in (periods, edges):
        assert "get_property $klt_pin clocks" in text
        assert "out_edge_iterator" in text
        assert "is_ideal_clock" not in text
    assert "foreach klt_edge {low high}" in edges
    assert "(low)" not in periods


@pytest.mark.parametrize("key", _CLASSES)
def test_a_pin_name_holding_the_unsupported_sentinel_is_data(key):
    name = "port_KLT_LIMIT_CENSUS_UNSUPPORTED"
    result = _parse(key, _census_block(key, (1, 0, 1, 0), name))
    assert result["unlimited_sample"] == [name]


@pytest.mark.parametrize("key", ["min_pulse_width", "min_period"])
def test_marker_text_in_a_pin_keeps_the_passing_margin_and_census(key):
    begin, end, unit = _CLASSES[key]
    pin = f"ff{end}/CLK"
    # A pin in an earlier class also contains the upcoming class's begin marker.
    stdout = _session_stdout(
        {
            "max_transition": _census_block(
                "max_transition", (1, 0, 1, 0), f"ff{begin}/Y"
            ),
            key: _census_block(key, (2, 2, 0, 0), margin=(0.80452, pin)),
        }
    )
    check = electrical._electrical_checks_block(stdout, has_spef=False)[key]
    assert (check["coverage"], check["violation_count"]) == ("checked", 0)
    assert check["limit_census"] == _census(unit, 2, 2, 0, [], 0)
    assert (check["min_slack_ns"], check["min_slack_pin"]) == (0.80452, pin)


@pytest.mark.parametrize("key", _CLASSES)
def test_an_oversized_count_is_unknown_not_an_error(key):
    """Past Python's integer-string limit ``int`` raises; the rest of the
    block must survive."""
    huge = "9" * 4301
    stdout = _census_block(key, (huge, huge, 0, 0))
    block = electrical._electrical_checks_block(stdout, has_spef=False)
    assert block[key]["limit_census"] == census._empty_census(_CLASSES[key][2])
    assert block["parasitics_source"] == "none"


# -- captured real-engine output -------------------------------------------- #


def test_captured_def_session_replays_to_the_recorded_census():
    """Real OpenROAD ``26Q3-1510-g6cb3f2b704`` output on the fixture DEF +
    SPEF (sky130_fd_sc_hd ``ff_n40C_1v95``): six clock-buffer/flop pins and
    the ``clk`` port are ideal-clock fanout (11 of 22 pins), capacitance also
    skips the six other pins that drive nothing, the other input ports carry no
    limit, and sky130 declares no ``min_period`` anywhere."""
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
        "pins", 22, 2, 3, ["d1", "d2", "rst_n"], 17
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
                    "min_period": _census_block(
                        "min_period", (2, 2, 0, 0), margin=(0.625, "ff2/CLK")
                    ),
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
    assert (typical_period["min_slack_ns"], typical_period["min_slack_pin"]) == (
        0.625,
        "ff2/CLK",
    )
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
    assert (slow_period["min_slack_ns"], slow_period["min_slack_pin"]) == (None, None)
    assert slow_period["limit_census"] == _census(
        "pins", 2, 0, 2, ["ff1/CLK", "ff2/CLK"], 0
    )
