"""What ``pdk.repair_corners`` reads (issue #12204): the report names the deck
bytes the repair stages used, ``--check`` refuses the corner modes a run
refuses, and a macro deck is judged with its ``include_file`` contents."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from helpers.subprocess_fakes import patch_openroad_run
from klayout_tools import _liberty_includes, place_and_route
from klayout_tools import place_and_route_macro_lib as macro_lib
from klayout_tools import place_and_route_resume as resume_module
from klayout_tools._provenance import content_hash
from klayout_tools.place_and_route import (
    PlaceAndRouteError,
    check_place_and_route_report,
    run_place_and_route,
)
from test_place_and_route import (
    _stub_openroad_success,
    _write_macro_lef,
    _write_macro_lib,
)
from test_place_and_route_batch import fake  # noqa: F401
from test_place_and_route_batch_async import _submit
from test_place_and_route_batch_single import _single
from test_place_and_route_corners import CORNERS
from test_place_and_route_corners import _setup as _setup_rebuild
from test_place_and_route_repair_corners import (
    CLOCK,
    FF,
    SS,
    TT,
    _env,
    _lib,
    _macro,
    _pdk,
)
from test_place_and_route_resume import _record_stage_runs

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _edit_at_stage(monkeypatch, stage: str, deck: Path) -> None:
    """Rewrite ``deck`` while ``stage``'s engine run is in progress."""
    inner = place_and_route.subprocess.run

    def fake_run(cmd, **kwargs):
        if os.path.basename(cmd[-1]).endswith(f"_{stage}.tcl"):
            deck.write_text(deck.read_text() + "    /* replaced */\n")
        return inner(cmd, **kwargs)

    patch_openroad_run(monkeypatch, fake_run)


# -- the report names the bytes the repair stages read ----------------------- #


@pytest.mark.parametrize("corner", [TT, SS])
@pytest.mark.parametrize("stage", ["floorplan", "place", "cts"])
def test_deck_replaced_before_its_last_use_fails_the_run(
    tmp_path, monkeypatch, stage, corner
):
    request_path = _env(tmp_path, monkeypatch)
    ran = _record_stage_runs(monkeypatch)
    _edit_at_stage(monkeypatch, stage, Path(_lib(tmp_path, corner)))
    with pytest.raises(PlaceAndRouteError, match=f"{corner}.*changed during the run"):
        run_place_and_route(request_path)
    # A change under `floorplan` is caught before `place` launches.
    last = {"floorplan": ["floorplan"], "place": ["floorplan", "place"]}
    assert ran == last.get(stage, ["floorplan", "place", "cts"])


def test_deck_replaced_after_its_last_use_shows_as_drift(tmp_path, monkeypatch):
    pdk = _pdk(repair_corners=[SS], sweep_corners=[])  # `cts` reads SS last
    request_path = _env(tmp_path, monkeypatch, pdk=pdk)
    deck = Path(_lib(tmp_path, SS))
    used = content_hash(str(deck))
    _edit_at_stage(monkeypatch, "route", deck)

    report = run_place_and_route(request_path)

    assert content_hash(str(deck)) != used
    assert report["provenance"]["repair_decks"] == {SS: used}
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(report))
    result = check_place_and_route_report(str(report_path), request_path)
    assert [c["field"] for c in result["checks"] if not c["match"]] == [
        f"provenance.repair_decks[{SS}]"
    ]


# -- the post-route reads ---------------------------------------------------- #


@pytest.mark.parametrize("during", ["route", "route_corners"])
@pytest.mark.parametrize("corner", [TT, SS])
def test_a_deck_swapped_for_the_sweep_never_enters_the_route_checkpoint(
    tmp_path, monkeypatch, corner, during
):
    request_path = _env(tmp_path, monkeypatch, pdk=_pdk(repair_corners=[SS]))
    deck = Path(_lib(tmp_path, corner))
    original = deck.read_text()
    _edit_at_stage(monkeypatch, during, deck)
    with pytest.raises(PlaceAndRouteError, match=f"{corner}.*changed during the run"):
        run_place_and_route(request_path)

    deck.write_text(original)
    _stub_openroad_success(monkeypatch)  # drops the editing hook
    ran = _record_stage_runs(monkeypatch)
    run_place_and_route(request_path, resume=True)
    assert ran == ["route"]


