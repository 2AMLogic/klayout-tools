"""``sdc_check`` against an SDC ``-reference_pin`` (issue #11037).

The drift reader (:mod:`klayout_tools._sta_sdc_reader`) reads an I/O-delay
command's ``-reference_pin`` as a bare name, ``[get_pins X]`` or
``[get_ports X]``, and the comparison (:mod:`klayout_tools._sta_sdc_check`)
holds it against the request entry's ``reference_pin`` the way it holds
``-clock``: a disagreement is a mismatch, never a false ``match``. A line
whose ``-reference_pin`` it cannot read is named under ``not_compared`` and
reads ``drift``.
"""

from __future__ import annotations

import pytest

from klayout_tools._sta_sdc_check import parse_sdc, sdc_drift_block

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_ENTRY = {"min_ns": 0.5, "max_ns": 0.5, "reference_pin": "ff1/CLK"}


_SDC_CLOCKS = [{"port": "clk", "period_ns": 2.0}]


def _drift(tmp_path, sdc, **kw):
    path = tmp_path / "c.sdc"
    path.write_text(sdc, encoding="utf-8")
    args = dict(
        request_dir=str(tmp_path),
        clocks=_SDC_CLOCKS,
        clock_port="clk",
        input_delay_ns=None,
        output_delay_ns=None,
        input_delays={"d0": dict(_ENTRY)},
        output_delays=None,
        clock_uncertainty=None,
        reference_objects={"ff1/CLK": "pin", "clk": "port"},
    )
    args.update(kw)
    return sdc_drift_block(str(path), **args)


_BASE_SDC = "create_clock -name clk -period 2.0 [get_ports clk]\n"
_PIN_LINES = (
    "set_input_delay -min 0.5 -clock clk -reference_pin %s [get_ports d0]\n"
    "set_input_delay -max 0.5 -clock clk -reference_pin %s [get_ports d0]\n"
)


@pytest.mark.parametrize(
    ("form", "pin"),
    [
        ("ff1/CLK", "ff1/CLK"),
        ("[get_pins ff1/CLK]", "ff1/CLK"),
        ("clk", "clk"),
        ("[get_ports clk]", "clk"),
    ],
)
def test_sdc_reference_pin_agreeing_with_the_entry_is_match(tmp_path, form, pin):
    out = _drift(
        tmp_path,
        _BASE_SDC + _PIN_LINES % (form, form),
        input_delays={"d0": {**_ENTRY, "reference_pin": pin}},
    )
    assert (out["status"], out["mismatches"], "not_compared" in out) == (
        "match",
        [],
        False,
    )


def test_reader_keeps_the_reference_pin_name():
    for form in ("ff1/CLK", "[get_pins ff1/CLK]"):
        line = f"set_output_delay 0.4 -clock clk -reference_pin {form} [get_ports q0]"
        (command,) = parse_sdc(line)[0]
        assert command["reference_pin"] == "ff1/CLK"
        (plain,) = parse_sdc("set_output_delay 0.4 -clock clk [get_ports q0]")[0]
        assert "reference_pin" not in plain


@pytest.mark.parametrize(
    ("sdc_ref", "request_entry", "sdc_side", "request_side"),
    [
        ("ff2/CLK", _ENTRY, "ff2/CLK", "ff1/CLK"),  # both name a pin, different
        ("ff1/CLK", {"min_ns": 0.5, "max_ns": 0.5}, "ff1/CLK", None),  # SDC only
        (None, _ENTRY, None, "ff1/CLK"),  # request only
    ],
    ids=["different", "sdc-only", "request-only"],
)
def test_sdc_reference_pin_disagreement_is_drift(
    tmp_path, sdc_ref, request_entry, sdc_side, request_side
):
    lines = (
        _PIN_LINES % (sdc_ref, sdc_ref)
        if sdc_ref
        else "set_input_delay 0.5 -clock clk [get_ports d0]\n"
    )
    out = _drift(tmp_path, _BASE_SDC + lines, input_delays={"d0": request_entry})
    assert out["status"] == "drift"
    assert out["mismatches"]
    for mismatch in out["mismatches"]:
        assert mismatch["command"] == "set_input_delay"
        assert (mismatch["sdc_reference_pin"], mismatch["request_reference_pin"]) == (
            sdc_side,
            request_side,
        )
        assert (mismatch["sdc_value"], mismatch["request_value"]) == (0.5, 0.5)


