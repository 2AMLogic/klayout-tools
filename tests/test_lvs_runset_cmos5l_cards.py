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
"""

from __future__ import annotations

import json
import math
import re
import shutil
from pathlib import Path

import klayout.db as kdb
import pytest

import test_lvs_runset_sg13g2_cards as sg
from klayout_tools._spice_number import parse
from klayout_tools.lvs import run_lvs
from klayout_tools.signoff_runset import PINNED_RUNSETS, unrecognised_device_gaps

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


def _lvs(runset: Path, tmp_path: Path, gds: str, spice: str, **reference) -> dict:
    ref = tmp_path / f"ref_{abs(hash(spice))}.sp"
    ref.write_text(spice)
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
