"""Synthetic ``cap_cmomi`` layouts and ``klt lvs`` requests shared by the MoM
marker-extent and tile-count tests.

The layouts hold only the recognition marker and the two ports, at the
positions IHP's PCell puts them for each ``feed`` variant (no PDK needed).
A ``w=30 l=30`` request draws 35 columns by 33 rows, whatever the variant.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb

from klayout_tools.lvs import run_lvs

_DECKS = ["sg13g2", "sg13cmos5l"]
_NX, _NY = 35, 33
_CORE_X, _CORE_Y = _NX * 0.84, _NY * 0.89  # 29.4 x 29.37 um


def _pcell(feed: str, nx: int = _NX, ny: int = _NY):
    """The marker box, then each port as ``(metal, x, y)`` of its centre, for a
    PCell of ``nx`` columns by ``ny`` rows."""
    x, y = nx * 0.84, ny * 0.89
    return {
        "double": (
            (-0.9, -0.32, x + 0.9, y + 0.32),
            [(1, -0.6, y / 2), (1, x + 0.6, y / 2)],
        ),
        "same": (
            (-1.2, -0.21, x + 0.05, y + 0.21),
            [(2, -0.75, y / 2), (1, -0.75, y / 2)],
        ),
        "none": ((-0.05, 0.0, x + 0.05, y), [(1, 0.1, 0.0), (1, x - 0.1, y)]),
    }[feed]


_PCELL = {feed: _pcell(feed) for feed in ("double", "same", "none")}
#: Per feed: the ``(w_um, l_um)`` marker extents.
_EXTENTS = {"double": (30.01, 31.2), "same": (29.79, 30.65), "none": (29.37, 29.5)}
#: Drawn layer number of Metal1/Metal2 (datatype 0 drawing, 2 pin).
_METAL = {1: 8, 2: 10}
#: Per deck, the net-label datatype on those layers.
_LABEL_DATATYPE = {"sg13g2": 25, "sg13cmos5l": 2}


def _write_cap_gds(
    path: Path,
    deck: str,
    marker,
    ports,
    *,
    transform: kdb.Trans | None = None,
    marker_layer: tuple[int, int] = (99, 39),  # Recog.mom (`cap_cmomi`)
    more: tuple = (),
) -> str:
    """One capacitor on nets ``PLUS``/``MINUS``; each ``(marker, ports)`` of
    ``more`` adds one on ``PLUS<i>``/``MINUS<i>``, placed well to the right."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("capblock")

    def box(x0, y0, x1, y1) -> kdb.Box:
        return kdb.Box(*(round(v / layout.dbu) for v in (x0, y0, x1, y1)))

    for index, (cap_marker, cap_ports) in enumerate(((marker, ports), *more)):
        shift = 100.0 * index
        x0, y0, x1, y1 = cap_marker
        top.shapes(layout.layer(*marker_layer)).insert(
            box(x0 + shift, y0, x1 + shift, y1)
        )
        for net, (metal, x, y) in zip(("PLUS", "MINUS"), cap_ports, strict=True):
            pad = box(x + shift - 0.1, y - 0.105, x + shift + 0.1, y + 0.105)
            top.shapes(layout.layer(_METAL[metal], 0)).insert(pad)
            top.shapes(layout.layer(_METAL[metal], 2)).insert(pad)
            top.shapes(layout.layer(_METAL[metal], _LABEL_DATATYPE[deck])).insert(
                kdb.Text(
                    f"{net}{index or ''}",
                    kdb.Trans(pad.center().x, pad.center().y),
                )
            )
    if transform is not None:
        top.transform(transform)
    layout.write(str(path))
    return str(path)


def _compare(
    tmp_path: Path,
    deck: str,
    layout: dict,
    *cards: str,
    options: dict | None = None,
    model: str = "cap_cmomi",
) -> dict:
    """LVS against a reference of one ``model`` card per parameter string, the
    ``i``-th on the nets of the layout's ``i``-th capacitor."""
    nets = [f"PLUS{i or ''} MINUS{i or ''}" for i in range(len(cards))]
    reference = tmp_path / "ref.spice"
    reference.write_text(
        f".subckt capblock {' '.join(nets)}\n"
        + "".join(
            f"XC{i} {pair} {model} {params}\n"
            for i, (pair, params) in enumerate(zip(nets, cards, strict=True))
        )
        + ".ends capblock\n"
    )
    request = {
        "layout": {"deck": deck, **layout},
        "reference": {"netlist": str(reference), "top": "capblock", "deck": deck},
    }
    if options is not None:
        request["options"] = options
    return run_lvs(json.dumps(request))


def _entries(report: dict, category: str) -> dict[str, dict]:
    return {
        entry["property"]["name"]: entry
        for entry in report["mismatches"]
        if entry["category"] == category
    }


def _property_entries(report: dict) -> dict[str, dict]:
    return _entries(report, "device.property")


def _tile_entries(report: dict) -> dict[str, dict]:
    return _entries(report, "device.parameter_tile_matched")


#: Compare the two numbers as they are, instead of by tile count.
_PLAIN_NUMBERS = {"compare_parameters": {"cap_cmomi": ["W", "L"]}}
