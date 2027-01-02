"""The VCD and SAIF readers behind ``klt sta``'s
``constraints.power_activity_file`` (issue #12032): per-bit toggle rate and
duty below one DUT scope, signal naming, the clock period, and the files they
reject. FST input is tested in ``test_sta_activity_fst.py``."""

from __future__ import annotations

import pytest

from klayout_tools._sta_activity_common import ActivityFileError, FileActivity
from klayout_tools._sta_activity_file import read_activity_file

_HEADER = """$date today $end
$timescale 1 ns $end
$scope module tb $end
$scope module dut $end
"""
_END_HEADER = """$upscope $end
$upscope $end
$enddefinitions $end
"""


def _vcd(variables: str, changes: str, header: str = _HEADER) -> str:
    return header + variables + _END_HEADER + changes


def _read(tmp_path, text: str, scope: str = "tb/dut", clock: str = "clk"):
    path = tmp_path / "activity"
    path.write_text(text, encoding="utf-8")
    return read_activity_file(str(path), scope, clock)[0]


#: A 10 ns clock over 40 ns and ``n1`` high from 10 to 30 ns.
_BASIC = _vcd(
    "$var wire 1 ! clk $end\n$var wire 1 # n1 $end\n",
    "#0\n$dumpvars\n0!\n0#\n$end\n#5\n1!\n#10\n0!\n1#\n#15\n1!\n#20\n0!\n"
    "#25\n1!\n#30\n0!\n0#\n#35\n1!\n#40\n0!\n",
)


def test_vcd_rate_duty_and_clock_period(tmp_path):
    activity = _read(tmp_path, _BASIC)
    assert activity.format == "vcd"
    assert activity.duration_ns == 40
    assert activity.signals == {"clk": (8 / 40, 0.5), "n1": (2 / 40, 0.5)}
    assert activity.clock_period_ns == 10
    assert activity.clock_matches(10) is True
    assert activity.clock_matches(10.005) is True
    assert activity.clock_matches(12) is False


def test_vcd_timescale_scales_time(tmp_path):
    activity = _read(tmp_path, _BASIC.replace("1 ns", "100ps"))
    assert activity.duration_ns == pytest.approx(4)
    assert activity.clock_period_ns == pytest.approx(1)
    assert activity.signals["n1"][0] == pytest.approx(2 / 4)


def test_vcd_clock_period_is_the_median_edge_interval(tmp_path):
    """A stopped clock stretches one interval; the period is still 10."""
    changes = "#0\n0!\n#5\n1!\n#10\n0!\n#15\n1!\n#20\n0!\n#25\n1!\n#30\n0!\n"
    changes += "#525\n1!\n#530\n0!\n"
    activity = _read(tmp_path, _vcd("$var wire 1 ! clk $end\n", changes))
    assert activity.clock_period_ns == 10


@pytest.mark.parametrize("clock", ["virtual", "n1"])
def test_vcd_without_two_clock_edges_has_no_period(tmp_path, clock):
    activity = _read(tmp_path, _BASIC, clock=clock)
    assert activity.clock_period_ns is None
    assert activity.clock_matches(10) is None


def test_vcd_names_bus_bits_escapes_instances_and_aliases(tmp_path):
    variables = (
        "$var wire 2 a d [1:0] $end\n"
        "$var wire 2 b up [0:1] $end\n"
        "$var wire 2 c flat $end\n"
        "$var wire 1 d one [3] $end\n"
        "$var wire 1 e zero [0:0] $end\n"
        "$var wire 2 f glued[7:6] $end\n"
        "$var wire 1 g \\esc.net $end\n"
        "$var wire 1 h x $end\n$var wire 1 h alias $end\n"
        "$scope module \\r[0] $end\n$var wire 1 a2 Q $end\n$upscope $end\n"
    )
    changes = "#0\nb10 a\nb10 b\nb10 c\n1d\n1e\nb10 f\n1g\n1h\n1a2\n#10\n"
    signals = _read(tmp_path, _vcd(variables, changes)).signals
    high = {name for name, (_, duty) in signals.items() if duty == 1}
    low = {name for name, (_, duty) in signals.items() if duty == 0}
    assert high == {
        "d[1]",
        "up[0]",
        "flat[1]",
        "one[3]",
        "zero[0]",
        "glued[7]",
        "esc.net",
        "x",
        "alias",
        "r[0]/Q",
    }
    assert low == {"d[0]", "up[1]", "flat[0]", "glued[6]"}


