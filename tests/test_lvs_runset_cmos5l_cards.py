"""Issue #9437: the three device families an xschem export of ``sg13cmos5l``
emits, through ``klt lvs --engine klayout-runset`` on the **pinned** IHP
``ihp-sg13cmos5l`` runset.

``sg13cmos5l.lvs`` reads through the same ``custom_reader.lvs`` as
``sg13g2.lvs``, but the native-card conversion (#7836, #7855) was keyed on the
latter's file name: a MOS call landed under generic ``nfet``/``pfet``, a poly
resistor kept the positional ``0`` its reader misreads, and a ``pnpMPA`` call
-- which no runset converted -- vanished with no finding. The controls are the
PDK's own unit layouts and CDL netlists (``mos_devices/sg13_hv_{n,p}mos``,
``res_devices/rppd``, ``bjt_devices/pnpMPA``); the lateral PNP, new under both
IHP runsets, runs against each. Everything skips cleanly when the standalone
``klayout`` binary, the IHP install or the pinned runset is absent -- the
hermetic coverage of the same conversion is in ``tests/test_lvs_runset_cmos5l.py``.

Issue #9779: the value-only passive preflight of #9749 also covers this
runset, whose reader shares the same model-only device-class cache.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
from pathlib import Path

import klayout.db as kdb
import pytest

import test_lvs_runset_sg13g2_cards as sg
from klayout_tools._spice_number import parse
from klayout_tools.lvs import LvsError, rerun_lvs_report, run_lvs
from klayout_tools.signoff_runset import PINNED_RUNSETS, unrecognised_device_gaps
from test_signoff_runset import _item_4

pytestmark = pytest.mark.skipif(
    shutil.which("klayout") is None, reason="klayout binary absent"
)

_UNRESOLVED = "reference.unresolved_subckt_call"


def _pinned_runset(variant: str) -> Path:
    """The install's ``tech/lvs/<runset>`` when it hashes to the signoff pin."""
    from klayout_tools import pdk
    from klayout_tools._provenance import sha256_file

    pin = next(h for h, e in PINNED_RUNSETS.items() if e.get("pdk") == variant)
    try:
        root = Path(pdk.find_pdk(variant=variant)["assets"]["klayout"])
    except Exception:  # any resolution failure means "absent"
        pytest.skip(f"no {variant} PDK install")
    deck = root / "tech" / "lvs" / f"{variant.removeprefix('ihp-')}.lvs"
    if not deck.is_file():
        pytest.skip(f"{variant} install lacks the {deck.name} runset")
    if sha256_file(str(deck)) != pin.removeprefix("sha256:"):
        pytest.skip(f"installed {deck.name} does not hash to the pin ({pin})")
    return deck


@pytest.fixture(scope="module")
def runset() -> Path:
    return _pinned_runset("ihp-sg13cmos5l")


@pytest.fixture(scope="module", params=["ihp-sg13cmos5l", "ihp-sg13g2"])
def any_ihp_runset(request) -> Path:
    """The ``pnpMPA`` card is new under both IHP runsets, which share a reader."""
    return _pinned_runset(request.param)


def _control(runset: Path, tmp_path: Path, group: str, name: str) -> tuple[str, str]:
    """The unit's layout (top renamed ``TOP``) and CDL text (top ``top``): the
    case-only top difference the request reconciles."""
    unit = runset.parent / "testing/testcases/unit" / group
    if not (unit / "layout" / f"{name}.gds").is_file():
        pytest.skip(f"install lacks the {group}/{name} unit control")
    layout = kdb.Layout()
    layout.read(str(unit / "layout" / f"{name}.gds"))
    layout.top_cell().name = "TOP"
    gds = tmp_path / f"{name}_top.gds"
    layout.write(str(gds))
    cdl = (unit / "netlist" / f"{name}.cdl").read_text()
    cdl = re.sub(r"(?im)^\.SUBCKT\s+\S+", ".SUBCKT top", cdl)
    cdl = re.sub(r"(?im)^\.ENDS.*$", ".ENDS top", cdl)
    return str(gds), cdl


