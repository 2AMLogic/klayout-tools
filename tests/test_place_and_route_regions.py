"""Glob fences and guides for enforced ``instance_groups`` regions (issue #11289).

Exact-name fences are ``test_place_and_route_fences.py``. Here an enforced
group's ``instances`` may be a glob, and ``region_type: "guide"`` asks for an
advisory region that reports instead of failing.
"""

import re
import shutil

import pytest

from klayout_tools.place_and_route_fences import (
    checked_fence_reports,
    fence_failure_context,
    placement_fence_lines,
)
from klayout_tools.place_and_route_pins import read_def_instance_groups
from klayout_tools.place_and_route_request import (
    PlaceAndRouteError,
    _validate_instance_groups,
)
from test_place_and_route_fences import (
    _inside_fence,
    _placed_origins,
    _run_fence_placement,
)
from test_place_and_route_pins import _COMPONENTS_DEF

GROUP = {"name": "pair", "instances": ["dly0", "dly[2]"], "region_um": [10, 20, 16, 22]}
GLOB = {
    "name": "left",
    "instances": ["u_child_0/*"],
    "region_um": [1.0, 0.0, 4.0, 2.0],
    "enforce_region": True,
}


def _group(name, instances, region_um, **extra):
    (group,) = _validate_instance_groups(
        [{"name": name, "instances": instances, "region_um": region_um, **extra}]
    )
    return group


def _fenced(instances, region_um, **extra):
    return _group("pair", instances, region_um, enforce_region=True, **extra)


@pytest.mark.parametrize(
    "update,diagnostic",
    [
        ({"enforce_region": True, "region_type": "wall"}, "must be 'fence' or 'guide'"),
        ({"region_type": "guide"}, "region_type requires enforce_region: true"),
        (
            {"enforce_region": False, "region_type": "guide"},
            "region_type requires enforce_region: true",
        ),
    ],
)
def test_invalid_region_type(update, diagnostic):
    with pytest.raises(PlaceAndRouteError, match=diagnostic):
        _validate_instance_groups([{**GROUP, **update}])


@pytest.mark.parametrize("region_type", [None, "fence", "guide"])
def test_enforced_region_accepts_globs(region_type):
    (group,) = _validate_instance_groups([dict(GLOB, region_type=region_type)])
    assert group["instances"] == ["u_child_0/*"]
    # Only the non-default kind is kept, so a fence validates as before.
    assert group.get("region_type") == ("guide" if region_type == "guide" else None)


def test_order_still_rejects_globs():
    with pytest.raises(PlaceAndRouteError, match="order requires exact instance names"):
        _validate_instance_groups([dict(GLOB, order={"axis": "x"})])


def test_glob_fence_and_guide_scripts():
    guide = dict(GLOB, name="right", instances=["u_child_1/*"], region_type="guide")
    # The guide is requested first; the fence is still installed first.
    lines = placement_fence_lines(_validate_instance_groups([guide, GLOB]))
    script = "\n".join(lines)
    installer = "proc klt_install_fence {name members x0 y0 x1 y1 {type EXCLUSIVE}} {"
    assert installer in script
    assert "proc klt_fence_members {b kind name pattern} {" in script
    commands = [line for line in lines if "catch {klt_install_fence" in line]
    assert commands == [
        "if {[catch {klt_install_fence left [list u_child_0/*] 1.0 0.0 4.0 2.0}"
        " reason]} {",
        "if {[catch {klt_install_fence right [list u_child_1/*] 1.0 0.0 4.0 2.0"
        " SUGGESTED} reason]} {",
    ]
    # An explicit "fence" is the default: no guide anywhere in the script.
    explicit = "\n".join(
        placement_fence_lines(
            _validate_instance_groups([dict(GLOB, region_type="fence")])
        )
    )
    assert "SUGGESTED" not in explicit


