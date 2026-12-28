"""Compare the strip scheduler with exhaustive enumeration of legal schedules.

The oracle derives each column's constraints from the plan by hand at a coarse
database unit, enumerates every integer schedule within the scheduler's own
width, and checks that the returned one is the narrowest and, among those, the
pointwise earliest. It uses no scheduler code.
"""

import pytest

from cmos_row_plan_support import cell
from cmos_row_schedule_support import devices, layout, sizes
from klayout_tools.cmos_row_schedule import schedule_row

#: sky130 at 0.05um/DBU: contact region, isolation gap and pad clearance by L.
CR, ISO, OFFSET = 9, 6, {3: 1, 4: 1}
SPECS = {
    "N1": ("a", "A", "b"),
    "N2": ("x", "B", "a"),
    "N3": ("y", "C", "x"),
    "P1": ("a", "A", "d"),
    "P2": ("x", "B", "a"),
    "P3": ("a", "C", "x"),
}
CASES = [
    ("N1[S-D] N2[S-D]", "P1[S-D] P2[S-D]", [("N1", "P1", "A"), ("N2", "P2", "B")]),
    ("N1[S-D] N2[S-D]", "P1[S-D] P2[S-D]", [("N2", "P2", "B")]),
    ("N1[S-D] N2[S-D]", "P1[S-D] P2[S-D]", []),
    ("N1[S-D] | N2[S-D]", "P1[S-D] P2[S-D]", [("N1", "P1", "A"), ("N2", "P2", "B")]),
    ("N1[S-D] N2[S-D]", "P1[S-D] | P2[S-D]", [("N1", "P1", "A"), ("N2", "P2", "B")]),
    ("N1[S-D] | N2[S-D]", "P1[S-D] | P2[S-D]", [("N1", "P1", "A"), ("N2", "P2", "B")]),
    ("N1[S-D] | N2[S-D]", "P1[S-D] | P2[S-D]", []),
    (
        "N1[S-D] N2[S-D] N3[S-D]",
        "P1[S-D] P2[S-D] P3[S-D]",
        [("N1", "P1", "A"), ("N3", "P3", "C")],
    ),
    (
        "N1[S-D] N2[S-D] | N3[S-D]",
        "P1[S-D] | P2[S-D] P3[S-D]",
        [("N1", "P1", "A"), ("N3", "P3", "C")],
    ),
    ("N1[S-D] | N2[S-D]", "", []),
]
LENGTHS = [{}, {"N": 4, "P": 3}, {"N": 3, "P": 4}, {"N": 4, "P": 4}]


def model(row, plan):
    """Columns, ``x_b >= x_a + w`` edges and edge offsets, built from the plan."""
    length = {d["id"]: d["l_dbu"] for d in row["devices"]}
    paired = {pair["p"]: pair["n"] for pair in plan["gate_pairs"]}
    n_ids = [o["id"] for o in plan["rows"]["n"]]
    columns, where = [], {}
    for pol in "np":
        for k, o in enumerate(plan["rows"][pol]):
            if pol == "p" and o["id"] in paired:
                where[pol, k] = where["n", n_ids.index(paired[o["id"]])]
            else:
                where[pol, k] = len(columns)
                columns.append((pol, k))

    def lead(device_id):
        return length[device_id] // 2 + OFFSET[length[device_id]]

    def reach(device_id):
        return length[device_id] - length[device_id] // 2 + OFFSET[length[device_id]]

    edges = []
    for pol in "np":
        rows, breaks = plan["rows"][pol], plan["breaks_before"][pol]
        for k, (a, b) in enumerate(zip(rows, rows[1:], strict=False)):
            gap = CR + ISO if b["id"] in breaks else 0
            edges.append(
                (
                    where[pol, k],
                    where[pol, k + 1],
                    reach(a["id"]) + CR + gap + lead(b["id"]),
                )
            )
    return columns, edges, where, lead, reach


def extents(x, plan, where, lead, reach):
    """Per-strip (left, right) X edges drawn at references ``x``."""
    result = {}
    for pol in "np":
        rows = plan["rows"][pol]
        if rows:
            result[pol] = (
                x[where[pol, 0]] - lead(rows[0]["id"]) - CR,
                x[where[pol, len(rows) - 1]] + reach(rows[-1]["id"]) + CR,
            )
    return result


def schedules(columns, edges, window):
    """Every legal reference assignment with column 0 at 0, within the window."""
    count = len(columns)
    found = []

    def visit(x):
        c = len(x)
        if c == count:
            found.append(x)
            return
        lo = max([x[a] + w for a, b, w in edges if b == c and a in x] + [-window])
        hi = min([x[b] - w for a, b, w in edges if a == c and b in x] + [window])
        for v in range(lo, hi + 1) if c else [0]:
            if all(x[a] + w <= x[b] for a, b, w in edges if a in x and b in x):
                visit(x | {c: v})

    visit({})
    return found


@pytest.mark.parametrize("lengths", LENGTHS)
@pytest.mark.parametrize("n,p,pairs", CASES)
def test_schedule_is_narrowest_and_earliest(n, p, pairs, lengths):
    ids = [t.split("[")[0] for t in (n + " " + p).split() if t != "|"]
    row = cell(
        {k: SPECS[k] for k in ids if k[0] == "N"},
        {k: SPECS[k] for k in ids if k[0] == "P"},
    )
    row["dbu_um"] = 0.05
    sizes(
        row, w=20, length=3, **{k: (20, lengths[k[0]]) for k in ids if k[0] in lengths}
    )
    plan = layout(n, p, pairs)
    geometry = schedule_row(row, plan)
    columns, edges, where, lead, reach = model(row, plan)
    width = geometry["bounds_dbu"][2]
    found = {}
    for x in schedules(columns, edges, window=width):
        edges_x = extents(x, plan, where, lead, reach)
        lo = min(lo for lo, _ in edges_x.values())
        hi = max(hi for _, hi in edges_x.values())
        found.setdefault(hi - lo, set()).add(tuple(v - lo for v in x.values()))
    chosen = tuple(
        devices(geometry, pol)[plan["rows"][pol][k]["id"]]["column_dbu"]
        for pol, k in columns
    )
    assert min(found) == width
    assert chosen in found[width]
    assert chosen == tuple(min(x[c] for x in found[width]) for c in range(len(columns)))
    drawn = extents(dict(enumerate(chosen)), plan, where, lead, reach)
    for pol, (lo, hi) in drawn.items():
        assert geometry["strips"][pol]["x_dbu"] == [lo, hi]