def _lvs(
    runset: Path,
    tmp_path: Path,
    gds: str,
    spice: str,
    deck_vars: dict | None = None,
    **reference,
) -> dict:
    ref = tmp_path / f"ref_{abs(hash(spice))}.sp"
    ref.write_text(spice)
    return run_lvs(
        json.dumps(
            {
                "engine": "klayout-runset",
                "deck_file": str(runset),
                "deck_vars": deck_vars or {},
                "layout": {"file": gds, "top": "TOP"},
                "reference": {"netlist": str(ref), "top": "top", **reference},
            }
        )
    )


def _unresolved(report: dict) -> list[dict]:
    return [m for m in report["mismatches"] if m["category"] == _UNRESOLVED]


def _agrees_with_native(calls: dict, native: dict) -> None:
    """Every laid-out device pairs with a converted call: the same device
    tallies and the same findings as the native cards, the control's own
    port findings included, and no call reported as unresolved."""
    assert calls["device_census"]["reference"] == native["device_census"]["reference"]
    assert calls["counts"] == native["counts"]
    assert calls["category_counts"] == native["category_counts"]
    assert not _unresolved(calls)
    assert calls["reference_conversion"]["native_cards"] is True


_MOS = [("sg13_hv_nmos", 4), ("sg13_hv_pmos", 4)]


@pytest.mark.parametrize(("model", "count"), _MOS, ids=[m for m, _ in _MOS])
def test_cmos5l_mos_calls_keep_the_runset_class(runset, tmp_path, model, count):
    gds, cdl = _control(runset, tmp_path, "mos_devices", model)
    native = _lvs(runset, tmp_path, gds, cdl)
    # The symbols' simulation form: ``X.. D G S B <model> w= l= ng= m=``.
    calls = "\n".join("X" + x[1:] if x.startswith("M") else x for x in cdl.splitlines())
    for deck in (None, "sg13cmos5l"):
        report = _lvs(runset, tmp_path, gds, calls, form="subckt-call", deck=deck)
        # Not the generic ``{"nfet": 4}`` / ``{"pfet": 4}`` against a layout
        # census of ``sg13_hv_*``: the class names are the runset's own.
        assert report["device_census"]["reference"] == {model: count}
        assert report["device_census"]["layout"] == {model: count}
        _agrees_with_native(report, native)


_RF_MOS = [("rfnmos", 15), ("rfnmoshv", 4), ("rfpmos", 20), ("rfpmoshv", 4)]
#: ``RF_TO_BASE_MOS_MODEL`` of ``rule_decks/globals.lvs``: the class the
#: ``sg13g2.lvs`` reader gives each alias (issue #11213).
_RF_BASE = {
    "rfnmos": "sg13_lv_nmos",
    "rfnmoshv": "sg13_hv_nmos",
    "rfpmos": "sg13_lv_pmos",
    "rfpmoshv": "sg13_hv_pmos",
}


@pytest.mark.parametrize(("cls", "count"), _RF_MOS, ids=[c for c, _ in _RF_MOS])
def test_cmos5l_rf_mos_cards_are_counted_under_the_runset_class(
    runset, tmp_path, cls, count
):
    """Issue #11169. This install has no RF MOS unit control; the ``sg13g2``
    layouts and netlists extract on it, and their netlists write both
    spellings (``rfnmos`` and ``sg13_lv_nmos rfmode=1``)."""
    sg13g2 = _pinned_runset("ihp-sg13g2")
    gds, cdl = _control(sg13g2, tmp_path, "rfmos_devices", cls)
    assert "rfmode=1" in cdl
    # The control's port labels are not under test.
    ports = {"ignore_top_ports_mismatch": "true"}
    report = _lvs(runset, tmp_path, gds, cdl, deck_vars=ports)
    census = report["device_census"]
    assert report["status"] == "match"
    assert census["layout"] == census["reference"] == {cls: count}
    assert census["reference_source"] == {cls.upper(): count}
    assert unrecognised_device_gaps(report) == []


