"""The digests in `macros[].lib_content_hashes` are of what the run read (issue
#12660, PR #12663 review).

They are taken once, before the first stage. Every engine session that reads a
macro Liberty file is held to them, with or without `pdk.repair_corners`; a
reused stage is keyed on them; and a declared file that cannot be read has
none, so the run stops. Only OpenROAD and the DEF->GDS merge are stubbed.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from helpers.place_and_route_macro_view_fakes import SWEEP
from helpers.place_and_route_macro_view_fakes import _setup as _view_setup
from helpers.subprocess_fakes import patch_openroad_run
from klayout_tools import place_and_route
from klayout_tools import place_and_route_macro_echo as macro_echo
from klayout_tools._digest import content_hash
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from test_place_and_route import (
    _stub_openroad_success,
    _write_macro_lef,
    _write_macro_lib,
)
from test_place_and_route_macro_gaps import _ENGINE_LINES
from test_place_and_route_macro_gaps_flow import _answer_probe, _stack_request
from test_place_and_route_repair_corners import FF, SS, TT, _env, _macro, _pdk
from test_place_and_route_repair_inputs import _edit_at_stage
from test_place_and_route_resume import _record_stage_runs

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

STAGES = ["floorplan", "place", "cts", "route"]
needs_file_modes = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root reads any file"
)


def _run_env(tmp_path, monkeypatch, *, sweep=(TT, SS), repair=None, **extra) -> str:
    """A request whose one macro has a file per corner: `tt.lib`, `ss.lib`,
    `ff.lib`. The run is at TT."""
    _write_macro_lef(tmp_path / "analog_block.lef")
    lib = {TT: "tt.lib", SS: "ss.lib", FF: "ff.lib"}
    for name in lib.values():
        _write_macro_lib(tmp_path / name)
    pdk = _pdk(
        sweep_corners=list(sweep), **({"repair_corners": repair} if repair else {})
    )
    return _env(tmp_path, monkeypatch, macros=[_macro(lib)], pdk=pdk, **extra)


def _digests(report: dict) -> dict:
    return report["macros"][0]["lib_content_hashes"]


@pytest.mark.parametrize("stage", STAGES)
def test_an_edit_while_a_stage_reads_the_file_fails_before_it_commits(
    tmp_path, monkeypatch, stage
):
    request_path = _run_env(tmp_path, monkeypatch)
    original = (tmp_path / "tt.lib").read_text()
    _edit_at_stage(monkeypatch, stage, tmp_path / "tt.lib")
    message = rf"request\.macros\[\]\.lib: .*tt\.lib' changed .* the {stage} stage"
    with pytest.raises(PlaceAndRouteError, match=message):
        run_place_and_route(request_path)

    (tmp_path / "tt.lib").write_text(original)
    _stub_openroad_success(monkeypatch)  # drops the editing hook
    ran = _record_stage_runs(monkeypatch)
    run_place_and_route(request_path, resume=True)
    assert ran == STAGES[STAGES.index(stage) :]


def test_a_file_that_disappears_during_a_stage_fails_the_run(tmp_path, monkeypatch):
    request_path = _run_env(tmp_path, monkeypatch)
    inner = place_and_route.subprocess.run

    def removing(cmd, **kwargs):
        if str(cmd[-1]).endswith("_place.tcl"):
            (tmp_path / "tt.lib").unlink()
        return inner(cmd, **kwargs)

    patch_openroad_run(monkeypatch, removing)
    with pytest.raises(PlaceAndRouteError, match="tt.lib' changed during the run"):
        run_place_and_route(request_path)


@pytest.mark.parametrize("repair", [None, [FF]], ids=["plain", "repair_corners"])
def test_an_edit_while_the_sweep_reads_the_file_fails_the_run(
    tmp_path, monkeypatch, repair
):
    request_path = _run_env(tmp_path, monkeypatch, repair=repair)
    _edit_at_stage(monkeypatch, "route_corners", tmp_path / "ss.lib")
    message = r"request\.macros.*ss\.lib' changed .*post-route corner sweep"
    with pytest.raises(PlaceAndRouteError, match=message):
        run_place_and_route(request_path)


def test_an_edit_while_a_post_route_session_reads_the_file_fails_the_run(
    tmp_path, monkeypatch
):
    request_path = _run_env(tmp_path, monkeypatch, post_route_spef=True)
    _edit_at_stage(monkeypatch, "route_spef", tmp_path / "tt.lib")
    with pytest.raises(PlaceAndRouteError, match="tt.lib.*post-route timing sessions"):
        run_place_and_route(request_path)


def test_an_edit_while_a_timing_model_session_reads_the_file_fails_the_run(
    tmp_path, monkeypatch
):
    """Without `post_route_spef`, the models' sessions are the only ones."""
    _write_macro_lef(tmp_path / "analog_block.lef")
    for name in ("tt.lib", "ss.lib"):
        _write_macro_lib(tmp_path / name)
    request_path, _calls = _view_setup(
        tmp_path,
        monkeypatch,
        macro_views=True,
        pdk=SWEEP,
        macros=[_macro({TT: "tt.lib", SS: "ss.lib"})],
    )
    _edit_at_stage(monkeypatch, f"timing_{SS}", tmp_path / "ss.lib")
    with pytest.raises(PlaceAndRouteError, match="ss.lib.*post-route timing sessions"):
        run_place_and_route(request_path)