def test_a_deck_swapped_under_a_post_route_session_fails_the_run(tmp_path, monkeypatch):
    request_path = _env(
        tmp_path, monkeypatch, pdk=_pdk(repair_corners=[SS]), post_route_spef=True
    )
    _edit_at_stage(monkeypatch, "route_spef", Path(_lib(tmp_path, TT)))
    with pytest.raises(PlaceAndRouteError, match=f"{TT}.*post-route timing sessions"):
        run_place_and_route(request_path)


# -- corner modes ------------------------------------------------------------ #


def _with_repair_corners(request_path: str, corners: list[str]) -> None:
    path = Path(request_path)
    document = json.loads(path.read_text())
    document["pdk"]["repair_corners"] = corners
    document["constraints"] = CLOCK
    path.write_text(json.dumps(document))


def test_check_rejects_repair_corners_beside_rebuild_corners(tmp_path, monkeypatch):
    request_path = _setup_rebuild(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(run_place_and_route(request_path)))
    assert (
        check_place_and_route_report(str(report_path), request_path)["status"]
        == "match"
    )

    _with_repair_corners(request_path, [SS])

    with pytest.raises(PlaceAndRouteError, match="mutually exclusive"):
        check_place_and_route_report(str(report_path), request_path)


# -- include_file ------------------------------------------------------------ #


def _included_macro(tmp_path, monkeypatch, library: str, fragment: str | None) -> str:
    """A repair run whose one macro deck is ``library``, started from
    ``tmp_path`` (where OpenSTA resolves an included name)."""
    _write_macro_lef(tmp_path / "analog_block.lef")
    (tmp_path / "analog.lib").write_text(library)
    if fragment is not None:
        (tmp_path / "child.lib.inc").write_text(fragment)
    monkeypatch.chdir(tmp_path)
    return _env(
        tmp_path,
        monkeypatch,
        macros=[_macro({"default": "analog.lib"})],
        pdk=_pdk(repair_corners=[SS, FF], sweep_corners=[]),
        target_stage="place",
    )


def _cell(tmp_path) -> str:
    """The ``cell`` group of the stock macro liberty."""
    _write_macro_lib(tmp_path / "whole.lib")
    text = (tmp_path / "whole.lib").read_text()
    return text[text.index("cell") : text.rindex("}")]


_INCLUDING = "library (analog) {\n  include_file(child.lib.inc);\n}\n"


def test_a_cell_supplied_by_include_file_is_accepted(tmp_path, monkeypatch):
    request_path = _included_macro(tmp_path, monkeypatch, _INCLUDING, _cell(tmp_path))
    report = run_place_and_route(request_path)
    assert report["timing_repair"]["corners"] == [TT, SS, FF]


@pytest.mark.parametrize(
    ("library", "fragment", "message"),
    [
        (_INCLUDING, "cell (other) {}", "to define cell 'analog_block'"),
        (_INCLUDING, None, "'child.lib.inc' cannot be opened"),
        (_INCLUDING, "include_file(other.inc);", "has its own include_file"),
        (
            "library (analog) { /* include_file(child.lib.inc); */ }",
            "cell (analog_block) {}",
            "to define cell 'analog_block'",
        ),
    ],
)
def test_a_binding_the_engine_would_not_get_fails_before_any_stage(
    tmp_path, monkeypatch, library, fragment, message
):
    request_path = _included_macro(tmp_path, monkeypatch, library, fragment)
    ran = _record_stage_runs(monkeypatch)
    with pytest.raises(PlaceAndRouteError, match=message) as error:
        run_place_and_route(request_path)
    assert "u_analog" in str(error.value) and "analog.lib" in str(error.value)
    assert ran == []