@pytest.mark.parametrize(
    ("digits", "duties"),
    [("1", [0, 0, 0, 1]), ("x1", [None, None, None, 1]), ("z", [None] * 4)],
)
def test_vcd_vector_values_are_left_extended(tmp_path, digits, duties):
    variables = "$var wire 4 ! v [3:0] $end\n$var wire 1 # k $end\n"
    text = _vcd(variables, f"#0\nb{digits} !\n1#\n#10\n")
    signals = _read(tmp_path, text).signals
    got = [
        signals[f"v[{i}]"][1] if f"v[{i}]" in signals else None for i in (3, 2, 1, 0)
    ]
    assert got == duties


def test_vcd_vector_identifier_can_look_like_a_timestamp(tmp_path):
    variables = "$var wire 2 #10 a [1:0] $end\n"
    changes = "#0\nb01 #10\n#10\nb10 #10\n#20\n"
    assert _read(tmp_path, _vcd(variables, changes)).signals == {
        "a[0]": (1 / 20, 0.5),
        "a[1]": (1 / 20, 0.5),
    }


def test_vcd_unknown_values_are_not_toggles_or_high_time(tmp_path):
    variables = "$var wire 1 ! a $end\n$var wire 1 # never $end\n"
    changes = "#0\nx!\nx#\n#10\n1!\n#20\nx!\n#30\n1!\n#40\n0!\n#50\n"
    activity = _read(tmp_path, _vcd(variables, changes))
    # 1 -> x -> 1 is no toggle; a signal that was never 0/1 is not listed.
    assert activity.signals == {"a": (1 / 50, 0.4)}


def test_vcd_dumpoff_window_is_not_counted(tmp_path):
    changes = "#0\n1!\n#10\n$dumpoff\nx!\n$end\n#90\n$dumpon\n0!\n$end\n#95\n1!\n#100\n"
    activity = _read(tmp_path, _vcd("$var wire 1 ! a $end\n", changes))
    assert activity.duration_ns == 20
    assert activity.signals == {"a": (1 / 20, 0.75)}


@pytest.mark.parametrize("with_parameter", [False, True])
@pytest.mark.parametrize("start", [0, 100])
def test_vcd_window_starts_at_dumpvars(tmp_path, with_parameter, start):
    variables = "$var reg 1 ! a $end\n"
    changes = ""
    if with_parameter:
        # Icarus writes a parameter-only snapshot before the first timestamp.
        variables += "$var parameter 32 p N $end\n"
        changes = "$dumpall\nb10 p\n$end\n"
    if start:
        changes += f"#{start}\n"
    changes += f"$dumpvars\n1!\n$end\n#{start + 10}\n0!\n#{start + 20}\n"
    activity = _read(tmp_path, _vcd(variables, changes))
    assert activity.duration_ns == 20
    assert activity.signals == {"a": (1 / 20, 0.5)}


def test_vcd_skips_non_logic_variables_comments_and_outside_scopes(tmp_path):
    header = _HEADER.replace(
        "$scope module dut $end\n",
        "$var wire 2 o outside [1:0] $end\n$scope module dut $end\n",
    )
    variables = (
        "$var real 64 r level $end\n$var string 1 s mode $end\n$var wire 1 ! a $end\n"
    )
    changes = (
        "$comment free text $end\n1!\nb10 o\nr1.5 r\nsidle s\n#10\n$dumpall\n$end\n"
    )
    activity = _read(tmp_path, _vcd(variables, changes, header))
    assert activity.signals == {"a": (0.0, 1.0)}


