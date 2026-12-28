"""`klt erc --deck`: a drawn poly resistor's terminal-enclosure band is
severed the way `klt extract` severs it (issue #11508).

An SB.10-compliant gf180mcu resistor (`poly2.enclosing.sab.1`: Poly2 220 nm
beyond SAB) is drawn with unmarked Poly2 wrapping its recognised body. That
band touches both leads, so a connectivity model that subtracts only the
body reads one resistor as a wire between its terminals -- merging every
gate net that reaches either one, and shorting two supplies it spans.
`klt extract` already severs those band flanks (#5889,
`sever_terminal_enclosure_bands`); these tests gate `klt erc` applying the
same function to the conductor it walks, and pin the deliberately unchanged
cases: no `--deck`, and a role a hand-declared `devices[]` entry wins.
"""

from __future__ import annotations

import json

import klayout.db as kdb

from klayout_tools._layout import region
from klayout_tools.cli import main
from klayout_tools.decks import get_extraction_deck
from klayout_tools.erc import run_erc
from klayout_tools.erc_deck_devices import _deck_device_cuts
from klayout_tools.extract_passive_regions import device_cut_conductors

DBU = 0.001
HALO = 0.22  # SB.10 / poly2.enclosing.sab.1, 220 nm
_POLY, _CONTACT, _MET1, _LABEL = (30, 0), (33, 0), (34, 0), (34, 5)
_RES_MK, _PPLUS, _SAB, _RESISTOR = (110, 5), (31, 0), (49, 0), (62, 0)
_ROLE_LAYERS = {"poly": _POLY}
_BODY_UM2 = 6.0  # the 6 x 1 um recognised body, `body_area_um2`


def _um(value: float) -> int:
    return int(round(value / DBU))


def _box(x0: float, y0: float, x1: float, y1: float) -> kdb.Box:
    return kdb.Box.new(_um(x0), _um(y0), _um(x1), _um(y1))


def _draw(
    path,
    *,
    halo: float = HALO,
    bodies: tuple[tuple[float, float], ...] = ((2.0, 8.0),),
    names: tuple[str, ...] = ("RA", "RB"),
    high_sheet: bool = False,
    bypass: bool = False,
) -> tuple[kdb.Layout, kdb.Cell]:
    """One Poly2 bar at y=[0.3, 0.7] carrying each 1 um tall resistor body
    in ``bodies`` (an ``(x0, x1)`` span), its conductor extended ``halo``
    beyond the RES_MK + Pplus + SAB marker on every edge, and a labelled
    Metal1 head contacting the bar before, between and after the bodies.

    ``high_sheet`` adds the `Resistor` layer, which turns the same marker
    into `ppolyf_u_1k` (`ppolyf_u` excludes it). ``bypass`` draws a Metal1
    wire between the outer heads: a real short past the resistor."""
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("TOP")
    conductor_layers = (_POLY, _CONTACT, _MET1, _LABEL)
    marker_layers = (_RES_MK, _PPLUS, _SAB, _RESISTOR)
    layers = {layer: layout.layer(*layer) for layer in conductor_layers}
    markers = {layer: layout.layer(*layer) for layer in marker_layers}

    top.shapes(layers[_POLY]).insert(
        _box(bodies[0][0] - 1.5, 0.3, bodies[-1][1] + 1.5, 0.7)
    )
    for x0, x1 in bodies:
        top.shapes(layers[_POLY]).insert(_box(x0 - halo, -halo, x1 + halo, 1 + halo))
        marker = _box(x0, 0.0, x1, 1.0)
        for layer in (_RES_MK, _PPLUS, _SAB):
            top.shapes(markers[layer]).insert(marker)
        if high_sheet:
            top.shapes(markers[_RESISTOR]).insert(marker)

    heads = [bodies[0][0] - 1.0]
    heads += [
        (right[1] + left[0]) / 2
        for right, left in zip(bodies, bodies[1:], strict=False)
    ]
    heads.append(bodies[-1][1] + 1.0)
    assert len(heads) == len(names)
    for centre, name in zip(heads, names, strict=True):
        top.shapes(layers[_MET1]).insert(_box(centre - 0.5, 0.0, centre + 0.5, 1.0))
        top.shapes(layers[_CONTACT]).insert(
            _box(centre - 0.15, 0.35, centre + 0.15, 0.65)
        )
        top.shapes(layers[_LABEL]).insert(
            kdb.Text(name, kdb.Trans(_um(centre), _um(0.5)))
        )
    if bypass:
        top.shapes(layers[_MET1]).insert(
            _box(heads[0] + 0.5, 0.4, heads[-1] - 0.5, 0.6)
        )
    layout.write(str(path))
    return layout, top


