"""Issue #12660: `place-and-route --check --rerun` and `macros[].lib`.

The report echoes each macro's Liberty files as a `{corner: absolute path}`
map. The paths differ between two checkouts of the same inputs, and a path
says nothing about the bytes behind it. So the rerun compares the map by file
name per corner, and the file contents by the digest the original run recorded
in `lib_content_hashes`.

Every end-to-end test here runs the real report producer and the real CLI
comparison; only OpenROAD and the DEF->GDS merge are stubbed, with the same
metrics on both sides.
"""

from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path

import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space
from klayout_tools import place_and_route
from klayout_tools._digest import content_hash
from klayout_tools.cli import main
from klayout_tools.evidence_canonicalize import canonicalize
from test_macros import _write_macro_lef, _write_macro_lib
from test_place_and_route import (
    _base_request,
    _make_pdk_install,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
)
from test_place_and_route_repair_inputs import _edit_at_stage

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

CORNER = "tt_025C_1v80"
SLOW = "ss_100C_1v60"
LIB = "sram_8x8.lib"


def _checkout(root: Path, *, rebuild: bool = False) -> Path:
    """One copy of the request and its inputs under `root`; every call writes
    the same bytes."""
    root.mkdir(parents=True)
    _write_macro_lef(root / "sram_8x8.lef")
    _write_macro_lib(root / LIB)
    (root / "gcd_synth.v").write_text("// fake mapped netlist\n")
    pdk: dict = {"cell_library": "sky130_fd_sc_hd", "corner": CORNER}
    if rebuild:
        pdk = {"cell_library": "sky130_fd_sc_hd", "rebuild_corners": [CORNER, SLOW]}
    macro = {
        "instance": "u_sram",
        "lef": "sram_8x8.lef",
        "lib": {"default": LIB, CORNER: LIB},
        "x_um": 5,
        "y_um": 5,
    }
    request = _base_request(pdk=pdk, macros=[macro])
    (root / "request.json").write_text(json.dumps(request))
    return root


@pytest.fixture
def flow(tmp_path, monkeypatch):
    """A fixture PDK with two corners, and the stubbed engine and merge."""
    isolate_pdk_search_space(monkeypatch, tmp_path)
    for corner in (CORNER, SLOW):
        _make_pdk_install(tmp_path / "install", "sky130A", corner=corner)
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "install"))
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    return tmp_path


def _run(checkout: Path) -> dict:
    return place_and_route.run_place_and_route(str(checkout / "request.json"))


def _save(path: Path, report: dict) -> Path:
    path.write_text(json.dumps(report))
    return path


def _rerun_cli(capsys, checkout: Path, report_path: Path) -> tuple[int, dict]:
    capsys.readouterr()
    args = ["--check", str(report_path), "--rerun", "--format", "json"]
    code = main(["place-and-route", str(checkout / "request.json"), *args])
    return code, json.loads(capsys.readouterr().out)


def _units(report: dict) -> list[dict]:
    return report.get("corner_runs") or [report]


def _without_digests(report: dict) -> dict:
    """`report` as a release before #12660 wrote it."""
    older = copy.deepcopy(report)
    for unit in _units(older):
        for macro in unit["macros"]:
            del macro["lib_content_hashes"]
    return older


@pytest.mark.parametrize("rebuild", [False, True], ids=["single", "corner_runs"])
@pytest.mark.parametrize("digests", [True, False], ids=["recorded", "older-report"])
def test_relocated_inputs_match(flow, capsys, rebuild, digests):
    """Byte-identical inputs in another directory, with the original gone."""
    first = _checkout(flow / "a", rebuild=rebuild)
    report = _run(first)
    for unit in _units(report):
        assert unit["macros"][0]["lib"] == {
            "default": str(first / LIB),
            CORNER: str(first / LIB),
        }
    committed = report if digests else _without_digests(report)
    report_path = _save(flow / "committed.json", committed)
    shutil.rmtree(first)

    second = _checkout(flow / "job" / "b", rebuild=rebuild)
    code, result = _rerun_cli(capsys, second, report_path)

    assert result["drift"] == []
    assert (code, result["status"]) == (0, "match")
    # The embedded fresh report keeps the real paths and always has digests.
    fresh_macro = _units(result["fresh"])[0]["macros"][0]
    assert fresh_macro["lib"]["default"] == str(second / LIB)
    assert set(fresh_macro["lib_content_hashes"]) == {"default", CORNER}


