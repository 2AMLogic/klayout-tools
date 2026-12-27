"""Fixtures of the ``--parasitics-file`` tests (issue #11236): a made-up
three-level process, its complete coefficient file, sky130's (and any other
curated deck's) tables written in the file format, and a wiring layout whose
R and C the tests hand-compute.

Shared by ``tests/test_parasitics_file*.py``. Units are micrometres for the
layout, ohm/sq, fF/um^2 and fF/um for the coefficients.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb

from klayout_tools.decks import get_parasitics_deck
from klayout_tools.extract import run_extract

__all__ = [
    "CONTACT",
    "LABEL",
    "METAL0",
    "METAL1",
    "METAL2",
    "POLY",
    "V1",
    "V2",
    "curated_document",
    "document",
    "make_wiring_layout",
    "nets",
    "run_wiring",
    "sky130_document",
    "write_file",
]

#: The made-up process: layer numbers no curated deck reads.
POLY, CONTACT, METAL0, METAL1, METAL2 = 100, 101, 102, 103, 106
V1, V2 = 104, 105
LABEL = 10  # the datatype every net label sits on


def document() -> dict:
    """A complete coefficient file for the made-up three-level stack."""
    return {
        "layers": {
            "poly": f"{POLY}/0",
            "contact": f"{CONTACT}/0",
            "metals": [f"{METAL0}/0", f"{METAL1}/0", f"{METAL2}/0"],
            "cuts": [f"{V1}/0", f"{V2}/0"],
            "metal_labels": [f"{METAL0}/{LABEL}", f"{METAL1}/{LABEL}", None],
        },
        "diffusion": None,
        "poly": {
            "sheet_res_ohm_sq": 10.0,
            "cap_area_ff_um2": 0.1,
            "cap_perim_ff_um": 0.05,
        },
        "metals": [
            {
                "sheet_res_ohm_sq": 1.0,
                "cap_area_ff_um2": 0.05,
                "cap_perim_ff_um": 0.04,
            },
            {
                "sheet_res_ohm_sq": 0.5,
                "cap_area_ff_um2": 0.03,
                "cap_perim_ff_um": 0.03,
            },
            {
                "sheet_res_ohm_sq": 0.25,
                "cap_area_ff_um2": 0.02,
                "cap_perim_ff_um": 0.02,
            },
        ],
        "metal_overlaps": [0.02, 0.01],
        "metal_sidewalls": [0.06, 0.05, None],
        "metal_sidewall_lookback_um": [0.2, 0.2, None],
        "cuts": [
            {"name": "V1", "nominal_ohm": 5.0},
            {"name": "V2", "nominal_ohm": 4.0},
        ],
        "poly_contact": {"name": "PC", "nominal_ohm": 2.0},
        "diffusion_contacts": None,
    }


def write_file(tmp_path: Path, doc: dict, name: str = "coeff.json") -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(doc, indent=1))
    return path


def curated_document(deck_name: str, **override) -> dict:
    """A curated deck's parasitics tables in the file format -- every list
    padded with ``null`` to its full length, as the file requires -- so a
    file run can be compared with the no-file run it must reproduce."""

    def conductor(rc):
        if rc is None:
            return None
        entry = {
            "sheet_res_ohm_sq": rc.sheet_res_ohm_sq,
            "cap_area_ff_um2": rc.cap_area_ff_um2,
            "cap_perim_ff_um": rc.cap_perim_ff_um,
        }
        for key in ("sheet_res_high_ohm_sq", "sheet_res_low_ohm_sq"):
            if getattr(rc, key) is not None:
                entry[key] = getattr(rc, key)
        return entry

    def cut(row):
        if row is None:
            return None
        entry = {"name": row.name, "nominal_ohm": row.nominal_ohm}
        for key in ("high_ohm", "low_ohm"):
            if getattr(row, key) is not None:
                entry[key] = getattr(row, key)
        return entry

    def padded(values, length):
        values = list(values)
        return values + [None] * (length - len(values))

    deck = get_parasitics_deck(deck_name)
    n = len(deck.metals)
    doc = {
        "diffusion": conductor(deck.diffusion),
        "poly": conductor(deck.poly),
        "metals": [conductor(rc) for rc in deck.metals],
        "metal_overlaps": padded(deck.metal_overlaps, n - 1),
        "metal_sidewalls": padded(deck.metal_sidewalls, n),
        "metal_sidewall_lookback_um": padded(deck.metal_sidewall_lookback_um, n),
        "cuts": padded(
            [
                next((row for row in deck.cuts if row.lower_metal_index == i), None)
                for i in range(n - 1)
            ],
            n - 1,
        ),
        "poly_contact": cut(deck.poly_contact),
        "diffusion_contacts": (
            None
            if not deck.diffusion_contacts
            else {"nfet_sd": None, "pfet_sd": None}
            | {role: cut(row) for role, row in deck.diffusion_contacts}
        ),
    }
    doc["cuts"] = [cut(row) if row is not None else None for row in doc["cuts"]]
    doc.update(override)
    return doc


def sky130_document(**override) -> dict:
    return curated_document("sky130", **override)


def make_wiring_layout() -> kdb.Layout:
    """Five labelled, device-free nets on the made-up stack (um):

    - ``S``: a 4 x 0.17 metal0 bar with a contact landing at its far end, a
      V1 landing under a 2 x 0.17 metal1 bar at the other, and an open V2
      landing on the metal1 far end -- one net, three landings, two
      terminals (F5 of the resistance-graph fixtures, on invented layers).
    - ``B``: a 1 x 1 metal1 square over ``S``'s left end with no via, so the
      two nets overlap on 1 x 0.17 um between metal0 and metal1.
    - ``AGR``/``VIC``/``FAR``: 2 x 1 metal0 bars, ``VIC`` 0.1 um (inside the
      0.2 um lookback) and ``FAR`` 0.35 um (outside it) from their
      left-hand neighbour.
    """
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")

    def draw(layer: int, box: tuple[int, int, int, int]) -> None:
        top.shapes(layout.layer(layer, 0)).insert(kdb.Box(*box))

    def label(layer: int, text: str, x: int, y: int) -> None:
        top.shapes(layout.layer(layer, LABEL)).insert(kdb.Text(text, kdb.Trans(x, y)))

    draw(METAL0, (0, 0, 4000, 170))
    draw(METAL1, (2000, 0, 4000, 170))
    draw(CONTACT, (0, 0, 170, 170))
    draw(V1, (3830, 0, 4000, 170))
    draw(V2, (2000, 0, 2170, 170))
    label(METAL0, "S", 1000, 85)
    draw(METAL1, (0, 0, 1000, 1000))
    label(METAL1, "B", 500, 500)
    for name, x0 in (("AGR", 10000), ("VIC", 12100), ("FAR", 14450)):
        draw(METAL0, (x0, 0, x0 + 2000, 1000))
        label(METAL0, name, x0 + 1000, 500)
    return layout


def run_wiring(tmp_path: Path, doc: dict, **kwargs) -> dict:
    """A deck-less ``--parasitics`` run of the wiring layout with ``doc``."""
    tmp_path.mkdir(parents=True, exist_ok=True)
    path = str(tmp_path / "w.gds")
    make_wiring_layout().write(path)
    return run_extract(
        path,
        None,
        output=str(tmp_path / "w.spice"),
        parasitics=True,
        parasitics_file=str(write_file(tmp_path, doc)),
        **kwargs,
    )


def nets(report: dict) -> dict[str, dict]:
    return {entry["net"]: entry for entry in report["parasitics"]["nets"]}
