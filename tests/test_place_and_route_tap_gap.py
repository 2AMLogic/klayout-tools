"""Tap-cell gap pre-flight for ``klt place-and-route`` (issue #10883).

A ``request.power`` run fixes its tap cells in every row before placement.
A standard-cell master wider than the gap between two neighbouring tap cells
then does not fit between them, yet ``repair_design``, ``repair_timing`` and
``clock_tree_synthesis`` can still select it, and the ``place`` stage's
legalizer ends in ``DPL-0701``. The pre-flight derives the gap with
OpenROAD's own arithmetic (``place_and_route_tap_gap`` records the live
measurements) and names each over-wide master before any stage runs.

Pure-function tests over deterministic LEFs -- one width ladder per track
option, mirroring the real one. ``test_place_and_route_tap_gap_run.py`` runs
the same fixtures through the orchestrator with a stubbed engine.
"""

from __future__ import annotations

import os

import pytest

from klayout_tools.place_and_route_deck_warnings import GF180MCU_MV_LIBRARIES
from klayout_tools.place_and_route_power_request import _validate_power
from klayout_tools.place_and_route_request import _validate_library
from klayout_tools.place_and_route_tap_gap import (
    preflight_tap_gap,
    tap_gap_risk,
    tap_gap_warning,
    tap_gap_warnings,
)
from test_place_and_route import _find_real_pnr_variant, _write

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_NINE_TRACK, _SEVEN_TRACK = GF180MCU_MV_LIBRARIES
_HEADLINE = "tapcell gap warning (issue #10883)"
_SKY130 = "sky130_fd_sc_hd"
#: Signal-bearing masters of both 5 V libraries that exceed the 28 um gap.
_OVER_WIDE = {"oai222_4": 28.56, "invz_12": 29.12, "buf_20": 34.72, "invz_16": 36.96}
#: The over-wide masters in the warning's own (LEF name) order.
_OVER_WIDE_ORDERED = ("buf_20", "invz_12", "invz_16", "oai222_4")
#: A signal-bearing master exactly as wide as the gap: never flagged.
_AT_THE_GAP = {"buf_16": 28.0}
#: The real ``sdffsnq_4`` widths: inside the 9-track gap, beyond the 7-track one.
_SDFFSNQ_4 = {_NINE_TRACK: 27.44, _SEVEN_TRACK: 29.68}
#: The masters #10883 reports for the 9-track library (LEF name order).
_NINE_TRACK_REPORTED = tuple(
    "buf_20 bufz_16 clkbuf_20 invz_12 invz_16 oai222_4 oai33_4 sdffrsnq_4".split()
)
#: Each library's built-in tap master and its LEF width: the pitch counts
#: tap-cell widths, so the gap depends on it.
_TAP = {
    _NINE_TRACK: {"filltie": 1.12},
    _SEVEN_TRACK: {"filltie": 1.12},
    _SKY130: {"tapvpwrvgnd_1": 0.46},
}
#: Wider than the gap, but no repair pass selects a cell with no signal pin.
_PHYSICAL = {"endcap": 1.12, "fill_64": 35.84}
_STRAP = {"layer": "Metal1", "width_um": 0.28, "pitch_um": 0.56, "followpins": True}
_TECH = "VERSION 5.7 ;\nUNITS\n  DATABASE MICRONS {} ;\nEND UNITS\nEND LIBRARY\n"


def _signal_pin(name="I", *, use="SIGNAL"):
    """One input pin; ``use=None`` leaves its ``USE`` statement out, which is
    LEF's ``SIGNAL`` default."""
    statement = f"    USE {use} ;\n" if use is not None else ""
    return (
        f"  PIN {name}\n"
        "    DIRECTION INPUT ;\n"
        f"{statement}"
        "    PORT\n"
        "      LAYER Metal1 ;\n"
        "      RECT ( 0.14 0.14 ) ( 0.42 0.42 ) ;\n"
        "    END\n"
        f"  END {name}\n"
    )


_RAILS = (
    "  PIN VDD\n    DIRECTION INOUT ;\n    USE POWER ;\n  END VDD\n"
    "  PIN VSS\n    DIRECTION INOUT ;\n    USE GROUND ;\n  END VSS\n"
)