def test_glob_fence_is_judged_by_its_expansion(tmp_path):
    path = tmp_path / "placed.def"
    path.write_text(_COMPONENTS_DEF)
    # ``dly*`` expands to three cells here, against one requested pattern.
    group = _fenced(["dly*"], region_um=[0, 0, 100, 50])
    reports = read_def_instance_groups(str(path), [group])
    assert reports[0]["matched"] == 3
    assert checked_fence_reports(reports, [group], PlaceAndRouteError) == reports
    # One expanded cell outside fails it, wherever the pattern count stands.
    tight = dict(group, region_um=[0, 0, 15, 50])
    reports = read_def_instance_groups(str(path), [tight])
    assert (reports[0]["matched"], reports[0]["within_region"]) == (3, False)
    with pytest.raises(PlaceAndRouteError, match="placement fence 'pair'"):
        checked_fence_reports(reports, [tight], PlaceAndRouteError)
    # A pattern matching nothing is not evidence of a satisfied fence.
    ghost = _fenced(["ghost*"], region_um=[0, 0, 100, 50])
    reports = read_def_instance_groups(str(path), [ghost])
    assert reports[0]["within_region"] is None
    with pytest.raises(PlaceAndRouteError, match="placement fence 'pair'"):
        checked_fence_reports(reports, [ghost], PlaceAndRouteError)


def test_glob_fence_is_judged_by_its_recorded_members(tmp_path):
    # A repeater a repair inserted whose name happens to match the glob is
    # not a member: the hard check covers the cells recorded at installation
    # alone (issue #11303; `fence_audit` reports the insertion instead),
    # whatever their ``+ SOURCE``.
    path = tmp_path / "placed.def"
    path.write_text(
        "UNITS DISTANCE MICRONS 1000 ;\n"
        "DIEAREA ( 0 0 ) ( 100000 50000 ) ;\n"
        "COMPONENTS 3 ;\n"
        "  - tile/src sky130_fd_sc_hd__dfrtp_1 + PLACED ( 10000 20000 ) N ;\n"
        "  - tile/load sky130_fd_sc_hd__xor2_1 + SOURCE USER"
        " + PLACED ( 12000 20000 ) N ;\n"
        "  - tile/inserted sky130_fd_sc_hd__buf_1 + SOURCE TIMING"
        " + PLACED ( 11000 60000 ) N ;\n"
        "END COMPONENTS\n"
    )
    fence = _fenced(["tile/*"], region_um=[0, 0, 20, 50])
    members = {"tile/src", "tile/load"}
    (report,) = read_def_instance_groups(str(path), [fence], members)
    assert (report["matched"], report["within_region"]) == (2, True)
    assert report["bbox"] == {
        "x_min_um": 10.0,
        "x_max_um": 12.0,
        "y_min_um": 20.0,
        "y_max_um": 20.0,
    }
    assert checked_fence_reports([report], [fence], PlaceAndRouteError) == [report]
    # A measurement group and a guide still count every DEF name matched.
    for group in (
        _group("measure", ["tile/*"], [0, 0, 20, 50]),
        _group(
            "soft", ["tile/*"], [0, 0, 20, 50], enforce_region=True, region_type="guide"
        ),
    ):
        (report,) = read_def_instance_groups(str(path), [group])
        assert (report["matched"], report["within_region"]) == (3, False)


def test_guide_reports_fraction_and_never_fails(tmp_path):
    path = tmp_path / "placed.def"
    path.write_text(_COMPONENTS_DEF)
    guide = _fenced(["dly*"], region_um=[0, 0, 15, 25], region_type="guide")
    (report,) = read_def_instance_groups(str(path), [guide])
    # dly0 (10, 20) and dly1 (13, 22) are inside; dly[2] (16, 21) is not.
    assert report["region_type"] == "guide"
    assert report["within_region"] is False
    assert report["inside_fraction"] == 0.6667
    assert checked_fence_reports([report], [guide], PlaceAndRouteError) == [report]
    assert checked_fence_reports(None, [guide], PlaceAndRouteError) is None
    # The same cells fully inside, and the groups that carry no guide keys:
    # an unenforced group and a fence respond exactly as they did.
    entries = [
        _group("measure", ["dly*"], [0, 0, 100, 50]),
        _group("hard", ["dly*"], [0, 0, 100, 50], enforce_region=True),
        _group(
            "soft", ["dly*"], [0, 0, 100, 50], enforce_region=True, region_type="guide"
        ),
    ]
    reports = {r["name"]: r for r in read_def_instance_groups(str(path), entries)}
    for name in ("measure", "hard"):
        assert "inside_fraction" not in reports[name]
        assert "region_type" not in reports[name]
        assert reports[name]["within_region"] is True
    assert reports["soft"]["within_region"] is True
    assert reports["soft"]["inside_fraction"] == 1.0
    assert checked_fence_reports(list(reports.values()), entries, PlaceAndRouteError)


