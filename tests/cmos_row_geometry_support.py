"""Builders for the completed CMOS row geometry tests.

``pair`` is the sky130 SPICE ``pair`` leaf (mixed sizes, one aligned pair, an
unpaired n gate on the same net, a well net and a substrate net of their own);
``nand`` is a two-input NAND shape (an n chain, two p islands, two pairs) and
``broken`` an n chain with an explicit diffusion break, both naming the rails
as their bodies. ``build`` completes a row through the scheduler, ``written``
writes it as GDS and reads it back, and ``reach`` follows conductors through
shapes and cuts.
"""

import klayout.db as kdb

from cmos_row_plan_support import cell, fixture
from cmos_row_schedule_support import layout
from klayout_tools.cmos_row_geometry import complete_row_geometry, write_row_geometry
from klayout_tools.cmos_row_plan import plan_row
from klayout_tools.cmos_row_schedule import schedule_row

NAND = cell(
    {"N1": ("a", "A", "VSS"), "N2": ("Z", "B", "a")},
    {"P1": ("Z", "A", "VDD"), "P2": ("Z", "B", "VDD")},
)
NAND_PLAN = layout(
    "N1[S-D] N2[S-D]", "P1[S-D] | P2[S-D]", [("N1", "P1", "A"), ("N2", "P2", "B")]
)
BROKEN = cell(
    {"N1": ("a", "A", "b"), "N2": ("x", "B", "a"), "N3": ("y", "C", "x")},
    {"P1": ("d", "A", "a"), "P2": ("b", "B", "d")},
)
BROKEN_PLAN = layout(
    "N1[S-D] | N2[S-D] N3[S-D]", "P1[S-D] P2[S-D]", [("N1", "P1", "A")]
)
SIZES = {
    "N1": (650, 150),
    "N2": (420, 150),
    "N3": (1000, 200),
    "P1": (1200, 180),
    "P2": (840, 150),
}
CONDUCTORS = (
    "diff.drawing",
    "tap.drawing",
    "poly.drawing",
    "li1.drawing",
    "met1.drawing",
)
LOWER = ("diff.drawing", "tap.drawing", "poly.drawing")


def sized(row):
    """Mixed sizes by ID; every device keeps its size in DBU and micrometres."""
    for device in row["devices"]:
        device["model"] = device["polarity"] + "fet"
        device["w_dbu"], device["l_dbu"] = SIZES.get(device["id"], (1000, 150))
        device["w_um"], device["l_um"] = device["w_dbu"] * 1e-3, device["l_dbu"] * 1e-3
    return row


def tied(row):
    """Name each rail as its polarity's body: the ties must reach the rails."""
    row["bodies"] = {"n": row["rails"]["vss"], "p": row["rails"]["vdd"]}
    for device in row["devices"]:
        device["terminals"]["B"] = row["bodies"][device["polarity"]]
    return row


def cases():
    """The three unrouted fixtures as ``(name, row, plan)``."""
    pair = fixture("sky130")
    return [
        ("pair", pair, plan_row(pair)),
        ("nand", sized(tied(NAND)), NAND_PLAN),
        ("broken", sized(tied(BROKEN)), BROKEN_PLAN),
    ]


def build(row, plan):
    """The completed geometry document of ``row`` scheduled by ``plan``."""
    return complete_row_geometry(row, schedule_row(row, plan))


def written(document, path):
    """Write ``document`` to ``path`` and read it back as ``(layout, top)``."""
    write_row_geometry(document, path)
    loaded = kdb.Layout()
    loaded.read(str(path))
    return loaded, loaded.top_cell()


def box(raw) -> kdb.Box:
    return raw if isinstance(raw, kdb.Box) else kdb.Box(*raw)


def single(raw) -> kdb.Region:
    return kdb.Region(box(raw))


def region(loaded, top, pair) -> kdb.Region:
    return kdb.Region(top.shapes(loaded.layer(*pair))).merged()


def placed(document, pol):
    """The placed devices of one strip."""
    return [d for s in document["strips"][pol]["segments"] for d in s["devices"]]


def reach(loaded, top, layers, seed_layer, seed_box):
    """Every conductor shape reachable from one seed through overlaps and cuts.

    Conductors are diffusion outside poly (a gate cuts it), tap, poly, li1 and
    met1; a licon joins the first three to li1 and an mcon joins li1 to met1.
    Returns ``{layer name: Region}`` of the whole reached shapes.
    """
    shapes = {name: region(loaded, top, layers[name]) for name in CONDUCTORS}
    shapes["diff.drawing"] -= shapes["poly.drawing"]
    licon = region(loaded, top, layers["licon1.drawing"])
    mcon = region(loaded, top, layers["mcon.drawing"])
    found = {name: kdb.Region() for name in CONDUCTORS}
    found[seed_layer] += single(seed_box)
    while True:
        before = sum(r.count() for r in found.values())
        for name in CONDUCTORS:
            found[name] = shapes[name].interacting(found[name])
        hot = licon.interacting(sum((found[k] for k in LOWER), kdb.Region()))
        hot += licon.interacting(found["li1.drawing"])
        for k in LOWER:
            found[k] |= shapes[k].interacting(hot)
        found["li1.drawing"] |= shapes["li1.drawing"].interacting(hot)
        bridges = mcon.interacting(found["li1.drawing"])
        bridges += mcon.interacting(found["met1.drawing"])
        for k in ("li1.drawing", "met1.drawing"):
            found[k] |= shapes[k].interacting(bridges)
        if sum(r.count() for r in found.values()) == before:
            return found


def overlap(a, b) -> bool:
    """Whether two reach results share any conductor shape."""
    return any((a[k] & b[k]).count() for k in a)