@pytest.mark.parametrize(("cls", "count"), _RF_MOS, ids=[c for c, _ in _RF_MOS])
def test_sg13g2_rf_mos_cards_are_counted_under_the_base_class(tmp_path, cls, count):
    """Issue #11213: the same controls on the deck they belong to. Its reader
    maps ``rfnmos`` to ``sg13_lv_nmos`` and keeps ``rfmode`` as a parameter,
    so every card must land in the base class. Before the fix the source
    census split them into ``RFNMOS`` and ``SG13_LV_NMOS``, and a matching
    report failed signoff item 4 on an ``RFNMOS`` class the runset declares
    nowhere."""
    runset = _pinned_runset("ihp-sg13g2")
    gds, cdl = _control(runset, tmp_path, "rfmos_devices", cls)
    assert "rfmode=1" in cdl
    # The control's port labels are not under test.
    ports = {"ignore_top_ports_mismatch": "true"}
    report = _lvs(runset, tmp_path, gds, cdl, deck_vars=ports)
    census = report["device_census"]
    base = _RF_BASE[cls]
    assert report["status"] == "match"
    assert census["layout"] == census["reference"] == {base: count}
    assert census["reference_source"] == {base.upper(): count}
    assert unrecognised_device_gaps(report) == []
    item = _item_4(tmp_path, report)
    assert item["status"] == "met", item


_RF_SPLIT_SHORTFALL = [
    "source class 'SG13_LV_NMOS' requires 16 converted device cards, but "
    "the reference accounts for 15. Devices may have been dropped on both "
    "sides or converted under an unverified class name"
]


@pytest.mark.parametrize(
    ("second", "source", "gaps"),
    [
        ("sg13_lv_nmos rfmode=1", 15, []),
        # The alias states no mode, which the reader turns on; a base card
        # stating off is another device to the source census (#11149). The
        # pinned deck folds the pair regardless, so this is the refusal that
        # stays (#11179): it fails closed and names a class the runset keeps.
        ("sg13_lv_nmos rfmode=0", 16, _RF_SPLIT_SHORTFALL),
        ("RFNMOS", 15, []),
    ],
    ids=["same_mode", "other_mode", "two_aliases"],
)
def test_sg13g2_folds_an_rf_alias_with_its_base_card_as_its_mode_allows(
    tmp_path, second, source, gaps
):
    """Issue #11213. The control's ``MN1`` as two parallel unit cards of
    equal ``W``, the alias first and then a card of the same mode. Both land
    in the base class and fold into the one device the layout holds, so the
    source count is the runset's own and item 4 is met."""
    runset = _pinned_runset("ihp-sg13g2")
    gds, cdl = _control(runset, tmp_path, "rfmos_devices", "rfnmos")
    original = "MN1 D1 G1 S1 sub rfnmos w=1.0u l=0.72u ng=1 m=1"
    assert original in cdl.splitlines()
    split = (
        "MN1 D1 G1 S1 sub rfnmos w={0.5u * 1} l=0.72u ng=1 m=1\n"
        f"MN1B D1 G1 S1 sub {second} w={{0.5u * 1}} l=0.72u ng=1 m=1"
    )
    # The control's port labels are not under test.
    report = _lvs(
        runset,
        tmp_path,
        gds,
        cdl.replace(original, split, 1),
        deck_vars={"ignore_top_ports_mismatch": "true"},
    )

    assert report["status"] == "match"
    census = report["device_census"]
    assert census["layout"] == census["reference"] == {"sg13_lv_nmos": 15}
    assert census["reference_source"] == {"SG13_LV_NMOS": source}
    assert unrecognised_device_gaps(report) == gaps
    item = _item_4(tmp_path, report)
    if gaps:
        assert item["status"] == "unmet", item
        assert item["reason"] == "runset_unrecognised_device", item
    else:
        assert item["status"] == "met", item


