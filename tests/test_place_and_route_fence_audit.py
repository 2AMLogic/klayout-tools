"""The inserted-repeater audit of a hard placement fence (issue #11303), on
synthetic connectivity models: which repeaters qualify for a fence, and which
of those ended a stage outside it. The Tcl itself runs in
``test_place_and_route_fence_audit_live.py``."""

from __future__ import annotations

import dataclasses
import re
from pathlib import Path

import pytest

from helpers.subprocess_fakes import patch_openroad_run
from klayout_tools import place_and_route
from klayout_tools import place_and_route_detour as detour
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_fence_audit import (
    FenceAuditTcl,
    _tcl_words,
    audit_file_name,
    escaped_repeaters,
    fence_audit_lines,
    read_fence_audit,
    response_fields,
    retained_artifacts,
)
from klayout_tools.place_and_route_fence_release import release_warnings
from klayout_tools.place_and_route_request import _validate_instance_groups
from test_place_and_route import (
    _TCL_PATH_WORD,
    _script_write_path,
    _setup_success_env,
    _stub_merge_with_pdk_layer_map,
    _stub_openroad_success,
)

#: The DEF the stubbed engine writes: the six linked ``tile/`` cells of
#: :func:`_design`, all inside the region, and nothing inserted.
_TILE_DEF = (
    "UNITS DISTANCE MICRONS 1000 ;\n"
    "DIEAREA ( 0 0 ) ( 100000 50000 ) ;\n"
    "COMPONENTS 6 ;\n"
    + "".join(
        f"  - {name} sky130_fd_sc_hd__cell + PLACED ( {x} 1000 ) N ;\n"
        for name, x in (
            ("tile/src", 1000),
            ("tile/buf0", 2000),
            ("tile/load", 3000),
            ("tile/load_b", 4000),
            ("tile/sink", 5000),
            ("tile/load_c", 6000),
        )
    )
    + "END COMPONENTS\n"
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

UNITS = 1000
REGION = [0, 0, 10, 10]
OUT = (11000, 1000)  # 11 um, outside REGION
LINKED, INSERTED = "NONE", "TIMING"
STAGES = ("place", "cts", "route")


def _group(name="tile", instances=("tile/*",), **extra):
    return _validate_instance_groups(
        [{"name": name, "instances": list(instances), "region_um": REGION, **extra}]
    )[0]


def _fence(**extra):
    return _group(enforce_region=True, **extra)


def _cell(name, master="buf", at=OUT, source=INSERTED, group=None, placed=1, **pins):
    return (name, master, *at, source, group, pins, placed)


def _dump(cells, ports=()):
    """``klt_fence_dump`` text for ``cells`` and ``ports`` (``name, io, net``)."""
    lines = [f"units {UNITS}"]
    for name, master, x, y, source, group, pins, placed in cells:
        lines.append(f"inst {name} {master} {x} {y} {source} {group or '{}'} {placed}")
        lines += [
            f"pin {name} {pin} {io} SIGNAL {net}" for pin, (io, net) in pins.items()
        ]
    lines += [f"port {name} {io} {net}" for name, io, net in ports]
    lines.append(f"end {len(lines)}")
    return "\n".join(lines) + "\n"


#: A fence over ``tile/src`` (flop), ``tile/buf0`` (a repeater the netlist
#: already had), ``tile/load``, ``tile/load_b``, ``tile/load_c`` and
#: ``tile/sink``; every ``other/`` cell is outside it. Every inserted
#: repeater sits outside the region.
def _design():
    member = dict(source=LINKED, group="klt_fence_0")
    outside = dict(source=LINKED, group=None, at=(50000, 50000))
    return [
        _cell("tile/src", "dfrtp", (1000, 1000), **member, Q=("OUTPUT", "q")),
        _cell(
            "tile/buf0",
            "buf",
            (2000, 1000),
            **member,
            A=("INPUT", "n0"),
            X=("OUTPUT", "n1"),
        ),
        _cell("tile/load", "xor", (3000, 1000), **member, A=("INPUT", "n2")),
        _cell("tile/load_b", "xor", (4000, 1000), **member, A=("INPUT", "n10")),
        _cell("tile/load_c", "xor", (6000, 1000), **member, A=("INPUT", "n6")),
        _cell("tile/sink", "xor", (5000, 1000), **member, A=("INPUT", "n3")),
        _cell("other/gate", "and", **outside, A=("INPUT", "n4"), X=("OUTPUT", "n5")),
        _cell("other/gate2", "and", **outside, A=("INPUT", "n6")),
        _cell("other/gate3", "and", **outside, A=("INPUT", "n7")),
        # A member drives it; its loads are all outside: driver only.
        _cell("r_driver", A=("INPUT", "q"), X=("OUTPUT", "n4")),
        # A port drives it; its loads are all members: loads only.
        _cell("r_loads", A=("INPUT", "in"), X=("OUTPUT", "n2")),
        # A member (a pre-existing repeater) drives it into a member: both.
        _cell("r_both", A=("INPUT", "n1"), X=("OUTPUT", "n3")),
        # A member drives it, but one load is outside: the loads do not qualify.
        _cell("r_mixed", A=("INPUT", "q"), X=("OUTPUT", "n6")),
        # An outside cell drives it: nothing qualifies it.
        _cell("r_ext", A=("INPUT", "n5"), X=("OUTPUT", "n7")),
        # A chain between two members: every link qualifies both ways.
        _cell("c1", A=("INPUT", "q"), X=("OUTPUT", "n8")),
        _cell("c2", A=("INPUT", "n8"), X=("OUTPUT", "n10")),
    ]


def _model(tmp_path, cells, ports=()):
    path = tmp_path / "place.txt"
    path.write_text(_dump(cells, ports))
    return read_fence_audit(str(path))


def _escaped(tmp_path, cells, group=None, ports=()):
    return escaped_repeaters(_model(tmp_path, cells, ports), group or _fence())


def test_tcl_words_reads_list_quoting():
    assert _tcl_words("inst {q0[6]} buf 1 2 NONE {} 1") == [
        "inst",
        "q0[6]",
        "buf",
        "1",
        "2",
        "NONE",
        "",
        "1",
    ]
    assert _tcl_words("pin a\\ b\\}c A") == ["pin", "a b}c", "A"]
    assert _tcl_words("") == []
    assert _tcl_words("units 1000") == ["units", "1000"]


def test_read_fence_audit_missing_or_malformed(tmp_path):
    assert read_fence_audit(str(tmp_path / "absent.txt")) is None
    bare = tmp_path / "bare.txt"
    bare.write_text("inst a b 1 2 NONE {} 1\n")
    assert read_fence_audit(str(bare)) is None
    model = _model(tmp_path, _design())
    assert model.scale == UNITS
    assert model.instances["tile/src"].net("OUTPUT") == "q"
    assert model.instances["r_driver"].inserted
    assert not model.instances["tile/buf0"].inserted


def test_member_driver_member_loads_and_mixed_loads(tmp_path):
    by = {entry["name"]: entry for entry in _escaped(tmp_path, _design())}
    assert sorted(by) == ["c1", "c2", "r_both", "r_driver", "r_loads", "r_mixed"]
    assert by["r_driver"]["qualified_by"] == ["driver"]
    assert (by["r_driver"]["driver"], by["r_driver"]["loads"]) == (
        "tile/src",
        ["other/gate"],
    )
    assert by["r_loads"]["qualified_by"] == ["loads"]
    assert (by["r_loads"]["driver"], by["r_loads"]["loads"]) == (None, ["tile/load"])
    assert by["r_both"]["qualified_by"] == ["driver", "loads"]
    # A member drives it, but a load outside the fence fails the loads rule.
    assert by["r_mixed"]["qualified_by"] == ["driver"]
    assert sorted(by["r_mixed"]["loads"]) == ["other/gate2", "tile/load_c"]
    assert (by["r_driver"]["x_um"], by["r_driver"]["y_um"]) == (11.0, 1.0)
    assert by["r_driver"]["group"] is None and by["r_driver"]["master"] == "buf"


def test_repeater_chain_qualifies_through_its_links(tmp_path):
    chain = [e for e in _escaped(tmp_path, _design()) if e["name"] in ("c1", "c2")]
    assert [(e["name"], e["qualified_by"], e["driver"], e["loads"]) for e in chain] == [
        ("c1", ["driver", "loads"], "tile/src", ["tile/load_b"]),
        ("c2", ["driver", "loads"], "tile/src", ["tile/load_b"]),
    ]


def test_top_level_port_is_an_external_endpoint(tmp_path):
    # The input port ``in`` drives ``r_loads``: no member driver. The output
    # port ``out`` is a load outside the fence, so ``r_port`` (member driver)
    # no longer qualifies by its loads, and ``r_loads`` (the same net) not at all.
    cells = [c for c in _design() if c[0] != "r_ext"]
    cells.append(_cell("r_port", A=("INPUT", "q"), X=("OUTPUT", "n2")))
    ports = [("out", "OUTPUT", "n2"), ("in", "INPUT", "in")]
    by = {e["name"]: e for e in _escaped(tmp_path, cells, ports=ports)}
    assert by["r_port"]["qualified_by"] == ["driver"]
    assert by["r_port"]["loads"] == ["tile/load"]
    assert "r_loads" not in by


def test_cells_outside_the_audit(tmp_path):
    # Nothing qualifies ``r_ext`` (an outside driver, outside loads);
    # ``tile/inserted`` matches the fence glob but was inserted and drives
    # only outside cells; a diode and a filler are not repeaters.
    cells = [
        c
        for c in _design()
        if c[0] not in ("r_driver", "r_loads", "r_both", "r_mixed", "c1", "c2")
    ]
    cells += [
        _cell("tile/inserted", A=("INPUT", "n5"), X=("OUTPUT", "n9")),
        _cell(
            "other/gate4",
            "and",
            source=LINKED,
            group=None,
            at=(50000, 50000),
            A=("INPUT", "n9"),
        ),
        _cell("tile/diode", "diode", DIODE=("INPUT", "q")),
        _cell("FILLER_1", "fill", source="DIST"),
    ]
    assert _escaped(tmp_path, cells) == []


def test_only_placed_origins_outside_the_closed_region_escape(tmp_path):
    src = _cell(
        "tile/src", "dfrtp", (1000, 1000), LINKED, "klt_fence_0", Q=("OUTPUT", "q")
    )
    cells = [
        src,
        _cell("on_edge", A=("INPUT", "q"), X=("OUTPUT", "n2"), at=(10000, 10000)),
        _cell("just_out", A=("INPUT", "q"), X=("OUTPUT", "n2"), at=(10001, 1000)),
        _cell("unplaced", at=(0, 0), placed=0, A=("INPUT", "q"), X=("OUTPUT", "n2")),
    ]
    (entry,) = _escaped(tmp_path, cells)
    assert entry["name"] == "just_out"
    assert (entry["x_um"], entry["y_um"]) == (10.001, 1.0)


def test_members_are_the_cells_matching_the_fence_patterns(tmp_path):
    # An exact-name fence over three of the six ``tile/`` cells: ``tile/sink``
    # is linked but not a member, so ``r_both``'s loads no longer qualify.
    listed = ["tile/src", "tile/buf0", "tile/load"]
    group = _fence(instances=listed)
    # OpenDB holds only the listed cells in the fence's group.
    cells = [
        (*c[:5], None, *c[6:]) if c[4] == LINKED and c[0] not in listed else c
        for c in _design()
    ]
    by = {e["name"]: e for e in _escaped(tmp_path, cells, group)}
    assert by["r_both"]["qualified_by"] == ["driver"]
    assert by["r_loads"]["qualified_by"] == ["loads"]
    assert sorted(by) == ["c1", "c2", "r_both", "r_driver", "r_loads", "r_mixed"]


def test_empty_result_when_everything_qualifying_is_inside(tmp_path):
    cells = [
        _cell(
            "tile/src", "dfrtp", (1000, 1000), LINKED, "klt_fence_0", Q=("OUTPUT", "q")
        ),
        _cell(
            "tile/load", "xor", (2000, 1000), LINKED, "klt_fence_0", A=("INPUT", "n2")
        ),
        _cell(
            "bound",
            at=(3000, 1000),
            group="klt_fence_0",
            A=("INPUT", "q"),
            X=("OUTPUT", "n2"),
        ),
    ]
    assert _escaped(tmp_path, cells) == []


@pytest.mark.parametrize("stage", STAGES)
def test_fenced_lines_per_stage(tmp_path, stage):
    audit = fence_audit_lines(stage, [_fence()], str(tmp_path), "top")
    assert audit.declarations[0].startswith("proc klt_inserted ")
    assert audit.before_def == [
        f"klt_fence_dump {tmp_path}/{audit_file_name('top', stage)}"
    ]
    assert audit.before_legalization == ([] if stage == "route" else ["klt_fence_bind"])
    assert retained_artifacts([_fence()], "top", stage) == [
        audit_file_name("top", stage)
    ]


@pytest.mark.parametrize(
    "groups",
    [
        None,
        [],
        [_group()],
        [_fence(region_type="guide")],
        [_group(), _fence(region_type="guide")],
    ],
)
def test_no_lines_without_a_hard_fence(tmp_path, groups):
    empty = FenceAuditTcl()
    assert all(
        fence_audit_lines(s, groups, str(tmp_path), "top") == empty for s in STAGES
    )
    assert all(retained_artifacts(groups, "top", s) == [] for s in STAGES)
    assert (
        response_fields(groups, str(tmp_path), "top", "route", PlaceAndRouteError) == {}
    )


def test_floorplan_and_literal_paths(tmp_path):
    assert (
        fence_audit_lines("floorplan", [_fence()], str(tmp_path), "top")
        == FenceAuditTcl()
    )
    assert retained_artifacts([_fence()], "top", "floorplan") == []
    audit = fence_audit_lines("cts", [_fence()], "/tmp/a b", "top")
    assert audit.before_def == [r"klt_fence_dump /tmp/a\ b/top_cts_fence_audit.txt"]


def test_response_per_stage_up_to_the_target(tmp_path):
    for stage in STAGES:
        (tmp_path / audit_file_name("top", stage)).write_text(_dump(_design()))
    fields = response_fields(
        [_fence()], str(tmp_path), "top", "route", PlaceAndRouteError
    )
    (fence,) = fields["fence_audit"]
    assert fence["name"] == "tile"
    assert [s["stage"] for s in fence["stages"]] == list(STAGES)
    assert [len(s["escaped"]) for s in fence["stages"]] == [6, 6, 6]
    assert (
        fence["stages"][0]
        == response_fields(
            [_fence()], str(tmp_path), "top", "place", PlaceAndRouteError
        )["fence_audit"][0]["stages"][0]
    )
    (tmp_path / audit_file_name("top", "cts")).write_text(_dump([]))
    fields = response_fields(
        [_fence()], str(tmp_path), "top", "cts", PlaceAndRouteError
    )
    assert [(s["stage"], s["escaped"]) for s in fields["fence_audit"][0]["stages"]] == [
        ("place", fence["stages"][0]["escaped"]),
        ("cts", []),
    ]
    assert response_fields(
        [_fence()], str(tmp_path), "top", "floorplan", PlaceAndRouteError
    ) == {"fence_audit": [{"name": "tile", "stages": []}]}


def test_missing_evidence_is_refused_not_reported_clean(tmp_path):
    (tmp_path / audit_file_name("top", "place")).write_text(_dump(_design()))
    with pytest.raises(
        PlaceAndRouteError,
        match="evidence for placement fence 'tile' after the 'cts' stage",
    ):
        response_fields([_fence()], str(tmp_path), "top", "route", PlaceAndRouteError)


_MEASURED = {"name": "pair", "instances": ["tile/*"], "region_um": REGION}
_GUIDE = {**_MEASURED, "enforce_region": True, "region_type": "guide"}
_HARD = {**_MEASURED, "enforce_region": True}


_FENCE_DUMP_RE = re.compile(rf"^klt_fence_dump {_TCL_PATH_WORD}$")


def write_fence_models(monkeypatch, text: str) -> None:
    """Have the stubbed engine write ``text`` as every stage's
    ``klt_fence_dump``; the stage stub itself knows nothing of fences."""
    base = place_and_route.subprocess.run

    def fake_run(cmd, **kwargs):
        completed = base(cmd, **kwargs)
        if cmd[:2] != ["openroad", "-version"]:
            path = _script_write_path(cmd[-1], _FENCE_DUMP_RE)
            if path is not None:
                Path(path).write_text(text)
        return completed

    patch_openroad_run(monkeypatch, fake_run)


def _run(tmp_path, monkeypatch, groups):
    request = _setup_success_env(
        tmp_path, monkeypatch, instance_groups=groups, outputs={"dir": "artifacts"}
    )
    _stub_openroad_success(monkeypatch, def_text=_TILE_DEF)
    write_fence_models(monkeypatch, _dump(_design()))
    _stub_merge_with_pdk_layer_map(monkeypatch)
    return run_place_and_route(request), tmp_path / "artifacts"


def test_stubbed_run_reports_the_audit_and_emits_the_lines(tmp_path, monkeypatch):
    report, artifacts = _run(tmp_path, monkeypatch, [_HARD])
    assert report["status"] == "ok"
    (fence,) = report["fence_audit"]
    assert (
        fence["name"],
        [(s["stage"], len(s["escaped"])) for s in fence["stages"]],
    ) == (
        "pair",
        [("place", 6), ("cts", 6), ("route", 6)],
    )
    assert {e["name"] for e in fence["stages"][2]["escaped"]} >= {"c1", "r_loads"}
    for stage in STAGES:
        script = (artifacts / f"pnr_gcd_{stage}.tcl").read_text()
        assert script.count("proc klt_fence_bind {} {") == 1
        assert f"klt_fence_dump {artifacts}/gcd_{stage}_fence_audit.txt" in script
        # Nothing legalizes at `route`, so nothing is bound there.
        assert ("\nklt_fence_bind\n" in script) == (stage != "route")
    cts = (artifacts / "pnr_gcd_cts.tcl").read_text()
    place = (artifacts / "pnr_gcd_place.tcl").read_text()
    assert (
        "klt_fence_bind\ndetailed_placement" in cts
        and "klt_fence_bind\ndetailed_placement" in place
    )
    # The hard check itself still covers the six linked cells.
    assert [(g["matched"], g["within_region"]) for g in report["instance_groups"]] == [
        (6, True)
    ]


@pytest.mark.parametrize(
    "groups", [[], [_MEASURED], [_GUIDE]], ids=["none", "measured", "guide"]
)
def test_request_without_a_hard_fence_is_unchanged(tmp_path, monkeypatch, groups):
    report, artifacts = _run(tmp_path, monkeypatch, groups)
    assert "fence_audit" not in report
    for stage in STAGES:
        script = (artifacts / f"pnr_gcd_{stage}.tcl").read_text()
        assert "klt_fence_" not in script and "klt_inserted" not in script
        assert not (artifacts / f"gcd_{stage}_fence_audit.txt").exists()


def test_a_full_fence_releases_its_repeaters_instead_of_failing(tmp_path, monkeypatch):
    # The legalizer cannot fit the bound repeaters (DPL-0701) at `place`: the
    # stage runs once more without the binder and the audit reports them.
    base = detour.run_openroad
    attempts: list[tuple[str, bool]] = []

    def fake_openroad(script_path, metrics_path, **kwargs):
        bound = "\nklt_fence_bind\n" in Path(script_path).read_text()
        attempts.append((Path(script_path).name, bound))
        result = base(script_path, metrics_path, **kwargs)
        if bound and script_path.endswith("_place.tcl"):
            return dataclasses.replace(
                result,
                stdout=result.stdout
                + "[WARNING DPL-0701] NegotiationLegalizer did not fully "
                "converge. Violations remain: 40\n",
            )
        return result

    monkeypatch.setattr(detour, "run_openroad", fake_openroad)
    report, artifacts = _run(tmp_path, monkeypatch, [_HARD])
    assert report["status"] == "ok"
    assert attempts[:3] == [
        ("pnr_gcd_floorplan.tcl", False),
        ("pnr_gcd_place.tcl", True),
        ("pnr_gcd_place.tcl", False),
    ]
    assert ("pnr_gcd_cts.tcl", True) in attempts
    assert "\nklt_fence_bind\n" not in (artifacts / "pnr_gcd_place.tcl").read_text()
    (warning,) = [w for w in report["warnings"] if "fence repeaters" in w]
    assert warning == release_warnings(["place"])[0]
    assert "at the 'place' stage" in warning
    assert [
        (s["stage"], len(s["escaped"])) for s in report["fence_audit"][0]["stages"]
    ] == [
        ("place", 6),
        ("cts", 6),
        ("route", 6),
    ]
    assert release_warnings([]) == []


def test_a_converging_bound_stage_runs_once(tmp_path, monkeypatch):
    base = detour.run_openroad
    attempts = []

    def fake_openroad(script_path, metrics_path, **kwargs):
        attempts.append(Path(script_path).name)
        return base(script_path, metrics_path, **kwargs)

    monkeypatch.setattr(detour, "run_openroad", fake_openroad)
    report, _ = _run(tmp_path, monkeypatch, [_HARD])
    assert attempts.count("pnr_gcd_place.tcl") == 1
    assert not [w for w in report["warnings"] if "fence repeaters" in w]