def test_an_edit_while_the_pin_gap_probe_reads_the_file_fails_the_run(
    tmp_path, monkeypatch
):
    request_path = _stack_request(tmp_path, monkeypatch, target_stage="place")
    _write_macro_lib(tmp_path / "blk.lib")
    request = json.loads(Path(request_path).read_text())
    request["macros"][0]["lib"] = {"default": "blk.lib"}
    Path(request_path).write_text(json.dumps(request))
    _stub_openroad_success(monkeypatch)
    _answer_probe(monkeypatch, _ENGINE_LINES)
    _edit_at_stage(monkeypatch, "macro_gaps", tmp_path / "blk.lib")
    with pytest.raises(PlaceAndRouteError, match="blk.lib' changed during the run"):
        run_place_and_route(request_path)


def test_an_edit_to_a_file_no_session_reads_leaves_the_run_alone(tmp_path, monkeypatch):
    """The report names the bytes it was asked about, and a rerun then sees
    the edit."""
    request_path = _run_env(tmp_path, monkeypatch)
    before = content_hash(str(tmp_path / "ff.lib"))
    _edit_at_stage(monkeypatch, "route", tmp_path / "ff.lib")
    assert _digests(run_place_and_route(request_path))[FF] == before
    assert content_hash(str(tmp_path / "ff.lib")) != before


# -- a reused stage ---------------------------------------------------------- #


@pytest.mark.parametrize(
    ("name", "rerun"),
    [("tt.lib", STAGES), ("ss.lib", ["route"]), ("ff.lib", [])],
    ids=["run-corner", "swept-corner", "unread-corner"],
)
def test_resume_reuses_no_stage_that_read_other_bytes(
    tmp_path, monkeypatch, name, rerun
):
    """The route checkpoint holds the sweep's grades, so a swept corner's file
    is an input of it."""
    request_path = _run_env(tmp_path, monkeypatch)
    run_place_and_route(request_path)
    ran = _record_stage_runs(monkeypatch)
    run_place_and_route(request_path, resume=True)
    assert ran == []

    with (tmp_path / name).open("a") as handle:
        handle.write("/* edited */\n")
    report = run_place_and_route(request_path, resume=True)

    assert ran == rerun
    corner = {"tt.lib": TT, "ss.lib": SS, "ff.lib": FF}[name]
    assert _digests(report)[corner] == content_hash(str(tmp_path / name))


# -- a file that has no digest ----------------------------------------------- #


@needs_file_modes
@pytest.mark.parametrize("repair", [None, [SS]], ids=["plain", "repair_corners"])
@pytest.mark.parametrize("name", ["tt.lib", "ss.lib", "ff.lib"])
def test_an_unreadable_file_fails_before_any_stage(tmp_path, monkeypatch, name, repair):
    """Also for a corner the run does not read: two reports that could not read
    the file would agree whatever it held."""
    request_path = _run_env(tmp_path, monkeypatch, sweep=[], repair=repair)
    ran = _record_stage_runs(monkeypatch)
    (tmp_path / name).chmod(0)
    with pytest.raises(PlaceAndRouteError, match=f"cannot read .*{name}") as error:
        run_place_and_route(request_path)
    assert "ermission denied" in str(error.value)
    assert ran == []


@needs_file_modes
def test_an_unreadable_included_file_fails_and_a_missing_one_does_not(
    tmp_path, monkeypatch
):
    """OpenROAD carries on without an include it cannot open, so a missing one
    is part of the identity. One that exists has contents to vouch for."""
    request_path = _run_env(tmp_path, monkeypatch, sweep=[])
    (tmp_path / "ff.lib").write_text("library (ff) {\n  include_file(part.inc);\n}\n")
    monkeypatch.chdir(tmp_path)
    missing = _digests(run_place_and_route(request_path))[FF]

    part = tmp_path / "part.inc"
    part.write_text("/* arcs */\n")
    present = _digests(run_place_and_route(request_path))[FF]
    assert len({missing, present, content_hash(str(tmp_path / "ff.lib"))}) == 3

    part.chmod(0)
    message = rf"'u_analog' at corner '{FF}': cannot read 'part\.inc' .*ff\.lib"
    with pytest.raises(PlaceAndRouteError, match=message):
        run_place_and_route(request_path)


def test_each_file_is_read_once_and_a_pinned_digest_is_reused(monkeypatch):
    read: list[str] = []

    def identity(path: str) -> tuple[str | None, list[str]]:
        read.append(path)
        return (None if path == "gone.lib" else f"sha256:{path}"), []

    monkeypatch.setattr(macro_echo, "captured_identity", identity)
    macros = [
        {"instance": "u0", "lib": {"default": "a.lib", TT: "pinned.lib"}},
        {"instance": "u1", "lib": {"default": "a.lib", SS: "b.lib"}},
        {"instance": "u2", "lib": None},
    ]

    hashes = macro_echo.lib_content_hashes(macros, {"pinned.lib": "sha256:first"})

    assert hashes == {
        "pinned.lib": "sha256:first",
        "a.lib": "sha256:a.lib",
        "b.lib": "sha256:b.lib",
    }
    assert read == ["a.lib", "b.lib"]
    gone = [{"instance": "u3", "lib": {SS: "gone.lib"}}]
    with pytest.raises(PlaceAndRouteError, match="'gone.lib' .it is not a file"):
        macro_echo.lib_content_hashes(gone, {})
