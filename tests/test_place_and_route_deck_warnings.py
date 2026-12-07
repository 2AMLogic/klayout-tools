"""Deck-known configuration warnings for ``klt place-and-route`` (issue #7311).

Two accepted ``request.power`` shapes are known to produce geometry that
``klt drc --deck gf180mcu`` rejects, yet a run using them reported
``status: "ok"`` with an empty ``warnings[]``: an explicit
``power.connects[].split_cuts`` (#4301), and a ``tapcell -distance`` pitch
above the deck's 15 um 5 V/6 V tap-distance reach. The second shape used to
be reachable with no request input at all -- the per-library gf180mcu default
was ORFS's 100 um -- until issue #9238 lowered the table default to the
deck's own 15 um reach, so today only a ``power.tapcell.distance_um``
override above 15 um trips it. ``place_and_route_deck_warnings`` derives a
``warnings[]`` entry for each from the validated request alone -- no DRC run,
no refusal; ``status``, exit code and ``route_drc_violation_count`` are
unchanged. This module also pins the table pitch to the deck limit, so the
default cannot drift back over it.

Pure-function tests, same split as ``test_place_and_route_latch_warning.py``
(no OpenROAD needed), plus stubbed-OpenROAD checks that the strings reach
``response["warnings"]`` and stderr. Fixtures come from the parent module.
"""

from __future__ import annotations

import json
import os

import pytest

