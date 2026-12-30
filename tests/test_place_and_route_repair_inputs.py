"""What ``pdk.repair_corners`` reads (issue #12204): the report names the deck
bytes the repair stages used, ``--check`` refuses the corner modes a run
refuses, and a macro deck is judged with its ``include_file`` contents."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from helpers.subprocess_fakes import patch_openroad_run
from klayout_tools import place_and_route
from klayout_tools import place_and_route_macro_lib as macro_lib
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
    request_path = _env(tmp_path, monkeypatch, pdk=_pdk(repair_corners=[SS]))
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


def test_included_output_arcs_are_checked_without_repair_corners(tmp_path, monkeypatch):
    (tmp_path / "child.lib.inc").write_text(
        "cell (analog_block) { pin (Z) { direction : output; timing () { "
        'related_pin : "A"; cell_rise() { values("0.1"); } } } }'
    )
    (tmp_path / "analog.lib").write_text(_INCLUDING)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(PlaceAndRouteError, match="rise_transition missing"):
        macro_lib.check_output_transition_tables(["analog.lib"])
