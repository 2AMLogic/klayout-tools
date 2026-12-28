"""Live glob fences and guides on a hierarchical netlist (issue #11289).

``klt synthesize`` a design with two instances of one child module, then
``klt place-and-route`` it through ``route`` with each child fenced into its
own half of the core by the glob ``u_child_<n>/*``, a channel between the
two. The response and the routed DEF carry the evidence: every group
``within_region`` and no group cell in the channel. Measured on OpenROAD
26Q3-1510-g6cb3f2b704, Yosys 0.67 and sky130A. Gated like the other
real-toolchain tests in ``test_place_and_route.py`` (skipped, never failed,
without the toolchain).
"""

from __future__ import annotations

import re

import pytest

from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_pins import match_pins
from test_place_and_route import (
    _REAL_SKY130_PNR_VARIANT,
    _base_request,
    _write_request,
)
from test_place_and_route import HAVE_OPENROAD as _HAVE_OPENROAD
from test_synthesize_modules_live import (
    _CELL_RE,
    _MODULE_RE,
    HAVE_YOSYS,
    synth_netlist,
    two_child_synthesis,
)

pytestmark = [
    pytest.mark.skipif(
        not _HAVE_OPENROAD, reason="openroad is not installed on this machine"
    ),
    pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine"),
    pytest.mark.skipif(
        _REAL_SKY130_PNR_VARIANT is None,
        reason="no real sky130_fd_sc_hd LEF/liberty/GDS set resolves via list_pdks()",
    ),
    pytest.mark.usefixtures("real_build_identity_git"),
]

#: The core's left half, the channel between the two regions, and its right
#: half, in micrometres.
_LEFT = [5, 5, 45, 55]
_CHANNEL = (45, 75)
_RIGHT = [75, 5, 115, 55]
_PATTERNS = {"left": "u_child_0/*", "right": "u_child_1/*"}

_COMPONENT_RE = re.compile(r"^\s*- (?P<name>\S+) (?P<master>\S+) (?P<rest>.*?);", re.M)
_PLACED_RE = re.compile(r"(?:PLACED|FIXED|COVER) \( (-?\d+) (-?\d+) \)")
_REGION_RE = re.compile(
    r"^\s*- (klt_fence_\d+) \( (-?\d+) (-?\d+) \) \( (-?\d+) (-?\d+) \) "
    r"\+ TYPE (\w+) ;",
    re.M,
)


def _group(name: str, region: list, **extra) -> dict:
    return {
        "name": name,
        "instances": [_PATTERNS[name]],
        "region_um": region,
        "enforce_region": True,
        **extra,
    }


def _route(tmp_path, monkeypatch, groups: list[dict]):
    """Synthesize the fixture and route it with ``groups``: the report, the
    final DEF text and one child's mapped cell names."""
    root, variant = _REAL_SKY130_PNR_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)
    synth = two_child_synthesis(tmp_path)
    netlist = synth_netlist(tmp_path, synth).read_text(encoding="utf-8")
    request = _base_request(
        hdl_toplevel="top",
        netlist=str(synth_netlist(tmp_path, synth)),
        floorplan={
            "method": "explicit",
            "die_area_um": [0, 0, 120, 60],
            "core_area_um": [5, 5, 115, 55],
            "site": "unithd",
        },
        constraints={"clock_port": "clk", "clock_period_ns": 10.0},
        instance_groups=groups,
    )
    report = run_place_and_route(
        _write_request(tmp_path / "pnr_request.json", request), pdk_variant=variant
    )
    assert report["def_path"]
    with open(report["def_path"], encoding="utf-8") as handle:
        modules = dict(_MODULE_RE.findall(netlist))
        cells = [instance for _, instance in _CELL_RE.findall(modules["child"])]
        return report, handle.read(), cells


def _components(def_text: str) -> list[tuple[str, str, float, float]]:
    """``(name, master, x_um, y_um)`` for every placed COMPONENT."""
    units = re.search(r"UNITS DISTANCE MICRONS (\d+) ;", def_text)
    assert units
    scale = int(units.group(1))
    found = []
    for name, master, rest in _COMPONENT_RE.findall(def_text):
        at = _PLACED_RE.search(rest)
        if at:
            x, y = (int(value) / scale for value in at.groups())
            found.append((name.replace("\\", ""), master, x, y))
    return found


def _def_groups(def_text: str) -> dict[str, set[str]]:
    """Group name -> its member names, from a ``GROUPS`` section write_def
    wraps over as many lines as it takes."""
    start = def_text.find("\nGROUPS ")
    end = def_text.find("END GROUPS", start)
    groups = {}
    for record in re.split(r"\n\s*- ", def_text[start:end])[1:]:
        tokens = record.split(";")[0].split()
        groups[tokens[0]] = {
            member.replace("\\", "") for member in tokens[1 : tokens.index("+")]
        }
    return groups