@pytest.mark.parametrize(
    ("text", "match"),
    [
        (_BASIC.replace("$timescale 1 ns $end\n", ""), "no '\\$timescale'"),
        (_BASIC.replace("1 ns", "3 parsec"), "unsupported timescale"),
        (_BASIC.split("$enddefinitions")[0], "no '\\$enddefinitions'"),
        ("$date today", "unterminated"),
        ("$date x $end\nhello\n", "unexpected 'hello' in the VCD header"),
        (_BASIC.replace("$scope module dut $end", "$scope $end"), "without a name"),
        ("$upscope $end\n", "without an open"),
        (_BASIC.replace("wire 1 ! clk", "wire ! clk"), "malformed '\\$var"),
        (
            _BASIC.replace("1 # n1 $end\n", "1 # n1 $end\n$var wire 2 # m $end\n"),
            "two widths",
        ),
        (_BASIC + "#1\n", "bad or decreasing timestamp '#1'"),
        (_BASIC + "#abc\n", "bad or decreasing timestamp"),
        (_BASIC + "b0101\n", "without an identifier"),
        (_BASIC + "b0\n#50\n", "undeclared identifier '#50'"),
        (_BASIC + "0missing\n", "undeclared identifier 'missing'"),
        (_BASIC + "b0101 #\n", "bad vector value"),
        (_BASIC + "q#\n", "unexpected 'q#' among value changes"),
        (_vcd("$var wire 1 ! a $end\n", "#0\n1!\n"), "no simulated time"),
        (_vcd("$var wire 1 ! a $end\n", "#0\nx!\n#5\n"), "ever has a 0 or 1 value"),
        ("hello\n", "not a VCD, SAIF or FST file"),
        ("\n\n", "not a VCD, SAIF or FST file"),
    ],
)
def test_vcd_rejects(tmp_path, text, match):
    with pytest.raises(ActivityFileError, match=match):
        _read(tmp_path, text)


def test_missing_scope_lists_the_file_s_scopes(tmp_path):
    with pytest.raises(ActivityFileError, match=r"'tb/cpu' is not in the file") as exc:
        _read(tmp_path, _BASIC, scope="tb/cpu")
    assert "(scopes: tb, tb/dut)" in str(exc.value)
    many = "".join(f"$scope module s{i} $end\n$upscope $end\n" for i in range(12))
    with pytest.raises(ActivityFileError, match=r"\.\.\. \(14 in all\)"):
        _read(tmp_path, _vcd(many, "#0\n#1\n"), scope="nope")


def test_binary_file_is_rejected(tmp_path):
    path = tmp_path / "activity.fst"
    path.write_bytes(b"\xff\xfe\x00\x01binary")
    with pytest.raises(ActivityFileError, match="not a VCD or SAIF text file, nor"):
        read_activity_file(str(path), "tb", "clk")


#: An escaped wire ``\u/Y`` (high throughout) and instance ``u``'s toggling
#: ``Y`` both flatten to ``u/Y``.
_WIRE = "$var wire 1 ! \\u/Y $end\n"
_PIN = "$scope module u $end\n$var wire 1 # Y $end\n$upscope $end\n"
_TOGGLES = "#0\n1!\n0#\n#5\n1#\n#10\n0#\n#20\n"


@pytest.mark.parametrize("variables", [_WIRE + _PIN, _PIN + _WIRE])
@pytest.mark.parametrize("changes", [_TOGGLES, _TOGGLES.replace("1!", "x!")])
def test_vcd_rejects_two_signals_that_flatten_to_one_name(tmp_path, variables, changes):
    """Also when the escaped wire is never 0/1: it must not take ``u.Y``'s."""
    text = _vcd(variables + "$var wire 1 k k $end\n", changes + "1k\n")
    with pytest.raises(ActivityFileError, match="'u/Y' names two signals"):
        _read(tmp_path, text)