def _lef_text(cell_library, cells, physical=(), *, rails=_RAILS, signal=_signal_pin):
    """A merged cell LEF: ``cells`` are signal-bearing masters and
    ``physical`` the masters that carry only ``rails``, as ``{name: width}``."""
    blocks = [
        f"MACRO {cell_library}__{name}\n  CLASS CORE ;\n"
        f"  SIZE {width} BY 5.04 ;\n{rails}{signal()}END {cell_library}__{name}\n"
        for name, width in cells.items()
    ]
    return (
        "VERSION 5.7 ;\n"
        + "".join(blocks)
        + "".join(
            f"MACRO {cell_library}__{name}\n  CLASS CORE ;\n"
            f"  SIZE {width} BY 5.04 ;\n{rails}END {cell_library}__{name}\n"
            for name, width in physical.items()
        )
        + "END LIBRARY\n"
    )


def _stage(
    tmp_path, cell_library, cells, physical=None, *, dbu=2000, stem="a", **lef_options
):
    """Write a tech LEF declaring ``dbu`` and a cell LEF of ``cells`` under
    ``tmp_path``, the library's own tap master included; return the
    ``(cell_lef, tech_lef)`` paths."""
    tech_lef = _write(tmp_path / f"{stem}.tlef", _TECH.format(dbu))
    cell_lef = _write(
        tmp_path / f"{stem}.lef",
        _lef_text(
            cell_library,
            cells,
            {**_TAP.get(cell_library, {}), **(physical or {})},
            **lef_options,
        ),
    )
    return cell_lef, tech_lef


def _power(cell_library, **overrides):
    return _validate_power({"straps": [_STRAP], **overrides}, cell_library)


def _names(risk):
    return tuple(name.split("__", 1)[1] for name, _width_um in risk.masters)


def _expected(cell_library):
    if cell_library == _SEVEN_TRACK:
        return (*_OVER_WIDE_ORDERED, "sdffsnq_4")
    return _OVER_WIDE_ORDERED


@pytest.mark.parametrize("cell_library", GF180MCU_MV_LIBRARIES)
def test_default_pitch_leaves_a_28_um_gap_on_both_track_options(tmp_path, cell_library):
    """Acceptance criterion: with the built-in ``tapcell -distance 15`` the
    1.12 um tap leaves a 29.12 - 1.12 = 28 um gap, and the warning names
    every signal-bearing master wider than it -- for the 9-track library and
    the 7-track one, whose ``sdffsnq_4`` is wider."""
    cell_lef, tech_lef = _stage(
        tmp_path,
        cell_library,
        {**_AT_THE_GAP, **_OVER_WIDE, "sdffsnq_4": _SDFFSNQ_4[cell_library]},
        _PHYSICAL,
    )

    risk = tap_gap_risk(cell_library, None, _power(cell_library), cell_lef, tech_lef)

    assert risk is not None
    assert risk.tap_master == f"{cell_library}__filltie"
    assert (risk.pitch_um, risk.gap_um, risk.distance_um) == (29.12, 28.0, 15)
    assert risk.distance_source == "the built-in per-library pitch"
    assert _names(risk) == _expected(cell_library)
    assert risk.masters[0] == (f"{cell_library}__buf_20", 34.72)
    assert tap_gap_warnings(
        cell_library, None, _power(cell_library), cell_lef, tech_lef
    ) == [tap_gap_warning(risk)]


@pytest.mark.parametrize("cell_library", GF180MCU_MV_LIBRARIES)
def test_master_exactly_as_wide_as_the_gap_is_not_flagged(tmp_path, cell_library):
    """Test-plan edge case: 28.00 um fits the 28 um gap; 28.01 um does not."""
    cell_lef, tech_lef = _stage(tmp_path, cell_library, _AT_THE_GAP)

    assert (
        tap_gap_risk(cell_library, None, _power(cell_library), cell_lef, tech_lef)
        is None
    )

    just_over = _stage(tmp_path, cell_library, {"buf_16": 28.01}, stem="b")

    risk = tap_gap_risk(cell_library, None, _power(cell_library), *just_over)

    assert _names(risk) == ("buf_16",)