@pytest.mark.parametrize(
    ("first_width", "width", "fingers"),
    [
        ("{0.5u * 1}", "{0.5u * 1}", "{1 * 1}"),
        ("{0.5u * 1}", "{0.5u *1}", "{1 * 1}"),
        ("{0.5u * 1}", "{0.5u * 1}", "{1* 1}"),
        ('"0.5u * 1"', '"0.5u *1"', "{1 * 1}"),
        # The deck's MOS4 combiner drops ``ng`` and sums any ``w`` (#11149).
        ("{0.25u}", "{0.75u}", "2"),
    ],
    ids=[
        "same-text",
        "width-spacing",
        "ng-spacing",
        "double-quoted-width",
        "different-ng-and-width",
    ],
)
def test_cmos5l_split_rf_mos_cards_pass_signoff(
    runset, tmp_path, first_width, width, fingers
):
    sg13g2 = _pinned_runset("ihp-sg13g2")
    gds, cdl = _control(sg13g2, tmp_path, "rfmos_devices", "rfnmos")
    original = "MN1 D1 G1 S1 sub rfnmos w=1.0u l=0.72u ng=1 m=1"
    assert original in cdl.splitlines()
    split = (
        f"MN1 D1 G1 S1 sub rfnmos w={first_width} l=0.72u ng={{1 * 1}} m=1\n"
        f"MN1B D1 G1 S1 sub rfnmos w={width} l=0.72u ng={fingers} m=1"
    )
    report = _lvs(
        runset,
        tmp_path,
        gds,
        cdl.replace(original, split, 1),
        deck_vars={"ignore_top_ports_mismatch": "true"},
    )

    assert report["status"] == "match"
    census = report["device_census"]
    assert census["layout"] == census["reference"] == {"rfnmos": 15}
    assert census["reference_source"] == {"RFNMOS": 15}
    item = _item_4(tmp_path, report)
    assert item["status"] == "met", item


def test_cmos5l_rppd_calls_pair_with_the_layout(runset, tmp_path):
    gds, cdl = _control(runset, tmp_path, "res_devices", "rppd")
    native = _lvs(runset, tmp_path, gds, cdl)
    calls = sg._passives_as_calls(cdl, "rppd")
    assert sum(x.startswith("XR") for x in calls.splitlines()) == 84
    for deck in (None, "sg13cmos5l"):
        report = _lvs(runset, tmp_path, gds, calls, form="subckt-call", deck=deck)
        # Before the fix the generic ``R.. a b sub 0 rppd A= P=`` card made
        # none of the 84 resistors pair.
        devices = report["counts"]["devices"]
        assert devices["reference"] == devices["layout"] == devices["matched"] == 84
        _agrees_with_native(report, native)
        census = report["device_census"]
        assert {k.upper(): v for k, v in census["reference_source"].items()} == {
            k.upper(): v for k, v in census["reference"].items()
        }
        assert unrecognised_device_gaps(report) == []


def test_one_converted_rppd_call_pairs_with_its_native_siblings(runset, tmp_path):
    gds, cdl = _control(runset, tmp_path, "res_devices", "rppd")
    native = _lvs(runset, tmp_path, gds, cdl)
    mixed = sg._passives_as_calls(cdl, "rppd", {"Rp3"})
    assert "\nXRp3 net5 net6 sub rppd " in mixed  # the card really was converted
    swapped = _lvs(runset, tmp_path, gds, mixed, form="subckt-call")
    _agrees_with_native(swapped, native)


def _sides(area: float, perimeter: float) -> tuple[float, float]:
    """The ``(w, l)`` in metres whose ``w * l`` is ``area`` and ``2 * (w + l)``
    is ``perimeter`` -- what the symbol's ``a``/``p`` expressions state."""
    half = perimeter / 2
    root = math.sqrt(half * half - 4 * area)
    return (half - root) / 2, (half + root) / 2


def _pnp_as_calls(cdl: str, *, braces: bool) -> str:
    """Rewrite the control's ``pnpMPA`` ``Q`` cards as the symbol's xschem
    ``format``: ``a``/``p`` as the card's own suffixed values, or as the brace
    expressions a simulation export keeps (``a={ 1u * 2u } p={ ( 1u + 2u ) *
    2 }``, from the ``w``/``l`` whose area and perimeter they are)."""
    card = re.compile(r"(?i)^(Q\S*)\s+(\S+\s+\S+\s+\S+)\s+pnpMPA\s+(.*)$")
    out = []
    for line in cdl.splitlines():
        m = card.match(line)
        if not m:
            out.append(line)
            continue
        fields = dict(re.findall(r"(\w+)=(\S+)", m.group(3)))
        mult = f" m={fields['m']}" if "m" in fields else ""
        if braces:
            width, length = (
                f"{x * 1e6:.10g}u"
                for x in _sides(parse(fields["a"]), parse(fields["p"]))
            )
            geometry = f"a={{ {width} * {length} }} p={{ ( {width} + {length} ) * 2 }}"
        else:
            geometry = f"a={fields['a']} p={fields['p']}"
        out.append(f"X{m.group(1)} {m.group(2)} pnpMPA {geometry}{mult}")
    return "\n".join(out) + "\n"


