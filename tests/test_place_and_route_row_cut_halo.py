"""The row cut ``tapcell`` makes around a hard macro (issue #10203).

``request.library.tapcell.row_cut_halo`` is the first request field that
reaches that cut: it is passed to ``tapcell`` as ``-halo_width_x``/
``-halo_width_y``, and a gf180mcu 9-track run with the library's own end
cap around a macro gets a default wide enough to keep the end cap's 2.93 um
N-well overhang 0.60 um (the deck's ``nwell.space.1``) outside the macro
outline. These tests pin the request validation, the default/override
selection and the generated Tcl; the live regression (cut rows in DEF,
``klt drc --deck gf180mcu`` markers on the merged GDS) is
``tests/test_place_and_route_row_cut_halo_live.py``.
"""

from __future__ import annotations

import re

import pytest

from klayout_tools import place_and_route
from klayout_tools.decks import get_deck, get_nominal_dbu
from klayout_tools.place_and_route import (
    PlaceAndRouteError,
    _tapcell_lines,
    run_place_and_route,
)
from klayout_tools.place_and_route_cell_libraries import _TAPCELL_CELLS
from klayout_tools.place_and_route_request import _validate_library
from klayout_tools.place_and_route_row_cut_halo import (
    ENDCAP_NWELL_OVERHANG_UM,
    ROW_CUT_HALO_DEFAULTS,
    _effective_row_cut_halo,
    row_cut_halo_flags,
    validate_row_cut_halo,
)
from klayout_tools.place_and_route_well_overlap import _WARNING
from test_place_and_route import (
    _BASE_STRAPS,
    _GF180MCU_7T_CELL_LIBRARY,
    _GF180MCU_CELL_LIBRARY,
    _setup_gf180mcu_7t_success_env,
    _setup_gf180mcu_success_env,
    _setup_sg13g2_success_env,
    _setup_success_env,
    _stage_script,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
    _write_macro_lef,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_9T = _GF180MCU_CELL_LIBRARY
_7T = _GF180MCU_7T_CELL_LIBRARY
_ENDCAP = _TAPCELL_CELLS[_9T][1]
_TAPCELL = _TAPCELL_CELLS[_9T][0]
_TAPCELL_7T, _ENDCAP_7T, _ = _TAPCELL_CELLS[_7T]
_WHERE = "request.library.tapcell.row_cut_halo"
#: One hard macro beside standard-cell rows, its LEF next to the request.
_MACRO = {
    "instance": "u_analog",
    "lef": "analog_block.lef",
    "x_um": 30.0,
    "y_um": 10.08,
    "orientation": "R0",
}
_SKY130_POWER = {"straps": _BASE_STRAPS}


def _tapcell(halo: dict | None, **fields) -> dict:
    """A ``library.tapcell`` naming the 9-track masters, plus ``halo``."""
    return {
        "master": _TAPCELL,
        "endcap": _ENDCAP,
        "distance_um": 15,
        **fields,
        **({"row_cut_halo": halo} if halo is not None else {}),
    }


def _library(halo: dict | None, **fields) -> dict:
    return _validate_library({"tapcell": _tapcell(halo, **fields)}, _9T)


def _route(tmp_path, monkeypatch, *, setup, power, library=None, with_macro=True):
    """A stubbed route with one hard macro; the report and the floorplan
    stage's Tcl lines."""
    if with_macro:
        _write_macro_lef(tmp_path / _MACRO["lef"])
    overrides = {"power": power, "macros": [_MACRO] if with_macro else []}
    if library is not None:
        overrides["library"] = library
    request_path = setup(tmp_path, monkeypatch, **overrides)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    report = run_place_and_route(request_path)
    with open(_stage_script(request_path, "floorplan"), encoding="utf-8") as handle:
        lines = handle.read().splitlines()
    return report, lines


def _mkdir(path):
    path.mkdir()
    return path


def _well_block(status: str, **fields) -> dict:
    return {
        "status": status,
        "reason": None,
        "layer": [21, 0],
        "count": 0,
        "overlaps": [],
        **fields,
    }


def _gf180_9t(tmp_path, monkeypatch, **kwargs):
    kwargs.setdefault("power", {"preset": "gf180mcu_9t_6M"})
    return _route(tmp_path, monkeypatch, setup=_setup_gf180mcu_success_env, **kwargs)


# --------------------------------------------------------------------------- #
# Request validation
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "raw, expected",
    [
        ({"x_um": 4, "y_um": 2.5}, {"x_um": 4, "y_um": 2.5}),
        # One axis named: the other stays OpenROAD's own default.
        ({"x_um": 4.0}, {"x_um": 4, "y_um": None}),
        ({"y_um": 0}, {"x_um": None, "y_um": 0}),
    ],
)
def test_row_cut_halo_validates_to_both_axes(raw, expected):
    """``{"x_um", "y_um"}`` in um; an axis left out is ``None``, never a
    guessed OpenROAD default, and an integral value is echoed as an int."""
    assert validate_row_cut_halo(raw, error_cls=PlaceAndRouteError) == expected
    assert _library(raw)["tapcell"] == (_TAPCELL, _ENDCAP, 15, expected)