def test_sky130_gap_counts_tap_widths_not_sites(tmp_path):
    """The floor is over whole tap-cell widths: sky130hd's one-site tap at
    ``-distance 14`` gives a 27.6 um pitch and a 27.14 um gap."""
    at_the_gap = _stage(tmp_path, _SKY130, {"dfxtp_4": 27.14}, dbu=1000)

    assert tap_gap_risk(_SKY130, None, _power(_SKY130), *at_the_gap) is None

    one_over = _stage(
        tmp_path,
        _SKY130,
        {"dfxtp_4": 27.14, "dfrtp_4": 27.6},
        stem="b",
        dbu=1000,
    )

    risk = tap_gap_risk(_SKY130, None, _power(_SKY130), *one_over)

    assert (risk.pitch_um, risk.gap_um) == (27.6, 27.14)
    assert _names(risk) == ("dfrtp_4",)


@pytest.mark.parametrize("cell_library", GF180MCU_MV_LIBRARIES)
def test_distance_override_changes_which_masters_qualify(tmp_path, cell_library):
    """Test-plan edge case: ``power.tapcell.distance_um`` moves the gap. A
    wider pitch clears every over-wide master; a narrower one widens the
    set, and the warning names the override as its source."""
    cells = {**_AT_THE_GAP, **_OVER_WIDE, "sdffsnq_4": _SDFFSNQ_4[cell_library]}
    cell_lef, tech_lef = _stage(tmp_path, cell_library, cells)

    wider = tap_gap_risk(
        cell_library,
        None,
        _power(cell_library, tapcell={"distance_um": 20}),
        cell_lef,
        tech_lef,
    )

    assert wider is None

    narrower = tap_gap_risk(
        cell_library,
        None,
        _power(cell_library, tapcell={"distance_um": 14}),
        cell_lef,
        tech_lef,
    )
    assert (narrower.pitch_um, narrower.gap_um) == (28.0, 26.88)
    assert _names(narrower) == (
        "buf_16",
        "buf_20",
        "invz_12",
        "invz_16",
        "oai222_4",
        "sdffsnq_4",
    )
    assert narrower.distance_source == "request.power.tapcell.distance_um"


@pytest.mark.parametrize("cell_library", GF180MCU_MV_LIBRARIES)
def test_supplied_tapcell_master_and_pitch_apply(tmp_path, cell_library):
    """``library.tapcell`` replaces the built-in tap: a two-site master at a
    shorter pitch shrinks the gap further."""
    cell_lef, tech_lef = _stage(
        tmp_path,
        cell_library,
        _AT_THE_GAP,
        {"tap2": 2.24},
    )
    library = _validate_library(
        {
            "tapcell": {
                "master": f"{cell_library}__tap2",
                "endcap": None,
                "distance_um": 14,
            }
        },
        cell_library,
    )

    risk = tap_gap_risk(cell_library, library, _power(cell_library), cell_lef, tech_lef)

    assert risk.tap_master == f"{cell_library}__tap2"
    assert (risk.pitch_um, risk.gap_um) == (26.88, 24.64)
    assert _names(risk) == ("buf_16",)
    assert risk.distance_source == "request.library.tapcell.distance_um"

    # A power override outranks the library pitch, and is named as the source.
    override = _power(cell_library, tapcell={"distance_um": 13.5})
    both = tap_gap_risk(cell_library, library, override, cell_lef, tech_lef)
    assert both.distance_source == "request.power.tapcell.distance_um"


@pytest.mark.parametrize("cell_library", GF180MCU_MV_LIBRARIES)
def test_already_excluded_master_is_not_named(tmp_path, cell_library):
    """Test-plan edge case: a master an effective ``set_dont_use`` pattern
    already covers is not selectable, so it is left out -- by exact name or
    by glob -- while the rest of the ladder is still named."""
    cell_lef, tech_lef = _stage(tmp_path, cell_library, _OVER_WIDE)
    library = _validate_library(
        {"dont_use": [f"{cell_library}__buf_20", f"{cell_library}__invz_*"]},
        cell_library,
    )

    risk = tap_gap_risk(cell_library, library, _power(cell_library), cell_lef, tech_lef)

    assert _names(risk) == ("oai222_4",)

    everything = _validate_library({"dont_use": [f"{cell_library}__*"]}, cell_library)
    assert (
        tap_gap_risk(cell_library, everything, _power(cell_library), cell_lef, tech_lef)
        is None
    )