from klayout_tools.cli import main
from klayout_tools.decks import TapDistanceSpec, get_deck
from klayout_tools.place_and_route import _tapcell_lines, run_place_and_route
from klayout_tools.place_and_route_cell_libraries import _TAPCELL_CELLS
from klayout_tools.place_and_route_deck_warnings import (
    GF180MCU_MV_LIBRARIES,
    MEASURED_DIRTY_SPLIT_CUTS,
    SPLIT_CUTS_DRC_RULES,
    TAP_DISTANCE_MV_RULES,
    deck_warnings,
    gf180mcu_mv_tap_distance_um,
    split_cuts_warning,
    tap_distance_warning,
)
from test_place_and_route import (
    _script_lines,
    _setup_gf180mcu_7t_success_env,
    _setup_gf180mcu_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_NINE_TRACK, _SEVEN_TRACK = GF180MCU_MV_LIBRARIES
_OTHER_LIBRARIES = ("sky130_fd_sc_hd", "asap7sc7p5t_28", "sg13g2_stdcell")
_M1_M4 = ("Metal1", "Metal4")
_ORFS_SPLIT_CUTS = {"layer": "Metal3", "width_um": 0.128}
#: An override above the deck's reach -- the only shape that still trips the
#: tap-pitch entry since the table default became the 15 um reach (#9238).
_ABOVE_THE_LIMIT = 20


def _connect(layers: tuple[str, str] = _M1_M4, split_cuts: dict | None = None) -> dict:
    """One ``power.connects[]`` echo entry in the response's own shape."""
    return {
        "layers": list(layers),
        "max_columns": 5,
        "ongrid": ["Metal2", "Metal3", "Metal4"],
        "split_cuts": split_cuts,
    }


def _power_info(
    connects: list[dict] | None = None, tapcell_distance_um: float | None = 15
) -> dict:
    """The response's ``power`` object, reduced to the two fields read. The
    pitch defaults to the gf180mcu table default -- the deck's 15 um reach
    since #9238."""
    return {
        "connects": [_connect()] if connects is None else connects,
        "tapcell_distance_um": tapcell_distance_um,
    }


def _power(tapcell_distance_um: float | None = None) -> dict:
    """The validated ``request.power`` block, reduced to the field read."""
    return {"tapcell_distance_um": tapcell_distance_um}


# --------------------------------------------------------------------------- #
# The two strings
# --------------------------------------------------------------------------- #


def test_split_cuts_warning_names_value_rules_and_issue():
    """Names the layer/width applied and the strap pair, all seven rule ids
    the measured run tripped, and #4301 -- and stays honest about the
    evidence: measured for the ORFS value only, unverified for others."""
    text = split_cuts_warning("Metal3", 0.128, "Metal1", "Metal4")

    assert text.startswith("gf180mcu deck warning (issue #7311): ")
    assert "-split_cuts {Metal3 0.128} between Metal1 and Metal4" in text
    for rule in SPLIT_CUTS_DRC_RULES:
        assert rule in text
    assert "issue #4301" in text
    assert "measured DRC-dirty" in text
    assert "unverified" in text
    assert "gf180mcu_9t_6M" in text and "gf180mcu_7t_6M" in text
    assert "route_drc_violation_count" in text
    assert "klt drc --deck gf180mcu" in text


def test_split_cuts_warning_still_cites_the_measured_value_for_any_request():
    """A value other than the measured one is named as applied, while the
    measured-dirty claim keeps naming the ORFS value it was measured on."""
    layer, width = MEASURED_DIRTY_SPLIT_CUTS

    text = split_cuts_warning("Metal2", 0.2, "Metal1", "Metal4")

    assert "-split_cuts {Metal2 0.2}" in text
    assert f"measured DRC-dirty for -split_cuts {{{layer} {width}}}" in text


def test_split_cuts_drc_rules_are_the_seven_reported_rule_ids():
    assert SPLIT_CUTS_DRC_RULES == (
        "metal2.ongrid.1",
        "metal3.ongrid.1",
        "metal4.ongrid.1",
        "via2.ongrid.1",
        "via3.ongrid.1",
        "via2.width.1",
        "via3.width.1",
    )
    assert MEASURED_DIRTY_SPLIT_CUTS == ("Metal3", 0.128)


def test_tap_distance_warning_names_rules_pitch_and_default_source():
    text = tap_distance_warning(100, 15, None)

    assert text.startswith("gf180mcu deck warning (issue #7311): ")
    assert "effective tapcell pitch 100 um" in text
    assert "per-library default" in text
    assert "exceeds the 15 um" in text
    for rule in TAP_DISTANCE_MV_RULES:
        assert rule in text
    assert "may fail" in text
    assert "placement input" in text
    assert "request.power.tapcell.distance_um" in text
    assert "klt drc --deck gf180mcu" in text


def test_tap_distance_warning_names_the_override_as_source():
    text = tap_distance_warning(20, 15, 20)

    assert "effective tapcell pitch 20 um" in text
    assert "request.power.tapcell.distance_um override" in text
    assert "per-library default" not in text


def test_tap_distance_rule_ids_are_the_decks_mv_pair():
    assert TAP_DISTANCE_MV_RULES == (
        "comp.tap_distance.nwell.mv.1",
        "comp.tap_distance.psub.mv.1",
    )


def test_tap_distance_limit_is_read_from_the_deck_rule_table():
    """The 15 um is the deck's own number, not a second literal: both MV
    rules carry it in ``region_spec``, and the warning reads it from there
    so the two cannot drift."""
    deck_limits = {
        rule.id: rule.region_spec.max_distance_um
        for rule in get_deck("gf180mcu")
        if rule.id in TAP_DISTANCE_MV_RULES
        and isinstance(rule.region_spec, TapDistanceSpec)
    }

    assert deck_limits == {rule: 15.0 for rule in TAP_DISTANCE_MV_RULES}
    assert gf180mcu_mv_tap_distance_um() == 15.0


# --------------------------------------------------------------------------- #
# Which requests warn
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("cell_library", GF180MCU_MV_LIBRARIES)
def test_gf180mcu_default_pitch_adds_no_tap_warning(cell_library):
    """Issue #9238: the table default *is* the deck's 15 um reach, so a run
    that supplies no ``power.tapcell.distance_um`` no longer carries the
    tap-pitch entry -- the default and the warning's own threshold agree by
    construction (``15 <= 15``), whatever a literal here would say."""
    table_pitch_info = _power_info(tapcell_distance_um=_TAPCELL_CELLS[cell_library][2])

    assert deck_warnings(cell_library, _power(), _power_info()) == []
    assert deck_warnings(cell_library, _power(), table_pitch_info) == []


@pytest.mark.parametrize("cell_library", GF180MCU_MV_LIBRARIES)
def test_gf180mcu_default_tcl_pitches_taps_at_the_decks_reach(cell_library):
    """The behavior change itself: with no override the emitted ``tapcell``
    line carries the table pitch, not ORFS's 100 um."""
    tap_master, endcap_master, pitch = _TAPCELL_CELLS[cell_library]

    assert _tapcell_lines(cell_library, None) == [
        f"tapcell -distance {pitch} -tapcell_master {tap_master} "
        f"-endcap_master {endcap_master}"
    ]
    assert pitch == 15


@pytest.mark.parametrize("cell_library", GF180MCU_MV_LIBRARIES)
def test_gf180mcu_table_pitch_stays_within_the_decks_mv_reach(cell_library):
    """The drift guard (#9238): each gf180mcu ``_TAPCELL_CELLS`` pitch is
    read from the table and compared to ``gf180mcu_mv_tap_distance_um()``,
    the same helper the warning uses -- no OpenROAD, no coupling at runtime
    between the table and ``decks/``. A future deck edit that tightens the
    reach, or a table edit that raises a pitch, fails here instead of
    quietly re-opening the 100 um gap."""
    assert _TAPCELL_CELLS[cell_library][2] <= gf180mcu_mv_tap_distance_um()


def test_sky130_table_pitch_is_unchanged():
    """Scope guard: #9238 touches only the two gf180mcu libraries."""
    assert _TAPCELL_CELLS["sky130_fd_sc_hd"][2] == 14


@pytest.mark.parametrize("cell_library", GF180MCU_MV_LIBRARIES)
def test_gf180mcu_split_cuts_and_default_pitch_warn_once_for_split_cuts(
    cell_library,
):
    """An explicit ``-split_cuts`` on the default pitch carries the
    ``-split_cuts`` entry alone: the default pitch no longer adds the
    tap-pitch one."""
    warnings = deck_warnings(
        cell_library, _power(), _power_info([_connect(split_cuts=_ORFS_SPLIT_CUTS)])
    )

    assert warnings == [split_cuts_warning("Metal3", 0.128, "Metal1", "Metal4")]


@pytest.mark.parametrize("cell_library", GF180MCU_MV_LIBRARIES)
def test_gf180mcu_split_cuts_and_over_limit_override_both_warn(cell_library):
    """Both entries together: the ORFS connect tuning transcribed explicitly
    plus an override above the deck's reach."""
    override = _ABOVE_THE_LIMIT
    warnings = deck_warnings(
        cell_library,
        _power(override),
        _power_info([_connect(split_cuts=_ORFS_SPLIT_CUTS)], override),
    )

    assert warnings == [
        split_cuts_warning("Metal3", 0.128, "Metal1", "Metal4"),
        tap_distance_warning(override, 15, override),
    ]


def test_split_cuts_warning_fires_once_per_tuned_pair():
    connects = [
        _connect(_M1_M4, _ORFS_SPLIT_CUTS),
        _connect(("Metal4", "Metal5")),
        _connect(("Metal1", "Metal4"), _ORFS_SPLIT_CUTS),
    ]

    warnings = deck_warnings(_SEVEN_TRACK, _power(), _power_info(connects, None))

    assert warnings == [
        split_cuts_warning("Metal3", 0.128, "Metal1", "Metal4"),
        split_cuts_warning("Metal3", 0.128, "Metal1", "Metal4"),
    ]


@pytest.mark.parametrize("distance_um", [15, 12.5, 1])
def test_tapcell_override_at_or_under_the_limit_has_no_tap_warning(distance_um):
    """Test-plan edge case: exactly the deck's 15 um does not warn."""
    warnings = deck_warnings(
        _NINE_TRACK,
        _power(distance_um),
        _power_info(tapcell_distance_um=distance_um),
    )

    assert warnings == []


@pytest.mark.parametrize("cell_library", GF180MCU_MV_LIBRARIES)
def test_tapcell_override_above_the_limit_warns_naming_the_override(cell_library):
    """An override above the reach is the one shape that still trips the
    entry, and it names the override -- never the default -- as its source."""
    warnings = deck_warnings(
        cell_library,
        _power(_ABOVE_THE_LIMIT),
        _power_info(tapcell_distance_um=_ABOVE_THE_LIMIT),
    )

    assert warnings == [tap_distance_warning(_ABOVE_THE_LIMIT, 15, _ABOVE_THE_LIMIT)]


def test_tapless_request_shape_has_no_tap_distance_warning():
    """``request.library.tapcell: null`` places no tapcells at all: the
    effective pitch is ``null``, and ``null > 15`` is not a comparison to
    make."""
    warnings = deck_warnings(
        _NINE_TRACK, _power(), _power_info(tapcell_distance_um=None)
    )

    assert warnings == []


@pytest.mark.parametrize("cell_library", _OTHER_LIBRARIES)
@pytest.mark.parametrize(
    "connects, distance_um, override",
    [
        ([_connect(split_cuts=_ORFS_SPLIT_CUTS)], 100, None),
        ([_connect(split_cuts=_ORFS_SPLIT_CUTS)], 20, 20),
        ([_connect()], 100, None),
    ],
)
def test_non_gf180mcu_libraries_never_warn(
    cell_library, connects, distance_um, override
):
    """Both triggers are gf180mcu deck facts; sky130/asap7/sg13g2 runs with
    the same shapes stay silent."""
    warnings = deck_warnings(
        cell_library,
        _power(override),
        _power_info(connects, distance_um),
    )

    assert warnings == []


@pytest.mark.parametrize("cell_library", (*GF180MCU_MV_LIBRARIES, *_OTHER_LIBRARIES))
def test_power_omitted_never_warns(cell_library):
    """Without ``request.power`` neither trigger can apply (the pitch is
    never emitted and there are no ``add_pdn_connect`` calls)."""
    power_info = _power_info([], None)

    assert deck_warnings(cell_library, None, power_info) == []


# --------------------------------------------------------------------------- #
# The strings reach the response and stderr (stubbed OpenROAD)
# --------------------------------------------------------------------------- #


def _run_gf180mcu(request_path, monkeypatch) -> dict:
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    return run_place_and_route(request_path)


def _tap_pitch_warnings(report: dict) -> list[str]:
    """The response's tap-pitch deck entries alone. The stubbed environment
    always carries the measured power audit's and the layer map's own
    ``warnings[]`` strings, which are not under test here."""
    return [w for w in report["warnings"] if "effective tapcell pitch" in w]


def test_response_carries_both_warnings_and_status_stays_ok(tmp_path, monkeypatch):
    """Integration level: a preset whose ``connects`` override sets
    ``split_cuts`` and whose ``tapcell`` override exceeds the deck's reach
    (the test plan's preset-plus-override edge case) reaches the response's
    ``warnings[]`` with both strings, and nothing else about the run's
    verdict changes."""
    request_path = _setup_gf180mcu_success_env(
        tmp_path,
        monkeypatch,
        power={
            "preset": "gf180mcu_9t_6M",
            "connects": [{"layers": list(_M1_M4), "split_cuts": _ORFS_SPLIT_CUTS}],
            "tapcell": {"distance_um": _ABOVE_THE_LIMIT},
        },
    )

    report = _run_gf180mcu(request_path, monkeypatch)

    assert report["status"] == "ok"
    assert report["stage_reached"] == "route"
    assert report["route_drc_violation_count"] == 0
    assert report["power"]["connects"][0]["split_cuts"] == _ORFS_SPLIT_CUTS
    assert report["power"]["tapcell_distance_um"] == _ABOVE_THE_LIMIT
    assert split_cuts_warning("Metal3", 0.128, *_M1_M4) in report["warnings"]
    assert (
        tap_distance_warning(_ABOVE_THE_LIMIT, 15, _ABOVE_THE_LIMIT)
        in report["warnings"]
    )


def test_gf180mcu_9t_preset_run_on_the_default_pitch_carries_no_tap_warning(
    tmp_path, monkeypatch
):
    """Issue #9238's acceptance criterion: a default-pitch gf180mcu
    ``request.power`` run no longer carries the tap-distance entry. The
    response echoes the deck's 15 um and the floorplan Tcl pitches
    ``tapcell`` at it -- the placed design changes, not just the echo."""
    request_path = _setup_gf180mcu_success_env(
        tmp_path, monkeypatch, power={"preset": "gf180mcu_9t_6M"}
    )

    report = _run_gf180mcu(request_path, monkeypatch)

    assert report["status"] == "ok"
    assert report["power"]["tapcell_distance_um"] == 15
    assert _tap_pitch_warnings(report) == []
    floorplan_script = os.path.join(
        os.path.dirname(request_path),
        ".klt",
        "place-and-route",
        "pnr_gcd_floorplan.tcl",
    )
    assert (
        "tapcell -distance 15 -tapcell_master gf180mcu_fd_sc_mcu9t5v0__filltie "
        "-endcap_master gf180mcu_fd_sc_mcu9t5v0__endcap"
    ) in _script_lines(floorplan_script)


def test_gf180mcu_7t_preset_run_on_the_default_pitch_carries_no_tap_warning(
    tmp_path, monkeypatch
):
    """Test-plan edge case: the 7-track sibling behaves like the 9t one --
    its table default is the same 15 um, echoed and silent."""
    request_path = _setup_gf180mcu_7t_success_env(
        tmp_path, monkeypatch, power={"preset": "gf180mcu_7t_6M"}
    )

    report = _run_gf180mcu(request_path, monkeypatch)

    assert report["power"]["tapcell_distance_um"] == 15
    assert _tap_pitch_warnings(report) == []


def test_gf180mcu_7t_override_above_the_limit_still_warns(tmp_path, monkeypatch):
    request_path = _setup_gf180mcu_7t_success_env(
        tmp_path,
        monkeypatch,
        power={
            "preset": "gf180mcu_7t_6M",
            "tapcell": {"distance_um": _ABOVE_THE_LIMIT},
        },
    )

    report = _run_gf180mcu(request_path, monkeypatch)

    assert report["power"]["tapcell_distance_um"] == _ABOVE_THE_LIMIT
    assert _tap_pitch_warnings(report) == [
        tap_distance_warning(_ABOVE_THE_LIMIT, 15, _ABOVE_THE_LIMIT)
    ]


def test_tapcell_override_within_the_limit_silences_the_response_warning(
    tmp_path, monkeypatch
):
    request_path = _setup_gf180mcu_success_env(
        tmp_path,
        monkeypatch,
        power={"preset": "gf180mcu_9t_6M", "tapcell": {"distance_um": 12}},
    )

    report = _run_gf180mcu(request_path, monkeypatch)

    assert report["power"]["tapcell_distance_um"] == 12
    assert not any("tap_distance" in w for w in report["warnings"])


def test_cli_mirrors_deck_warnings_to_stderr(tmp_path, monkeypatch, capsys):
    """Acceptance criterion: both strings reach stderr like every other
    ``warnings`` entry, one line each, leaving stdout one JSON document."""
    request_path = _setup_gf180mcu_success_env(
        tmp_path,
        monkeypatch,
        power={
            "preset": "gf180mcu_9t_6M",
            "connects": [{"layers": list(_M1_M4), "split_cuts": _ORFS_SPLIT_CUTS}],
            "tapcell": {"distance_um": _ABOVE_THE_LIMIT},
        },
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    exit_code = main(["place-and-route", request_path, "--format", "json"])

    assert exit_code == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    stderr_warnings = [
        line.removeprefix("klt place-and-route: warning: ")
        for line in captured.err.splitlines()
    ]
    assert payload["warnings"] == stderr_warnings
    assert split_cuts_warning("Metal3", 0.128, *_M1_M4) in stderr_warnings
    assert (
        tap_distance_warning(_ABOVE_THE_LIMIT, 15, _ABOVE_THE_LIMIT) in stderr_warnings
    )
