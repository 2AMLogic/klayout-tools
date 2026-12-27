"""`klt pex --digital-switch-source` refuses a card that provably holds one
value for the whole run (issue #10301): a `PULSE` whose two levels are equal,
a `PWL` whose values are all equal, and either one whose first edge is at or
past the transient stop time. A level or time the check cannot evaluate -- a
`{param}` expression, a parameter name -- is not compared, so such a card
passes on that field. A testbench whose request states no readable stop time
is refused outright (issue #10445), whatever its card: no window, nothing to
hold the first edge against. The card-form checks are in
`tests/test_pex_digital_in_place.py`.
"""

from __future__ import annotations

import re

import pytest

from klayout_tools._spice_voltage_source import static_waveform_reason
from klayout_tools.pex import PexError
from klayout_tools.pex_digital_in_place import (
    DigitalInPlace,
    switching_sources,
    tran_stop_s,
)

_DECL = DigitalInPlace("D", ("Vclk",))
_TRAN = {"analysis": {"kind": "tran", "args": "0.05n 200n"}}
_AC = {"analysis": {"kind": "ac", "args": "dec 10 1 1g"}}
_PULSE = "Vclk A 0 PULSE(0 1.8 2n 0.5n 0.5n 40n 80n)"
_LATE = "Vclk A 0 PULSE(0 1.8 900n 0.5n 0.5n 40n 80n)"
_UNREADABLE = "states no readable transient stop time"
_REQUIREMENT = (
    "requires a scalar `tran` analysis with a readable, finite, positive stop time"
)

#: The two-argument form: no requests, so no stop time is known.
_NO_REQUESTS = object()

#: Requests that state no single readable transient window: another analysis
#: kind, a step sequence, a `commands` / `decks` list, or a `tran` whose stop
#: time -- or one corner's -- is not a plain, finite, positive number.
_UNREADABLE_WINDOWS = [
    None,
    {},
    {"analysis": "tran 0.05n 200n"},
    _AC,
    {"analysis": {"kind": "op", "args": ""}},
    {"analysis": {"kind": "dc", "args": "Vpwr 0 1.8 0.1"}},
    {"analysis": {"kind": "tran", "args": "0.05n"}},
    {"analysis": {"kind": "tran", "args": ["0.05n", "200n"]}},
    {"analysis": {"kind": "tran", "args": "0.05n {stop}"}},
    {"analysis": {"kind": "tran", "args": "0.05n 0"}},
    {"analysis": {"kind": "tran", "args": "0.05n 1e999"}},
    {"analysis_steps": [{"kind": "tran", "args": "0.05n 200n"}]},
    {"commands": ["tran 0.05n 200n"]},
    {"decks": [{"netlist": "tb.spice"}]},
    {**_TRAN, "analysis_overrides": [{"match": {}, "args": "0.05n {stop}"}]},
    {**_TRAN, "analysis_overrides": ["0.05n 1u"]},
    {**_TRAN, "analysis_overrides": {"args": "0.05n 1u"}},
]


def _check(tmp_path, card, request=_TRAN):
    body = tmp_path / "tb.spice"
    body.write_text(card + "\n")
    requests = None if request is _NO_REQUESTS else [request]
    return switching_sources(_DECL, [("tb.json", str(body))], requests)


# --- One level for the whole waveform -------------------------------------- #


@pytest.mark.parametrize(
    ("card", "reason"),
    [
        ("Vclk A 0 PULSE(0 0 2n 0.5n 0.5n 40n 80n)", "PULSE levels are both 0"),
        ("Vclk A 0 PULSE(1.8 1.8 2n 0.5n 0.5n 40n 80n)", "PULSE levels are both 1.8"),
        ("Vclk A 0 PULSE(1.8 1.8V 2n)", "PULSE levels are both 1.8"),
        ("Vclk A 0 PULSE(1800m,1.8,2n)", "PULSE levels are both 1800m"),
        ("Vclk A 0 PULSE({vdd} {VDD} 2n)", "PULSE levels are both {vdd}"),
        ("Vclk A 0 DC 0 PULSE (0 0 2n)", "PULSE levels are both 0"),
        ("Vclk A 0 PULSE(0)", "PULSE names one level"),
        ("Vclk A 0 PWL(0 0 100n 0)", "every PWL value is 0"),
        ("Vclk A 0 PWL(0 1.8 10n 1.8 20n 1800m)", "every PWL value is 1.8"),
        ("Vclk A 0 PWL(0 {lo} 10n {lo})", "every PWL value is {lo}"),
        ("Vclk A 0 PWL(0 0 100n 0) r=0", "every PWL value is 0"),
        ("Vclk A 0 PWL(0 1.8)", "PWL names one point"),
        ("Vclk A 0 PWL(0)", "PWL names no point"),
    ],
)
@pytest.mark.parametrize("request_", [_TRAN, _NO_REQUESTS])
def test_a_card_that_never_changes_level_is_refused(tmp_path, card, reason, request_):
    """Refused with or without a stop time: none is needed to see it."""
    with pytest.raises(PexError, match=re.escape(reason)) as exc:
        _check(tmp_path, card, request_)

    message = str(exc.value)
    assert "--digital-switch-source 'Vclk': testbench 'tb.json'" in message
    assert "never switches" in message
    assert message.endswith(card)