@pytest.mark.parametrize(
    "lef_options",
    [
        dict(signal=lambda: "", rails=_RAILS),
        dict(signal=lambda: "", rails=""),
        dict(signal=lambda: _signal_pin("VNW", use="POWER")),
        dict(signal=lambda: _signal_pin("TIE", use="NC")),
    ],
    ids=["rails-only", "no-pins", "second-power-pin", "nc-pin"],
)
@pytest.mark.parametrize("cell_library", GF180MCU_MV_LIBRARIES)
def test_master_without_a_signal_pin_is_never_flagged(
    tmp_path, cell_library, lef_options
):
    """A 35.84 um fill is wider than the gap, but no repair pass selects a
    cell without a signal pin and ``filler_placement`` fills only what fits."""
    cell_lef, tech_lef = _stage(
        tmp_path, cell_library, {"fill_64": 35.84}, **lef_options
    )

    assert (
        tap_gap_risk(cell_library, None, _power(cell_library), cell_lef, tech_lef)
        is None
    )


@pytest.mark.parametrize("cell_library", GF180MCU_MV_LIBRARIES)
def test_pin_without_a_use_statement_is_a_signal_pin(tmp_path, cell_library):
    """LEF's default ``USE`` is ``SIGNAL``: gf180mcu's own signal pins carry
    no ``USE`` statement at all."""
    cell_lef, tech_lef = _stage(
        tmp_path, cell_library, {"buf_20": 34.72}, signal=lambda: _signal_pin(use=None)
    )

    risk = tap_gap_risk(cell_library, None, _power(cell_library), cell_lef, tech_lef)

    assert _names(risk) == ("buf_20",)


@pytest.mark.parametrize("cell_library", GF180MCU_MV_LIBRARIES)
def test_no_tap_insertion_never_warns(tmp_path, cell_library):
    """Test-plan edge case: no ``request.power``, or a ``library.tapcell``
    of ``null``, places no tap cells, so there is no gap to exceed."""
    cell_lef, tech_lef = _stage(tmp_path, cell_library, _OVER_WIDE)

    assert tap_gap_risk(cell_library, None, None, cell_lef, tech_lef) is None
    tapless = _validate_library({"tapcell": None}, cell_library)
    assert (
        tap_gap_risk(cell_library, tapless, _power(cell_library), cell_lef, tech_lef)
        is None
    )


def test_unverified_library_without_power_never_warns(tmp_path):
    """A ``cell_library`` with no table entry places no tap cells unless
    ``request.power`` asks for it; the pre-flight does not resolve a tap
    master for such a library."""
    cell_lef, tech_lef = _stage(tmp_path, _NINE_TRACK, _OVER_WIDE)

    assert tap_gap_risk("acme_fd_sc_hd", None, None, cell_lef, tech_lef) is None


def test_library_without_tap_cells_never_warns(tmp_path):
    """A ``_NO_TAPCELL_LIBRARIES`` library emits no ``tapcell`` line."""
    cell_library = "sg13g2_stdcell"
    cell_lef, tech_lef = _stage(tmp_path, cell_library, {"inv_1": 35.0}, dbu=1000)

    assert (
        tap_gap_risk(cell_library, None, _power(cell_library), cell_lef, tech_lef)
        is None
    )


@pytest.mark.parametrize("cell_library", GF180MCU_MV_LIBRARIES)
def test_unreadable_evidence_stays_silent(tmp_path, cell_library):
    """Never a guess: no ``UNITS`` in the tech LEF, no ``SIZE`` for the tap
    master, or a LEF that cannot be read leaves the verdict to OpenROAD."""
    cell_lef, tech_lef = _stage(tmp_path, cell_library, _OVER_WIDE, _PHYSICAL)
    power = _power(cell_library)
    units_free = _write(tmp_path / "nounits.tlef", "VERSION 5.7 ;\nEND LIBRARY\n")
    unsized = _write(
        tmp_path / "unsized.lef",
        f"MACRO {cell_library}__filltie\n  CLASS CORE WELLTAP ;\n"
        f"{_RAILS}END {cell_library}__filltie\nEND LIBRARY\n",
    )
    missing = os.path.join(tmp_path, "missing.lef")

    assert tap_gap_risk(cell_library, None, power, cell_lef, units_free) is None
    assert tap_gap_risk(cell_library, None, power, cell_lef, None) is None
    assert tap_gap_risk(cell_library, None, power, unsized, tech_lef) is None
    assert tap_gap_risk(cell_library, None, power, None, tech_lef) is None
    assert tap_gap_risk(cell_library, None, power, missing, tech_lef) is None
    assert tap_gap_risk(cell_library, None, power, cell_lef, missing) is None
    too_close = _power(cell_library, tapcell={"distance_um": 0.55})
    assert tap_gap_risk(cell_library, None, too_close, cell_lef, tech_lef) is None


