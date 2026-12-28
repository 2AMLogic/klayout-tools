"""Issue #11559: an ``ideal_passives`` binding states two drawn facts a
value-only card cannot -- the multiplicity (``m``, for a card that stands for
N parallel PDK units) and, for a capacitor, the plate order (``top``, the node
the layout draws as the top plate). Hermetic, on the stub runsets; the live
check on the pinned ``sg13g2.lvs`` reader is
``tests/test_lvs_runset_ideal_passives_pinned.py``. Split from
``tests/test_lvs_runset_ideal_passives.py`` (file-size ratchet).
"""

import json
from pathlib import Path

import pytest

import test_lvs_runset_ideal_passives as ideal
import test_lvs_runset_reference as ref
from klayout_tools.lvs import LvsError, rerun_lvs_report, run_lvs
from klayout_tools.lvs_runset_reference import tolerant_spice_reader
from test_lvs_runset_source_cards import _assert_conforms_to_shipped_schema

tmp_path = ref.tmp_path
fake_klayout = ref.fake_klayout

FORMS = ideal.FORMS
RUNSETS = ideal.RUNSETS
CAPACITOR = {"model": "cap_cmim", "w": "64.5u", "l": "64.5u"}
RESISTOR = {"model": "rppd", "w": "0.5u", "l": "1.675u", "substrate": "0"}
SOURCE = (
    ".subckt TOP A B\n"
    "R1 a b 1k m=1\n"
    "C1 A B 100p m=1\n"
    "C2 B A 1p m=1\n"
    "C3 B A 1p m=1\n"
    "C4 A B 1p\n"
    "C5 A B 1p m=2\n"
    ".ends\n"
)
POLICY = {
    "top": {
        "R1": {**RESISTOR, "m": 4},
        "C1": {**CAPACITOR, "m": 16},
        "C2": {**CAPACITOR, "top": "A"},
        "C3": {**CAPACITOR, "top": "B", "m": "16"},
        "C4": {**CAPACITOR, "top": "A"},
        "C5": CAPACITOR,
    }
}
DRAWN = [
    "R1 a b 0 rppd w=0.5u l=1.675u m=4",
    "C1 A B cap_cmim w=64.5u l=64.5u m=16",
    "C2 A B cap_cmim w=64.5u l=64.5u m=1",
    "C3 B A cap_cmim w=64.5u l=64.5u m=16",
    "C4 A B cap_cmim w=64.5u l=64.5u m=1",
    "C5 A B cap_cmim w=64.5u l=64.5u m=2",
]


@RUNSETS
@FORMS
def test_drawn_facts_reach_the_runset_and_replay(tmp_path, fake_klayout, form, runset):
    """``m`` overrides the card's own ``m`` (``C1``, ``R1``), as a JSON number
    or a decimal string (``C3``); ``top`` moves the named node first (``C2``)
    and leaves an in-order card as is (``C4``); without them the card's own
    ``m`` carries through as written (``C5``)."""
    fake_klayout["netlist_options"]["reference_reader"] = tolerant_spice_reader()
    request = ideal._request(tmp_path, SOURCE, runset, ideal_passives=POLICY)
    request["reference"]["form"] = form
    if form == "subckt-call":
        request["reference"]["deck"] = runset.removesuffix(".lvs")
    report, seen = ref._capture_reference(request)
    lines = seen["text"].splitlines()
    assert [line for line in lines if line[:1].upper() in "RC"] == DRAWN
    conversion = report["reference_conversion"]
    assert conversion["ideal_passives"] == POLICY
    _assert_conforms_to_shipped_schema(report)
    assert Path(report["reference"]).read_text() == SOURCE
    committed = tmp_path / "report.json"
    committed.write_text(json.dumps(report))
    replay = rerun_lvs_report(str(committed))
    assert replay["status"] == "match", replay.get("drift")
    assert replay["fresh"]["reference_conversion"] == conversion