@pytest.mark.parametrize("braces", [True, False], ids=["xschem_braces", "values"])
def test_pnpmpa_calls_pair_with_their_native_q_control(
    any_ihp_runset, tmp_path, braces
):
    runset = any_ihp_runset
    gds, cdl = _control(runset, tmp_path, "bjt_devices", "pnpMPA")
    native = _lvs(runset, tmp_path, gds, cdl)
    assert "PNPMPA" in native["device_census"]["reference"]
    calls = _pnp_as_calls(cdl, braces=braces)
    assert not [x for x in calls.splitlines() if x.startswith(("Q", "q"))]
    for deck in (None, runset.stem):
        report = _lvs(runset, tmp_path, gds, calls, form="subckt-call", deck=deck)
        # Before the fix the call stayed an ``X`` card, the reader dropped it,
        # and the reference census simply had no ``pnpMPA`` -- no finding.
        devices = report["counts"]["devices"]
        assert devices["reference"] == devices["layout"] == devices["matched"] > 0
        _agrees_with_native(report, native)


def test_unconvertible_pnpmpa_call_is_named_while_the_layout_declares_it(
    runset, tmp_path
):
    # The issue's silent symptom: the layout side declares ``pnpMPA``, the
    # reference call names it, and the declared-class exemption used to let
    # the lost card through. A bare ``a`` is not a number this conversion
    # assumes to be metres, so the call stays and the scan names it.
    gds, cdl = _control(runset, tmp_path, "bjt_devices", "pnpMPA")
    bare = _pnp_as_calls(cdl, braces=False).replace("a=2e-12", "a=2")
    assert "XQQ1 sub! PAD VDD pnpMPA a=2 p=6e-06 m=1" in bare
    report = _lvs(runset, tmp_path, gds, bare, form="subckt-call", deck="sg13cmos5l")
    assert report["device_census"]["layout"] == {"pnpMPA": 1, "ptap1": 1}
    assert "PNPMPA" not in report["device_census"]["reference"]
    found = _unresolved(report)
    assert [(m["circuit"]["reference"], m["instance"]["reference"]) for m in found] == [
        ("TOP", "QQ1")
    ]
    assert found[0]["subcircuit"]["reference"] == "PNPMPA"
    assert found[0]["severity"] == "error"
    assert report["status"] == "mismatch"
    assert report["reference_conversion"]["native_cards"] is True


def _pin_wires(tmp_path: Path) -> str:
    """Issue #9749's design-free layout: a ``TOP`` of two labelled Metal1
    wires, on the pin purpose this runset reads (``Metal1.pin``, 8/2)."""
    ly = kdb.Layout()
    ly.dbu = 0.001
    m1, pin = ly.layer(8, 0), ly.layer(8, 2)
    top = ly.create_cell("TOP")
    top.shapes(m1).insert(kdb.DBox(0, 0, 2000, 1000))
    top.shapes(m1).insert(kdb.DBox(4000, 0, 6000, 1000))
    top.shapes(pin).insert(kdb.Text("a", kdb.Trans(200, 200)))
    top.shapes(pin).insert(kdb.Text("b", kdb.Trans(4200, 200)))
    gds = str(tmp_path / "wires.gds")
    ly.write(gds)
    return gds


_R = "line 2, circuit top, R1 (R)"
_C = "line 2, circuit top, C1 (C)"
_IDEAL_REFERENCES = [
    ("R1 a b 1k m=1\n", [_R]),
    ("C1 a b 100p m=1\n", [_C]),
    ("R1 a b 1k m=1\nC1 a b 100p m=1\n", [_R, "line 3, circuit top, C1 (C)"]),
    ("C1 a b 100p m=1\nR1 a b 1k m=1\n", [_C, "line 3, circuit top, R1 (R)"]),
]