def test_a_scalar_request_drifts_against_a_reference_pin_on_all_inputs(tmp_path):
    out = _drift(
        tmp_path,
        _BASE_SDC + "set_input_delay 0.5 -clock clk "
        "-reference_pin [get_pins ff1/CLK] [all_inputs]\n",
        input_delays=None,
        input_delay_ns=0.5,
    )
    assert out["status"] == "drift"
    # One mismatch per bound the line sets, each against every port.
    assert [
        (m["bound"], m["subject"], m["sdc_reference_pin"]) for m in out["mismatches"]
    ] == [
        ("min", "*", "ff1/CLK"),
        ("max", "*", "ff1/CLK"),
    ]


@pytest.mark.parametrize(
    "line",
    [
        "set_input_delay 0.5 -clock clk -reference_pin $ref [get_ports d0]",
        "set_input_delay 0.5 -clock clk -reference_pin [get_pins a b] [get_ports d0]",
        "set_input_delay 0.5 -clock clk -reference_pin {ff1/CLK} [get_ports d0]",
        "set_output_delay 0.5 -clock clk -reference_pin",
        # A getter of the other object type resolves to nothing in OpenSTA.
        "set_input_delay 0.5 -clock clk -reference_pin [get_ports ff1/CLK] "
        "[get_ports d0]",
        "set_input_delay 0.5 -clock clk -reference_pin [get_pins clk] [get_ports d0]",
    ],
)
def test_an_unreadable_reference_pin_is_not_compared_never_match(tmp_path, line):
    """Neither compared nor waved through: the line is named under
    ``not_compared`` and the status reads ``drift``."""
    out = _drift(tmp_path, _BASE_SDC + line + "\n")
    reason = "-reference_pin form not understood (not compared)"
    assert out["status"] == "drift"
    assert out["not_compared"] == [
        {"command": line.split()[0], "line": 2, "reason": reason}
    ]
    assert out["unchecked"][0]["reason"] == reason
    assert out["unchecked_supported_count"] == 1


@pytest.mark.parametrize(
    "line",
    [
        # No literal -reference_pin on the unread line.
        "set_input_delay 0.5 -clock [get_clocks clk] [get_ports d0]",
        "set_input_delay 0.5 -clock clk -reference_pin [get_ports ff1/CLK] "
        "[get_ports d0]",
    ],
)
def test_a_reference_pin_no_readable_line_establishes_is_drift(tmp_path, line):
    """An unread line may supply the values, but nothing compared the pin."""
    out = _drift(tmp_path, _BASE_SDC + line + "\n")
    assert out["status"] == "drift"
    assert [
        (m["subject"], m["bound"], m["sdc_value"], m["request_reference_pin"])
        for m in out["mismatches"]
    ] == [("d0", "min", None, "ff1/CLK"), ("d0", "max", None, "ff1/CLK")]


def test_unreadable_reference_pin_keeps_missing_secondary_clock_uncertainty(tmp_path):
    aux = {"port": "aux", "period_ns": 4.0}
    out = _drift(
        tmp_path,
        _BASE_SDC + "create_clock -period 4 [get_ports aux]\n"
        "set_clock_uncertainty -setup 0.1 [get_clocks clk]\n"
        "set_input_delay 0.5 -clock aux -reference_pin $ref [get_ports d0]\n",
        clocks=[*_SDC_CLOCKS, aux],
        clock_extras={"clocks": [aux]},
        input_delays={"d0": {**_ENTRY, "clock": "aux"}},
        clock_uncertainty={"setup_ns": 0.1},
    )
    assert out["status"] == "drift"
    (unread,) = out["not_compared"]
    assert (unread["command"], unread["line"]) == ("set_input_delay", 4)
    # The entry's two referenced bounds, then the uncertainty no line covers.
    assert [m.get("request_reference_pin") for m in out["mismatches"][:2]] == [
        "ff1/CLK",
        "ff1/CLK",
    ]
    assert out["mismatches"][2:] == [
        {
            "command": "set_clock_uncertainty",
            "subject": "aux",
            "bound": "setup",
            "sdc_value": None,
            "request_value": 0.1,
        }
    ]