@pytest.mark.parametrize(
    ("literal", "written"),
    [("+016", "16"), ("0" * 4300 + "1", "1")],
    ids=["plus-and-zeroes", "past-int-digit-limit"],
)
def test_decimal_string_m_is_written_normalized(
    tmp_path, fake_klayout, literal, written
):
    """A decimal string loses its plus and leading zeroes, however many:
    ``int`` refuses a string past its digit limit even when it spells one."""
    fake_klayout["netlist_options"]["reference_reader"] = tolerant_spice_reader()
    request = ideal._request(
        tmp_path,
        ".subckt TOP A B\nC1 A B 100p m=1\n.ends\n",
        ideal_passives={"top": {"C1": {**CAPACITOR, "m": literal}}},
    )
    _, seen = ref._capture_reference(request)
    card = f"C1 A B cap_cmim w=64.5u l=64.5u m={written}"
    assert card in seen["text"].splitlines()


_NOT_INTEGER = "m must be a positive integer"
_NOT_A_NODE = "top must name one of the card's two nodes: B A"


@RUNSETS
@pytest.mark.parametrize(
    ("card", "binding", "why"),
    [
        ("C1 A B 100p m=1", {**CAPACITOR, "m": 0}, _NOT_INTEGER),
        ("C1 A B 100p m=1", {**CAPACITOR, "m": -1}, _NOT_INTEGER),
        ("C1 A B 100p m=1", {**CAPACITOR, "m": 1.5}, _NOT_INTEGER),
        ("C1 A B 100p m=1", {**CAPACITOR, "m": True}, _NOT_INTEGER),
        ("C1 A B 100p m=1", {**CAPACITOR, "m": None}, _NOT_INTEGER),
        ("C1 A B 100p m=1", {**CAPACITOR, "m": "16.0"}, _NOT_INTEGER),
        ("C1 A B 100p m=1", {**CAPACITOR, "m": "1k"}, _NOT_INTEGER),
        ("C1 A B 100p m=1", {**CAPACITOR, "m": "+000"}, _NOT_INTEGER),
        ("C1 A B 100p m=1", {**CAPACITOR, "m": "0" * 4301}, _NOT_INTEGER),
        ("R1 A B 1k m=1", {**RESISTOR, "m": 0}, _NOT_INTEGER),
        ("C2 B A 1p m=1", {**CAPACITOR, "top": "Z"}, _NOT_A_NODE),
        ("C2 B A 1p m=1", {**CAPACITOR, "top": True}, _NOT_A_NODE),
        ("C2 B A 1p m=1", {**CAPACITOR, "top": "a"}, _NOT_A_NODE),
        (
            "R1 B A 1k",
            {**RESISTOR, "top": "A"},
            "unsupported binding or source parameters: top",
        ),
    ],
)
def test_bad_drawn_fact_names_the_card(
    tmp_path, fake_klayout, card, binding, why, runset
):
    name = card.split()[0]
    request = ideal._request(
        tmp_path,
        f".subckt TOP\n{card}\n.ends\n",
        runset,
        ideal_passives={"top": {name: binding}},
    )
    with pytest.raises(LvsError) as exc:
        run_lvs(json.dumps(request))
    assert f"line 2, circuit TOP, {name} ({name[0]})" in str(exc.value)
    assert why in str(exc.value)
    assert "cmd" not in fake_klayout


@pytest.mark.parametrize("key", ["m", "top"])
@pytest.mark.parametrize("coil", [ideal.COIL, ideal.TAP], ids=["inductor", "inductor3"])
def test_inductor_binding_refuses_both_keys(tmp_path, fake_klayout, coil, key):
    """The reader ignores ``m`` for an inductor, so a binding must not state
    it with no effect; an inductor has no plate order."""
    request = ideal._request(
        tmp_path,
        ".subckt TOP\nL1 a b 1n\n.ends\n",
        deck=ideal.INDUCTOR_DECK,
        ideal_passives={"top": {"L1": {**coil, key: 2 if key == "m" else "a"}}},
    )
    with pytest.raises(
        LvsError, match=f"unsupported binding or source parameters: {key}"
    ) as exc:
        run_lvs(json.dumps(request))
    assert "line 2, circuit TOP, L1 (L)" in str(exc.value)
    assert "cmd" not in fake_klayout