@pytest.mark.parametrize("rebuild", [False, True], ids=["single", "corner_runs"])
def test_changed_liberty_bytes_drift_by_macro_and_corner(flow, capsys, rebuild):
    """Same file name, same metrics, other bytes, and no original checkout:
    only the recorded digests can tell."""
    first = _checkout(flow / "a", rebuild=rebuild)
    before = content_hash(str(first / LIB))
    report_path = _save(flow / "committed.json", _run(first))
    shutil.rmtree(first)

    second = _checkout(flow / "b", rebuild=rebuild)
    with (second / LIB).open("a") as handle:
        handle.write("/* edited */\n")
    after = content_hash(str(second / LIB))
    code, result = _rerun_cli(capsys, second, report_path)

    assert before != after
    assert (code, result["status"]) == (3, "drifted")
    prefixes = ["corner_runs.0.", "corner_runs.1."] if rebuild else [""]
    assert result["drift"] == [
        {
            "field": f"{prefix}macros.0.lib_content_hashes.{key}",
            "committed": before,
            "fresh": after,
        }
        for prefix in prefixes
        for key in ("default", CORNER)
    ]


def test_only_the_edited_corner_of_the_edited_macro_drifts(flow, capsys):
    """Two macros and two files: the entry names the one that changed, here a
    declared corner this run does not read."""
    checkout = _checkout(flow / "a")
    _write_macro_lib(checkout / "slow.lib")
    request = json.loads((checkout / "request.json").read_text())
    other = {**request["macros"][0], "instance": "u_other", "x_um": 50}
    other["lib"] = {"default": LIB, SLOW: "slow.lib"}
    request["macros"].append(other)
    (checkout / "request.json").write_text(json.dumps(request))
    report_path = _save(flow / "committed.json", _run(checkout))

    with (checkout / "slow.lib").open("a") as handle:
        handle.write("/* edited */\n")
    code, result = _rerun_cli(capsys, checkout, report_path)

    assert code == 3
    assert [entry["field"] for entry in result["drift"]] == [
        f"macros.1.lib_content_hashes.{SLOW}"
    ]


@pytest.mark.parametrize("change", ["renamed", "added", "removed"])
def test_older_report_still_detects_a_changed_liberty_map(flow, capsys, change):
    """Without recorded digests the map is still compared by corner and file
    name."""
    checkout = _checkout(flow / "a")
    committed = _without_digests(_run(checkout))
    lib = committed["macros"][0]["lib"]
    if change == "renamed":
        lib[CORNER] = "/elsewhere/other.lib"
    elif change == "added":  # the fresh run has an entry the record lacks
        del lib[CORNER]
    else:
        lib[SLOW] = f"/elsewhere/{LIB}"
    report_path = _save(flow / "committed.json", committed)

    code, result = _rerun_cli(capsys, checkout, report_path)

    assert code == 3
    key = SLOW if change == "removed" else CORNER
    assert [entry["field"] for entry in result["drift"]] == [f"macros.0.lib.{key}"]


def test_older_report_has_no_baseline_for_changed_bytes(flow, capsys):
    """The documented limit: nothing was recorded, so nothing is compared."""
    checkout = _checkout(flow / "a")
    report_path = _save(flow / "committed.json", _without_digests(_run(checkout)))
    with (checkout / LIB).open("a") as handle:
        handle.write("/* edited */\n")

    code, result = _rerun_cli(capsys, checkout, report_path)

    assert (code, result["status"]) == (0, "match")


