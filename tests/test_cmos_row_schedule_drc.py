"""Check scheduled diffusion and contact access against the curated DRC decks."""

import itertools

import klayout.db as kdb
import pytest

from cmos_row_plan_support import cell
from cmos_row_schedule_support import devices, layout, regions, sizes
from klayout_tools.cmos_row_schedule import RowScheduleError, schedule_row
from klayout_tools.drc import run_drc

ACTIVE = {"sky130": (65, 20), "gf180mcu": (22, 0)}
DUALGATE = (55, 0)
CONTACT, METAL1 = (33, 0), (34, 0)
RULES = {
    "sky130": ["diff.width.1", "diff.space.1"],
    "gf180mcu": [
        "comp.width.1",
        "comp.width.mv.1",
        "comp.space.1",
        "comp.space.mv.1",
    ],
}
SPECS = {"N1": ("a", "A", "b"), "N2": ("x", "B", "a"), "N3": ("y", "C", "x")}
TRAILS = [
    "N1[S-D] N2[S-D] N3[S-D]",
    "N1[S-D] | N2[S-D] N3[S-D]",
    "N1[S-D] N2[S-D] | N3[S-D]",
]


def drc(tmp_path, pdk, boxes, rules):
    """Run ``rules`` on merged ``(layer, box)`` pairs drawn at 1 nm."""
    database = kdb.Layout()
    database.dbu = 0.001
    top = database.create_cell("row")
    merged = {}
    for layer, box in boxes:
        merged.setdefault(layer, kdb.Region()).insert(kdb.Box(*box))
    for layer, region in merged.items():
        top.shapes(database.layer(*layer)).insert(region.merged())
    path = tmp_path / "row.gds"
    database.write(str(path))
    report = run_drc(str(path), pdk, rules=rules)
    # A rule whose layers are absent is skipped, so say which ones must run.
    present = [r for r in rules if ".mv." not in r or DUALGATE in merged]
    assert set(present) <= set(report["coverage"]["rules_checked"])
    return report["violations"]


def drawn(row, geometry, dy):
    """Pads, the diffusion between them, and Dualgate over each MV channel."""
    active = ACTIVE[row["pdk"]]
    models = {d["id"]: d.get("model") or "" for d in row["devices"]}
    for segment in geometry["strips"]["n"]["segments"]:
        pads = segment["regions"]
        for pad in pads:
            x0, y0, x1, y1 = pad["box_dbu"]
            yield active, (x0, y0 + dy, x1, y1 + dy)
        for k, device in enumerate(segment["devices"]):
            y = geometry["strips"]["n"]["y_dbu"] + dy
            left, right = pads[k]["box_dbu"][2], pads[k + 1]["box_dbu"][0]
            yield active, (left, y, right, y + device["w_dbu"])
            if "06v0" in models[device["id"]]:
                x0, y0, x1, y1 = device["channel_dbu"]
                yield DUALGATE, (x0, y0 + dy, x1, y1 + dy)


@pytest.mark.parametrize(
    "pdk,widths,mv",
    [
        ("sky130", (150, 200, 420, 500, 1000), ()),
        ("gf180mcu", (220, 420, 500, 1000), ()),
        ("gf180mcu", (300, 420, 1000), ("N1",)),
        ("gf180mcu", (300, 420, 1000), ("N1", "N3")),
    ],
)
def test_diffusion_is_clean_across_mixed_widths_and_breaks(tmp_path, pdk, widths, mv):
    """Necked channels and shared Dualgate segments meet width and space rules."""
    boxes = []
    cases = itertools.product(TRAILS, itertools.product(widths, repeat=3))
    for index, (trail, sizing) in enumerate(cases):
        row = sizes(cell(SPECS, {}), pdk=pdk, N1=(1000, 150))
        for device, w in zip(row["devices"], sizing, strict=True):
            device["w_dbu"], device["l_dbu"] = w, 150
            device["model"] = "nfet_06v0" if device["id"] in mv else "nfet"
        geometry = schedule_row(row, layout(trail, ""))
        boxes.extend(drawn(row, geometry, 5000 * index))
    assert drc(tmp_path, pdk, boxes, RULES[pdk]) == []