def test_live_glob_fences_keep_each_child_in_its_own_region(tmp_path, monkeypatch):
    groups = [_group("left", _LEFT), _group("right", _RIGHT)]
    report, def_text, cells = _route(tmp_path, monkeypatch, groups)

    assert report["status"] == "ok"
    assert report["stage_reached"] == "route"
    reports = {entry["name"]: entry for entry in report["instance_groups"]}
    assert sorted(reports) == ["left", "right"]

    # Each group matched exactly one child's cells, all placed inside.
    components = _components(def_text)
    members = {
        side: {name for name, *_ in components if match_pins(pattern, [name])}
        for side, pattern in _PATTERNS.items()
    }
    for side, region in (("left", _LEFT), ("right", _RIGHT)):
        assert len(members[side]) == len(cells) > 0
        assert reports[side]["matched"] == len(cells)
        assert reports[side]["within_region"] is True
        assert reports[side]["region_um"] == region
        # A fence group's response carries no guide keys.
        assert "region_type" not in reports[side]
        assert "inside_fraction" not in reports[side]
        assert all(
            region[0] <= x <= region[2] and region[1] <= y <= region[3]
            for name, _, x, y in components
            if name in members[side]
        )
    assert not members["left"] & members["right"]

    # Two fences, one per group, each confined to its half of the core.
    regions = {
        name: (int(x0), int(x1), kind)
        for name, x0, _, x1, _, kind in _REGION_RE.findall(def_text)
    }
    assert len(regions) == 2 and {kind for _, _, kind in regions.values()} == {
        "FENCE"
    }, def_text
    left_id = min(regions, key=lambda name: regions[name][0])
    right_id = max(regions, key=lambda name: regions[name][0])
    assert regions[left_id][1] <= _CHANNEL[0] * 1000
    assert regions[right_id][0] >= _CHANNEL[1] * 1000
    # Each group holds its child's cells and, besides them, only repeaters
    # the fence qualified for and klt bound before legalization (#11303).
    def_groups = _def_groups(def_text)
    for fence_id, side in ((left_id, "left"), (right_id, "right")):
        assert members[side] <= def_groups[fence_id]
        bound = def_groups[fence_id] - members[side]
        assert all(not name.startswith("u_child_") for name in bound), bound

    # The channel holds no child cell: only buffers, taps, decap and fill.
    strays = [c for c in components if _CHANNEL[0] <= c[2] < _CHANNEL[1]]
    assert all(c[0] not in members["left"] | members["right"] for c in strays)
    assert all(re.search(r"buf|dlygate|tap|decap|fill", c[1]) for c in strays), strays


def test_live_guides_report_the_fraction_and_never_fail(tmp_path, monkeypatch):
    groups = [
        _group("left", _LEFT, region_type="guide"),
        _group("right", _RIGHT, region_type="guide"),
    ]
    report, def_text, cells = _route(tmp_path, monkeypatch, groups)

    assert report["status"] == "ok"
    assert report["stage_reached"] == "route"
    assert {kind for *_, kind in _REGION_RE.findall(def_text)} == {"GUIDE"}
    components = _components(def_text)
    for entry in report["instance_groups"]:
        x0, y0, x1, y1 = entry["region_um"]
        hits = [
            (x, y)
            for name, _, x, y in components
            if match_pins(_PATTERNS[entry["name"]], [name])
        ]
        assert len(hits) == len(cells) == entry["matched"]
        inside = [x0 <= x <= x1 and y0 <= y <= y1 for x, y in hits]
        assert entry["region_type"] == "guide"
        # The report says what the routed DEF says; it never fails the run.
        assert entry["within_region"] == all(inside)
        assert entry["inside_fraction"] == pytest.approx(
            sum(inside) / len(inside), abs=1e-4
        )


def test_live_zero_match_glob_fails_before_placement(tmp_path, monkeypatch):
    groups = [
        _group("left", _LEFT),
        {
            "name": "ghost",
            "instances": ["u_child_2/*"],
            "region_um": _RIGHT,
            "enforce_region": True,
        },
    ]
    with pytest.raises(PlaceAndRouteError) as info:
        _route(tmp_path, monkeypatch, groups)
    assert "placement fence 'ghost' pattern 'u_child_2/*' matches no instance" in str(
        info.value
    )
    assert not (tmp_path / ".klt" / "place-and-route" / "top.def").exists()


def test_live_two_fences_on_one_cell_fail_before_placement(tmp_path, monkeypatch):
    groups = [
        _group("left", _LEFT),
        {
            "name": "again",
            "instances": ["u_child_0/_01_"],
            "region_um": _RIGHT,
            "enforce_region": True,
        },
    ]
    with pytest.raises(PlaceAndRouteError) as info:
        _route(tmp_path, monkeypatch, groups)
    assert (
        "placement fence 'again': instance 'u_child_0/_01_' is already in fence 'left'"
        in str(info.value)
    )
    assert not (tmp_path / ".klt" / "place-and-route" / "top.def").exists()