@pytest.mark.parametrize(
    "line",
    [
        "set_input_delay 0.5 -clock clk -add_delay [get_ports d0]",
        "set_input_delay 0.5 -clock [get_clocks clk] [get_ports d0]",
        "set_clock_uncertainty 0.1 [get_pins u/A]",
        "create_clock -period 2 [get_pins u/A]",
        "set_input_delay 1 -clock clk [get_pins u/A]",
    ],
)
def test_other_unread_forms_keep_their_reason_and_no_not_compared(tmp_path, line):
    out = _drift(tmp_path, _BASE_SDC + line + "\n")
    assert out["unchecked"][0]["reason"] == "unsupported option or argument form"
    assert "not_compared" not in out


def test_derived_entry_and_unreadable_reference_pin_are_both_not_compared(tmp_path):
    """The two reasons an entry goes uncompared (issues #10952, #11037) share
    the ``not_compared`` list; neither replaces the other."""
    line = "set_output_delay 0.5 -clock clk -reference_pin $pin [get_ports q0]\n"
    out = _drift(
        tmp_path,
        _BASE_SDC + line,
        input_delays={"d0": {"after_port": "q0", "delay_ns": 0.25}},
        output_delays={"q0": dict(_ENTRY)},
    )
    assert out["status"] == "drift"
    assert [entry["command"] for entry in out["not_compared"]] == [
        "set_input_delay",
        "set_output_delay",
    ]


@pytest.mark.parametrize(
    ("kinds", "getter", "compared"),
    [
        ({"fwd/test": "port"}, "get_ports", True),
        ({"fwd/test": "port"}, "get_pins", False),
        ({"fwd/test": "pin"}, "get_pins", True),
        ({"fwd/test": "pin"}, "get_ports", False),
        # Identity not established: neither getter may read as a match.
        (None, "get_ports", False),
        (None, "get_pins", False),
    ],
)
def test_a_getter_is_held_to_the_resolved_object_kind(
    tmp_path, kinds, getter, compared
):
    form = f"[{getter} fwd/test]"
    out = _drift(
        tmp_path,
        _BASE_SDC + _PIN_LINES % (form, form),
        input_delays={"d0": {**_ENTRY, "reference_pin": "fwd/test"}},
        reference_objects=kinds,
    )
    assert out["status"] == ("match" if compared else "drift")
    assert [row["line"] for row in out.get("not_compared", [])] == (
        [] if compared else [2, 3]
    )


@pytest.mark.parametrize("getter", ["get_ports", "get_pins"])
def test_a_getter_naming_another_object_is_a_mismatch(tmp_path, getter):
    form = f"[{getter} ff2/CLK]"
    out = _drift(tmp_path, _BASE_SDC + _PIN_LINES % (form, form))
    assert out["status"] == "drift"
    assert {row.get("sdc_reference_pin") for row in out["mismatches"]} >= {"ff2/CLK"}


@pytest.mark.parametrize(
    ("flag", "status"), [("-reference_pin ff1/CLK ", "match"), ("", "drift")]
)
def test_per_corner_bound_is_still_held_to_the_reference_pin(tmp_path, flag, status):
    """Issue #11280 with #11037: a value equal to one corner's bound matches
    only on the entry's reference pin."""
    line = f"set_input_delay -max 0.9 -clock clk {flag}[get_ports d0]\n"
    entry = {"max_ns": {"tt": 0.5, "ss": 0.9}, "reference_pin": "ff1/CLK"}
    out = _drift(tmp_path, _BASE_SDC + line, input_delays={"d0": entry})
    assert out["status"] == status
    if status == "drift":
        assert out["mismatches"][0]["sdc_reference_pin"] is None
        assert out["mismatches"][0]["request_reference_pin"] == "ff1/CLK"