@pytest.mark.parametrize(
    ("variables", "idents"),
    [
        # One identifier, or two that record the same changes.
        ("$var wire 1 # \\u/Y $end\n" + _PIN, "#"),
        ("$var wire 1 ! \\u/Y $end\n" + _PIN.replace("# Y", "! Y"), "!"),
        (_WIRE + _PIN, "!#"),
        (_PIN + _PIN, "#"),
    ],
)
def test_vcd_keeps_aliases_that_agree(tmp_path, variables, idents):
    changes = "#0\n" + "".join(f"0{i}\n" for i in idents)
    changes += "#10\n" + "".join(f"1{i}\n" for i in idents) + "#20\n"
    assert _read(tmp_path, _vcd(variables, changes)).signals == {"u/Y": (1 / 20, 0.5)}


@pytest.mark.parametrize("command", ["$dumpvars", "$dumpall", "$dumpon", "$dumpoff"])
def test_vcd_rejects_a_file_that_ends_inside_a_dump_block(tmp_path, command):
    with pytest.raises(ActivityFileError, match=rf"unterminated '\{command}' block"):
        _read(tmp_path, _BASIC + f"{command}\n1#\n")


# -- SAIF --------------------------------------------------------------------#


def _entry(name: str, t1: float, tc: int, t0: float | None = None) -> str:
    t0 = 40 - t1 if t0 is None else t0
    return f"({name} (T0 {t0}) (T1 {t1}) (TX 0) (TC {tc}) (IG 0))"


def _saif(body: str, header: str = "(TIMESCALE 1 ns) (DURATION 40)") -> str:
    return f'// comment\n(SAIFILE (SAIFVERSION "2.0") (DIVIDER / )\n{header}\n{body})\n'


#: SAIF escapes the brackets of a bus bit.
_SAIF_BUS_BIT = "d\\[0\\]"
_SAIF_BODY = (
    "(INSTANCE tb (INSTANCE dut\n"
    f"  (PORT {_entry('clk', 20, 8)} {_entry(_SAIF_BUS_BIT, 10, 1)})\n"
    f"  (NET {_entry('n1', 20, 2)} {_entry('dead', 0, 0, t0=0)})\n"
    f'  (INSTANCE "sky130_inv" u1 (PORT {_entry("Y", 30, 4)}))\n'
    f"))\n(INSTANCE other (NET {_entry('n9', 1, 1)}))\n"
)


def test_saif_rate_duty_and_names(tmp_path):
    activity = _read(tmp_path, _saif(_SAIF_BODY))
    assert activity == FileActivity(
        format="saif",
        duration_ns=40,
        signals={
            "clk": (0.2, 0.5),
            "d[0]": (0.025, 0.25),
            "n1": (0.05, 0.5),
            "u1/Y": (0.1, 0.75),
        },
        clock_period_ns=10,
        clock_toggles=8,
    )


@pytest.mark.parametrize(
    ("period", "matches"), [(10, True), (9, True), (20, False), (5, False)]
)
def test_saif_clock_match_allows_one_boundary_toggle(tmp_path, period, matches):
    assert _read(tmp_path, _saif(_SAIF_BODY)).clock_matches(period) is matches


def test_saif_without_a_clock_entry_has_no_period(tmp_path):
    activity = _read(tmp_path, _saif(_SAIF_BODY), clock="virtual")
    assert activity.clock_period_ns is None
    assert activity.clock_matches(10) is None


def test_saif_instance_path_splits_on_the_divider(tmp_path):
    body = f"(INSTANCE tb.dut (NET {_entry('n1', 20, 2)}))"
    text = _saif(body).replace("(DIVIDER / )", "(DIVIDER . )")
    assert list(_read(tmp_path, text).signals) == ["n1"]


