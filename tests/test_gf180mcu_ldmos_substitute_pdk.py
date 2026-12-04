"""The gf180mcu 10 V substitute against a real gf180mcu install (issue #8839).

Runs wherever an install ships a loadable ``gf180mcu_klayoutapi`` library
and skips elsewhere (CI downloads no PDK). It pins what the operator accepted
for the Run 3 GDS: the substitute clears CO.4 on both devices at the four
W/L points and extracts like the stock cell, without touching the deck's own
false positives.

The stock control is drawn by the vendor's own routine, so the pins are
conditional on the install's vintage. While it lacks fd_pr#59 the stock cell
carries the CO.4 counts below and the substitute none; once a release ships
the fix both are clean and identical, which is the fall-through.
"""

from __future__ import annotations

import importlib
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers import gf180mcu_10v0_pcells as toy
from klayout_tools import gf180mcu_ldmos as ldmos
from klayout_tools.drc import run_drc
from klayout_tools.extract import run_extract
from klayout_tools.pdk_pcell import PdkPCellError, _resolve_library, generate_pdk_pcell

#: The curated gf180mcu deck's names for CO.4 and for the PFET residual the
#: native fd_pv deck reports as DF.13_MV x3 (+ MDN.17 x6 in its default mode).
CO4 = "comp.enclosing.contact.1"
PFET_RESIDUAL = "comp.tap_distance.nwell.mv.1"

#: ``(polarity, W, L)`` -> the stock cell's CO.4 count under the curated
#: deck, which the native fd_pv deck at 2ff7c8a reports identically.
STOCK_CO4 = {
    ("n", 4.0, 0.6): 16,
    ("n", 4.37, 0.6): 18,
    ("n", 10.0, 1.0): 42,
    ("n", 50.0, 20.0): 212,
    ("p", 4.0, 0.6): 16,
    ("p", 4.37, 0.6): 18,
    ("p", 10.0, 1.0): 42,
    ("p", 50.0, 20.0): 212,
}


def _real():
    try:
        installs = ldmos._gf180mcu_installs(None, None)
    except PdkPCellError:
        return None
    for pdk_info in installs:
        try:
            entry = _resolve_library(pdk_info, ldmos.LIBRARY)
        except PdkPCellError:
            continue
        module = f"{entry['package']}.{ldmos.DRAW_MODULE}"
        return pdk_info, importlib.import_module(module)
    return None


_REAL = _real()
needs_pdk = pytest.mark.skipif(
    _REAL is None,
    reason="no gf180mcu install with a loadable gf180mcu_klayoutapi library",
)


def _connections(text: str, model: str) -> list[tuple[int, ...]]:
    """Each ``X`` card's terminals with nets renumbered by first appearance,
    so anonymous net naming cannot hide or fake a wiring change."""
    cards: list[list[str]] = []
    for line in text.splitlines():
        if line.startswith("X"):
            cards.append(line.split())
        elif line.startswith("+") and cards:
            cards[-1].append(line[1:].strip())
    names: dict[str, int] = {}
    out = []
    for tokens in cards:
        terminals = tokens[1 : tokens.index(model)]
        out.append(tuple(names.setdefault(net, len(names)) for net in terminals))
    return out