def test_an_unopenable_fragment_under_a_declared_cell_fails_before_any_stage(
    tmp_path, monkeypatch
):
    library = (
        "library (analog) { cell (analog_block) { pin (Z) { direction : output;\n"
        "  include_file(child.lib.inc);\n} } }\n"
    )
    arc = (
        'timing () { related_pin : "A"; cell_rise(scalar) { values("8"); } '
        'rise_transition(scalar) { values("0.1"); } }'
    )
    request_path = _included_macro(tmp_path, monkeypatch, library, arc)
    run_place_and_route(request_path)

    (tmp_path / "child.lib.inc").unlink()
    ran = _record_stage_runs(monkeypatch)
    with pytest.raises(PlaceAndRouteError, match="'child.lib.inc' cannot be") as error:
        run_place_and_route(request_path)
    assert "u_analog" in str(error.value) and "analog.lib" in str(error.value)
    assert ran == []


def test_included_output_arcs_are_checked_without_repair_corners(tmp_path, monkeypatch):
    (tmp_path / "child.lib.inc").write_text(
        "cell (analog_block) { pin (Z) { direction : output; timing () { "
        'related_pin : "A"; cell_rise() { values("0.1"); } } } }'
    )
    (tmp_path / "analog.lib").write_text(_INCLUDING)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(PlaceAndRouteError, match="rise_transition missing"):
        macro_lib.check_output_transition_tables(["analog.lib"])


# -- included files are part of a standard-cell deck ------------------------- #


def _include_fragment(tmp_path, corner: str) -> Path:
    """Make ``corner``'s deck read a fragment; return the fragment."""
    fragment = tmp_path / f"{corner}.inc"
    fragment.write_text("/* delay 2 */\n")
    deck = Path(_lib(tmp_path, corner))
    deck.write_text(deck.read_text() + f"include_file({fragment});\n")
    return fragment


@pytest.mark.parametrize("corner", [TT, SS])
def test_a_repair_deck_with_an_unopenable_fragment_fails_before_any_stage(
    tmp_path, monkeypatch, corner
):
    request_path = _env(tmp_path, monkeypatch, pdk=_pdk(repair_corners=[SS]))
    _include_fragment(tmp_path, corner).unlink()
    ran = _record_stage_runs(monkeypatch)
    with pytest.raises(PlaceAndRouteError, match=f"cannot be.*corner '{corner}'"):
        run_place_and_route(request_path)
    assert ran == []


def test_an_unopenable_fragment_is_left_to_the_engine_without_repair_corners(
    tmp_path, monkeypatch
):
    request_path = _env(tmp_path, monkeypatch, pdk=_pdk())
    _include_fragment(tmp_path, TT).unlink()
    assert run_place_and_route(request_path)["stage_reached"] == "route"


@pytest.mark.parametrize(
    ("corner", "repair", "rerun_from"),
    [
        (TT, True, "floorplan"),
        (SS, True, "place"),
        (TT, False, "floorplan"),
    ],
)
def test_resume_reruns_from_the_first_stage_that_reads_an_edited_fragment(
    tmp_path, monkeypatch, corner, repair, rerun_from
):
    pdk = _pdk(repair_corners=[SS]) if repair else _pdk()
    request_path = _env(tmp_path, monkeypatch, pdk=pdk)
    fragment = _include_fragment(tmp_path, corner)
    run_place_and_route(request_path)
    stages = list(place_and_route.STAGE_ORDER)

    ran = _record_stage_runs(monkeypatch)
    run_place_and_route(request_path, resume=True)
    assert ran == []

    fragment.write_text("/* delay 8 */\n")
    run_place_and_route(request_path, resume=True)
    assert ran == stages[stages.index(rerun_from) :]