@pytest.mark.parametrize(
    ("text", "match"),
    [
        ("(SAIFILE (DURATION 1)", "unbalanced parentheses"),
        ('(SAIFILE "open)', "unbalanced parentheses"),
        ("(SAIFILE))", "unbalanced '\\)'"),
        ("(OTHER)", "not a SAIF file"),
        (_saif(_SAIF_BODY, "(TIMESCALE 1 ns)"), "DURATION is not a non-negative"),
        (_saif(_SAIF_BODY, "(DURATION 40)"), "unsupported timescale"),
        (_saif(_SAIF_BODY, "(TIMESCALE 1 ns) (DURATION 0)"), "no simulated time"),
        (_saif("(INSTANCE (NET))"), "without a name"),
        (_saif("(INSTANCE tb (INSTANCE dut (NET loose)))"), "malformed NET/PORT"),
        (
            _saif("(INSTANCE tb (INSTANCE dut (NET (a (T1 1)))))"),
            "has no 'T1' and 'TC'",
        ),
        (
            _saif(f"(INSTANCE tb (INSTANCE dut (NET {_entry('a', 99, 1, t0=0)})))"),
            r"T0\+T1\+TX exceeds DURATION",
        ),
        (
            _saif("(INSTANCE tb (INSTANCE dut (NET (a (T1 x) (TC 1)))))"),
            "T1 is not a non-negative number",
        ),
        (_saif("(INSTANCE tb)"), "'tb/dut' is not in the file"),
        (_saif("(INSTANCE tb (INSTANCE dut))"), "ever has a 0 or 1 value"),
    ],
)
def test_saif_rejects(tmp_path, text, match):
    with pytest.raises(ActivityFileError, match=match):
        _read(tmp_path, text)


@pytest.mark.parametrize("states", ["(T0 40) (T1 40)", "(T0 20) (T1 10) (TX 11)"])
def test_saif_rejects_state_times_longer_than_the_duration(tmp_path, states):
    body = f"(INSTANCE tb (INSTANCE dut (NET (n {states} (TC 1)))))"
    with pytest.raises(ActivityFileError, match="entry 'n': .* exceeds DURATION"):
        _read(tmp_path, _saif(body))


@pytest.mark.parametrize("low_time", ["", "(T0 0)"])
@pytest.mark.parametrize(
    ("duration", "other_states"),
    [(40, "(TX 40)"), (40, "(TX 20) (TZ 10) (TB 10)"), (0.8, "(TX 0.7) (TZ 0.1)")],
)
def test_saif_with_only_unknown_time_has_no_activity(
    tmp_path, low_time, duration, other_states
):
    entry = f"(n {low_time} (T1 0) {other_states} (TC 0))"
    body = f"(INSTANCE tb (INSTANCE dut (NET {entry})))"
    with pytest.raises(ActivityFileError, match="ever has a 0 or 1 value"):
        _read(tmp_path, _saif(body, f"(TIMESCALE 1 ns) (DURATION {duration})"))


def test_saif_infers_low_time_from_unaccounted_duration(tmp_path):
    body = "(INSTANCE tb (INSTANCE dut (NET (n (T1 0) (TX 20) (TZ 10) (TB 5) (TC 0)))))"
    assert _read(tmp_path, _saif(body)).signals == {"n": (0.0, 0.0)}


@pytest.mark.parametrize("wire_first", [True, False])
@pytest.mark.parametrize("wire_t1", [40, 0])
def test_saif_rejects_two_signals_that_flatten_to_one_name(
    tmp_path, wire_first, wire_t1
):
    wire = f"(NET {_entry('u' + chr(92) + '/Y', wire_t1, 0)})"
    pin = f"(INSTANCE u (PORT {_entry('Y', 20, 4)}))"
    inner = f"{wire} {pin}" if wire_first else f"{pin} {wire}"
    with pytest.raises(ActivityFileError, match="'u/Y' names two signals"):
        _read(tmp_path, _saif(f"(INSTANCE tb (INSTANCE dut {inner}))"))


def test_saif_keeps_a_signal_listed_as_both_net_and_port(tmp_path):
    entry = _entry("n1", 20, 2)
    body = f"(INSTANCE tb (INSTANCE dut (NET {entry}) (PORT {entry})))"
    assert _read(tmp_path, _saif(body)).signals == {"n1": (0.05, 0.5)}
