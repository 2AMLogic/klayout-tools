"""Builders for the completed CMOS row geometry tests.

``pair`` is a family's SPICE ``pair`` leaf (mixed sizes, one aligned pair, an
unpaired n gate on the same net, a well net and a substrate net of their own);
``nand`` is a two-input NAND shape (an n chain, two p islands, two pairs),
``chain`` a three-device gf180mcu chain whose narrow channels sit between
taller ones and ``broken`` an n chain with an explicit diffusion break, all
naming the rails as their bodies. ``cases`` are the sky130 rows and
``gf180mcu_cases`` the gf180mcu ones. ``build`` completes a row through the
scheduler, ``written`` writes it as GDS and reads it back, and ``reach``
follows conductors through shapes and cuts.
"""

import copy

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
CHAIN = cell(
    {"N1": ("a", "A", "VSS"), "N2": ("b", "B", "a"), "N3": ("Z", "C", "b")},
    {"P1": ("Z", "A", "VDD"), "P2": ("VDD", "B", "Z"), "P3": ("Z", "C", "VDD")},
)
CHAIN_PLAN = layout(
    "N1[S-D] N2[S-D] N3[S-D]",
    "P1[S-D] P2[S-D] P3[S-D]",
    [("N1", "P1", "A"), ("N2", "P2", "B"), ("N3", "P3", "C")],
)
#: gf180mcu (w, l): every L is at least PL.2's 280; 220 is DF.2a's channel.
GF_SIZES = {
    "N1": (1000, 280),
    "N2": (220, 280),
    "N3": (600, 350),
    "P1": (500, 350),
    "P2": (1200, 280),
    "P3": (220, 600),
}
#: A conductor stack: its diffusion, its poly and what each cut layer joins.
SKY130_STACK = (
    "diff.drawing",
    "poly.drawing",
    {
        "licon1.drawing": (
            "diff.drawing",
            "tap.drawing",
            "poly.drawing",
            "li1.drawing",
        ),
        "mcon.drawing": ("li1.drawing", "met1.drawing"),
    },
)
GF180MCU_STACK = ("Comp", "Poly2", {"Contact": ("Comp", "Poly2", "Metal1")})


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


def gf180mcu(row, kind):
    """A copy of a hand-built row on gf180mcu, with ``kind`` generic MOS names."""
    row = copy.deepcopy(row)
    row["pdk"] = "gf180mcu"
    for device in row["devices"]:
        device["model"] = device["polarity"] + kind
        device["w_dbu"], device["l_dbu"] = GF_SIZES[device["id"]]
        device["w_um"], device["l_um"] = device["w_dbu"] * 1e-3, device["l_dbu"] * 1e-3
    return row


def gf180mcu_cases():
    """The three unrouted gf180mcu fixtures as ``(name, row, plan)``."""
    pair = fixture("gf180mcu")
    return [
        ("pair", pair, plan_row(pair)),
        ("chain", gf180mcu(tied(copy.deepcopy(CHAIN)), "mos"), CHAIN_PLAN),
        ("broken", gf180mcu(tied(copy.deepcopy(BROKEN)), "fet"), BROKEN_PLAN),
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


def reach(loaded, top, layers, seed_layer, seed_box, stack=SKY130_STACK):
    """Every conductor shape reachable from one seed through overlaps and cuts.

    Conductors are those the stack's cuts join, with the diffusion taken outside
    poly (a gate cuts it). Returns ``{layer name: Region}`` of the whole reached
    shapes.
    """
    diffusion, poly, cuts = stack
    conductors = dict.fromkeys(name for joined in cuts.values() for name in joined)
    shapes = {name: region(loaded, top, layers[name]) for name in conductors}
    shapes[diffusion] -= shapes[poly]
    found = {name: kdb.Region() for name in conductors}
    found[seed_layer] += single(seed_box)
    while True:
        before = sum(r.count() for r in found.values())
        for name in conductors:
            found[name] = shapes[name].interacting(found[name])
        for cut, joined in cuts.items():
            every = sum((found[k] for k in joined), kdb.Region())
            hot = region(loaded, top, layers[cut]).interacting(every)
            for k in joined:
                found[k] |= shapes[k].interacting(hot)
        if sum(r.count() for r in found.values()) == before:
            return found


def overlap(a, b) -> bool:
    """Whether two reach results share any conductor shape."""
    return any((a[k] & b[k]).count() for k in a)