@pytest.mark.parametrize("pdk,offset", [("sky130", 75), ("gf180mcu", 100)])
def test_narrow_channel_between_heads_has_no_notch(pdk, offset):
    """W=L=0.2um-class channels: the heads stay a diffusion space apart.

    The field poly beside the 420-DBU heads then also keeps sky130 poly.4's
    0.075um (gf180mcu PL.5b's 0.10um) from them, which exceeds what the notch
    alone reserves.
    """
    row = sizes(cell({"N1": SPECS["N1"]}, {}), w=220, length=150, pdk=pdk)
    geometry = schedule_row(row, layout("N1[S-D]", ""))
    left, right = [r["box_dbu"] for r in regions(geometry, "n")]
    assert right[0] - left[2] == 150 + 2 * offset


@pytest.mark.parametrize("model,offset", [("nfet", 100), ("nfet_06v0", 300)])
def test_gf180mcu_field_poly_clears_a_taller_region(model, offset):
    """PL.5a/PL.5b: a gate lower than its neighbour's region keeps 0.10um from
    it at 3.3V and 0.30um under Dualgate; the taller gate keeps the 80-DBU
    contact floor at 3.3V and MV alike."""
    row = sizes(cell(SPECS, {}), pdk="gf180mcu", length=350, N2=(500, 350))
    for device in row["devices"]:
        device["model"] = model
    geometry = schedule_row(row, layout(TRAILS[0], ""))
    pads = [r["box_dbu"] for r in regions(geometry, "n")]
    placed = devices(geometry, "n")
    for k, expected in enumerate((80, offset, 80)):
        x0, _, x1, _ = placed[f"N{k + 1}"]["channel_dbu"]
        assert (x0 - pads[k][2], pads[k + 1][0] - x1) == (expected, expected)


def test_wider_neighbors_enlarge_the_heads_around_a_channel():
    """A 500-DBU channel between 1000-DBU heads is necked though above 420."""
    row = sizes(cell(SPECS, {}), N2=(500, 150))
    geometry = schedule_row(row, layout(TRAILS[0], ""))
    pads = [r["box_dbu"] for r in regions(geometry, "n")]
    assert [b[0] - a[2] for a, b in zip(pads, pads[1:], strict=False)] == [
        250,
        300,
        250,
    ]


def test_dualgate_segment_rejects_a_narrow_lv_neighbor():
    row = sizes(cell(SPECS, {}), pdk="gf180mcu", N2=(220, 150))
    row["devices"][0]["model"] = "nfet_06v0"
    with pytest.raises(RowScheduleError) as exc:
        schedule_row(row, layout(TRAILS[0], ""))
    assert (exc.value.code, str(exc.value)) == (
        "narrow_width",
        "N2: W 220 DBU is 80 DBU below comp.width.mv.1 (gf180mcu); "
        "it shares diffusion with N1",
    )


def test_break_between_dualgate_segments_uses_the_mv_space():
    """The LV devices facing the break belong to MV polygons."""
    row = sizes(cell(SPECS | {"N4": ("z", "D", "y")}, {}), pdk="gf180mcu")
    for device in row["devices"]:
        device["model"] = "nfet_06v0" if device["id"] in ("N1", "N4") else "nfet"
    geometry = schedule_row(row, layout("N1[S-D] N2[S-D] | N3[S-D] N4[S-D]", ""))
    first, second = [s["x_dbu"] for s in geometry["strips"]["n"]["segments"]]
    assert second[0] - first[1] == 360


def test_coarse_grid_contact_access_holds_an_enclosed_cut(tmp_path):
    """At 0.22um/DBU the cut is 1 DBU and each enclosure rounds up to 1 DBU."""
    row = sizes(cell({"N1": SPECS["N1"]}, {}), w=2, length=2, pdk="gf180mcu")
    row["dbu_um"] = 0.22
    geometry = schedule_row(row, layout("N1[S-D]", ""))
    assert devices(geometry, "n")["N1"]["channel_dbu"][3] == 2
    boxes = []
    for entry in geometry["access"]:
        x0, y0, x1, y1 = entry["box_dbu"]
        assert (x1 - x0, y1 - y0) == (3, 3)
        boxes.append((METAL1, [220 * v for v in entry["box_dbu"]]))
        cut = (x0 + 1, y0 + 1, x0 + 2, y0 + 2)
        boxes.append((CONTACT, [220 * v for v in cut]))
    assert drc(tmp_path, "gf180mcu", boxes, ["metal1.enclosing.contact.1"]) == []