def test_canonical_view_reduces_each_lib_shape_and_keeps_digests():
    """A scrubbed path, a `portable_paths` envelope and a corner that happens
    to be named `path` all reduce; digests and the input stay as they were."""
    hashes = {"default": "sha256:aa", "path": "sha256:bb", SLOW: None}
    report = {
        "macros": [
            {
                "lib": {
                    "default": "$PDK_ROOT/sky130A/m.lib",
                    "path": "/host/a/p.lib",
                    SLOW: {"path": "views/s.lib", "scope": "repo"},
                },
                "lib_content_hashes": hashes,
            },
            {"lib": None},
        ],
        "corner_runs": [{"macros": [{"lib": {"default": "/host/a/m.lib"}}]}, None],
    }
    original = copy.deepcopy(report)

    view = canonicalize(report, "place-and-route")

    assert view["macros"] == [
        {
            "lib": {
                "default": "m.lib",
                "path": "p.lib",
                SLOW: {"path": "s.lib", "scope": "repo"},
            },
            "lib_content_hashes": hashes,
        },
        {"lib": None},
    ]
    assert view["corner_runs"] == [{"macros": [{"lib": {"default": "m.lib"}}]}, None]
    assert report == original


# -- a corner may be named like a report field (PR #12663 review) ------------ #

_FIELD_NAMES = ["engine_logs", "odb_content_hash", "path", "lef"]


def _declare(checkout: Path, corner: str) -> Path:
    """Add `corner`, backed by its own file, to the request's macro."""
    request = json.loads((checkout / "request.json").read_text())
    request["macros"][0]["lib"][corner] = "own.lib"
    (checkout / "request.json").write_text(json.dumps(request))
    return _write_macro_lib(checkout / "own.lib")


@pytest.mark.parametrize("rebuild", [False, True], ids=["single", "corner_runs"])
@pytest.mark.parametrize("corner", _FIELD_NAMES)
def test_a_corner_named_like_a_report_field_drifts(flow, capsys, corner, rebuild):
    checkout = _checkout(flow / "a", rebuild=rebuild)
    own = _declare(checkout, corner)
    report_path = _save(flow / "committed.json", _run(checkout))
    assert _rerun_cli(capsys, checkout, report_path)[0] == 0

    with own.open("a") as handle:
        handle.write("/* edited */\n")
    code, result = _rerun_cli(capsys, checkout, report_path)

    assert code == 3
    prefixes = ["corner_runs.0.", "corner_runs.1."] if rebuild else [""]
    assert [entry["field"] for entry in result["drift"]] == [
        f"{prefix}macros.0.lib_content_hashes.{corner}" for prefix in prefixes
    ]


@pytest.mark.parametrize("rebuild", [False, True], ids=["single", "corner_runs"])
@pytest.mark.parametrize("corner", _FIELD_NAMES)
def test_removing_such_a_corner_drifts_against_an_older_report(
    flow, capsys, corner, rebuild
):
    checkout = _checkout(flow / "a", rebuild=rebuild)
    request = (checkout / "request.json").read_text()
    _declare(checkout, corner)
    report_path = _save(flow / "committed.json", _without_digests(_run(checkout)))
    (checkout / "request.json").write_text(request)

    code, result = _rerun_cli(capsys, checkout, report_path)

    assert code == 3
    prefixes = ["corner_runs.0.", "corner_runs.1."] if rebuild else [""]
    assert result["drift"] == [
        {"field": f"{p}macros.0.lib.{corner}", "committed": "own.lib", "fresh": None}
        for p in prefixes
    ]


def test_bookkeeping_is_still_dropped_outside_the_corner_maps():
    maps = {"lib": {"engine_logs": "/a/m.lib"}, "lib_content_hashes": {"path": "s"}}
    macro = {**maps, "engine_logs": [1]}
    report = {"macros": [macro], "engine_logs": [2], "odb_content_hash": "sha256:00"}

    view = canonicalize(report, "place-and-route")

    assert view == {"macros": [{**maps, "lib": {"engine_logs": "m.lib"}}]}


# -- a rerun whose inputs cannot be vouched for ------------------------------ #


def test_an_edit_during_the_rerun_is_an_error_not_a_match(flow, capsys, monkeypatch):
    checkout = _checkout(flow / "a")
    report_path = _save(flow / "committed.json", _run(checkout))
    _edit_at_stage(monkeypatch, "floorplan", checkout / LIB)

    args = ["--check", str(report_path), "--rerun", "--format", "json"]
    code = main(["place-and-route", str(checkout / "request.json"), *args])

    captured = capsys.readouterr()
    assert (code, captured.out) == (1, "")
    assert f"{LIB}' changed during the run" in captured.err