def test_row_cut_halo_is_optional_and_absent_validates_to_none():
    assert _library(None)["tapcell"] == (_TAPCELL, _ENDCAP, 15, None)


@pytest.mark.parametrize(
    "raw, message",
    [
        (2, "must be a JSON object naming any of: x_um, y_um"),
        ([4], "must be a JSON object naming any of: x_um, y_um"),
        ({}, "must name at least one of: x_um, y_um"),
        ({"x": 4}, "has unknown key(s): x"),
        ({"x_um": -0.5}, f"{_WHERE}.x_um must be a finite nonnegative number"),
        ({"y_um": float("nan")}, f"{_WHERE}.y_um must be a finite nonnegative number"),
        ({"x_um": float("inf")}, f"{_WHERE}.x_um must be a finite nonnegative number"),
        ({"x_um": True}, f"{_WHERE}.x_um must be a finite nonnegative number"),
        ({"x_um": "4"}, f"{_WHERE}.x_um must be a finite nonnegative number"),
    ],
)
def test_row_cut_halo_rejects_what_it_cannot_pass_to_tapcell(raw, message):
    with pytest.raises(PlaceAndRouteError, match=re.escape(message)):
        _library(raw)


def test_row_cut_halo_rides_along_with_endcaps_disabled():
    """``endcap: null`` keeps disabling end caps; the halo is still the
    caller's to set, on the same ``tapcell`` call."""
    library = _library({"x_um": 3}, endcap=None)
    assert library["tapcell"] == (_TAPCELL, None, 15, {"x_um": 3, "y_um": None})


def test_tapless_library_still_states_no_tapcell_at_all():
    """``library.tapcell: null`` (issue #4127) is unchanged: no masters and
    no row-cut halo to carry."""
    assert _validate_library({"tapcell": None}, _9T)["tapcell"] == (
        None,
        None,
        None,
        None,
    )
    assert _tapcell_lines(_9T, library=_validate_library({"tapcell": None}, _9T)) == []


@pytest.mark.parametrize(
    "setup,power,library",
    [
        (_setup_sg13g2_success_env, {"preset": "sg13g2"}, None),
        (_setup_success_env, _SKY130_POWER, {"tapcell": None}),
    ],
    ids=["tapless-default", "explicit-null"],
)
@pytest.mark.parametrize("with_macro", [True, False])
def test_tapless_row_cut_before_followpins(
    tmp_path, monkeypatch, setup, power, library, with_macro
):
    """Even a macro with no halo or keepout needs a row cut (#12517)."""
    report, lines = _route(
        tmp_path,
        monkeypatch,
        setup=setup,
        power=power,
        library=library,
        with_macro=with_macro,
    )

    applied = report["power"]
    assert applied["tapless"] is True
    assert applied["tapcell_master"] is applied["endcap_master"] is None
    assert applied["row_cut_halo_um"] is None
    assert not any(line.startswith("tapcell ") for line in lines)
    cuts = [line for line in lines if line.startswith("cut_rows")]
    assert cuts == (["cut_rows"] if with_macro else [])
    if with_macro:
        place = next(
            i for i, line in enumerate(lines) if line.startswith("place_macro ")
        )
        rail = next(i for i, line in enumerate(lines) if "-followpins" in line)
        assert place < lines.index("cut_rows") < rail < lines.index("pdngen")


# --------------------------------------------------------------------------- #
# The Tcl suffix
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "halo, flags",
    [
        (None, ""),
        ({"x_um": None, "y_um": None}, ""),
        ({"x_um": 4, "y_um": None}, " -halo_width_x 4"),
        ({"x_um": None, "y_um": 2.5}, " -halo_width_y 2.5"),
        ({"x_um": 2, "y_um": 2}, " -halo_width_x 2 -halo_width_y 2"),
    ],
)
def test_row_cut_halo_flags_name_each_axis_it_carries(halo, flags):
    assert row_cut_halo_flags(halo) == flags


