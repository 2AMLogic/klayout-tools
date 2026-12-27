"""Live: the repeaters OpenROAD's repairs insert next to a hard fence (issue #11303).

``klt synthesize`` a top over two children whose register ``en`` fans out to
every ``q`` bit, then ``klt place-and-route`` it through ``route`` with
``constraints.max_fanout: 2`` and each child fenced (``u_child_<n>/*``) into
its own half of the core. The fanout bound makes the timing-driven global
placement's ``repair_design`` insert ``u_child_<n>/place*``/``fanout*``
buffers between a child's own cells, and ``clock_tree_synthesis`` inserts
``clkbuf_*`` buffers whose loads are those cells' CLK pins.

Measured on OpenROAD ``26Q3-1510-g6cb3f2b704``, Yosys 0.67 and sky130A
(2026-12-27), 40 linked cells per child:

* **No repair step inherits the fence's group.** With the binder off, the
  ``place`` and ``cts`` DEF ``GROUPS`` sections list the linked cells only;
  every inserted buffer is group-less, and the ones on a child's own nets sit
  in the space beside the full fence. The run completes -- the hard check
  covers the linked cells (``matched: 40``, ``within_region: true``) -- and
  ``fence_audit`` reports the same escapes at ``place``, ``cts`` and ``route``.
* **Group binding before ``detailed_placement`` contains them.** With the
  binder on, every qualifying repeater joins its fence's ``dbGroup``
  (``klt_fence_0``/``klt_fence_1``) and ends each stage inside the region, so
  ``fence_audit`` is ``[]`` for every fence and stage. Of the 38 repeaters
  that qualified per fence at ``place`` and the 48 at ``cts``:
  ``u_child_0/place125`` (``sky130_fd_sc_hd__buf_4``, driven by the fence's
  ``u_child_0/_57_`` flop into ``u_child_0/_35_``) qualified by driver and
  loads; the CTS buffer ``clkbuf_4_0_0_clk`` (driven by the ``clk`` port,
  into ``clk`` pins of the child's flops) by its loads alone. The buffers on
  nets the two children share (``rst_n``, the clock tree's upper levels)
  qualify for neither and stay outside both.

Gated like ``test_place_and_route_fence_glob_live.py``: skipped, never
failed, without the toolchain.
"""

from __future__ import annotations

import dataclasses
import json
import re
from pathlib import Path

import pytest

from klayout_tools import place_and_route_fence_audit as audit
from klayout_tools import place_and_route_script as script
from klayout_tools.place_and_route import run_place_and_route
from klayout_tools.place_and_route_pins import match_pins
from klayout_tools.place_and_route_request import _validate_instance_groups
from klayout_tools.synthesize import run_synthesize
from test_place_and_route import _REAL_SKY130_PNR_VARIANT, _base_request, _write_request
from test_place_and_route import HAVE_OPENROAD as _HAVE_OPENROAD
from test_place_and_route_fence_glob_live import _components, _def_groups
from test_synthesize_modules_live import HAVE_YOSYS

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

_LEFT = [5, 5, 45, 55]
_RIGHT = [75, 5, 115, 55]
_PATTERNS = {"left": "u_child_0/*", "right": "u_child_1/*"}
_STAGES = ["place", "cts", "route"]
_BOTH, _LOADS = ("driver", "loads"), ("loads",)

#: Two children; ``en`` is registered inside each and drives every ``q`` bit,
#: so the child's own cells talk to each other across a wide fanout.
_RTL = """\
module child (
    input  wire       clk,
    input  wire       rst_n,
    input  wire [7:0] a,
    input  wire [7:0] b,
    output reg  [7:0] q,
    output wire [7:0] y
);
    reg en;
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) en <= 1'b0;
        else en <= ^a;
    end
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) q <= 8'b0;
        else q <= (a & {8{en}}) ^ (b | {8{en}});
    end
    assign y = q ^ a;
endmodule

module top (
    input  wire       clk,
    input  wire       rst_n,
    input  wire [7:0] a0,
    input  wire [7:0] b0,
    input  wire [7:0] a1,
    input  wire [7:0] b1,
    output wire [7:0] q0,
    output wire [7:0] q1,
    output wire [7:0] y0,
    output wire [7:0] y1
);
    child u_child_0 (.clk(clk), .rst_n(rst_n), .a(a0), .b(b0), .q(q0), .y(y0));
    child u_child_1 (.clk(clk), .rst_n(rst_n), .a(a1), .b(b1), .q(q1), .y(y1));
endmodule
"""


