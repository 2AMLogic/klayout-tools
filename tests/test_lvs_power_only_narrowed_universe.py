"""Gate-level LVS: a tap cell that declares fewer supply pins than the filler
and logic cells no longer strands the filler on the reference side (issue
#10160). Split out of test_lvs.py for the file-size ratchet.

The library below has the shape of gf180mcu's 9-track library, where
`filltie` declares `VDD VSS` while `fill_*`, `endcap` and every logic cell
declare `VDD VNW VPW VSS`. sky130 has the same shape (`tapvpwrvgnd_1` declares
`VGND VPWR`; `fill_*` and `decap_*` also declare the two well ties)."""

from __future__ import annotations

import json
import re

import pytest

from klayout_tools import lvs
from klayout_tools.lvs import run_lvs
from test_lvs import (
    _FakeCircuit,
    _FakeNetlist,
    _make_fake_pdk_library,
    _write,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_SUPPLIES = frozenset({"VDD", "VNW", "VPW", "VSS"})

#: Library pin orders, as `_resolve_gate_level_pin_orders` hands them over.
#: `filltie` declares a strict subset of the supplies every other cell
#: declares; `antenna` is physical-only but declares a signal pin (`I`).
_LIBRARY_PIN_ORDERS = {
    "mylib__inv_1": ["I", "ZN", "VDD", "VNW", "VPW", "VSS"],
    "mylib__nand2_1": ["A1", "A2", "ZN", "VDD", "VNW", "VPW", "VSS"],
    "mylib__fill_1": ["VDD", "VNW", "VPW", "VSS"],
    "mylib__endcap": ["VDD", "VNW", "VPW", "VSS"],
    "mylib__filltie": ["VDD", "VSS"],
    "mylib__antenna": ["I", "VDD", "VNW", "VPW", "VSS"],
}

_LIBRARY_SPICE = "".join(
    f".subckt {cell} {' '.join(pins)}\n.ends\n"
    for cell, pins in _LIBRARY_PIN_ORDERS.items()
)

#: The issue's `layout.spice`: the abstract cells declare only the pins they
#: carry, so both power-only masters are `VDD VSS` on the layout side.
_LAYOUT_LOGIC = """
.SUBCKT t VDD VSS a b y
Xinv0 a VDD VSS n1 mylib__inv_1
Xnand0 n1 b VDD VSS y mylib__nand2_1
{instances}.ENDS t

.SUBCKT mylib__inv_1 I VDD VSS ZN
.ENDS mylib__inv_1

.SUBCKT mylib__nand2_1 A1 A2 VDD VSS ZN
.ENDS mylib__nand2_1
{masters}"""

_LAYOUT_WITH_POWER_ONLY = _LAYOUT_LOGIC.format(
    instances="Xfill0 VDD VSS mylib__fill_1\nXtap0 VDD VSS mylib__filltie\n",
    masters=(
        "\n.SUBCKT mylib__fill_1 VDD VSS\n.ENDS mylib__fill_1\n"
        "\n.SUBCKT mylib__filltie VDD VSS\n.ENDS mylib__filltie\n"
    ),
)

_LAYOUT_WITHOUT_POWER_ONLY = _LAYOUT_LOGIC.format(instances="", masters="")

#: The same design with abstracts that carry the well pins (`VNW` tied to
#: `VDD`, `VPW` to `VSS`), so the layout has well-pin connections to check.
_LAYOUT_WITH_WELL_PINS = """
.SUBCKT t VDD VSS a b y
Xinv0 a n1 VDD VDD VSS VSS mylib__inv_1
Xnand0 n1 b y VDD VDD VSS VSS mylib__nand2_1
Xfill0 VDD VDD VSS VSS mylib__fill_1
Xtap0 VDD VSS mylib__filltie
.ENDS t

.SUBCKT mylib__inv_1 I ZN VDD VNW VPW VSS
.ENDS mylib__inv_1

.SUBCKT mylib__nand2_1 A1 A2 ZN VDD VNW VPW VSS
.ENDS mylib__nand2_1

.SUBCKT mylib__fill_1 VDD VNW VPW VSS
.ENDS mylib__fill_1

.SUBCKT mylib__filltie VDD VSS
.ENDS mylib__filltie
"""

_FILL = "mylib__fill_1 FILLER_0 ();"
_TAP = "mylib__filltie TAP_0 ();"

#: The three references of the issue's table: what each one instantiates
#: besides the logic, and the power-only masters that names.
_REFERENCES = [
    pytest.param([_FILL], {"MYLIB__FILL_1"}, id="fill-only"),
    pytest.param([_TAP], {"MYLIB__FILLTIE"}, id="tap-only"),
    pytest.param([_FILL, _TAP], {"MYLIB__FILL_1", "MYLIB__FILLTIE"}, id="fill-and-tap"),
]


def _reference_verilog(extra_instances: list[str]) -> str:
    """The issue's `ref.v`, with `extra_instances` after the two logic cells."""
    lines = [
        "module t (a, b, y);",
        " input a;",
        " input b;",
        " output y;",
        " wire n1;",
        " mylib__inv_1 u1 (.I(a), .ZN(n1));",
        " mylib__nand2_1 u2 (.A1(n1), .A2(b), .ZN(y));",
        *(f" {line}" for line in extra_instances),
        "endmodule",
    ]
    return "\n".join(lines) + "\n"


def _run(tmp_path, layout_spice: str, extra_instances: list[str]) -> dict:
    tmp_path.mkdir(exist_ok=True)
    root = _make_fake_pdk_library(tmp_path, "myvariant", "mylib", _LIBRARY_SPICE)
    request = {
        "layout": {
            "netlist": _write(tmp_path / "layout.spice", layout_spice),
            "top": "t",
        },
        "reference": {
            "netlist": _write(tmp_path / "ref.v", _reference_verilog(extra_instances)),
            "top": "t",
            "form": "gate-level-verilog",
            "library": "mylib",
            "pdk": "myvariant",
            "pdk_root": root,
        },
        "options": {"combine_devices": False},
    }
    return run_lvs(json.dumps(request))


def _pruned(report: dict) -> tuple[str | None, set[str], set[str]]:
    """`(side, layout names, reference names)` of the run's one
    `topology.power_only_pruned` entry, or `(None, set(), set())` when the
    run pruned nothing. The names are read from `description`, the only place
    the entry carries them."""
    entries = [
        entry
        for entry in report["mismatches"]
        if entry["category"] == "topology.power_only_pruned"
    ]
    if not entries:
        return None, set(), set()
    (entry,) = entries
    assert entry["severity"] == "warning"
    description = entry["description"]
    if entry["side"] == "both":
        match = re.search(
            r"circuit\(s\): layout (.*?); reference (.*?) \(see", description
        )
        assert match, description
        layout, reference = match.group(1), match.group(2)
    else:
        match = re.search(r"circuit\(s\): (.*?) \(see", description)
        assert match, description
        names = match.group(1)
        layout, reference = (names, "") if entry["side"] == "layout" else ("", names)
    return entry["side"], _names(layout), _names(reference)


def _names(listed: str) -> set[str]:
    return {name for name in listed.split(", ") if name}


def _assert_clean_match(report: dict) -> None:
    assert report["status"] == "match", report["mismatches"]
    assert report["error_count"] == 0
    assert "topology" not in report.get("category_counts", {})


def _reference_netlist(*masters: tuple[str, list[str]]) -> _FakeNetlist:
    """A converted reference as it reads back: `masters` are `(name, pins the
    Verilog connects)`, so a power-only master instantiated as `cell X ();`
    is `(name, [])`."""
    return _FakeNetlist(
        [
            _FakeCircuit("T", ["A", "B", "Y"]),
            *(_FakeCircuit(name, pins) for name, pins in masters),
        ]
    )


_INV = ("MYLIB__INV_1", ["I", "ZN"])
_NAND = ("MYLIB__NAND2_1", ["A1", "A2", "ZN"])
_FILL_STUB = ("MYLIB__FILL_1", [])
_ENDCAP_STUB = ("MYLIB__ENDCAP", [])
_TAP_STUB = ("MYLIB__FILLTIE", [])
_ANTENNA_STUB = ("MYLIB__ANTENNA", [])


@pytest.mark.parametrize("extra_instances, reference_masters", _REFERENCES)
def test_run_lvs_reference_tap_does_not_strand_the_filler(
    tmp_path, extra_instances, reference_masters
):
    """Issue #10160's table: the layout carries a filler and a tap cell, and
    the reference instantiates one or both with empty connection lists. All
    three references match, and whatever the reference instantiates is
    pruned from it -- including the filler when the tap cell is there too,
    which used to leave `MYLIB__FILL_1` behind as two `topology` errors."""
    report = _run(tmp_path, _LAYOUT_WITH_POWER_ONLY, extra_instances)
    _assert_clean_match(report)
    assert report["power_connectivity"]["status"] == "match"
    side, layout_names, reference_names = _pruned(report)
    assert side == "both"
    assert layout_names == {"MYLIB__FILL_1", "MYLIB__FILLTIE"}
    assert reference_names == reference_masters


@pytest.mark.parametrize("extra_instances, reference_masters", _REFERENCES)
def test_run_lvs_reference_only_tap_and_filler_are_pruned(
    tmp_path, extra_instances, reference_masters
):
    """The #2244 reference-only shape: the layout carries neither power-only
    master, so nothing on the layout side can prompt the reference prune.
    Every power-only master the reference instantiates is still removed."""
    report = _run(tmp_path, _LAYOUT_WITHOUT_POWER_ONLY, extra_instances)
    _assert_clean_match(report)
    side, layout_names, reference_names = _pruned(report)
    assert side == "reference"
    assert layout_names == set()
    assert reference_names == reference_masters


def test_run_lvs_endcap_is_pruned_alongside_tap_and_filler(tmp_path):
    """A routed block's third power-only master: `endcap` declares the same
    four supplies as the filler and is pruned with it."""
    report = _run(
        tmp_path,
        _LAYOUT_WITHOUT_POWER_ONLY,
        [_FILL, _TAP, "mylib__endcap ENDCAP_0 ();"],
    )
    _assert_clean_match(report)
    assert _pruned(report) == (
        "reference",
        set(),
        {"MYLIB__ENDCAP", "MYLIB__FILL_1", "MYLIB__FILLTIE"},
    )


def test_power_pin_universe_is_not_narrowed_by_a_tap_beside_a_filler():
    """The derived universe for the `fill_1` + `filltie` reference is the four
    supplies, not the tap cell's two: the two connectionless masters count as
    one piece of evidence. `masters`, `corroborated` and the single-library
    rule (`libraries: None`) are what they were."""
    reference = _reference_netlist(_INV, _NAND, _FILL_STUB, _TAP_STUB)
    assert lvs._gate_level_power_pin_evidence_detail(
        reference, _LIBRARY_PIN_ORDERS
    ) == (
        _SUPPLIES,
        ["MYLIB__FILLTIE", "MYLIB__FILL_1", "MYLIB__INV_1", "MYLIB__NAND2_1"],
        True,
        None,
    )
    assert lvs._reference_power_only_masters(
        reference, _LIBRARY_PIN_ORDERS, _SUPPLIES
    ) == ["MYLIB__FILLTIE", "MYLIB__FILL_1"]


def test_power_pin_universe_with_only_the_tap_cell_is_unchanged():
    """Out of scope for issue #10160, pinned so a change is deliberate: when
    the tap cell is the reference's only connectionless master, nothing
    separates "the tap cell does not declare the well pins" from "the filler
    does not declare `ZN`", and the universe stays the tap cell's two pins."""
    reference = _reference_netlist(_INV, _NAND, _TAP_STUB)
    universe, masters, corroborated, libraries = (
        lvs._gate_level_power_pin_evidence_detail(reference, _LIBRARY_PIN_ORDERS)
    )
    assert universe == frozenset({"VDD", "VSS"})
    assert masters == ["MYLIB__FILLTIE", "MYLIB__INV_1", "MYLIB__NAND2_1"]
    assert corroborated is True
    assert libraries is None


@pytest.mark.parametrize(
    "power_only",
    [
        pytest.param([_FILL_STUB], id="filler"),
        pytest.param([_FILL_STUB, _TAP_STUB], id="filler-and-tap"),
        pytest.param([_FILL_STUB, _ENDCAP_STUB, _TAP_STUB], id="filler-endcap-tap"),
    ],
)
def test_dangling_signal_pin_stays_out_of_the_universe(power_only):
    """The #2076 guard: `ZN` is left dangling by the reference's only
    signal-bearing master, so no reference circuit carries it and only the
    power-only masters -- none of which declares it -- keep it out of the
    universe. Without them it is admitted, uncorroborated."""
    dangling_inv = ("MYLIB__INV_1", ["I"])
    alone = lvs._gate_level_power_pin_evidence_detail(
        _reference_netlist(dangling_inv), _LIBRARY_PIN_ORDERS
    )
    assert alone[0] == _SUPPLIES | {"ZN"}
    assert alone[2] is False

    universe, _, corroborated, _ = lvs._gate_level_power_pin_evidence_detail(
        _reference_netlist(dangling_inv, *power_only), _LIBRARY_PIN_ORDERS
    )
    assert universe == _SUPPLIES
    assert corroborated is True


def test_connectionless_logic_master_is_not_counted_with_the_fillers():
    """A connectionless instance of a cell that declares a pin the reference
    carries elsewhere (a spare `inv_1`-shaped cell here, `I` being carried by
    `inv_1`) is a signal-bearing master, not a supply-only one. Its dangling
    `ZN` must not ride into the universe on the fillers' joint evidence."""
    library = dict(
        _LIBRARY_PIN_ORDERS, mylib__inv_2=_LIBRARY_PIN_ORDERS["mylib__inv_1"]
    )
    reference = _reference_netlist(
        ("MYLIB__INV_1", ["I"]), ("MYLIB__INV_2", []), _FILL_STUB, _TAP_STUB
    )
    universe = lvs._gate_level_power_pin_names(reference, library)
    assert universe == _SUPPLIES


@pytest.mark.parametrize(
    "logic",
    [
        pytest.param([_INV, _NAND], id="antenna-pin-carried-elsewhere"),
        pytest.param([_NAND], id="antenna-pin-carried-nowhere"),
    ],
)
def test_antenna_master_is_never_power_only(logic):
    """A physical-only master that declares a signal pin (`antenna`, `I VDD
    VNW VPW VSS`) is never classified power-only, including when the
    reference instantiates it with an empty connection list beside a tap cell
    and a filler -- whether or not another master carries its `I` pin."""
    reference = _reference_netlist(*logic, _FILL_STUB, _TAP_STUB, _ANTENNA_STUB)
    universe = lvs._gate_level_power_pin_names(reference, _LIBRARY_PIN_ORDERS)
    assert universe == _SUPPLIES
    assert lvs._reference_power_only_masters(
        reference, _LIBRARY_PIN_ORDERS, universe
    ) == ["MYLIB__FILLTIE", "MYLIB__FILL_1"]
    layout_antenna = _FakeCircuit("MYLIB__ANTENNA", ["I", "VDD", "VSS"])
    assert lvs._is_power_only_circuit(layout_antenna, universe) is False


def test_connectionless_masters_alone_keep_the_plain_intersection():
    """With no signal-bearing master to anchor it, the connectionless masters
    are not counted jointly: a union on its own would admit every pin any of
    them declares, the antenna's `I` included. The rule is then the plain
    intersection it was, so `antenna` is not power-only here either."""
    reference = _reference_netlist(_FILL_STUB, _TAP_STUB, _ANTENNA_STUB)
    universe = lvs._gate_level_power_pin_names(reference, _LIBRARY_PIN_ORDERS)
    assert universe == frozenset({"VDD", "VSS"})
    assert lvs._reference_power_only_masters(
        reference, _LIBRARY_PIN_ORDERS, universe
    ) == ["MYLIB__FILLTIE"]


def test_joint_count_admits_a_pin_only_dangling_carriers_and_a_candidate_declare():
    """The documented limit of the joint count, pinned so a change is
    deliberate: `ZN` is declared by every signal-bearing master, connected by
    none, and declared by one candidate (`tie`) but not the other. Counted
    one by one, the filler would have rejected it; counted together, the
    candidates' union admits it."""
    library = dict(_LIBRARY_PIN_ORDERS, mylib__tie=["ZN", *sorted(_SUPPLIES)])
    reference = _reference_netlist(
        ("MYLIB__INV_1", ["I"]), _FILL_STUB, ("MYLIB__TIE", [])
    )
    universe = lvs._gate_level_power_pin_names(reference, library)
    assert universe == _SUPPLIES | {"ZN"}


def test_run_lvs_antenna_is_not_pruned_from_either_side(tmp_path):
    """End to end: a connectionless `antenna` beside the tap cell and the
    filler is left on both sides, where the two instances still pair, while
    the two power-only masters are pruned from both."""
    layout = _LAYOUT_LOGIC.format(
        instances=(
            "Xfill0 VDD VSS mylib__fill_1\n"
            "Xtap0 VDD VSS mylib__filltie\n"
            "Xant0 a VDD VSS mylib__antenna\n"
        ),
        masters=(
            "\n.SUBCKT mylib__fill_1 VDD VSS\n.ENDS mylib__fill_1\n"
            "\n.SUBCKT mylib__filltie VDD VSS\n.ENDS mylib__filltie\n"
            "\n.SUBCKT mylib__antenna I VDD VSS\n.ENDS mylib__antenna\n"
        ),
    )
    report = _run(tmp_path, layout, [_FILL, _TAP, "mylib__antenna ANT_0 ();"])
    _assert_clean_match(report)
    side, layout_names, reference_names = _pruned(report)
    assert side == "both"
    assert layout_names == {"MYLIB__FILL_1", "MYLIB__FILLTIE"}
    assert reference_names == {"MYLIB__FILL_1", "MYLIB__FILLTIE"}


def test_run_lvs_well_pins_stay_checked_beside_a_tap_cell(tmp_path):
    """With layout abstracts that carry the well pins, the `fill_1` +
    `filltie` reference checks all four supplies -- the list the
    `fill_1`-only reference gives -- and prunes both masters from both
    sides. Before issue #10160 the tap cell cut the checked pins to `VDD
    VSS` and left the filler on both sides."""
    fill_only = _run(tmp_path / "fill", _LAYOUT_WITH_WELL_PINS, [_FILL])
    _assert_clean_match(fill_only)
    assert fill_only["power_connectivity"]["power_pins"] == [
        "VDD",
        "VNW",
        "VPW",
        "VSS",
    ]

    report = _run(tmp_path / "both", _LAYOUT_WITH_WELL_PINS, [_FILL, _TAP])
    _assert_clean_match(report)
    power = report["power_connectivity"]
    assert power["status"] == "match"
    assert power["power_pins"] == fill_only["power_connectivity"]["power_pins"]
    assert power["power_pins_derivation"] == {
        "rule": "declared-by-every-instantiated-master",
        "masters": [
            "MYLIB__FILLTIE",
            "MYLIB__FILL_1",
            "MYLIB__INV_1",
            "MYLIB__NAND2_1",
        ],
        "master_count": 4,
        "corroborated": True,
        "reason": None,
    }
    assert _pruned(report) == (
        "both",
        {"MYLIB__FILL_1", "MYLIB__FILLTIE"},
        {"MYLIB__FILL_1", "MYLIB__FILLTIE"},
    )


def test_power_pin_universe_counts_connectionless_masters_per_library():
    """Under the per-library rule (issue #2707) the joint count is taken
    inside each library: the standard-cell library's tap cell does not narrow
    its filler, and the macro library's own supplies are unaffected."""
    pins = dict(_LIBRARY_PIN_ORDERS, sramlib__sram_1=["A", "VCCD1", "VSSD1"])
    orders = lvs._AttributedPinOrders(pins)
    orders.cell_libraries.update({cell.upper(): cell.split("__")[0] for cell in pins})
    reference = _reference_netlist(
        _INV, _NAND, _FILL_STUB, _TAP_STUB, ("SRAMLIB__SRAM_1", ["A"])
    )
    universe, _, corroborated, libraries = lvs._gate_level_power_pin_evidence_detail(
        reference, orders
    )
    assert universe == _SUPPLIES | {"VCCD1", "VSSD1"}
    assert corroborated is False
    assert libraries == [
        {
            "library": "mylib",
            "masters": [
                "MYLIB__FILLTIE",
                "MYLIB__FILL_1",
                "MYLIB__INV_1",
                "MYLIB__NAND2_1",
            ],
            "master_count": 4,
            "corroborated": True,
            "power_pins": ["VDD", "VNW", "VPW", "VSS"],
        },
        {
            "library": "sramlib",
            "masters": ["SRAMLIB__SRAM_1"],
            "master_count": 1,
            "corroborated": False,
            "power_pins": ["VCCD1", "VSSD1"],
        },
    ]