def _spec(names: tuple[str, ...], *, kind: str = "signal", devices=None) -> dict:
    spec: dict = {
        "stackup": [
            {"name": "poly", "layer": "30/0", "role": "gate"},
            {"name": "met1", "layer": "34/0", "label_layer": "34/5"},
        ],
        "vias": [{"name": "contact", "layer": "33/0", "between": ["poly", "met1"]}],
        "nets": [{"name": name, "kind": kind} for name in names],
    }
    if devices is not None:
        spec["devices"] = devices
    return spec


def _run(
    tmp_path, *, deck="gf180mcu", kind="signal", devices=None, name="sb10", **draw
):
    gds = tmp_path / f"{name}.gds"
    spec = tmp_path / f"{name}.erc.json"
    names = draw.get("names", ("RA", "RB"))
    _draw(gds, **draw)
    spec.write_text(json.dumps(_spec(names, kind=kind, devices=devices)))
    return run_erc(str(gds), str(spec), deck=deck)


def _gate_nets(report) -> list[str | None]:
    return [gate["net"] for gate in report["gates"]]


# --------------------------------------------------------------------------- #
# `klt erc --deck gf180mcu` on the SB.10 layout: the head nets stay distinct
# --------------------------------------------------------------------------- #


def test_sb10_band_keeps_the_head_nets_as_two_distinct_gates(tmp_path):
    """AC: the SB.10 layout reports the same `gate_count` and `gates[].net`
    set as the body-sized-marker control."""
    control = _run(tmp_path, halo=0.0, name="control")
    sb10 = _run(tmp_path, name="sb10")

    assert _gate_nets(control) == ["RA", "RB"]
    assert sb10["gate_count"] == control["gate_count"] == 2
    assert _gate_nets(sb10) == ["RA", "RB"]
    assert sb10["erc_findings"] == []
    assert sb10["erc_status"] == "clean"


def test_sb10_band_between_supplies_reports_no_false_short(tmp_path):
    """AC: with `RA`/`RB` declared supplies, the band is no longer read as
    a poly path between them."""
    report = _run(tmp_path, kind="supply", name="supplies")

    assert [f["rule"] for f in report["erc_findings"]] == []
    assert report["erc_status"] == "clean"
    assert report["gate_count"] == 2


def test_sb10_real_short_between_supplies_is_still_reported(tmp_path):
    """AC: a Metal1 wire bypassing the resistor is a genuine short, and
    severing the band must not hide it."""
    report = _run(tmp_path, kind="supply", bypass=True, name="bypass")

    assert [f["rule"] for f in report["erc_findings"]] == ["erc.supply_short"]
    assert report["gate_count"] == 1
    assert _gate_nets(report) == ["RA,RB"]


def test_high_sheet_ppolyf_u_1k_variant_behaves_the_same(tmp_path):
    """AC: the same marker on SAB + `Resistor` is `ppolyf_u_1k`, which
    declares the same `terminal_enclosure_um`."""
    report = _run(tmp_path, high_sheet=True, name="high_sheet")

    assert report["gate_count"] == 2
    assert _gate_nets(report) == ["RA", "RB"]
    assert report["erc_findings"] == []
    assert [d["name"] for d in report["provenance"]["devices"]] == ["ppolyf_u_1k"]


def test_series_resistors_on_shared_poly_keep_the_middle_node(tmp_path):
    """AC: two resistors in series on one Poly2 bar. The middle head stays
    one net, reaching both bodies' terminals (its gate bbox spans from the
    first body's edge to the second's), distinct from the outer heads."""
    report = _run(
        tmp_path,
        bodies=((2.0, 8.0), (12.0, 18.0)),
        names=("RA", "RM", "RB"),
        name="series",
    )

    assert _gate_nets(report) == ["RA", "RM", "RB"]
    assert report["erc_findings"] == []
    middle = report["gates"][1]["bbox"]
    assert (middle["left"], middle["right"]) == (_um(8.0), _um(12.0))


# --------------------------------------------------------------------------- #
# Deliberately unchanged: no `--deck`, and a role a `devices[]` entry wins
# --------------------------------------------------------------------------- #


def test_without_deck_the_band_still_merges_the_heads(tmp_path):
    """Without `--deck` no auto-detection runs: the band is read as wire,
    exactly as before this issue -- the declared `devices[]` carve-out is
    the caller's only tool there, and it has no enclosure value."""
    gates = _run(tmp_path, deck=None, name="no_deck")
    supplies = _run(tmp_path, deck=None, kind="supply", name="no_deck_supply")

    assert _gate_nets(gates) == ["RA,RB"]
    assert gates["gate_count"] == 1
    assert gates["provenance"]["devices"] == []
    assert [f["rule"] for f in supplies["erc_findings"]] == ["erc.supply_short"]