def _route(tmp_path, monkeypatch, *, bind: bool, target_stage: str = "route"):
    """Synthesize the fixture and run it to ``target_stage`` with both fences.
    ``bind=False`` keeps every production line except the binder call: the
    flow OpenROAD ran before issue #11303. Returns the report, the output directory and
    the validated groups."""
    root, variant = _REAL_SKY130_PNR_VARIANT
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)
    (tmp_path / "top.v").write_text(_RTL, encoding="utf-8")
    synth = tmp_path / "synth_request.json"
    synth.write_text(
        json.dumps(
            {
                "engine": "yosys",
                "sources": ["top.v"],
                "hdl_toplevel": "top",
                "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
            }
        ),
        encoding="utf-8",
    )
    report = run_synthesize(str(synth))
    netlist = tmp_path / ".klt" / "synthesize" / report["run_id"] / "top_synth.v"
    if not bind:
        emit = script.fence_audit_lines

        def unbound(*args):
            return dataclasses.replace(emit(*args), before_legalization=[])

        monkeypatch.setattr(script, "fence_audit_lines", unbound)
    groups = [
        {
            "name": name,
            "instances": [pattern],
            "region_um": region,
            "enforce_region": True,
        }
        for name, pattern, region in (
            ("left", _PATTERNS["left"], _LEFT),
            ("right", _PATTERNS["right"], _RIGHT),
        )
    ]
    request = _base_request(
        hdl_toplevel="top",
        netlist=str(netlist),
        floorplan={
            "method": "explicit",
            "die_area_um": [0, 0, 120, 60],
            "core_area_um": [5, 5, 115, 55],
            "site": "unithd",
        },
        constraints={"clock_port": "clk", "clock_period_ns": 10.0, "max_fanout": 2},
        instance_groups=groups,
        target_stage=target_stage,
    )
    routed = run_place_and_route(
        _write_request(tmp_path / "pnr_request.json", request), pdk_variant=variant
    )
    def_path = routed["def_path"] or routed["unrouted_def_path"]
    return routed, Path(def_path).parent, _validate_instance_groups(groups)


def _model(output: Path, stage: str):
    return audit.read_fence_audit(str(output / audit.audit_file_name("top", stage)))


def _qualifying(model, group):
    """The fence's qualifying repeaters (``name -> (qualified_by, driver,
    loads)``) and its linked members, read from the stage's model."""
    repeaters = audit._repeaters(model)
    members = audit._members(model, group)
    drivers, loads = audit._connectivity(model)
    found = {}
    for name in repeaters:
        driver = audit._endpoint_driver(name, repeaters, drivers)
        fanout = audit._endpoint_loads(name, repeaters, loads)
        by = (["driver"] if driver in members else []) + (
            ["loads"] if fanout and fanout <= members else []
        )
        if by:
            found[name] = (tuple(by), driver, sorted(fanout - {audit._PORT}))
    return found, members


def _inside(region, x, y) -> bool:
    return region[0] <= x <= region[2] and region[1] <= y <= region[3]


def _left_escapes(report: dict) -> dict[str, list[dict]]:
    (entry,) = [e for e in report["fence_audit"] if e["name"] == "left"]
    return {stage["stage"]: stage["escaped"] for stage in entry["stages"]}


def test_live_group_binding_keeps_the_repeaters_inside(tmp_path, monkeypatch):
    report, output, groups = _route(tmp_path, monkeypatch, bind=True)
    left, right = groups
    assert report["status"] == "ok" and report["stage_reached"] == "route"
    assert re.fullmatch(r"\S+", report["engine_version"])
    assert [e["name"] for e in report["fence_audit"]] == ["left", "right"]
    for entry in report["fence_audit"]:
        assert [s["stage"] for s in entry["stages"]] == _STAGES
        assert all(s["escaped"] == [] for s in entry["stages"]), entry

    counts = {}
    for stage in ("place", "cts"):
        model = _model(output, stage)
        for group, region in ((left, _LEFT), (right, _RIGHT)):
            qualifying, members = _qualifying(model, group)
            fence_group = model.instances[sorted(members)[0]].group
            kinds = {by for by, _, _ in qualifying.values()}
            counts[(stage, group["name"])] = len(qualifying)
            # Every repeater the fence qualified for was bound, and the
            # legalizer kept it inside the region.
            for name, (by, driver, fanout) in qualifying.items():
                cell = model.instances[name]
                assert cell.group == fence_group, name
                assert _inside(region, cell.x / model.scale, cell.y / model.scale), name
                if by == _BOTH:
                    # A net between two original members of the fence.
                    assert driver in members and fanout
                else:
                    # A top-level port drives it into members only.
                    assert by == _LOADS and driver is None
            # A repair's own buffer between a child's cells at both stages,
            # and a clock-tree buffer the clock port drives once CTS ran.
            assert {_BOTH, _LOADS} <= kinds, (stage, group["name"], kinds)
            assert any(
                by == _BOTH and name.startswith("u_child_")
                for name, (by, _, _) in qualifying.items()
            )
            if stage == "cts":
                assert any(
                    by == _LOADS and name.startswith("clkbuf_")
                    for name, (by, _, _) in qualifying.items()
                )
            # Members alone are the hard check's business.
            assert (
                report["instance_groups"][groups.index(group)]["within_region"] is True
            )
    assert (
        counts[("place", "left")] > 0
        and counts[("cts", "left")] > counts[("place", "left")]
    )
    def_groups = _def_groups((output / "top.cts.def").read_text())
    left_group = next(m for m in def_groups.values() if "u_child_0/_17_" in m)
    assert any(n.startswith("clkbuf_") for n in left_group)
    assert any(
        n.startswith("u_child_0/") and not n.startswith("u_child_0/_")
        for n in left_group
    )


