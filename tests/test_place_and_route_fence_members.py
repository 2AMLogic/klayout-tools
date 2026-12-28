"""Who is a member of a hard placement fence (issue #11303): the identities
``klt_fence_record`` wrote as the fences were installed, not a cell's DEF
``+ SOURCE`` -- in the hard check, the repeater audit and a resumed run."""

from __future__ import annotations

import os

import pytest

from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_fence_audit import (
    FenceAuditTcl,
    fence_audit_lines,
    members_file_name,
    read_fence_members,
    retained_artifacts,
)
from klayout_tools.place_and_route_fences import final_group_reports
from test_place_and_route_fence_audit import (
    LINKED,
    _cell,
    _design,
    _escaped,
    _fence,
    _group,
)
from test_place_and_route_resume import STAGES, _fenced_env, _record_stage_runs

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: A DEF floorplan's linked cells keep their ``+ SOURCE`` through every later
#: DEF; the repair's own buffer matches the fence glob and sits outside.
_TAGGED_DEF = (
    "UNITS DISTANCE MICRONS 1000 ;\n"
    "DIEAREA ( 0 0 ) ( 100000 50000 ) ;\n"
    "COMPONENTS 3 ;\n"
    "  - tile/src sky130_fd_sc_hd__dfrtp_1 + SOURCE USER"
    " + PLACED ( 1000 1000 ) N ;\n"
    "  - tile/g\\[0\\] sky130_fd_sc_hd__xor2_1 + SOURCE TIMING"
    " + PLACED ( 2000 1000 ) N ;\n"
    "  - tile/repair sky130_fd_sc_hd__buf_1 + SOURCE TIMING"
    " + PLACED ( 11000 1000 ) N ;\n"
    "END COMPONENTS\n"
)
_RECORD = (
    "inst tile/src klt_fence_0\n"
    "inst {tile/g\\[0\\]} klt_fence_0\n"
    "inst other/gate {}\n"
    "end 3\n"
)


def _reports(tmp_path, group, def_text=_TAGGED_DEF):
    path = tmp_path / "top.place.def"
    path.write_text(def_text)
    return final_group_reports(
        str(path), [group], PlaceAndRouteError, str(tmp_path), "top"
    )


@pytest.mark.parametrize(
    ("patterns", "matched"),
    [(["tile/*"], 2), (["tile/src"], 1), (["tile/g[0]"], 1)],
    ids=["glob", "exact", "escaped"],
)
def test_a_source_tagged_member_stays_in_the_hard_check(tmp_path, patterns, matched):
    (tmp_path / members_file_name("top")).write_text(_RECORD)
    (report,) = _reports(tmp_path, _fence(instances=patterns))
    assert (report["matched"], report["within_region"]) == (matched, True)


def test_a_source_tagged_member_outside_the_region_still_fails(tmp_path):
    (tmp_path / members_file_name("top")).write_text(_RECORD)
    moved = _TAGGED_DEF.replace("( 1000 1000 )", "( 50000 1000 )")
    with pytest.raises(PlaceAndRouteError, match="does not satisfy placement fence"):
        _reports(tmp_path, _fence(), moved)


@pytest.mark.parametrize(
    "record",
    [None, "", "inst tile/src klt_fence_0\n", "inst tile/src\nend 1\n"],
    ids=["absent", "empty", "truncated", "malformed"],
)
def test_a_hard_check_without_its_record_is_refused(tmp_path, record):
    if record is not None:
        (tmp_path / members_file_name("top")).write_text(record)
    with pytest.raises(PlaceAndRouteError, match="no complete record"):
        _reports(tmp_path, _fence())


def test_only_a_hard_fence_needs_the_record(tmp_path):
    (report,) = _reports(tmp_path, _group())
    assert report["matched"] == 3
    assert final_group_reports(None, [_fence()], PlaceAndRouteError, "", "top") is None


def test_the_record_lists_members_as_a_def_spells_them(tmp_path):
    path = tmp_path / "record.txt"
    path.write_text(_RECORD)
    assert read_fence_members(str(path)) == {"tile/src", "tile/g[0]"}


def test_floorplan_records_after_the_fences_and_literal_paths(tmp_path):
    audit = fence_audit_lines("floorplan", [_fence()], "/tmp/a b", "top")
    assert (audit.declarations, audit.before_legalization) == ([], [])
    assert audit.before_def[0] == "proc klt_fence_record {path} {"
    assert audit.before_def[-1] == r"klt_fence_record /tmp/a\ b/top_fence_members.txt"
    assert retained_artifacts([_fence()], "top", "floorplan") == [
        members_file_name("top")
    ]
    cts = fence_audit_lines("cts", [_fence()], "/tmp/a b", "top")
    assert cts.declarations[-1] == (
        r"set klt_fence_record /tmp/a\ b/top_fence_members.txt"
    )
    assert cts.before_def == [r"klt_fence_dump /tmp/a\ b/top_cts_fence_audit.txt"]
    assert fence_audit_lines("floorplan", [_group()], "/tmp", "top") == FenceAuditTcl()
    assert retained_artifacts([_group()], "top", "floorplan") == []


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


def test_a_bidirectional_macro_pin_is_an_external_load(tmp_path):
    # The port drives ``r_bidir`` into a member and a macro's INOUT pin, so its
    # loads are not all members; without the macro pin they are.
    member = dict(linked=LINKED, group="klt_fence_0", at=(1000, 1000))
    cells = [
        _cell("tile/load", "xor", **member, A=("INPUT", "n")),
        _cell("r_bidir", A=("INPUT", "in"), X=("OUTPUT", "n")),
    ]
    assert [e["name"] for e in _escaped(tmp_path, cells)] == ["r_bidir"]
    macro = _cell("external", "macro", linked=LINKED, DQ=("INOUT", "n"))
    assert _escaped(tmp_path, [*cells, macro]) == []


def test_resume_replays_from_floorplan_without_the_record(tmp_path, monkeypatch):
    request_path = _fenced_env(tmp_path, monkeypatch)
    first = run_place_and_route(request_path)
    record = tmp_path / "artifacts" / members_file_name("gcd")
    whole = record.read_text()
    ran = _record_stage_runs(monkeypatch)

    for damage in (lambda: os.unlink(record), lambda: record.write_text(whole[:20])):
        ran.clear()
        damage()
        replay = run_place_and_route(request_path, resume=True)
        assert ran == STAGES
        assert replay["fence_audit"] == first["fence_audit"]
        assert replay["instance_groups"] == first["instance_groups"]