# --- The first edge against the transient stop time ------------------------ #


@pytest.mark.parametrize(
    ("card", "reason"),
    [
        (
            "Vclk A 0 PULSE(0 1.8 900n 0.5n 0.5n 40n 80n)",
            "PULSE delay 900n is at or past the transient stop time (2e-07 s)",
        ),
        (
            "Vclk A 0 PULSE(0 1.8 200n 0.5n 0.5n 40n 80n)",
            "PULSE delay 200n is at or past the transient stop time (2e-07 s)",
        ),
        ("Vclk A 0 PULSE(0 1.8 0.2u)", "PULSE delay 0.2u is at or past"),
        ("Vclk A 0 PULSE({lo} {hi} 1)", "PULSE delay 1 is at or past"),
        (
            "Vclk A 0 PWL(0 0 250n 0 251n 1.8)",
            "PWL holds 0 until 250n, at or past the transient stop time (2e-07 s)",
        ),
        ("Vclk A 0 PWL(200n 0 201n 1.8)", "PWL holds 0 until 200n, at or past"),
        (
            "Vclk A 0 PWL(0 0 50n 0 51n 1.8) td=150n",
            "PWL holds 0 until 50n + td=150n, at or past",
        ),
    ],
)
def test_a_first_edge_at_or_past_the_stop_time_is_refused(tmp_path, card, reason):
    with pytest.raises(PexError, match=re.escape(reason)):
        _check(tmp_path, card)


@pytest.mark.parametrize(
    "card",
    [
        _PULSE,
        "Vclk A 0 PULSE(0 1.8)",
        "Vclk A 0 PULSE(0 1.8 199n 0.5n 0.5n 40n 80n)",
        "Vclk A 0 PWL(0 0 300n 1.8)",  # the ramp leaves 0 at t=0
        "Vclk A 0 PWL(0 0 50n 0 51n 1.8)",
        "Vclk A 0 PWL(0 0 50n 0 51n 1.8) r=0 td=100n",
        "Vclk A 0 PWL(0, 0, 10n, 1.8)",
    ],
)
def test_a_card_whose_first_edge_is_inside_the_run_is_accepted(tmp_path, card):
    assert _check(tmp_path, card)[0]["card"] == card


@pytest.mark.parametrize(
    "card",
    [
        _LATE,
        "Vclk A 0 PWL(0 0 250n 0 251n 1.8)",
    ],
)
def test_without_the_requests_no_stop_time_is_known(tmp_path, card):
    """The two-argument form: the levels are compared, the delay is not."""
    found = _check(tmp_path, card, _NO_REQUESTS)

    assert found[0]["card"] == card and found[0]["tran_stop_s"] is None


# --- A bench has to state a transient window (issue #10445) ---------------- #


@pytest.mark.parametrize("card", [_PULSE, _LATE])
@pytest.mark.parametrize("request_", _UNREADABLE_WINDOWS)
def test_a_bench_without_a_readable_transient_window_is_refused(
    tmp_path, card, request_
):
    """Whatever its card: an `ac`, `dc` or `op` analysis holds a `PULSE` card
    at its initial value, and a request with no single window has nothing to
    hold a first edge against, so the bench cannot be shown to switch."""
    with pytest.raises(PexError) as exc:
        _check(tmp_path, card, request_)

    message = str(exc.value)
    assert message.startswith(f"--digital-in-place: testbench 'tb.json' {_UNREADABLE}")
    assert _REQUIREMENT in message
    assert "separate `klt pex` without the declaration" in message


def test_the_window_is_refused_before_the_cards_are_read(tmp_path):
    with pytest.raises(PexError, match=re.escape(_UNREADABLE)):
        _check(tmp_path, "Vclk A 0 DC 1.8", _AC)


def test_a_suite_with_one_unreadable_bench_is_refused_naming_that_bench(tmp_path):
    bodies = []
    for index in range(3):
        body = tmp_path / f"tb{index}.spice"
        body.write_text(_PULSE + "\n")
        bodies.append((f"tb{index}.json", str(body)))

    for quiet in (1, 0):
        requests = [_TRAN, _TRAN, _TRAN]
        requests[quiet] = _AC
        with pytest.raises(PexError, match=rf"'tb{quiet}\.json' {_UNREADABLE}"):
            switching_sources(_DECL, bodies, requests)


def test_the_longest_readable_override_window_is_the_bound(tmp_path):
    """Readable corner overrides keep the bench eligible, under the longest
    window they declare: the refusal has to hold in every corner."""
    request = {
        **_TRAN,
        "analysis_overrides": [{"match": {"process": ["ss"]}, "args": "0.05n 1u"}],
    }
    late = "Vclk A 0 PULSE(0 1.8 500n 0.5n 0.5n 40n 80n)"

    assert _check(tmp_path, late, request)[0]["tran_stop_s"] == 1e-06
    with pytest.raises(PexError, match="delay 500n is at or past"):
        _check(tmp_path, late)