@pytest.mark.parametrize(
    ("corner", "field"),
    [
        (TT, "provenance.deck.content_hash"),
        (SS, f"provenance.repair_decks[{SS}]"),
    ],
)
def test_check_reports_an_edited_fragment_as_drift(
    tmp_path, monkeypatch, corner, field
):
    request_path = _env(tmp_path, monkeypatch, pdk=_pdk(repair_corners=[SS]))
    fragment = _include_fragment(tmp_path, corner)
    report_path = tmp_path / "report.json"
    report_path.write_text(json.dumps(run_place_and_route(request_path)))
    check = check_place_and_route_report
    assert check(str(report_path), request_path)["status"] == "match"

    fragment.write_text("/* delay 8 */\n")

    result = check(str(report_path), request_path)
    assert [c["field"] for c in result["checks"] if not c["match"]] == [field]


def test_liberty_identity_follows_only_what_the_engine_reads(tmp_path):
    deck = tmp_path / "deck.lib"
    assert macro_lib.liberty_identity(str(deck)) is None
    deck.write_text("library (a) { /* include_file(x.inc); */ }")
    assert macro_lib.liberty_identity(str(deck)) == content_hash(str(deck))

    fragment = tmp_path / "x.inc"
    deck.write_text(f"library (a) {{ include_file({fragment}); }}")
    unopened = macro_lib.liberty_identity(str(deck))
    fragment.write_text("cell (b) {}")
    opened = macro_lib.liberty_identity(str(deck))

    assert len({content_hash(str(deck)), unopened, opened}) == 3


# -- a cache hit names the bytes it was keyed on ----------------------------- #


def _swap_after_floorplan_lookup(monkeypatch, deck: Path, content: str) -> None:
    inner = resume_module.reuse_or_invalidate

    def swapping(output_dir, hdl_toplevel, stage, *args, **kwargs):
        record = inner(output_dir, hdl_toplevel, stage, *args, **kwargs)
        if stage == "floorplan":
            deck.write_text(content)
        return record

    monkeypatch.setattr(resume_module, "reuse_or_invalidate", swapping)


def test_resume_cannot_reuse_a_checkpoint_of_other_bytes_than_it_reports(
    tmp_path, monkeypatch
):
    request_path = _env(tmp_path, monkeypatch, pdk=_pdk(repair_corners=[SS]))
    deck = Path(_lib(tmp_path, SS))
    deck_a = deck.read_text()
    run_place_and_route(request_path)
    deck.write_text(deck_a + "/* deck B */\n")
    ran = _record_stage_runs(monkeypatch)
    _swap_after_floorplan_lookup(monkeypatch, deck, deck_a)

    with pytest.raises(PlaceAndRouteError, match=f"{SS}.*changed during the run"):
        run_place_and_route(request_path, resume=True)
    assert ran == []


def test_resume_keys_a_cache_hit_on_the_digests_it_reports(tmp_path, monkeypatch):
    request_path = _env(tmp_path, monkeypatch, pdk=_pdk(repair_corners=[SS]))
    deck = Path(_lib(tmp_path, SS))
    used = content_hash(str(deck))
    run_place_and_route(request_path)
    ran = _record_stage_runs(monkeypatch)
    _swap_after_floorplan_lookup(monkeypatch, deck, "/* replaced */\n")

    report = run_place_and_route(request_path, resume=True)

    assert ran == []
    assert report["provenance"]["repair_decks"] == {SS: used}


# -- batch ------------------------------------------------------------------- #