def test_guide_without_placed_members_reports_no_fraction(tmp_path):
    def_text = "UNITS DISTANCE MICRONS 1000 ;\nCOMPONENTS 1 ;\nEND COMPONENTS\n"
    path = tmp_path / "empty.def"
    path.write_text(def_text)
    guide = _fenced(["dly*"], region_um=[0, 0, 15, 25], region_type="guide")
    (report,) = read_def_instance_groups(str(path), [guide])
    assert report["matched"] == 0
    assert report["within_region"] is None
    assert report["inside_fraction"] is None


def test_only_fences_are_named_in_a_placement_failure():
    guide = dict(GLOB, region_type="guide")
    assert fence_failure_context("place", [guide]) == ""
    assert (
        fence_failure_context("place", [guide, GLOB]) == " (placement fences: 'left')"
    )
    assert fence_failure_context("floorplan", [GLOB]) == ""


# --- Live OpenROAD coverage: the glob- and guide-aware installer -------------
# ``_INSTALL_REGION`` runs through ``openroad`` so a break in the glob
# resolution, the region type or the diagnostics fails here. Skipped where the
# binary is absent (CI has no OpenROAD job).

needs_openroad = pytest.mark.skipif(
    shutil.which("openroad") is None, reason="OpenROAD is unavailable"
)


def _glob_entry(name, pattern, region_um=(1.0, 0.0, 4.0, 2.0), **extra):
    return {
        "name": name,
        "instances": [pattern],
        "region_um": list(region_um),
        "enforce_region": True,
        **extra,
    }


def _def_region_types(def_text):
    """Region name -> the ``TYPE`` write_def recorded for it."""
    return dict(
        re.findall(
            r"^\s*- (\S+) \( \d+ \d+ \) \( \d+ \d+ \) \+ TYPE (\w+) ;",
            def_text,
            re.MULTILINE,
        )
    )


def _def_group_members(def_text):
    """Group name -> its member names, as spelled in the DEF."""
    return {
        name: sorted(members.split())
        for name, members in re.findall(
            r"^\s*- (\S+) (.*?) \+ REGION \S+ ;", def_text, re.MULTILINE
        )
    }


@needs_openroad
@pytest.mark.parametrize(
    ("pattern", "members"),
    [
        ("*", ["dly\\[2\\]", "next"]),
        ("dly[?]", ["dly\\[2\\]"]),
        ("d?y*", ["dly\\[2\\]"]),
    ],
)
def test_openroad_glob_fence_resolves_members_like_match_pins(
    tmp_path, pattern, members
):
    # ``[`` and ``]`` are literal in a pattern, so ``dly[?]`` names the
    # bracketed cell -- the same cell ``match_pins`` picks from the DEF.
    run = _run_fence_placement(tmp_path, None, entries=[_glob_entry("glob", pattern)])
    assert run.returncode == 0, run.stdout
    written = (tmp_path / "final.def").read_text()
    assert _def_region_types(written) == {"klt_fence_0": "FENCE"}, written
    assert _def_group_members(written) == {"klt_fence_0": members}, written
    origins = _placed_origins(written)
    assert all(_inside_fence(origins[m]) for m in members), origins


@needs_openroad
def test_openroad_glob_with_a_backslash_matches_nothing(tmp_path):
    # A backslash in a pattern matches itself, as in ``match_pins``, and the
    # DEF-spelled ``dly\[2\]`` never survives that comparison: klt compares
    # against the linked names with the escapes stripped.
    run = _run_fence_placement(
        tmp_path, None, entries=[_glob_entry("glob", r"dly\[?\]")]
    )
    assert run.returncode != 0
    assert (
        "placement fence 'glob' pattern 'dly\\[?\\]' matches no instance" in run.stdout
    ), run.stdout
    assert not (tmp_path / "final.def").exists()


