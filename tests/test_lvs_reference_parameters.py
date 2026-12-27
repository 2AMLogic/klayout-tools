"""``klt lvs`` discloses a reference parameter the conversion dropped (#10538).

With ``reference.form: "subckt-call"`` a device card's geometry (and a
multiplier the conversion can expand) reaches the compare; every other
instance parameter is dropped. Before this issue nothing in the report named
such a parameter or its card, so a ``match`` could bind a layout to a
reference the simulator reads as a different device -- ``par=2`` on a gf180mcu
MIM capacitor, ``s=2`` on a poly resistor.

The report now lists, per device class, the parameters the conversion read
and the ones it dropped (``reference_parameter_coverage``), and adds one
``reference.parameter_dropped`` entry per class that dropped any: a warning by
default, an error that forces ``status: "mismatch"`` under
``options.strict_reference_parameters``.

The layout side is a pre-extracted plain-element netlist, so no PDK install
is needed. The controls -- a mapped dimension, a multiplier, and the resistor
multiplier the conversion refuses -- stay beside the dropped cases: they are
what tells a parameter the converter uses from one it drops.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import lvs_tmp_repo
from klayout_tools.cli import main
from klayout_tools.lvs import LvsError, run_lvs
from klayout_tools.lvs_reference_parameters import (
    CATEGORY_REFERENCE_PARAMETER_DROPPED,
    INSTANCE_LIMIT,
)
from test_lvs_layout_form_netgen import validate_schema

tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by module-level name

CAP = "cap_mim_2f0_m4m5_noshield"
RES = "ppolyf_u_1k"
CAP_LAYOUT = f".subckt C a b\nC1 a b 4.12298e-13 {CAP} A=200P P=60U\n.ends\n"
RES_LAYOUT = f".subckt R a b sub\nR1 a b sub 10000 {RES} L=10U W=1U\n.ends\n"
CAP_SCOPE = {"compare_parameters": {CAP: ["A", "P"]}}

#: A sky130 inverter whose NMOS card is spelled the way an xschem symbol
#: writes it: the parasitic estimates and ``mult`` beside the sizing.
MOS_LAYOUT = (
    ".subckt inv A Y VPWR VGND\n"
    "M1 Y A VGND VGND nfet L=0.15U W=0.65U\n"
    "M2 Y A VPWR VPWR pfet L=0.15U W=1U\n"
    ".ends\n"
)
MOS_REFERENCE = (
    ".subckt inv A Y VPWR VGND\n"
    "XM1 Y A VGND VGND sky130_fd_pr__nfet_01v8 L=0.15u W=0.65u nf=1 ad=1e-12 "
    "as=1e-12 pd=2u ps=2u nrd=0.4 nrs=0.4 sa=0 sb=0 sd=0 mult=1 m=1{extra}\n"
    "XM2 Y A VPWR VPWR sky130_fd_pr__pfet_01v8 L=0.15u W=1.0u\n"
    ".ends\n"
)
MOS_IGNORED = ["ad", "as", "nrd", "nrs", "pd", "ps", "sa", "sb", "sd"]


_SUBCKT_CALL = {"form": "subckt-call", "deck": "gf180mcu"}


def _request(
    tmp_path: Path,
    layout: str,
    reference: str,
    top: str,
    conversion: dict | None = None,
    **options,
) -> str:
    """Write the request; ``conversion`` is the reference's form and deck
    (``{}`` for a plain-element reference)."""
    (tmp_path / "layout.spice").write_text(layout)
    (tmp_path / "ref.spice").write_text(reference)
    conversion = _SUBCKT_CALL if conversion is None else conversion
    request = {
        "layout": {"netlist": "layout.spice", "top": top},
        "reference": {"netlist": "ref.spice", "top": top, **conversion},
        "options": options,
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    return str(path)


def _cap(tmp_path: Path, tail: str, **options) -> dict:
    reference = f".subckt C a b\nX1 a b {CAP} {tail}\n.ends C\n"
    return run_lvs(
        _request(tmp_path, CAP_LAYOUT, reference, "C", **CAP_SCOPE, **options)
    )


def _res(tmp_path: Path, tail: str, **options) -> dict:
    reference = f".subckt R a b sub\nX1 a b sub {RES} {tail}\n.ends R\n"
    return run_lvs(_request(tmp_path, RES_LAYOUT, reference, "R", **options))


def _coverage(report: dict) -> dict[str, dict]:
    return {row["class"]: row for row in report["reference_parameter_coverage"]}


def _dropped(report: dict) -> list[dict]:
    return [
        entry
        for entry in report["mismatches"]
        if entry["category"] == CATEGORY_REFERENCE_PARAMETER_DROPPED
    ]


def _devices(report: dict) -> tuple[int, int, int]:
    devices = report["counts"]["devices"]
    return devices["layout"], devices["reference"], devices["matched"]


def test_baseline_capacitor_lists_its_dimensions_as_read(tmp_path):
    report = _cap(tmp_path, "c_length=10u c_width=20u")
    assert report["status"] == "match"
    assert _devices(report) == (1, 1, 1)
    assert _coverage(report) == {
        CAP: {
            "class": CAP,
            "device_kind": "capacitor",
            "cards": 1,
            "read": ["c_length", "c_width"],
            "ignored": [],
            "dropped": [],
        }
    }
    assert _dropped(report) == []
    assert CATEGORY_REFERENCE_PARAMETER_DROPPED not in report["category_counts"]
    validate_schema(report)


@pytest.mark.parametrize("name", ["par", "no_such_parameter"])
def test_a_dropped_capacitor_parameter_is_named_with_its_card(tmp_path, name):
    """A parameter the PDK's subcircuit declares (``par``) and a name no model
    defines are dropped alike; both are now named under the class."""
    baseline = _cap(tmp_path, "c_length=10u c_width=20u")
    report = _cap(tmp_path, f"c_length=10u c_width=20u {name}=2")
    assert report["status"] == "match"
    assert _devices(report) == (1, 1, 1)
    row = _coverage(report)[CAP]
    assert row["read"] == ["c_length", "c_width"]
    assert row["dropped"] == [name]

    (entry,) = _dropped(report)
    assert entry["severity"] == "warning"
    assert entry["side"] == "reference"
    assert entry["device"] == {"layout": None, "reference": None, "class": CAP}
    assert entry["details"] == {
        "device_kind": "capacitor",
        "cards": 1,
        "read_parameters": ["c_length", "c_width"],
        "ignored_parameters": [],
        "dropped_parameters": [
            {
                "parameter": name,
                "instance_count": 1,
                "instances": [{"instance": "X1", "circuit": "c"}],
                "instances_truncated": False,
            }
        ],
    }
    assert f"'{name}'" in entry["description"]
    assert "X1" in entry["description"]
    assert "options.strict_reference_parameters" in entry["description"]
    # A warning discloses; it adds one entry and changes nothing else.
    assert report["category_counts"] == {
        **baseline["category_counts"],
        CATEGORY_REFERENCE_PARAMETER_DROPPED: 1,
    }
    assert report["error_count"] == 0
    assert CATEGORY_REFERENCE_PARAMETER_DROPPED not in report["category_error_counts"]
    validate_schema(report)


def test_a_resistor_s_is_named_under_its_class(tmp_path):
    report = _res(tmp_path, "r_length=10u r_width=1u s=2")
    assert report["status"] == "match"
    assert _devices(report) == (1, 1, 1)
    row = _coverage(report)[RES]
    assert row["device_kind"] == "resistor"
    assert row["read"] == ["r_length", "r_width"]
    assert row["dropped"] == ["s"]
    (entry,) = _dropped(report)
    assert entry["device"]["class"] == RES
    (parameter,) = entry["details"]["dropped_parameters"]
    assert parameter["parameter"] == "s"
    assert parameter["instances"] == [{"instance": "X1", "circuit": "r"}]


def test_a_resistor_multiplier_below_one_is_reported_and_fails_a_strict_run(tmp_path):
    """``m=0.5`` halves the simulated current, as ``s=2`` does, and the card
    converts as if it were not there."""
    tail = "r_length=10u r_width=1u m=0.5"
    report = _res(tmp_path, tail)
    assert report["status"] == "match"
    assert _coverage(report)[RES]["read"] == ["r_length", "r_width"]
    assert _coverage(report)[RES]["dropped"] == ["m"]
    (entry,) = _dropped(report)
    assert entry["severity"] == "warning"
    assert "did not carry instance parameter(s) 'm' on X1" in entry["description"]
    validate_schema(report)
    strict = _res(tmp_path, tail, strict_reference_parameters=True)
    assert strict["status"] == "mismatch"
    assert strict["category_error_counts"] == {CATEGORY_REFERENCE_PARAMETER_DROPPED: 1}


def test_a_control_character_in_a_parameter_name_is_escaped_in_the_text_report(
    tmp_path, capsys
):
    """The finding quotes the reference file, so a name holding an ANSI
    sequence must not reach the terminal as one. The JSON keeps the name."""
    name = "p\x1b[31mq"
    tail = f"c_length=10u c_width=20u {name}=2"
    assert _coverage(_cap(tmp_path, tail))[CAP]["dropped"] == [name]
    capsys.readouterr()
    assert main(["lvs", str(tmp_path / "request.json"), "--format", "text"]) == 0
    out = capsys.readouterr().out
    assert "\x1b" not in out
    assert "'p\\x1b[31mq' on X1" in out


def test_strict_option_fails_the_same_input(tmp_path, capsys):
    tail = "c_length=10u c_width=20u par=2"
    lenient = _cap(tmp_path, tail)
    strict = _cap(tmp_path, tail, strict_reference_parameters=True)
    assert lenient["status"] == "match"
    assert strict["status"] == "mismatch"
    # The compare itself still paired the device: the option fails the run on
    # the dropped parameter alone.
    assert _devices(strict) == (1, 1, 1)
    (entry,) = _dropped(strict)
    assert entry["severity"] == "error"
    assert entry["details"] == _dropped(lenient)[0]["details"]
    assert strict["category_error_counts"] == {CATEGORY_REFERENCE_PARAMETER_DROPPED: 1}
    assert strict["error_count"] == 1
    assert strict["options"]["strict_reference_parameters"] is True
    assert "strict_reference_parameters" not in lenient["options"]
    validate_schema(strict)

    request = str(tmp_path / "request.json")
    capsys.readouterr()
    assert main(["lvs", request, "--format", "json"]) == 3
    assert json.loads(capsys.readouterr().out)["status"] == "mismatch"


def test_strict_option_passes_a_reference_that_drops_nothing(tmp_path):
    report = _cap(
        tmp_path, "c_length=10u c_width=20u", strict_reference_parameters=True
    )
    assert report["status"] == "match"
    assert _dropped(report) == []
    assert report["options"]["strict_reference_parameters"] is True


def test_a_multiplier_and_a_mapped_dimension_still_reach_the_compare(tmp_path):
    """The controls: both change the compare, so neither is a dropped one."""
    multiplied = _cap(tmp_path, "c_length=10u c_width=20u m=2")
    assert multiplied["status"] == "mismatch"
    assert _devices(multiplied) == (1, 2, 0)
    assert _coverage(multiplied)[CAP]["read"] == ["c_length", "c_width", "m"]
    assert _dropped(multiplied) == []

    resized = _cap(tmp_path, "c_length=10u c_width=21u")
    assert resized["status"] == "mismatch"
    assert _devices(resized) == (1, 1, 0)
    assert _dropped(resized) == []


def test_a_resistor_multiplier_is_still_refused_before_the_compare(tmp_path):
    with pytest.raises(LvsError) as raised:
        _res(tmp_path, "r_length=10u r_width=1u m=2")
    message = str(raised.value)
    assert "device 'R1' (subcircuit 'ppolyf_u_1k')" in message
    assert "m=2 describes a multi-finger/multiplied device" in message


def test_each_dropped_parameter_names_its_own_instances(tmp_path):
    count = INSTANCE_LIMIT + 3
    nets = " ".join(f"n{i}" for i in range(count + 1))
    cards = "\n".join(
        f"X{i} n{i} n{i + 1} sub {RES} r_length=10u r_width=1u s=2"
        + (" par=4" if i == count - 1 else "")
        for i in range(count)
    )
    devices = "\n".join(
        f"R{i} n{i} n{i + 1} sub 10000 {RES} L=10U W=1U" for i in range(count)
    )
    layout = f".subckt chain {nets} sub\n{devices}\n.ends\n"
    reference = f".subckt chain {nets} sub\n{cards}\n.ends\n"
    report = run_lvs(_request(tmp_path, layout, reference, "chain"))
    assert report["status"] == "match"
    assert _coverage(report)[RES]["cards"] == count
    assert _coverage(report)[RES]["dropped"] == ["par", "s"]
    (entry,) = _dropped(report)
    par, s = entry["details"]["dropped_parameters"]
    # The one card carrying `par` is named even though it is past the cap
    # that truncates the `s` list.
    assert par == {
        "parameter": "par",
        "instance_count": 1,
        "instances": [{"instance": f"X{count - 1}", "circuit": "chain"}],
        "instances_truncated": False,
    }
    assert s["instance_count"] == count
    assert len(s["instances"]) == INSTANCE_LIMIT
    assert s["instances"][0] == {"instance": "X0", "circuit": "chain"}
    assert s["instances_truncated"] is True
    validate_schema(report)


def test_one_entry_per_device_class(tmp_path):
    layout = (
        ".subckt top a b sub\n"
        f"C1 a b 4.12298e-13 {CAP} A=200P P=60U\n"
        f"R1 a b sub 10000 {RES} L=10U W=1U\n"
        ".ends\n"
    )
    reference = (
        ".subckt top a b sub\n"
        f"X1 a b {CAP} c_length=10u c_width=20u par=2\n"
        f"X2 a b sub {RES} r_length=10u r_width=1u s=2 dtemp=3\n"
        ".ends\n"
    )
    report = run_lvs(_request(tmp_path, layout, reference, "top", **CAP_SCOPE))
    assert report["status"] == "match"
    assert [row["class"] for row in report["reference_parameter_coverage"]] == [
        CAP,
        RES,
    ]
    by_class = {entry["device"]["class"]: entry for entry in _dropped(report)}
    assert sorted(by_class) == [CAP, RES]
    assert [p["parameter"] for p in by_class[RES]["details"]["dropped_parameters"]] == [
        "dtemp",
        "s",
    ]


def _mos(tmp_path: Path, extra: str = "", **options) -> dict:
    reference = MOS_REFERENCE.format(extra=extra)
    sky130 = {"form": "subckt-call", "deck": "sky130"}
    return run_lvs(_request(tmp_path, MOS_LAYOUT, reference, "inv", sky130, **options))


@pytest.mark.parametrize("strict", [False, True])
def test_a_schematic_mos_card_stays_a_clean_match(tmp_path, strict):
    options = {"strict_reference_parameters": True} if strict else {}
    report = _mos(tmp_path, **options)
    assert report["status"] == "match"
    assert report["mismatch_count"] == 0
    assert _coverage(report) == {
        "nfet": {
            "class": "nfet",
            "device_kind": "mos",
            "cards": 1,
            "read": ["l", "m", "mult", "nf", "w"],
            "ignored": MOS_IGNORED,
            "dropped": [],
        },
        "pfet": {
            "class": "pfet",
            "device_kind": "mos",
            "cards": 1,
            "read": ["l", "w"],
            "ignored": [],
            "dropped": [],
        },
    }
    validate_schema(report)


def _strict_device(tmp_path, deck, pins, layout_card, reference_card):
    layout = f".subckt top {pins}\n{layout_card}\n.ends\n"
    reference = f".subckt top {pins}\n{reference_card}\n.ends\n"
    conversion = {"form": "subckt-call", "deck": deck}
    request = _request(
        tmp_path, layout, reference, "top", conversion, strict_reference_parameters=True
    )
    return run_lvs(request)


@pytest.mark.parametrize(("ng", "dropped"), [("1", []), ("2", ["ng"])])
def test_ihp_mos_gate_count_in_strict_mode(tmp_path, ng, dropped):
    ref = f"X1 d g s b sg13_lv_nmos w=1u l=0.13u ng={ng} m=1"
    report = _strict_device(
        tmp_path, "sg13cmos5l", "d g s b", "M1 d g s b nfet L=0.13U W=1U", ref
    )
    assert report["status"] == ("mismatch" if dropped else "match")
    assert _coverage(report)["nfet"]["dropped"] == dropped


@pytest.mark.parametrize(
    ("params", "ne", "dropped"),
    [
        ("m=1", 1, []),
        ("m=1 mult=1", 1, []),
        ("m=8.0 mult=8e0", 8, []),
        ("m=8", 1, ["m"]),
        ("m=8 mult=2", 2, ["m"]),
        ("m={unknown} mult=8", 8, ["m"]),
    ],
)
def test_sky130_bipolar_multiplier_in_strict_mode(tmp_path, params, ne, dropped):
    layout = f"Q1 c b e pnp AE=11.56P PE=13.6U NE={ne}"
    ref = f"X1 c b e sky130_fd_pr__pnp_05v5_W3p40L3p40 {params}"
    report = _strict_device(tmp_path, "sky130", "c b e", layout, ref)
    assert report["status"] == ("mismatch" if dropped else "match")
    row = _coverage(report)["pnp"]
    assert row["dropped"] == dropped
    assert ("m" in row["read"]) == (not dropped)


def test_a_mos_parameter_off_the_ignored_list_is_reported(tmp_path):
    report = _mos(tmp_path, " dtemp=5")
    assert report["status"] == "match"
    assert _coverage(report)["nfet"]["dropped"] == ["dtemp"]
    (entry,) = _dropped(report)
    assert entry["device"]["class"] == "nfet"
    assert entry["details"]["ignored_parameters"] == MOS_IGNORED
    assert [p["parameter"] for p in entry["details"]["dropped_parameters"]] == ["dtemp"]
    assert "'ad'" not in entry["description"]
    assert _mos(tmp_path, " dtemp=5", strict_reference_parameters=True)["status"] == (
        "mismatch"
    )


def test_a_plain_element_reference_carries_no_block(tmp_path):
    report = run_lvs(_request(tmp_path, CAP_LAYOUT, CAP_LAYOUT, "C", {}))
    assert report["status"] == "match"
    assert "reference_parameter_coverage" not in report
    assert "strict_reference_parameters" not in report["options"]


@pytest.mark.parametrize("value", ["error", 1, None, "true"])
def test_strict_option_must_be_a_boolean(tmp_path, value):
    with pytest.raises(LvsError, match="options.strict_reference_parameters"):
        _cap(tmp_path, "c_length=10u c_width=20u", strict_reference_parameters=value)


def test_strict_option_is_refused_where_nothing_is_converted(tmp_path):
    def plain(strict: bool) -> dict:
        return run_lvs(
            _request(
                tmp_path,
                CAP_LAYOUT,
                CAP_LAYOUT,
                "C",
                {},
                strict_reference_parameters=strict,
            )
        )

    with pytest.raises(LvsError, match='reference.form: "subckt-call"'):
        plain(True)
    # `false` states the default: it is accepted on any form and echoes nothing.
    assert "strict_reference_parameters" not in plain(False)["options"]


def test_check_rerun_replays_the_strict_option(tmp_path, capsys):
    reference = f".subckt C a b\nX1 a b {CAP} c_length=10u c_width=20u par=2\n.ends C\n"
    request = _request(
        tmp_path,
        CAP_LAYOUT,
        reference,
        "C",
        **CAP_SCOPE,
        strict_reference_parameters=True,
    )
    report_path = tmp_path / "lvs.json"
    assert main(["lvs", request, "--format", "json", "-o", str(report_path)]) == 3
    capsys.readouterr()
    assert main(["lvs", "--check", str(report_path), "--format", "json"]) == 0
    capsys.readouterr()
    code = main(["lvs", "--check", str(report_path), "--rerun", "--format", "json"])
    rerun = json.loads(capsys.readouterr().out)
    assert code == 0, rerun
    assert rerun["status"] == "match"


def test_rerun_of_a_report_that_predates_the_block_does_not_drift_on_it(
    tmp_path, capsys
):
    reference = f".subckt C a b\nX1 a b {CAP} c_length=10u c_width=20u\n.ends C\n"
    request = _request(tmp_path, CAP_LAYOUT, reference, "C", **CAP_SCOPE)
    report_path = tmp_path / "lvs.json"
    assert main(["lvs", request, "--format", "json", "-o", str(report_path)]) == 0
    committed = json.loads(report_path.read_text())
    del committed["reference_parameter_coverage"]
    report_path.write_text(json.dumps(committed))
    capsys.readouterr()
    code = main(["lvs", "--check", str(report_path), "--rerun", "--format", "json"])
    rerun = json.loads(capsys.readouterr().out)
    assert code == 0, rerun
    assert rerun["status"] == "match"