def test_declared_devices_entry_keeps_precedence_and_its_own_behaviour(tmp_path):
    """An explicit `devices[]` entry for `poly` wins, so the deck's own
    `ppolyf_u` match is superseded and nothing severs the band on its
    behalf: the hand-declared carve-out behaves exactly as before."""
    report = _run(
        tmp_path,
        devices=[{"name": "my_resistor", "body_layer": "110/5", "on": "poly"}],
        name="declared",
    )

    assert report["gate_count"] == 1
    assert _gate_nets(report) == ["RA,RB"]
    by_name = {d["name"]: d for d in report["provenance"]["devices"]}
    assert by_name["my_resistor"]["source"] == "declared"
    assert by_name["ppolyf_u"]["superseded_by"] == "my_resistor"
    assert by_name["ppolyf_u"]["body_area_um2"] == 0.0


# --------------------------------------------------------------------------- #
# The carve-out itself: band flanks cut, leads kept, extract-equivalent
# --------------------------------------------------------------------------- #


def _overlaps(cut: kdb.Region, x: float, y: float) -> bool:
    probe = kdb.Region(_box(x - 0.01, y - 0.01, x + 0.01, y + 0.01))
    return not (probe & cut).is_empty()


def test_deck_cut_severs_the_band_flanks_but_keeps_the_leads(tmp_path):
    """`_deck_device_cuts` subtracts the body *and* the band flanks, and
    keeps the band within one enclosure width of each crossing lead --
    the two lead nets' only route to their terminal. `body_area_um2` stays
    the recognised body's own area: the band is a per-layer result shared
    by every resistor on the role, not attributable to one entry."""
    layout, top = _draw(tmp_path / "unit.gds")

    cuts, applied = _deck_device_cuts(
        layout, top, get_extraction_deck("gf180mcu"), _ROLE_LAYERS, {}
    )

    cut = cuts["poly"]
    assert _overlaps(cut, 5.0, 0.5)  # the body
    for severed in ((5.0, 1.1), (5.0, -0.1), (1.9, 1.15), (1.9, -0.15)):
        assert _overlaps(cut, *severed), severed  # band flanks, lead-adjacent too
    for kept in ((1.9, 0.5), (8.1, 0.5), (1.0, 0.5), (9.0, 0.5)):
        assert not _overlaps(cut, *kept), kept  # band on the leads, and the leads
    assert [(d["name"], d["body_area_um2"]) for d in applied] == [
        ("ppolyf_u", _BODY_UM2)
    ]


def test_deck_cut_leaves_the_carved_poly_extract_carves(tmp_path):
    """The point of the issue: `klt erc`'s carved Poly2 -- raw layer minus
    the role's cut -- is the identical region `klt extract`'s connectivity
    graph walks (`device_cut_conductors`), on the control, the SB.10
    layout and two series resistors sharing one bar."""
    deck = get_extraction_deck("gf180mcu")
    for name, draw in (
        ("control", {"halo": 0.0}),
        ("sb10", {}),
        ("series", {"bodies": ((2.0, 8.0), (12.0, 18.0)), "names": ("RA", "RM", "RB")}),
    ):
        layout, top = _draw(tmp_path / f"{name}.gds", **draw)
        cuts, _ = _deck_device_cuts(layout, top, deck, _ROLE_LAYERS, {})
        raw = region(layout, top, _POLY)
        erc_poly = (raw - cuts["poly"]).merged()
        extract_poly = device_cut_conductors(
            layout,
            top,
            deck,
            raw.dup(),
            kdb.Region(),
            [kdb.Region() for _ in deck.metals],
            [kdb.Region() for _ in deck.vias],
        )[0]
        assert (erc_poly ^ extract_poly).is_empty(), name
        assert erc_poly.count() == len(draw.get("names", ("RA", "RB")))


def test_cli_deck_flag_reports_two_gates_on_the_sb10_layout(tmp_path, capsys):
    """The `--deck` CLI flag plumbs the fix through end to end. Exit code
    4 is the antenna half's `not_checked` (no `--pdk`); read `erc_status`
    and `gates[]` for the connectivity answer."""
    gds = tmp_path / "cli.gds"
    spec = tmp_path / "cli.erc.json"
    _draw(gds)
    spec.write_text(json.dumps(_spec(("RA", "RB"))))

    argv = ["erc", str(gds), str(spec), "--deck", "gf180mcu", "--format", "json"]
    assert main(argv) == 4
    out = json.loads(capsys.readouterr().out)
    assert out["gate_count"] == 2
    assert [gate["net"] for gate in out["gates"]] == ["RA", "RB"]
    assert out["erc_status"] == "clean"