@needs_openroad
def test_openroad_zero_match_glob_fails_before_placement(tmp_path):
    run = _run_fence_placement(
        tmp_path, None, entries=[_glob_entry("ghost_side", "u_child_9/*")]
    )
    assert run.returncode != 0
    assert (
        "placement fence 'ghost_side' pattern 'u_child_9/*' matches no instance"
        in run.stdout
    ), run.stdout
    # The install error exits before placement could write a DEF.
    assert not (tmp_path / "final.def").exists()


@needs_openroad
def test_openroad_two_fences_on_one_cell_fail(tmp_path):
    entries = [_glob_entry("first", "*"), _glob_entry("second", "next")]
    run = _run_fence_placement(tmp_path, None, entries=entries)
    assert run.returncode != 0
    assert (
        "placement fence 'second': instance 'next' is already in fence 'first'"
        in run.stdout
    ), run.stdout
    assert not (tmp_path / "final.def").exists()


@needs_openroad
def test_openroad_guide_leaves_a_fenced_cell_alone(tmp_path):
    # ``*`` is fenced; the guide that also names ``next`` goes without it.
    entries = [
        _glob_entry("soft", "*", region_type="guide"),
        _glob_entry("hard", "next"),
    ]
    run = _run_fence_placement(tmp_path, None, entries=entries)
    assert run.returncode == 0, run.stdout
    written = (tmp_path / "final.def").read_text()
    # Fences are installed first whatever the request order, so ``hard`` is
    # ``klt_fence_0``; the guide keeps the one cell no fence claimed.
    assert _def_region_types(written) == {
        "klt_fence_0": "FENCE",
        "klt_fence_1": "GUIDE",
    }, written
    assert _def_group_members(written) == {
        "klt_fence_0": ["next"],
        "klt_fence_1": [r"dly\[2\]"],
    }, written


@needs_openroad
def test_openroad_guide_moves_cells_like_a_fence_in_this_fixture(tmp_path):
    # Measured on OpenROAD 26Q3-1510-g6cb3f2b704: detailed_placement moves a
    # SUGGESTED region's members in as it does a FENCE's in this fixture.
    # Nothing keeps them there: the DEF check for a guide only reports.
    run = _run_fence_placement(
        tmp_path, None, entries=[_glob_entry("soft", "*", region_type="guide")]
    )
    assert run.returncode == 0, run.stdout
    written = (tmp_path / "final.def").read_text()
    assert _def_region_types(written) == {"klt_fence_0": "GUIDE"}, written
    origins = _placed_origins(written)
    assert all(_inside_fence(origin) for origin in origins.values()), origins


@needs_openroad
def test_openroad_guide_too_small_for_cells_fails(tmp_path):
    # A guide region that cannot hold its cells is still a request error.
    run = _run_fence_placement(
        tmp_path,
        None,
        entries=[
            _glob_entry(
                "soft", "*", region_um=(1.0, 0.0, 1.5, 2.0), region_type="guide"
            )
        ],
    )
    assert run.returncode != 0
    assert (
        "placement guide 'soft' is too small for its requested cells" in run.stdout
    ), run.stdout
    assert not (tmp_path / "final.def").exists()


@needs_openroad
def test_openroad_one_region_may_name_a_cell_twice(tmp_path):
    # Two patterns of one fence that overlap resolve to each cell once.
    entry = _glob_entry("both", "*")
    entry["instances"] = ["*", "next"]
    run = _run_fence_placement(tmp_path, None, entries=[entry])
    assert run.returncode == 0, run.stdout
    written = (tmp_path / "final.def").read_text()
    assert _def_group_members(written) == {"klt_fence_0": ["dly\\[2\\]", "next"]}, (
        written
    )


@needs_openroad
def test_openroad_second_guide_leaves_a_first_guides_cell_alone(tmp_path):
    entries = [
        _glob_entry("first", "*", region_type="guide"),
        _glob_entry("second", "next", region_type="guide"),
    ]
    run = _run_fence_placement(tmp_path, None, entries=entries)
    assert run.returncode == 0, run.stdout
    written = (tmp_path / "final.def").read_text()
    assert _def_region_types(written) == {
        "klt_fence_0": "GUIDE",
        "klt_fence_1": "GUIDE",
    }, written
    # The second guide ends up empty, and write_def omits an empty group.
    assert _def_group_members(written) == {"klt_fence_0": ["dly\\[2\\]", "next"]}, (
        written
    )