def test_live_without_binding_the_escapes_are_reported_not_fatal(tmp_path, monkeypatch):
    report, output, groups = _route(tmp_path, monkeypatch, bind=False)
    (left, _right) = groups
    assert report["status"] == "ok" and report["stage_reached"] == "route"
    escaped = _left_escapes(report)
    assert list(escaped) == _STAGES
    # A repeater on a net between two members of the fence: outside, in no
    # group, and the same cell at every later stage.
    between = [e for e in escaped["place"] if e["qualified_by"] == list(_BOTH)]
    assert between
    (first,) = between[:1]
    assert first["group"] is None
    assert first["driver"].startswith("u_child_0/") and first["name"].startswith(
        "u_child_0/"
    )
    assert all(load.startswith("u_child_0/") for load in first["loads"])
    for stage in _STAGES:
        surviving = {e["name"]: e for e in escaped[stage]}
        assert (surviving[first["name"]]["x_um"], surviving[first["name"]]["y_um"]) == (
            first["x_um"],
            first["y_um"],
        )
        assert all(
            not _inside(_LEFT, e["x_um"], e["y_um"]) and e["group"] is None
            for e in escaped[stage]
        )
    # A clock-tree buffer the top-level clock port drives into members.
    assert any(
        e["qualified_by"] == list(_LOADS)
        and e["driver"] is None
        and e["name"].startswith("clkbuf_")
        for e in escaped["cts"]
    )
    # No repair step inherited the group: the DEF groups hold linked cells.
    members = {
        n
        for group in _def_groups((output / "top.cts.def").read_text()).values()
        for n in group
    }
    assert all(n.startswith("u_child_") for n in members)
    linked = {
        n
        for n, *_ in _components((output / "top.cts.def").read_text())
        if n.startswith("u_child_0/_")
    }
    assert linked and linked <= members
    # The DEF also carries the hierarchical buffers the repair inserted
    # under the fence's own glob; the hard check leaves those to `fence_audit`.
    components = _components((output / "top.cts.def").read_text())
    under_glob = {n for n, *_ in components if match_pins(_PATTERNS["left"], [n])}
    assert len(under_glob) > len(linked)
    measured = {g["name"]: g for g in report["instance_groups"]}["left"]
    assert (measured["matched"], measured["within_region"]) == (len(linked), True)


def test_live_a_source_tagged_def_cell_stays_a_fence_member(tmp_path, monkeypatch):
    # ``floorplan.method: "def"``: OpenROAD keeps the input DEF's ``+ SOURCE``
    # on the linked cell, and the later repairs still buffer around it.
    _, output, _ = _route(tmp_path, monkeypatch, bind=True, target_stage="place")
    placed = (output / "top.place.def").read_text()
    member = "u_child_0/_17_"
    (master,) = re.findall(rf"- {member} (\S+)", placed)
    floorplan_def = tmp_path / "floorplan.def"
    header = placed[: placed.index("\nCOMPONENTS ")].splitlines()
    floorplan_def.write_text(
        # The floorplan stage runs `make_tracks` itself.
        "\n".join(line for line in header if not line.startswith("TRACKS "))
        + f"\nCOMPONENTS 1 ;\n    - {member} {master} + SOURCE USER ;\n"
        + "END COMPONENTS\nEND DESIGN\n"
    )
    request = json.loads((tmp_path / "pnr_request.json").read_text())
    request["floorplan"] = {"method": "def", "def_path": str(floorplan_def)}
    request["instance_groups"] = [
        {
            "name": "member",
            "instances": [member],
            "region_um": _LEFT,
            "enforce_region": True,
        }
    ]
    report = run_place_and_route(
        _write_request(tmp_path / "def_request.json", request),
        pdk_variant=_REAL_SKY130_PNR_VARIANT[1],
    )

    (measured,) = report["instance_groups"]
    assert (measured["matched"], measured["within_region"]) == (1, True)
    output = Path(report["unrouted_def_path"]).parent
    final = Path(report["unrouted_def_path"]).read_text()
    assert re.search(rf"- {member} {master} \+ SOURCE USER", final)
    model = _model(output, "place")
    assert model.instances[member].linked
    (group,) = _validate_instance_groups(request["instance_groups"])
    assert audit._members(model, group) == {member}
    assert any(not cell.linked for cell in model.instances.values())
    assert [s["stage"] for s in report["fence_audit"][0]["stages"]] == ["place"]