def test_submit_records_the_identity_the_runner_will_report(
    fake,  # noqa: F811
    tmp_path,
):
    nominal, slow = CORNERS
    request_path = _single(
        fake,
        pdk={"corner": nominal, "repair_corners": [slow]},
        target_stage="place",
        constraints={"clock_port": "clk", "clock_period_ns": 2},
    )
    decks = {}
    for corner in (nominal, slow):
        deck = next((tmp_path / "install").rglob(f"sky130_fd_sc_hd__{corner}.lib"))
        fragment = tmp_path / f"{corner}.inc"
        fragment.write_text("/* delay 2 */\n")
        deck.write_text(deck.read_text() + f"include_file({fragment});\n")
        decks[corner] = macro_lib.liberty_identity(str(deck))
        assert decks[corner] != content_hash(str(deck))

    manifest = json.loads(Path(_submit(request_path)["manifest_path"]).read_text())

    assert manifest["deck_content_hash"] == decks[nominal]
    assert manifest["repair_deck_hashes"] == {slow: decks[slow]}


# -- a fragment the engine does not get -------------------------------------- #


def test_a_fragment_removed_while_its_identity_is_taken_fails_before_any_stage(
    tmp_path, monkeypatch
):
    request_path = _env(tmp_path, monkeypatch, pdk=_pdk(repair_corners=[SS]))
    fragment = _include_fragment(tmp_path, SS)
    inner = _liberty_includes.file_include_names

    def removing(path):
        names = inner(path)  # the deck is read; its fragment is not hashed yet
        if str(fragment) in names:
            fragment.unlink()
        return names

    monkeypatch.setattr(_liberty_includes, "file_include_names", removing)
    ran = _record_stage_runs(monkeypatch)
    with pytest.raises(PlaceAndRouteError, match=f"cannot be.*corner '{SS}'"):
        run_place_and_route(request_path)
    assert not fragment.exists()
    assert ran == []


def _warn_at_script(monkeypatch, suffix: str) -> None:
    """Make the engine run of ``*{suffix}.tcl`` report a missing include."""
    inner = place_and_route.subprocess.run

    def fake_run(cmd, **kwargs):
        completed = inner(cmd, **kwargs)
        if os.path.basename(cmd[-1]).endswith(f"{suffix}.tcl"):
            completed.stdout = (completed.stdout or "") + (
                "[WARNING STA-0025] slow.lib line 2, cannot open include file "
                "../views/arcs.inc .\n"
            )
        return completed

    patch_openroad_run(monkeypatch, fake_run)


@pytest.mark.parametrize(
    ("script", "stage"),
    [
        ("_floorplan", "floorplan"),
        ("_place", "place"),
        ("_cts", "cts"),
        ("_route", "route"),
        ("_route_corners", "route"),
    ],
)
def test_an_include_the_engine_misses_fails_before_the_stage_commits(
    tmp_path, monkeypatch, script, stage
):
    request_path = _env(tmp_path, monkeypatch, pdk=_pdk(repair_corners=[SS]))
    _warn_at_script(monkeypatch, script)
    with pytest.raises(PlaceAndRouteError, match="'../views/arcs.inc' at") as error:
        run_place_and_route(request_path)
    assert "openroad invocation" in str(error.value)

    _stub_openroad_success(monkeypatch)  # drops the warning
    ran = _record_stage_runs(monkeypatch)
    run_place_and_route(request_path, resume=True)
    stages = list(place_and_route.STAGE_ORDER)
    assert ran == stages[stages.index(stage) :]


def test_an_include_a_post_route_session_misses_fails_the_run(tmp_path, monkeypatch):
    request_path = _env(
        tmp_path, monkeypatch, pdk=_pdk(repair_corners=[SS]), post_route_spef=True
    )
    _warn_at_script(monkeypatch, "_route_spef")
    with pytest.raises(PlaceAndRouteError, match="post-route timing sessions"):
        run_place_and_route(request_path)


def test_a_missed_include_is_left_to_the_engine_without_repair_corners(
    tmp_path, monkeypatch
):
    request_path = _env(tmp_path, monkeypatch, pdk=_pdk())
    _warn_at_script(monkeypatch, "_place")
    assert run_place_and_route(request_path)["stage_reached"] == "route"