@pytest.mark.parametrize(
    ("distance_um", "expected_gap"),
    [(15, 28.0), (14.56, 28.0), (14.5599, 28.0), (14.55, 26.88), (13.5, 25.76)],
)
def test_distance_is_rounded_to_database_units_like_openroad(
    tmp_path, distance_um, expected_gap
):
    """OpenROAD floors over integer database units: 14.5599 um is 29120 dbu
    at 2000 per um, the same 26 tap widths as 14.56 um, not one fewer."""
    cell_lef, tech_lef = _stage(tmp_path, _NINE_TRACK, _OVER_WIDE, _PHYSICAL)

    risk = tap_gap_risk(
        _NINE_TRACK,
        None,
        _power(_NINE_TRACK, tapcell={"distance_um": distance_um}),
        cell_lef,
        tech_lef,
    )

    assert risk.gap_um == expected_gap


@pytest.mark.parametrize("cell_library", GF180MCU_MV_LIBRARIES)
def test_warning_names_each_master_the_gap_and_the_fix(tmp_path, cell_library):
    cell_lef, tech_lef = _stage(tmp_path, cell_library, {**_AT_THE_GAP, **_OVER_WIDE})

    warning = tap_gap_warning(
        tap_gap_risk(cell_library, None, _power(cell_library), cell_lef, tech_lef)
    )

    assert warning.startswith(_HEADLINE)
    for fragment in (
        f"tapcell master {cell_library}__filltie in every row every 29.12 um "
        "(distance_um 15, the built-in per-library pitch)",
        "leaves a 28 um gap between tap cells",
        f"4 standard-cell masters of '{cell_library}'",
        "are wider than that gap, so they do not fit between two tap cells: "
        + ", ".join(f"{cell_library}__{name}" for name in _OVER_WIDE_ORDERED)
        + f" (widest {cell_library}__invz_16, 36.96 um).",
        f'request.library.dont_use, e.g. ["{cell_library}__buf_20", ...]',
        "DPL-0701",
        "The run proceeds after this warning",
    ):
        assert fragment in warning, fragment
    assert f"{cell_library}__buf_16" not in warning


def test_preflight_announces_with_the_corner_prefix_and_returns_the_slice(
    tmp_path, capsys
):
    flagged = _stage(tmp_path, _NINE_TRACK, _OVER_WIDE)
    clear = _stage(tmp_path, _SEVEN_TRACK, _AT_THE_GAP, stem="b")

    warnings, risk = preflight_tap_gap(
        _NINE_TRACK, None, _power(_NINE_TRACK), *flagged, "ff_125C_5v50"
    )
    assert preflight_tap_gap(_SEVEN_TRACK, None, _power(_SEVEN_TRACK), *clear) == (
        [],
        None,
    )

    assert capsys.readouterr().err == (
        f"klt place-and-route: warning: [ff_125C_5v50] {warnings[0]}\n"
    )
    assert _names(risk) == _OVER_WIDE_ORDERED


@pytest.mark.parametrize(
    ("cell_library", "expected"),
    [
        (_NINE_TRACK, _NINE_TRACK_REPORTED),
        (_SEVEN_TRACK, (*_NINE_TRACK_REPORTED, "sdffsnq_4")),
    ],
)
def test_real_lef_names_the_masters_the_issue_reported(cell_library, expected):
    """The report's own lists (#10883): eight masters of the 9-track
    library, the same set plus ``sdffsnq_4`` for the 7-track one."""
    variant = _find_real_pnr_variant(cell_library)
    if variant is None:
        pytest.skip("no real install ships this standard-cell library")
    root, name = variant
    lib_dir = os.path.join(root, name, "libs.ref", cell_library)

    risk = tap_gap_risk(
        cell_library,
        None,
        _power(cell_library),
        os.path.join(lib_dir, "lef", f"{cell_library}.lef"),
        os.path.join(lib_dir, "techlef", f"{cell_library}__nom.tlef"),
    )

    assert (risk.pitch_um, risk.gap_um) == (29.12, 28.0)
    assert _names(risk) == expected