def test_tapcell_line_appends_the_halo_after_the_masters():
    assert _tapcell_lines(
        _9T,
        library=_library({"x_um": 4, "y_um": 2}),
        row_cut_halo={"x_um": 4, "y_um": 2},
    ) == [
        f"tapcell -distance 15 -tapcell_master {_TAPCELL} "
        f"-endcap_master {_ENDCAP} -halo_width_x 4 -halo_width_y 2"
    ]
    # A halo passed with no tapcell master to place is not a call at all.
    assert _tapcell_lines("sg13g2_stdcell", row_cut_halo={"x_um": 4, "y_um": 2}) == []


# --------------------------------------------------------------------------- #
# The merged-GDS well check in the response
# --------------------------------------------------------------------------- #


def test_well_overlap_block_is_skipped_without_a_macro_to_measure_against(
    tmp_path, monkeypatch
):
    report, _ = _gf180_9t(tmp_path, monkeypatch, with_macro=False)
    assert report["physical_only_well_overlap"] == _well_block(
        "skipped", reason="no request.macros[] entry with a LEF SIZE"
    )


def test_unreadable_merged_gds_is_a_named_skip(tmp_path, monkeypatch):
    """The stubbed merge writes a placeholder GDS: the check cannot read it
    and says so rather than reading as clean or failing the route."""
    report, _ = _gf180_9t(tmp_path, monkeypatch)
    block = report["physical_only_well_overlap"]
    assert block["status"] == "skipped"
    assert block["reason"].startswith("could not read the merged GDS: ")
    assert report["status"] == "ok"


def test_measured_overlap_warns_without_changing_the_verdict(tmp_path, monkeypatch):
    """An overlap found on the merged GDS is one `warnings[]` entry per
    macro and master, beside the row-cut halo the run applied; `status` and
    `route_drc_violation_count` keep their meanings."""
    overlap = {
        "macro": "u_analog",
        "cell": "analog_block",
        "master": _ENDCAP,
        "overlap_um2": 2.2114,
        "bbox_um": [99.31, 85.25, 100.0, 88.455],
    }
    monkeypatch.setattr(
        place_and_route,
        "merged_gds_well_overlap",
        lambda *args: _well_block("overlap", count=2, overlaps=[overlap, overlap]),
    )

    report, _ = _gf180_9t(tmp_path, monkeypatch)

    assert report["physical_only_well_overlap"]["status"] == "overlap"
    assert report["status"] == "ok"
    assert report["route_drc_violation_count"] == 0
    assert report["power"]["row_cut_halo_um"] == {"x_um": 4.0, "y_um": None}
    (warning,) = [w for w in report["warnings"] if w.startswith(_WARNING)]
    assert warning.startswith(
        f"physical-only well overlap (issue #10203): 2 {_ENDCAP} instances beside "
        "macro 'u_analog' (analog_block) draw N-well 21/0 inside the macro outline "
        "(one over x 99.31..100.0, y 85.25..88.455 um), which klt drc --deck "
        "gf180mcu reports as nwell.space.1 or nwell.enclosing.comp.1"
    )


# --------------------------------------------------------------------------- #
# Default / override selection
# --------------------------------------------------------------------------- #


def test_gf180mcu_9t_default_endcap_gets_the_library_default_around_a_macro(
    tmp_path, monkeypatch
):
    """The issue's case: the library's own end cap beside a hard macro cuts
    the rows 4 um out in x and leaves y to OpenROAD. Nothing else in the
    ``tapcell`` call changes, and the response echoes what was applied."""
    report, lines = _gf180_9t(tmp_path, monkeypatch)

    assert _effective_row_cut_halo(_9T, None, [_MACRO]) == {
        "x_um": 4.0,
        "y_um": None,
    }
    assert [line for line in lines if line.startswith("tapcell")] == [
        f"tapcell -distance 15 -tapcell_master {_TAPCELL} "
        f"-endcap_master {_ENDCAP} -halo_width_x 4.0"
    ]
    assert report["power"]["row_cut_halo_um"] == {"x_um": 4.0, "y_um": None}
    assert report["status"] == "ok"
    assert report["power"]["tapcell_distance_um"] == 15


def test_explicit_row_cut_halo_replaces_the_default_whole(tmp_path, monkeypatch):
    """An explicit object wins axis by axis over what it names and does not
    borrow the default's other axis: ``y_um`` alone leaves x to OpenROAD."""
    library = {"tapcell": _tapcell({"y_um": 1.5})}

    report, lines = _gf180_9t(tmp_path, monkeypatch, library=library)

    assert not any(line.startswith("cut_rows") for line in lines)
    assert [line for line in lines if line.startswith("tapcell")] == [
        f"tapcell -distance 15 -tapcell_master {_TAPCELL} "
        f"-endcap_master {_ENDCAP} -halo_width_y 1.5"
    ]
    assert report["power"]["row_cut_halo_um"] == {"x_um": None, "y_um": 1.5}


