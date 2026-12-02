"""gf180mcu 6.0 V-area high-sheet-rho poly resistors (issue #8351).

The foundry runset splits the `Resistor`-marked poly body on Dualgate (55/0):
`ppolyf_u_h` is `.not(dualgate)` and extracts as `ppolyf_u_{1k,2k,3k}`, while
`ppolyf_u_6p0_h` is `.and(dualgate)` and extracts as `ppolyf_u_{1k,2k,3k}_6p0`,
both under the same `POLY_RES` selection. Before #8351 the curated deck ignored
Dualgate, so a 6 V body extracted as the 3.3 V class and the converter refused
the `_6p0` names; aliasing them onto the base classes would have let a 6 V
reference match a 3.3 V layout. These tests pin the voltage-area and
sheet-rho controls in each `poly_res` selection mode, plus a native-runset
cross-check of the same six extractions when a real gf180mcuD install and a
`klayout` binary are available. DNWELL variants (`_dw`) are #8355.

Issue #8554 adds the SPICE-writer side of the same split: the foundry runset
names `ppolyf_u_3k_6p0`, but the installed ngspice library declares no such
`.subckt`, so the writer must leave it unbound while the converter keeps
reading it.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import pdk, pdk_models
from klayout_tools.decks import get_extraction_deck, get_unmodeled_voltage_markers
from klayout_tools.extract import run_extract
from klayout_tools.lvs import run_lvs
from klayout_tools.netlist_normalize import convert_reference_netlist
from klayout_tools.pdk_models import (
    build_device_binding_map,
    known_device_subckt_names,
    resolve_device_bindings,
)

_DBU_UM = 0.001
_SIDE_UM = 4.0  # 4 um x 4 um body -> 1 square, R == sheet rho
_RHO = {"1k": 1000.0, "2k": 2000.0, "3k": 3000.0}
_FLAVOURS = ("1k", "2k", "3k")
_DUALGATE = (55, 0)


def _box(x0: float, y0: float, x1: float, y1: float) -> kdb.Box:
    return kdb.Box(*(round(v / _DBU_UM) for v in (x0, y0, x1, y1)))


def _draw_resistor(
    layout: kdb.Layout, top: kdb.Cell, y0: float, pins: tuple[str, str], dualgate: bool
) -> None:
    """One 4x4 um high-sheet-rho body at height `y0` with contacted, labelled
    leads -- the same SAB + Resistor narrowing the installed PCell draws,
    optionally inside Dualgate (the 5/6 V PCell)."""

    def draw(layer: tuple[int, int], box: kdb.Box) -> None:
        top.shapes(layout.layer(*layer)).insert(box)

    draw((30, 0), _box(0, y0, 12, y0 + _SIDE_UM))  # Poly2 bar
    draw((110, 5), _box(4, y0, 8, y0 + _SIDE_UM))  # RES_MK -> L = 4 um
    marked = _box(3.8, y0 - 0.2, 8.2, y0 + _SIDE_UM + 0.2)
    for layer in ((49, 0), (62, 0)) + ((_DUALGATE,) if dualgate else ()):
        draw(layer, marked)  # SAB, Resistor[, Dualgate]
    for x, name in ((1.0, pins[0]), (11.0, pins[1])):
        draw((33, 0), _box(x - 0.11, y0 + 1.89, x + 0.11, y0 + 2.11))  # Contact
        draw((34, 0), _box(x - 0.4, y0 + 1.6, x + 0.4, y0 + 2.4))  # Metal1
        top.shapes(layout.layer(34, 10)).insert(
            kdb.Text(name, kdb.Trans(round(x / _DBU_UM), round((y0 + 2) / _DBU_UM)))
        )


def _write_gds(path: Path, *dualgates: bool) -> str:
    """One resistor per entry of `dualgates`, pins RA/RB, RC/RD, ..."""
    layout = kdb.Layout()
    layout.dbu = _DBU_UM
    top = layout.create_cell("RES")
    for i, dualgate in enumerate(dualgates):
        pins = (chr(ord("A") + 2 * i), chr(ord("B") + 2 * i))
        _draw_resistor(layout, top, i * 8.0, (f"R{pins[0]}", f"R{pins[1]}"), dualgate)
    layout.write(str(path))
    return str(path)


def _class(flavour: str, dualgate: bool) -> str:
    return f"ppolyf_u_{flavour}" + ("_6p0" if dualgate else "")


def _extract(gds: str, tmp_path: Path, poly_res: str | None) -> dict:
    options = None if poly_res is None else {"poly_res": poly_res}
    return run_extract(
        gds,
        "gf180mcu",
        output=str(tmp_path / f"out_{poly_res}.spice"),
        deck_options=options,
    )


# --------------------------------------------------------------------------- #
# Extraction: voltage area from Dualgate, sheet rho from `poly_res`
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("poly_res", [None, *_FLAVOURS])
@pytest.mark.parametrize("dualgate", [False, True], ids=["3v3", "6v0"])
def test_dualgate_selects_6p0_class_in_every_poly_res_mode(
    tmp_path: Path, poly_res: str | None, dualgate: bool
) -> None:
    """AC1: a Dualgate body extracts as `ppolyf_u_<n>k_6p0` at the selected
    sheet rho (default `1k`); the same body without Dualgate is unchanged."""
    gds = _write_gds(tmp_path / "res.gds", dualgate)
    flavour = poly_res or "1k"
    report = _extract(gds, tmp_path, poly_res)

    assert report["device_counts"] == {_class(flavour, dualgate): 1}
    (device,) = report["devices"]
    assert device["params"]["r_ohm"] == pytest.approx(_RHO[flavour])
    assert {device["nets"]["a"], device["nets"]["b"]} == {"RA", "RB"}


@pytest.mark.parametrize("poly_res", _FLAVOURS)
def test_mixed_voltage_layout_keeps_both_classes(tmp_path: Path, poly_res: str) -> None:
    """One 3.3 V and one 6 V body in the same cell stay distinct classes."""
    report = _extract(_write_gds(tmp_path / "mix.gds", False, True), tmp_path, poly_res)
    assert report["device_counts"] == {
        _class(poly_res, False): 1,
        _class(poly_res, True): 1,
    }


def test_deck_declares_6p0_family_beside_the_3v3_family() -> None:
    """Two separate `poly_res` families: grouping is per voltage area (the
    DNWELL `_dw` families of #8355 are pinned in `test_gf180mcu_ppolyf_dw.py`)."""
    names = {
        r.name: [f.name for f in r.flavours]
        for r in get_extraction_deck("gf180mcu").resistors
        if r.flavour_option == "poly_res" and not r.name.endswith("_dw")
    }
    assert names == {
        "ppolyf_u_1k": ["ppolyf_u_1k", "ppolyf_u_2k", "ppolyf_u_3k"],
        "ppolyf_u_1k_6p0": ["ppolyf_u_1k_6p0", "ppolyf_u_2k_6p0", "ppolyf_u_3k_6p0"],
    }


# --------------------------------------------------------------------------- #
# Reference converter + LVS controls
# --------------------------------------------------------------------------- #


def test_converter_knows_every_6p0_name_for_gf180mcu_only() -> None:
    known = known_device_subckt_names()
    for flavour in _FLAVOURS:
        deck_name, lookup = known[f"ppolyf_u_{flavour}_6p0"]
        assert deck_name == "gf180mcu"
        assert lookup.kind == "resistor"
        assert lookup.device_class == f"ppolyf_u_{flavour}_6p0"


def _lvs(
    tmp_path: Path,
    gds: str,
    ref_classes: tuple[str, ...],
    poly_res: str,
    *,
    length_um: float = _SIDE_UM,
    compare_r: bool = False,
) -> dict:
    """`klt lvs` with a subckt-call reference naming one PDK cell per resistor
    in `ref_classes`, with no `device_map`; `compare_r` additionally names
    `R`/`L`/`W` in `options.compare_parameters`, which computes each
    reference `R` from its call's `r_length`/`r_width` through the deck."""
    sub = get_extraction_deck("gf180mcu").substrate_net
    pins = " ".join(
        f"R{chr(65 + 2 * i)} R{chr(66 + 2 * i)}" for i in range(len(ref_classes))
    )
    cards = "\n".join(
        f"XR{i} R{chr(65 + 2 * i)} R{chr(66 + 2 * i)} {sub} {cls} "
        f"r_width={_SIDE_UM}e-6 r_length={length_um}e-6 m=1"
        for i, cls in enumerate(ref_classes)
    )
    ref = tmp_path / "ref.spice"
    ref.write_text(f".subckt RES {pins} {sub}\n{cards}\n.ends\n")
    request: dict = {
        "layout": {
            "file": gds,
            "deck": "gf180mcu",
            "deck_options": {"poly_res": poly_res},
        },
        "reference": {
            "netlist": str(ref),
            "top": "RES",
            "form": "subckt-call",
            "deck": "gf180mcu",
        },
    }
    if compare_r:
        request["options"] = {
            "compare_parameters": {cls: ["R", "L", "W"] for cls in ref_classes}
        }
    return run_lvs(json.dumps(request))


@pytest.mark.parametrize("poly_res", _FLAVOURS)
@pytest.mark.parametrize("dualgate", [False, True], ids=["3v3", "6v0"])
def test_native_class_name_matches_its_own_voltage_area(
    tmp_path: Path, poly_res: str, dualgate: bool
) -> None:
    """AC2: each PDK cell name, `_6p0` included, converts and matches the
    layout drawn for it under the matching `poly_res` selection."""
    gds = _write_gds(tmp_path / "res.gds", dualgate)
    report = _lvs(tmp_path, gds, (_class(poly_res, dualgate),), poly_res)
    assert report["status"] == "match"


@pytest.mark.parametrize("poly_res", _FLAVOURS)
@pytest.mark.parametrize("layout_dualgate", [False, True], ids=["3v3", "6v0"])
def test_voltage_control_other_area_is_a_class_mismatch(
    tmp_path: Path, poly_res: str, layout_dualgate: bool
) -> None:
    """AC3: the voltage control. A 6 V name against the 3.3 V layout, and a
    3.3 V name against the Dualgate layout, both fail at the same sheet rho
    -- the silent false match that aliasing `_6p0` onto the base class gave."""
    gds = _write_gds(tmp_path / "res.gds", layout_dualgate)
    report = _lvs(tmp_path, gds, (_class(poly_res, not layout_dualgate),), poly_res)
    assert report["status"] == "mismatch"
    assert "device.class_family_unsatisfiable" not in report["category_counts"]


@pytest.mark.parametrize("dualgate", [False, True], ids=["3v3", "6v0"])
def test_sheet_control_other_flavour_is_a_mismatch(
    tmp_path: Path, dualgate: bool
) -> None:
    """The sheet control: the same voltage area at another sheet rho still
    fails, and the flavour warning points at the value that would select it."""
    gds = _write_gds(tmp_path / "res.gds", dualgate)
    report = _lvs(tmp_path, gds, (_class("2k", dualgate),), "1k")
    assert report["status"] == "mismatch"
    warning = next(
        m for m in report["mismatches"] if m["category"] == "device.flavour_mismatch"
    )
    assert warning["details"]["selected_class"] == _class("1k", dualgate)
    assert warning["details"]["suggested_value"] == "2k"


@pytest.mark.parametrize("poly_res", _FLAVOURS)
def test_mixed_voltage_reference_is_satisfiable(tmp_path: Path, poly_res: str) -> None:
    """AC4: one 3.3 V and one 6 V resistor of the same flavour are different
    geometry, not one unsatisfiable family, and match a layout with both."""
    gds = _write_gds(tmp_path / "mix.gds", False, True)
    classes = (_class(poly_res, False), _class(poly_res, True))
    report = _lvs(tmp_path, gds, classes, poly_res)
    assert report["status"] == "match"
    assert "device.class_family_unsatisfiable" not in report["category_counts"]
    assert "device.flavour_mismatch" not in report["category_counts"]


# --------------------------------------------------------------------------- #
# SPICE writer binding vs. the installed ngspice inventory (issue #8554)
# --------------------------------------------------------------------------- #

#: Every poly-resistor class the `--pdk` writer binds. The foundry runset
#: also names `ppolyf_u_3k_6p0`, but the installed `sm141064.ngspice` declares
#: no such `.subckt`, so that one stays unbound.
_WRITER_BOUND_POLY = frozenset(
    (
        "ppolyf_u",
        "ppolyf_u_1k",
        "ppolyf_u_2k",
        "ppolyf_u_3k",
        "ppolyf_u_1k_6p0",
        "ppolyf_u_2k_6p0",
    )
)


def _fake_pdk_install(tmp_path: Path) -> str:
    """A fabricated gf180mcuD install root. Only `find_pdk`'s directory probe
    is exercised by the writer (the curated binding table reads nothing off
    disk), so these tests do not need the real PDK and run on a CI runner."""
    root = tmp_path / "pdk_install"
    (root / "gf180mcuD" / "libs.tech").mkdir(parents=True)
    return str(root)


def _pdk_spice(tmp_path: Path, poly_res: str) -> list[str]:
    """The `X` cards `klt extract --pdk gf180mcuD --deck-option poly_res=…`
    writes for one Dualgate 4x4 um body."""
    output = tmp_path / "pdk.spice"
    run_extract(
        _write_gds(tmp_path / "res.gds", True),
        "gf180mcu",
        output=str(output),
        pdk_variant="gf180mcuD",
        pdk_root=_fake_pdk_install(tmp_path),
        deck_options={"poly_res": poly_res},
    )
    return [line.strip() for line in output.read_text().splitlines() if line[:1] == "X"]


@pytest.mark.parametrize("poly_res", _FLAVOURS)
def test_unmodelled_3k_6p0_is_not_writer_bound(poly_res: str) -> None:
    """AC1: `ppolyf_u_3k_6p0` is in neither the writer table nor
    `resolve_device_bindings`; every other poly class the selection declares
    stays bound."""
    table = pdk_models._RESISTOR_MODEL_TABLE[("gf180mcu", "gf180mcu")]
    assert {name for name in table if name.startswith("ppolyf_u")} == _WRITER_BOUND_POLY
    deck = get_extraction_deck("gf180mcu", deck_options={"poly_res": poly_res})
    bindings = resolve_device_bindings("gf180mcu", "gf180mcuD", deck)
    declared = {r.name for r in deck.resistors if r.name.startswith("ppolyf_u")}
    unmodelled = {"ppolyf_u_3k_6p0", *(n for n in declared if n.endswith("_dw"))}
    assert "ppolyf_u_3k_6p0" not in bindings
    assert declared & set(bindings) == declared - unmodelled


@pytest.mark.parametrize("poly_res", ["1k", "2k"])
def test_modelled_6p0_classes_write_pdk_bound_calls(
    tmp_path: Path, poly_res: str
) -> None:
    """AC1: the two `_6p0` classes the library does declare are still written
    as `--pdk`-bound `r_length`/`r_width` calls."""
    assert _pdk_spice(tmp_path, poly_res) == [
        f"X$1 RA RB vsubs {_class(poly_res, True)} r_length=4U r_width=4U"
    ]


def test_unmodelled_3k_6p0_writes_the_unbound_three_terminal_card(
    tmp_path: Path,
) -> None:
    """AC3: the unbound card keeps the runset class name with the measured
    value and geometry (issue #1157's `X` form -- ngspice `R` takes two
    nodes), so the netlist fails loudly on the missing subcircuit instead of
    binding a 3.3 V model or a subcircuit the library lacks."""
    assert _pdk_spice(tmp_path, "3k") == [
        "X$1 RA RB vsubs ppolyf_u_3k_6p0 r=3000 L=4U W=4U"
    ]


def test_unmodelled_3k_6p0_is_still_read_with_its_geometry() -> None:
    """AC2: not writer-bound, but both ingestion tables still resolve the
    runset name and read `r_length`/`r_width` from the call; `efuse` stays
    geometry-free."""
    bindings = build_device_binding_map("gf180mcu")
    lookup = bindings["ppolyf_u_3k_6p0"]
    assert (lookup.kind, lookup.device_class) == ("resistor", "ppolyf_u_3k_6p0")
    assert (lookup.length_param, lookup.width_param) == ("r_length", "r_width")
    assert known_device_subckt_names()["ppolyf_u_3k_6p0"] == ("gf180mcu", lookup)
    assert (bindings["efuse"].length_param, bindings["efuse"].width_param) == (
        None,
        None,
    )
    text = convert_reference_netlist(
        ".subckt RES RA RB vsubs\n"
        "XR0 RA RB vsubs ppolyf_u_3k_6p0 r_width=4e-6 r_length=4e-6 m=1\n"
        ".ends\n",
        deck="gf180mcu",
    ).text
    assert "R0 RA RB vsubs 0 ppolyf_u_3k_6p0 L=4U W=4U" in text


def test_unmodelled_3k_6p0_lvs_computes_r_from_the_call_geometry(
    tmp_path: Path,
) -> None:
    """AC2, LVS side: with `R` named in `compare_parameters`, the runset name
    resolves and the reference `R` comes from the call's `r_length`/`r_width`
    through the deck (no placeholder): the matching geometry compares clean,
    and a differing `r_length` is a `device.property` mismatch."""
    gds = _write_gds(tmp_path / "res.gds", True)
    matched = _lvs(tmp_path, gds, ("ppolyf_u_3k_6p0",), "3k", compare_r=True)
    assert matched["status"] == "match"
    assert "device.placeholder_value" not in matched["category_counts"]
    other_length = _lvs(
        tmp_path, gds, ("ppolyf_u_3k_6p0",), "3k", compare_r=True, length_um=8.0
    )
    assert other_length["status"] == "mismatch"
    assert "device.property" in other_length["category_counts"]


def _gf180mcu_ngspice_dir() -> Path | None:
    """The installed gf180mcuD `libs.tech/ngspice`, or `None` without one."""
    try:
        ngspice = pdk.find_pdk(variant="gf180mcuD")["assets"]["ngspice"]
    except pdk.PdkNotFoundError:
        return None
    return Path(ngspice) if ngspice else None


_NGSPICE_DIR = _gf180mcu_ngspice_dir()


@pytest.mark.skipif(_NGSPICE_DIR is None, reason="needs a gf180mcuD install")
def test_every_writer_bound_resistor_is_declared_by_the_installed_pdk() -> None:
    """AC4: `pdk_models`' writing-direction invariant -- every gf180mcu
    resistor the `--pdk` writer may call has a `.subckt` in the installed
    ngspice model library. Before #8554 `ppolyf_u_3k_6p0` was the one gap."""
    declared: set[str] = set()
    for path in _NGSPICE_DIR.rglob("*.ngspice"):
        declared.update(
            name.lower()
            for name in re.findall(
                r"(?im)^\s*\.subckt\s+(\S+)", path.read_text(errors="replace")
            )
        )
    bound = pdk_models._RESISTOR_MODEL_TABLE[("gf180mcu", "gf180mcu")].values()
    missing = sorted({name.lower() for name in bound} - declared)
    assert missing == [], f"writer-bound but undeclared under {_NGSPICE_DIR}: {missing}"


def test_dualgate_coverage_warning_names_the_6p0_resistor_selection() -> None:
    """AC5: the JSON-visible `klt drc` coverage warning lists the `_6p0` poly
    resistors Dualgate selects and no longer calls the MOS binding its whole
    device role."""
    description = get_unmodeled_voltage_markers("gf180mcu")[(55, 0)]
    assert "ppolyf_u_{1k,2k,3k}_6p0" in description
    assert "only" not in description


# --------------------------------------------------------------------------- #
# Native runset cross-check (skipped without klayout + gf180mcuD)
# --------------------------------------------------------------------------- #


def _native_deck() -> str | None:
    if shutil.which("klayout") is None:
        return None
    try:
        return pdk.lvs_deck_file(variant="gf180mcuD")
    except pdk.PdkNotFoundError:
        return None


_NATIVE_DECK = _native_deck()


@pytest.mark.skipif(_NATIVE_DECK is None, reason="needs klayout + a gf180mcuD install")
@pytest.mark.parametrize("poly_res", _FLAVOURS)
@pytest.mark.parametrize("dualgate", [False, True], ids=["3v3", "6v0"])
def test_class_and_r_agree_with_native_runset(
    tmp_path: Path, poly_res: str, dualgate: bool
) -> None:
    """The foundry runset extracts the same class and R as the curated deck
    for each voltage area and `poly_res` value (six of the nine foundry
    extractions in #8351; the three DNWELL ones are #8355)."""
    from helpers.extract_klayout_oracle import run_extract_klayout_engine

    gds = _write_gds(tmp_path / "res.gds", dualgate)
    compiled = _extract(gds, tmp_path, poly_res)
    native = run_extract_klayout_engine(
        gds,
        _NATIVE_DECK,
        timeout_s=120.0,
        extra_rd={"poly_res": poly_res},
        bare_length_area_units=False,
    )
    assert native["device_count"] == 1, native["device_counts"]
    (device,) = native["devices"]
    assert len(compiled["devices"]) == 1
    compiled_class = compiled["devices"][0]["class"]
    assert compiled_class == device["class"].lower()
    assert compiled_class == _class(poly_res, dualgate)
    assert device["params"]["R"] == pytest.approx(
        compiled["devices"][0]["params"]["r_ohm"]
    )