@needs_pdk
@pytest.mark.slow
@pytest.mark.parametrize(("kind", "w", "length"), sorted(STOCK_CO4))
def test_substitute_clears_co4_and_extracts_like_stock(tmp_path, kind, w, length):
    pdk_info, _vendor = _REAL
    top = f"DEV_{kind}_{w:g}_{length:g}".replace(".", "p")
    runs = {}
    for source, variant in (("stock", None), ("klt", pdk_info["variant"])):
        layout = kdb.Layout()
        layout.dbu = 0.001
        module = _REAL[1] if variant is None else ldmos
        routine = ldmos.DRAWS[f"{kind}fet_10v0_asym"]
        args = (length, w) if kind == "n" else (length, w, 1)
        if variant is None:
            cell = getattr(module, routine)(layout, *args)
        else:
            cell = getattr(module, routine)(layout, *args, variant=variant)
        layout.create_cell(top).insert(kdb.CellInstArray(cell, kdb.Trans()))
        gds = str(tmp_path / f"{source}.gds")
        layout.write(gds)
        extract = run_extract(
            gds,
            "gf180mcu",
            output=str(tmp_path / f"{source}.spice"),
            pdk_variant=pdk_info["variant"],
            pdk_root=pdk_info["root"],
            top=top,
        )
        # A Cell does not keep its Layout alive: hold every layout here.
        runs[source] = run_drc(gds, "gf180mcu", top=top), extract, layout, cell

    stock_drc, stock_x, _stock_layout, stock_cell = runs["stock"]
    klt_drc, klt_x, _klt_layout, klt_cell = runs["klt"]
    contact, shift = round(0.22 / 0.001), round(0.07 / 0.001)
    stock_fixed = ldmos.drain_comp_width(stock_cell)[0] >= contact + 2 * shift

    # Geometry: the substitute always provides the enclosure CO.4 needs.
    assert ldmos.drain_comp_width(klt_cell) == (contact + 2 * shift, contact)

    # Curated deck: CO.4 gone, the NFET clean, and the PFET left with exactly
    # the deck false positives the stock cell has too.
    residual = {} if kind == "n" else {PFET_RESIDUAL: 3}
    stock_counts = (
        residual if stock_fixed else {CO4: STOCK_CO4[(kind, w, length)], **residual}
    )
    assert stock_drc["rule_counts"] == stock_counts
    assert klt_drc["rule_counts"] == residual

    # Extraction: the asymmetric devices are there, wired the same way.
    for report in (stock_x, klt_x):
        assert report["device_counts"] == {f"{kind}fet": 2}
        assert report["unsupported_devices"] == []
        assert all(
            d["params"]["l_um"] == pytest.approx(length)
            and d["params"]["w_um"] == pytest.approx(w)
            for d in report["devices"]
        )
    stock_text = Path(stock_x["netlist_path"]).read_text()
    klt_text = Path(klt_x["netlist_path"]).read_text()
    model = f"{kind}fet_10v0_asym"
    wiring = _connections(klt_text, model)
    assert wiring == _connections(stock_text, model)
    assert len({card[0] for card in wiring}) == 1  # one shared drain
    assert len({card[2] for card in wiring}) == 2  # two sources

    # The netlists: identical for the PFET, and for both once the PDK ships
    # the fix. Until then the NFET's drain parasitics grow by exactly the
    # drain's added diffusion, split across the two devices sharing it.
    if kind == "p" or stock_fixed:
        assert (
            klt_x["netlist_normalized_sha256"] == stock_x["netlist_normalized_sha256"]
        )
    else:
        for stock_device, klt_device in zip(
            stock_x["devices"], klt_x["devices"], strict=True
        ):
            expected = stock_device["params"].copy()
            expected["ad_um2"] += 0.07 * w
            expected["pd_um"] += 0.14
            assert klt_device["params"] == pytest.approx(expected)


@needs_pdk
@pytest.mark.parametrize(
    ("cell", "params"),
    [
        (ldmos.NFET, {"w": 4.0, "l": 0.6}),
        (ldmos.PFET, {"w": 10.0, "l": 1.0, "double_gr": False}),
    ],
)
def test_cli_writes_the_fixed_cell_from_the_installed_pdk(tmp_path, cell, params):
    pdk_info, vendor = _REAL
    output = tmp_path / "out.gds"
    install = {
        "library": ldmos.LIBRARY,
        "variant": pdk_info["variant"],
        "root": pdk_info["root"],
    }

    report = generate_pdk_pcell(toy.request(install, cell, output, params))

    layout, written = toy.variant_cell(output)
    reference = kdb.Layout()
    reference.dbu = layout.dbu
    args = (params["l"], params["w"])
    if cell == ldmos.PFET:
        args += (params["double_gr"],)
    stock = getattr(vendor, ldmos.DRAWS[cell])(reference, *args)
    width, contact = ldmos.drain_comp_width(stock)
    assert contact == round(0.22 / layout.dbu)
    assert width in (contact, round(0.36 / layout.dbu))
    expected_source = (
        ldmos.SOURCE_SUBSTITUTE if width == contact else ldmos.SOURCE_STOCK
    )
    assert report["pdk_pcell"]["source"] == expected_source
    substitute = report["pdk_pcell"]["substitute"]
    assert substitute["drain_comp_width_um"] == pytest.approx(width * layout.dbu)
    assert substitute["required_drain_comp_width_um"] == pytest.approx(0.36)
    assert substitute["upstream"] == ldmos.UPSTREAM_PR
    assert substitute["upstream_url"] == ldmos.UPSTREAM_URL
    assert "fd_pr#59" in substitute["summary"]
    assert report["drc_hints"]["notes"][-1] == substitute["summary"]
    assert report["warnings"] == []
    assert ldmos.drain_comp_width(written) == (
        round(0.36 / layout.dbu),
        round(0.22 / layout.dbu),
    )