@pytest.mark.parametrize("form", ["plain-element", "subckt-call"])
@pytest.mark.parametrize(
    ("body", "named"), _IDEAL_REFERENCES, ids=["R", "C", "R_then_C", "C_then_R"]
)
def test_cmos5l_names_ideal_passives_before_the_reader_aborts(
    runset, tmp_path, form, body, named
):
    """Issue #9779: #9749's four references on the pinned sibling runset.
    Before the preflight covered this file name, a lone card vanished from
    the compare and the two mixed orders aborted the reader on an invalid
    terminal, and nothing named the card."""
    spice = ".subckt top a b\n" + body + ".ends\n"
    with pytest.raises(LvsError) as exc:
        _lvs(runset, tmp_path, _pin_wires(tmp_path), spice, form=form)
    lines = str(exc.value).splitlines()
    assert lines[0].startswith("sg13cmos5l.lvs reference ")
    found = [line for line in lines if line.startswith("line ")]
    assert [line.split(":")[0] for line in found] == named
    assert all("missing PDK model; " in line for line in found)


def _lvs_file(runset: Path, gds: str, ref: Path, **reference) -> dict:
    """``_lvs`` for a reference file the caller names, as ``--check --rerun``
    needs it: an input outside a checkout is not echoed in the report."""
    return run_lvs(
        json.dumps(
            {
                "engine": "klayout-runset",
                "deck_file": str(runset),
                "layout": {"file": gds, "top": "TOP"},
                "reference": {"netlist": str(ref), "top": "top", **reference},
            }
        )
    )


_IDEAL_POLICY = {
    "top": {
        "R1": {"model": "rppd", "substrate": "0", "w": "0.5u", "l": "1.675u"},
        "C1": {"model": "cap_cmim", "w": "1u", "l": "2u"},
    }
}


@pytest.mark.parametrize("form", ["plain-element", "subckt-call"])
def test_cmos5l_bound_ideal_passives_reach_the_reader_and_replay(
    runset, tmp_path, form
):
    """The reader takes both bound cards as their native classes: neither is
    dropped like a model-less card, and the pair no longer shares one class."""
    source = ".subckt top a b\nR1 a b 1k m=2\nC1 a b 100p\n.ends\n"
    ref = tmp_path / "ideal.sp"
    ref.write_text(source)
    gds = _pin_wires(tmp_path)
    report = _lvs_file(runset, gds, ref, form=form, ideal_passives=_IDEAL_POLICY)
    census = report["device_census"]["reference"]
    assert {k.lower(): v for k, v in census.items()} == {"rppd": 1, "cap_cmim": 1}
    assert report["reference_conversion"]["ideal_passives"] == _IDEAL_POLICY
    assert (
        report["environment"]["reference_sha256"]
        == hashlib.sha256(source.encode()).hexdigest()
    )
    committed = tmp_path / "report.json"
    committed.write_text(json.dumps(report))
    replay = rerun_lvs_report(str(committed), layout_path=gds, reference_path=str(ref))
    assert replay["status"] == "match", replay.get("drift")


def test_cmos5l_bound_ideal_resistor_pairs_with_its_native_siblings(runset, tmp_path):
    gds, cdl = _control(runset, tmp_path, "res_devices", "rppd")
    native = _lvs(runset, tmp_path, gds, cdl)
    card = "Rp3 net5 net6 sub rppd m=1 l=1.2u w=0.7u"
    assert card in cdl.splitlines()
    binding = {"model": "rppd", "substrate": "sub", "w": "0.7u", "l": "1.2u"}
    bound = _lvs(
        runset,
        tmp_path,
        gds,
        cdl.replace(card, "Rp3 net5 net6 1k m=1"),
        ideal_passives={"top": {"Rp3": binding}},
    )
    assert bound["reference_conversion"]["ideal_passives"] == {"top": {"Rp3": binding}}
    assert bound["device_census"]["reference"] == native["device_census"]["reference"]
    assert bound["counts"] == native["counts"]
    assert bound["category_counts"] == native["category_counts"]
    assert not _unresolved(bound)
    assert unrecognised_device_gaps(bound) == []
    devices = bound["counts"]["devices"]
    assert devices["reference"] == devices["layout"] == devices["matched"] == 84