# --- What the check cannot evaluate is not compared ------------------------ #


@pytest.mark.parametrize(
    "card",
    [
        "Vclk A 0 PULSE(0 {vdd} 2n)",
        "Vclk A 0 PULSE({lo} {hi} 2n)",
        "Vclk A 0 PULSE(lo 'hi*2' 2n)",
        "Vclk A 0 PULSE(0 1.8 {delay})",
        "Vclk A 0 PULSE(0 1.8 tdelay)",
        "Vclk A 0 PWL(0 0 {t1} 0 {t2} 1.8)",
        "Vclk A 0 PWL(0 {lo} 250n {hi})",
        # `{same}` may differ from 0, so the first edge may start at t=0.
        "Vclk A 0 PWL(0 0 50n {same} 300n {same} 301n 1.8)",
        "Vclk A 0 PWL(0 0 50n 0 51n 1.8) td={shift}",
    ],
)
def test_a_value_the_check_cannot_evaluate_is_not_compared(tmp_path, card):
    """The stated rule: only a provably static card is refused. An
    expression or a parameter name is never evaluated, so a card passes on
    the field that carries one (two identical level expressions aside)."""
    assert _check(tmp_path, card)[0]["card"] == card


# --- The stop time itself --------------------------------------------------- #


def test_the_stop_time_is_the_longest_window_the_request_declares():
    overrides = [
        {"match": {"process": ["ss"]}, "args": "0.05n 1u"},
        {"match": {"process": ["ff"]}, "args": "0.05n 100n"},
    ]

    assert tran_stop_s(_TRAN) == 2e-07
    assert tran_stop_s({"analysis": {"kind": "TRAN", "args": "1n 200n 0 uic"}}) == 2e-07
    assert tran_stop_s({**_TRAN, "analysis_overrides": overrides}) == 1e-06
    assert tran_stop_s({**_TRAN, "analysis_overrides": []}) == 2e-07


@pytest.mark.parametrize(
    ("base", "override", "stop"),
    [
        ("0.05n,200n", None, 2e-07),
        ("0.05n,200n,0,0.1n", None, 2e-07),
        ("0.05n 200n", "0.05n,1u", 1e-06),
        ("0.05n,200n", "0.05n,180n", 2e-07),
    ],
)
def test_a_comma_separates_the_arguments_of_a_window(tmp_path, base, override, stop):
    """``ngspice`` reads ``tran 0.05n,200n`` as ``tran 0.05n 200n``, so the
    bench states a stop time and its first edge is held to it."""
    request = {"analysis": {"kind": "tran", "args": base}}
    if override is not None:
        request["analysis_overrides"] = [{"match": {}, "args": override}]

    assert tran_stop_s(request) == stop
    assert _check(tmp_path, _PULSE, request)[0]["tran_stop_s"] == stop
    with pytest.raises(PexError, match="delay 2u is at or past"):
        _check(tmp_path, "Vclk A 0 PULSE(0 1.8 2u)", request)


@pytest.mark.parametrize("request_", _UNREADABLE_WINDOWS)
def test_a_request_without_a_readable_transient_window_states_no_stop(request_):
    assert tran_stop_s(request_) is None


def test_each_card_carries_the_stop_time_of_its_own_request(tmp_path):
    longer = {**_TRAN, "analysis_overrides": [{"match": {}, "args": "0.05n 1u"}]}
    bodies = []
    for index in range(2):
        body = tmp_path / f"tb{index}.spice"
        body.write_text(_PULSE + "\n")
        bodies.append((f"tb{index}.json", str(body)))

    found = switching_sources(_DECL, bodies, [_TRAN, longer])

    assert [(e["testbench"], e["tran_stop_s"]) for e in found] == [
        (0, 2e-07),
        (1, 1e-06),
    ]
    assert {tuple(entry) for entry in found} == {
        ("testbench", "source", "card", "tran_stop_s")
    }


# --- The shared reader, as `klt signoff` calls it --------------------------- #


def test_reason_is_none_for_a_card_that_switches_and_for_one_it_cannot_read():
    assert static_waveform_reason(_PULSE, "Vclk", 2e-07) is None
    assert static_waveform_reason(_PULSE, "Vclk") is None
    # Not a switching card at all: `is_switching_source_card` owns that refusal.
    assert static_waveform_reason("Vclk A 0 DC 1.8", "Vclk", 2e-07) is None


def test_the_stop_time_comparison_tolerates_float_spelling():
    """`0.2u` and `200n` are one instant, whatever the float product says."""
    for delay in ("200n", "0.2u", "2e-7", "200000p"):
        card = f"Vclk A 0 PULSE(0 1.8 {delay})"
        assert static_waveform_reason(card, "Vclk", 2e-07) is not None
    assert static_waveform_reason("Vclk A 0 PULSE(0 1.8 199.9n)", "Vclk", 2e-07) is None