def test_explicit_old_default_reproduces_the_old_clearance(tmp_path, monkeypatch):
    """``{"x_um": 2, "y_um": 2}`` is OpenROAD's own default on the pinned
    build -- the A/B baseline the live regression routes against."""
    library = {"tapcell": _tapcell({"x_um": 2, "y_um": 2})}

    report, lines = _gf180_9t(tmp_path, monkeypatch, library=library)

    assert [line for line in lines if line.startswith("tapcell")] == [
        f"tapcell -distance 15 -tapcell_master {_TAPCELL} "
        f"-endcap_master {_ENDCAP} -halo_width_x 2 -halo_width_y 2"
    ]
    assert report["power"]["row_cut_halo_um"] == {"x_um": 2, "y_um": 2}


@pytest.mark.parametrize(
    "fields",
    [
        {"endcap": None},
        {"endcap": "acme_fd_sc_hd__endcap"},
        {"endcap": None, "master": "acme_fd_sc_hd__tap"},
    ],
)
def test_default_is_derived_from_the_library_endcap_alone(
    tmp_path, monkeypatch, fields
):
    """Without that end cap at a cut end there is no 2.93 um overhang to
    clear, so the default stays out and OpenROAD's own cut is kept."""
    library = {"tapcell": _tapcell(None, **fields)}

    report, lines = _gf180_9t(tmp_path, monkeypatch, library=library)

    call = [line for line in lines if line.startswith("tapcell")]
    assert len(call) == 1 and "-halo_width" not in call[0]
    assert report["power"]["row_cut_halo_um"] is None


def test_macro_free_request_keeps_openroad_default_and_identical_tcl(
    tmp_path, monkeypatch
):
    """No macro, nothing to cut around: the request shape that every run
    before this issue used is byte-identical."""
    report, lines = _gf180_9t(tmp_path, monkeypatch, with_macro=False)

    assert [line for line in lines if line.startswith("tapcell")] == [
        f"tapcell -distance 15 -tapcell_master {_TAPCELL} -endcap_master {_ENDCAP}"
    ]
    assert report["power"]["row_cut_halo_um"] is None


def test_other_libraries_keep_openroad_default(tmp_path, monkeypatch):
    """sky130hd names no end cap and gf180mcu 7-track has no measured one:
    a macro beside their rows changes nothing in the ``tapcell`` call."""
    report, lines = _route(
        tmp_path,
        monkeypatch,
        setup=_setup_success_env,
        power=_SKY130_POWER,
    )
    assert [line for line in lines if line.startswith("tapcell")] == [
        "tapcell -distance 14 -tapcell_master sky130_fd_sc_hd__tapvpwrvgnd_1"
    ]
    assert report["power"]["row_cut_halo_um"] is None

    report, lines = _route(
        _mkdir(tmp_path / "7t"),
        monkeypatch,
        setup=_setup_gf180mcu_7t_success_env,
        power={"preset": "gf180mcu_7t_6M"},
    )
    assert [line for line in lines if line.startswith("tapcell")] == [
        f"tapcell -distance 15 -tapcell_master {_TAPCELL_7T} "
        f"-endcap_master {_ENDCAP_7T}"
    ]
    assert report["power"]["row_cut_halo_um"] is None


def test_no_power_means_no_tapcell_and_no_halo(tmp_path, monkeypatch):
    report, lines = _route(
        tmp_path,
        monkeypatch,
        setup=_setup_gf180mcu_success_env,
        power=None,
    )
    assert not any(line.startswith("tapcell") for line in lines)
    assert not any(line.startswith("cut_rows") for line in lines)
    assert report["power"]["row_cut_halo_um"] is None


# --------------------------------------------------------------------------- #
# The default's derivation, pinned against the deck
# --------------------------------------------------------------------------- #


def test_default_clears_the_endcap_well_overhang_plus_the_deck_spacing():
    """The drift guard: nothing reads ``decks/`` or the LEF at runtime, so
    a later deck edit or a corrected overhang must fail here. OpenROAD
    snaps the cut outward to the site grid, so a halo at least the overhang
    plus ``nwell.space.1`` leaves that spacing after snapping."""
    rule = next(r for r in get_deck("gf180mcu") if r.id == "nwell.space.1")
    spacing_um = rule.threshold_dbu * get_nominal_dbu("gf180mcu")
    assert spacing_um == 0.6
    assert ENDCAP_NWELL_OVERHANG_UM[_9T] == 2.93
    assert ROW_CUT_HALO_DEFAULTS == {_9T: {"x_um": 4.0, "y_um": None}}
    assert ROW_CUT_HALO_DEFAULTS[_9T]["x_um"] >= (
        ENDCAP_NWELL_OVERHANG_UM[_9T] + spacing_um
    )
