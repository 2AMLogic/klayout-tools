"""gf180mcu unsalicided `npolyf_u` / `nplus_u` / `pplus_u` resistors (issue #9403).

`res_extraction.lvs` at `f6eeac7` extracts five unsalicided (SAB-marked)
`RES_MK` device classes; the curated deck declared only `ppolyf_u` and its
high-sheet-rho siblings, so a correct body of any of the other three extracted
as no device -- a short between the heads plus a deck-coverage-gap warning.

Every fixture is the measured shape: a 12x1 um bar whose middle 6 um is
marked (L = 6 um, W = 1 um, 6 squares), contacted and labelled at both ends.
The issue's table is the contract:

- Poly2 + Nplus + SAB          -> `npolyf_u`, 6 x 310 = 1860 ohm
- Comp + Nplus + SAB           -> `nplus_u`, 6 x  60 =  360 ohm
- Comp + Pplus + SAB in Nwell  -> `pplus_u`, 6 x 185 = 1110 ohm

The first two tie `w` to the substrate; `pplus_u` lives in an Nwell and its
`w` is the well's contacted net, as the foundry runset's `nwell_con` has it.
The SAB-enclosed (SB.7 / SB.10 compliant) drawings are covered beside the
`ppolyf_u` ones in `tests/test_extract_gf180mcu_sab_resistor.py`.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import klayout_app, pdk
from klayout_tools.decks import history
from klayout_tools.decks.gf180mcu import EXTRACTION_DECK
from klayout_tools.extract import run_extract
from klayout_tools.lvs import run_lvs
from klayout_tools.pdk_models import resolve_device_bindings

_DBU_UM = 0.001
_SQUARES = 6.0  # 6 um marked segment / 1 um width

_COMP = (22, 0)
_POLY2 = (30, 0)
_NWELL = (21, 0)
_PPLUS = (31, 0)
_NPLUS = (32, 0)
_SAB = (49, 0)
_RESISTOR = (62, 0)
_RES_MK = (110, 5)
_DNWELL = (12, 0)
_DUALGATE = (55, 0)
_LVPWELL = (204, 0)
_LVS_COMMIT = "f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7"
_LVS_SOURCE = "libs.tech/klayout/tech/lvs/rule_decks/res_extraction.lvs"

#: class -> sheet rho (ohm/sq), `res_extraction.lvs`
_RHO = {"npolyf_u": 310.0, "nplus_u": 60.0, "pplus_u": 185.0}


def _box_um(x0: float, y0: float, x1: float, y1: float) -> kdb.Box:
    return kdb.Box(*(round(v / _DBU_UM) for v in (x0, y0, x1, y1)))


class _Fixture:
    """One `TOP` cell with the draw/label helpers every fixture below uses."""

    def __init__(self) -> None:
        self.layout = kdb.Layout()
        self.layout.dbu = _DBU_UM
        self.top = self.layout.create_cell("TOP")

    def draw(self, layer: tuple[int, int], box: kdb.Box) -> None:
        self.top.shapes(self.layout.layer(*layer)).insert(box)

    def label(self, layer: tuple[int, int], text: str, x: float, y: float) -> None:
        self.top.shapes(self.layout.layer(*layer)).insert(
            kdb.Text(text, kdb.Trans(round(x / _DBU_UM), round(y / _DBU_UM)))
        )

    def leads(self) -> None:
        """Two contacted, labelled heads -- the convention of every other
        gf180mcu resistor fixture, so each lead resolves to a named net."""
        self.draw((33, 0), _box_um(0.1, 0.3, 0.3, 0.7))  # Contact (head A)
        self.draw((33, 0), _box_um(11.7, 0.3, 11.9, 0.7))  # Contact (head B)
        self.draw((34, 0), _box_um(0.0, 0.2, 0.4, 0.8))  # Metal1 (head A pad)
        self.draw((34, 0), _box_um(11.6, 0.2, 12.0, 0.8))  # Metal1 (head B pad)
        self.label((34, 10), "RA", 0.2, 0.5)
        self.label((34, 10), "RB", 11.8, 0.5)

    def well_tap(self, net: str = "VDD") -> None:
        """A contacted n+ tie inside the Nwell: Comp + Nplus + Contact +
        Metal1, labelled ``net``."""
        self.draw(_COMP, _box_um(6.0, 1.5, 7.0, 2.5))
        self.draw(_NPLUS, _box_um(5.77, 1.27, 7.23, 2.73))
        self.draw((33, 0), _box_um(6.4, 1.9, 6.6, 2.1))
        self.draw((34, 0), _box_um(6.2, 1.7, 6.8, 2.3))
        self.label((34, 10), net, 6.5, 2.0)


def _npolyf(
    implant: tuple[int, int] = _NPLUS, *, sab: bool = True, extra: tuple = ()
) -> _Fixture:
    """A 12x1 um Poly2 bar, marked over the middle 6 um; ``implant``, the
    SAB and ``extra`` layers cover the body region."""
    fix = _Fixture()
    fix.draw(_POLY2, _box_um(0, 0, 12, 1))
    fix.draw(_RES_MK, _box_um(3, 0, 9, 1))
    over = _box_um(2.8, -0.2, 9.2, 1.2)
    fix.draw(implant, over)
    for layer in ((_SAB,) if sab else ()) + tuple(extra):
        fix.draw(layer, over)
    fix.leads()
    return fix


def _diffusion(
    implant: tuple[int, int],
    *,
    nwell: bool = False,
    tap: bool = False,
    sab: bool = True,
    extra: tuple = (),
) -> _Fixture:
    """A 12x1 um Comp bar, marked over the middle 6 um and implanted over its
    whole length (a diffusion resistor's heads are implanted too); the SAB
    and ``extra`` layers cover the body, optionally inside an Nwell with a
    contacted n+ tie."""
    fix = _Fixture()
    if nwell:
        fix.draw(_NWELL, _box_um(-2, -2, 14, 3.5))
    fix.draw(_COMP, _box_um(0, 0, 12, 1))
    fix.draw(_RES_MK, _box_um(3, 0, 9, 1))
    fix.draw(implant, _box_um(-0.23, -0.23, 12.23, 1.23))
    over = _box_um(2.8, -0.2, 9.2, 1.2)
    for layer in ((_SAB,) if sab else ()) + tuple(extra):
        fix.draw(layer, over)
    if tap:
        fix.well_tap()
    fix.leads()
    return fix


def _pplus_u(**kwargs) -> _Fixture:
    kwargs.setdefault("tap", True)
    return _diffusion(_PPLUS, nwell=True, **kwargs)


def _fixture_for(name: str, **kwargs) -> _Fixture:
    if name == "npolyf_u":
        return _npolyf(**kwargs)
    if name == "nplus_u":
        return _diffusion(_NPLUS, **kwargs)
    return _pplus_u(**kwargs)


def _extract(fix: _Fixture, tmp_path: Path, name: str) -> dict:
    path = str(tmp_path / f"{name}.gds")
    fix.layout.write(path)
    return run_extract(path, "gf180mcu")


def _one_device(report: dict, name: str) -> dict:
    assert report["device_counts"] == {name: 1}, report["warnings"]
    (device,) = report["devices"]
    assert device["class"] == name
    return device


def _assert_no_coverage_gap_warning(report: dict) -> None:
    """The issue's symptom: the marker is claimed by no declared class."""
    for warning in report["warnings"]:
        assert "deck-coverage gap" not in warning, warning
        assert "claimed by no declared resistor class" not in warning, warning


def _assert_no_resistor(report: dict) -> None:
    assert report["device_counts"] == {}, report["devices"]
    assert any("claimed by no declared" in w for w in report["warnings"])


# --------------------------------------------------------------------------- #
# Extraction: the issue's table
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("name", sorted(_RHO))
def test_class_extracts_one_device_at_its_sheet_rho(tmp_path: Path, name: str) -> None:
    """AC3/AC4: a correct body extracts as one device of its class with the
    drawn L/W and `R = squares * sheet_rho`, and the deck-coverage-gap and
    unclaimed-marker warnings the undeclared body used to raise are gone."""
    report = _extract(_fixture_for(name), tmp_path, name)
    _assert_no_coverage_gap_warning(report)

    device = _one_device(report, name)
    assert device["params"]["l_um"] == pytest.approx(6.0)
    assert device["params"]["w_um"] == pytest.approx(1.0)
    assert device["params"]["r_ohm"] == pytest.approx(_SQUARES * _RHO[name])
    assert {device["nets"]["a"], device["nets"]["b"]} == {"RA", "RB"}


@pytest.mark.parametrize("name", ["npolyf_u", "nplus_u"])
def test_substrate_classes_tie_w_to_the_substrate(tmp_path: Path, name: str) -> None:
    """`'W' => sub` for both: a third terminal on the deck's substrate
    global, as `ppolyf_u` has it."""
    device = _one_device(_extract(_fixture_for(name), tmp_path, name), name)
    assert device["nets"]["w"] == EXTRACTION_DECK.substrate_net


def test_pplus_u_w_is_the_contacted_nwell_net(tmp_path: Path) -> None:
    """`'W' => nwell_con`: the p+ diffusion resistor's bulk is the Nwell it
    sits in, named by that well's contacted n+ tie -- not the substrate."""
    device = _one_device(_extract(_pplus_u(), tmp_path, "pplus_u"), "pplus_u")
    assert device["nets"]["w"] == "VDD"


def test_pplus_u_without_a_tie_leaves_w_off_the_substrate(tmp_path: Path) -> None:
    """No tie drawn: `w` is an anonymous net of its own, never `vsubs`."""
    device = _one_device(_extract(_pplus_u(tap=False), tmp_path, "pplus_u"), "pplus_u")
    assert device["nets"]["w"] != EXTRACTION_DECK.substrate_net
    assert device["nets"]["w"] not in {"RA", "RB"}


# --------------------------------------------------------------------------- #
# Edge cases from the issue's test plan
# --------------------------------------------------------------------------- #


def test_pplus_u_needs_its_nwell(tmp_path: Path) -> None:
    """Upstream's body is `pcomp.and(nwell)`: p+ diffusion outside every well
    is a substrate tie, not this resistor."""
    _assert_no_resistor(_extract(_diffusion(_PPLUS), tmp_path, "pplus_no_nwell"))


def test_pplus_u_crossing_the_nwell_edge_extracts_nothing(tmp_path: Path) -> None:
    """Judged per whole body (`ResistorWell`): upstream clips such a body to
    its in-well part, which `pplus_cont` (`.inside(nwell)`) leaves one head
    short -- so it is no device here either, not a shorter resistor."""
    fix = _diffusion(_PPLUS)
    fix.draw(_NWELL, _box_um(-2, -2, 6, 3.5))  # the well edge bisects the body
    _assert_no_resistor(_extract(fix, tmp_path, "pplus_crossing"))


def test_nplus_u_body_over_nwell_extracts_nothing(tmp_path: Path) -> None:
    """`nplus_exclude` starts with `nwell`: n+ diffusion inside a well is a
    well tie, never `nplus_u`."""
    _assert_no_resistor(_extract(_diffusion(_NPLUS, nwell=True), tmp_path, "nplus"))


@pytest.mark.parametrize("name", sorted(_RHO))
def test_salicided_body_without_sab_stays_a_short(tmp_path: Path, name: str) -> None:
    """SAB is what separates these 60-310 ohm/sq devices from the ~6-7
    ohm/sq salicided ones; without it the bar stays ordinary interconnect."""
    report = _extract(_fixture_for(name, sab=False), tmp_path, f"{name}_salicided")
    _assert_no_resistor(report)
    # The two labelled heads are one net: the unrecognised body shorts them.
    assert any({"RA", "RB"} <= set(n["name"].split("|")) for n in report["nets"])


def test_head_butting_a_mos_source_drain_shares_its_net(tmp_path: Path) -> None:
    """A diffusion head is joined to the MOS source/drain layers: the NMOS
    drain island *is* the left head (no contact of its own beyond the head's),
    so the resistor terminal and the transistor drain are one named net."""
    fix = _fixture_for("nplus_u")
    fix.draw(_COMP, _box_um(-3.0, 0.0, 0.0, 1.0))  # extends the left head island
    fix.draw(_NPLUS, _box_um(-3.23, -0.23, 0.0, 1.23))
    fix.draw(_POLY2, _box_um(-1.5, -0.5, -0.5, 2.2))  # the NMOS gate
    fix.draw((33, 0), _box_um(-2.7, 0.3, -2.5, 0.7))  # source contact
    fix.draw((34, 0), _box_um(-2.9, 0.2, -2.3, 0.8))
    fix.label((34, 10), "S", -2.6, 0.5)
    fix.draw((33, 0), _box_um(-1.15, 1.6, -0.95, 1.8))  # gate contact
    fix.draw((34, 0), _box_um(-1.4, 1.5, -0.7, 1.9))
    fix.label((34, 10), "G", -1.0, 1.7)

    report = _extract(fix, tmp_path, "butted_head")

    assert report["device_counts"] == {"nfet": 1, "nplus_u": 1}
    (mos,) = [d for d in report["devices"] if d["class"] == "nfet"]
    assert (mos["nets"]["s"], mos["nets"]["d"], mos["nets"]["g"]) == ("S", "RA", "G")
    (resistor,) = [d for d in report["devices"] if d["class"] == "nplus_u"]
    assert {resistor["nets"]["a"], resistor["nets"]["b"]} == {"RA", "RB"}


def test_poly_implant_selects_ppolyf_u_or_npolyf_u(tmp_path: Path) -> None:
    """AC5: the same SAB + RES_MK poly body is `ppolyf_u` under Pplus and
    `npolyf_u` under Nplus; the two entries exclude each other's implant."""
    fix = _npolyf()
    fix.draw(_POLY2, _box_um(0, 4, 12, 5))
    fix.draw(_RES_MK, _box_um(3, 4, 9, 5))
    fix.draw(_PPLUS, _box_um(2.8, 3.8, 9.2, 5.2))
    fix.draw(_SAB, _box_um(2.8, 3.8, 9.2, 5.2))
    report = _extract(fix, tmp_path, "poly_implants")
    assert report["device_counts"] == {"npolyf_u": 1, "ppolyf_u": 1}
    values = {d["class"]: d["params"]["r_ohm"] for d in report["devices"]}
    assert values == {
        "npolyf_u": pytest.approx(_SQUARES * 310.0),
        "ppolyf_u": pytest.approx(_SQUARES * 350.0),
    }


def test_resistor_marked_poly_body_stays_the_high_sheet_class(tmp_path: Path) -> None:
    """AC5: `Resistor` (62/0) keeps routing a SAB poly body to the
    high-sheet-rho family -- `ppolyf_u_1k` under Pplus, and nothing at all
    under Nplus (`npoly_exclude` carries `resistor`)."""
    high = _npolyf(_PPLUS, extra=(_RESISTOR,))
    assert _extract(high, tmp_path, "resistor_marked")["device_counts"] == {
        "ppolyf_u_1k": 1
    }
    _assert_no_resistor(_extract(_npolyf(extra=(_RESISTOR,)), tmp_path, "npolyf_1k"))


@pytest.mark.parametrize("layer", [_DNWELL, _DUALGATE], ids=["dnwell", "dualgate"])
@pytest.mark.parametrize("name", sorted(_RHO))
def test_dnwell_and_dualgate_bodies_are_not_claimed(
    tmp_path: Path, name: str, layer: tuple[int, int]
) -> None:
    """`.not(dnwell)` heads every exclusion set (the `_dw` variants are not
    modelled); `dualgate` is excluded for both diffusion classes."""
    if layer == _DUALGATE and name == "npolyf_u":
        pytest.skip("`npoly_exclude` carries no dualgate term")
    fix = _fixture_for(name)
    fix.draw(layer, _box_um(2.0, -1.0, 10.0, 2.0))
    _assert_no_resistor(_extract(fix, tmp_path, f"{name}_{layer[0]}"))


# --------------------------------------------------------------------------- #
# The declaration: `klt deck devices` (AC2) and the runset predicates (AC1)
# --------------------------------------------------------------------------- #


def _resistor(name: str):
    return next(r for r in EXTRACTION_DECK.resistors if r.name == name)


def test_deck_devices_lists_each_class_with_its_lvs_provenance() -> None:
    by_name = {e["name"]: e for e in history.deck_devices("gf180mcu")["device_classes"]}
    for name, rho in _RHO.items():
        entry = by_name[name]
        assert entry["kind"] == "resistor"
        assert entry["topology"] == "overlap"
        assert (entry["marker"]["layer"], entry["marker"]["datatype"]) == _RES_MK
        provenance = entry["provenance"]
        assert provenance["source_path"] == _LVS_SOURCE
        assert provenance["rule_id"] == f"gf180mcu_fd_pr__{name}"
        assert provenance["commit"] == _LVS_COMMIT
        assert (
            provenance["source_repo"]
            == "google/globalfoundries-pdk-libs-gf180mcu_fd_pv"
        )
        assert _resistor(name).sheet_rho_ohm_sq == rho


def test_entries_transcribe_the_runset_predicates() -> None:
    """AC1: `res_derivations.lvs`'s `*_exclude` sets -- every member this
    deck carries a layer for -- as plain `requires`/`excludes`."""
    poly = _resistor("npolyf_u")
    assert (poly.body, poly.requires) == (_POLY2, (_NPLUS, _SAB))
    assert poly.excludes == (_COMP, _PPLUS, _RESISTOR, _DNWELL)

    nplus = _resistor("nplus_u")
    assert (nplus.body, nplus.requires) == (_COMP, (_NPLUS, _SAB))
    assert nplus.excludes == (_NWELL, _DUALGATE, _RESISTOR, _POLY2, _PPLUS, _DNWELL)

    pplus = _resistor("pplus_u")
    assert (pplus.body, pplus.requires) == (_COMP, (_PPLUS, _SAB))
    assert pplus.excludes == (_LVPWELL, _DUALGATE, _POLY2, _NPLUS, _RESISTOR, _DNWELL)
    assert pplus.well is not None
    assert (pplus.well.layer, pplus.well.inside) == (_NWELL, True)
    assert pplus.well.tap_requires == (_COMP, _NPLUS)  # `ntap = ncomp.and(nwell)`


def test_bulk_terminal_and_sab_enclosure_per_class() -> None:
    """`'W' => sub` for the substrate classes, the Nwell for `pplus_u`; and
    the #5889 field on all three -- SB.10 (poly) and SB.7 (diffusion) both
    mandate a 220 nm conductor band around SAB that would else merge the
    two heads into one terminal."""
    assert _resistor("npolyf_u").bulk_to_substrate
    assert _resistor("nplus_u").bulk_to_substrate
    assert not _resistor("pplus_u").bulk_to_substrate
    for name in _RHO:
        assert _resistor(name).terminal_enclosure_um == 0.22, name


# --------------------------------------------------------------------------- #
# LVS and the SPICE writer: the PDK's own three-pin `.subckt`s
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("name", sorted(_RHO))
def test_subckt_call_reference_matches_without_a_device_map(
    tmp_path: Path, name: str
) -> None:
    """A reference instantiating the PDK cell by its own name converts and
    matches the layout with no `device_map`, R/L/W compared."""
    bulk = "VDD" if name == "pplus_u" else EXTRACTION_DECK.substrate_net
    reference = tmp_path / "ref.spice"
    reference.write_text(
        f".subckt RES RA RB {bulk}\n"
        f"XR0 RA RB {bulk} {name} r_width=1e-6 r_length=6e-6 m=1\n"
        ".ends\n"
    )
    request = {
        "layout": {"file": str(tmp_path / "res.gds"), "deck": "gf180mcu"},
        "reference": {
            "netlist": str(reference),
            "top": "RES",
            "form": "subckt-call",
            "deck": "gf180mcu",
        },
        "options": {"compare_parameters": {name: ["R", "L", "W"]}},
    }
    _fixture_for(name).layout.write(request["layout"]["file"])
    report = run_lvs(json.dumps(request))
    assert report["status"] == "match", report["mismatches"]


def test_writer_binds_each_class_to_its_own_three_pin_subckt() -> None:
    """`sm141064.ngspice` declares `.subckt <name> 1 2 3 r_length=l
    r_width=w` for all three, so `--pdk` writes a bound three-terminal call
    -- `pplus_u`'s third pin included, although its bulk is the well."""
    bindings = resolve_device_bindings("gf180mcu", "gf180mcuD", EXTRACTION_DECK)
    for name in _RHO:
        binding = bindings[name]
        assert (binding.kind, binding.subckt) == ("resistor", name)
        assert binding.terminals == ("A", "B", "W")
        assert (binding.length_param, binding.width_param) == ("r_length", "r_width")


# --------------------------------------------------------------------------- #
# Native-runset cross-check (skipped without klayout + gf180mcuD)
# --------------------------------------------------------------------------- #


def _native_deck() -> str | None:
    if shutil.which("klayout") is None:
        return None
    try:
        return pdk.lvs_deck_file(variant="gf180mcuD")
    except pdk.PdkNotFoundError:
        return None


#: The classes whose `res_extraction.lvs` bulk terminal is `'W' => sub`.
#: `sub` is the deck's empty layer (`sub = tmp - tmp`), joined to the global
#: `SUB` only through `connect_global`. `pplus_u` binds `W` to the drawn
#: `nwell_con` instead, so it is not affected.
_SUB_BOUND_BULK = frozenset({"npolyf_u", "nplus_u"})

#: KLayout 0.30.9 (upstream issue #2345, "Substrate sequestration") fixed the
#: behaviour of empty layers in deep mode "which allows placing device
#: terminals on them". Measured on the same fixtures and the same deck: the
#: standalone binary at 0.28.16 (the apt version CI's
#: `native-extraction-cross-check` job installs) leaves `W` on an unconnected
#: net, `NC_1`, for both `sub`-bound classes; 0.30.12 puts it on `SUB`. The
#: 0.30.9 boundary is the changelog's, not a measurement: nothing between
#: 0.28.16 and 0.30.12 was run. A fail-closed default: a version that cannot be
#: read is treated as fixed, so the strict `SUB` assertion applies (the CI
#: oracle bump that retires this branch is #9466).
_EMPTY_LAYER_TERMINALS_FIXED_IN = (0, 30, 9)


def _native_binary_predates_empty_layer_terminals() -> bool:
    reported = klayout_app.klayout_app_version("klayout")
    if reported is None:
        return False
    parts = tuple(int(p) for p in reported.split("."))
    return parts < _EMPTY_LAYER_TERMINALS_FIXED_IN


@pytest.mark.skipif(_native_deck() is None, reason="no klayout/gf180mcuD install")
@pytest.mark.parametrize("name", sorted(_RHO))
def test_r_and_w_match_the_native_deck(tmp_path: Path, name: str) -> None:
    """The real `gf180mcu.lvs` extracts the same fixture as the same class
    at the same R and L/W, with `W` on the same net.

    The `W` net is the one half of that agreement a KLayout version can
    withhold: for the two `sub`-bound classes it is `SUB` only on a binary
    at 0.30.9 or later (see `_EMPTY_LAYER_TERMINALS_FIXED_IN`); below that
    the deck leaves it unconnected and the test pins exactly that."""
    from helpers.extract_klayout_oracle import run_extract_klayout_engine

    path = str(tmp_path / f"{name}.gds")
    _fixture_for(name).layout.write(path)
    compiled = _one_device(run_extract(path, "gf180mcu"), name)
    native = run_extract_klayout_engine(
        path, _native_deck(), timeout_s=120.0, bare_length_area_units=False
    )
    assert native["device_counts"] == {name.upper(): 1}
    (device,) = native["devices"]
    assert device["params"]["R"] == pytest.approx(compiled["params"]["r_ohm"])
    assert (device["params"]["L"], device["params"]["W"]) == (
        pytest.approx(compiled["params"]["l_um"]),
        pytest.approx(compiled["params"]["w_um"]),
    )
    bulk = device["nets"]["W"]
    if name in _SUB_BOUND_BULK and _native_binary_predates_empty_layer_terminals():
        # The deck's own netlist, on a KLayout that cannot place a terminal on
        # the empty `sub` layer: the bulk comes back unconnected. Pinned, not
        # skipped, so a binary that changes either way is noticed.
        assert bulk.startswith("NC_"), bulk
    else:
        assert bulk == ("VDD" if name == "pplus_u" else "SUB")
