"""Split-cut pitch diagnostics for ``klt place-and-route`` (issue #9239).

``power.connects[].split_cuts`` reaches OpenROAD verbatim as
``add_pdn_connect -split_cuts {<layer> <width>}``, and on the reported build
that makes ``pdngen`` emit the two via stacks sandwiching the named layer as
single-cut vias on a ``<width>`` pitch: a width below the stack's cut size
gives overlapping cuts, and a width off the manufacturing grid puts every
enclosing metal shape off-grid -- all invisible to ``route_drc_violation_count``,
which is TritonRoute's signal-routing report.

``place_and_route_split_cuts.input_warnings`` is the pitch precheck: from the
effective connects (explicit or preset-resolved) and the loaded tech LEF it
compares the requested pitch against each adjacent stack's
``VIARULE ... GENERATE`` cut ``RECT`` and against ``MANUFACTURINGGRID``, with
exact decimal arithmetic, and reports every check it could not make. Pure
LEF-text tests, no OpenROAD needed; the GF180 selected-rule deck result has
its own module (``test_place_and_route_split_cuts_drc.py``).
"""

from __future__ import annotations

import pytest

from klayout_tools.place_and_route import _validate_power
from klayout_tools.place_and_route_split_cuts import (
    diagnose_split_cuts,
    input_warnings,
)

_M1_M4 = ["Metal1", "Metal4"]
_CUT_026 = "-0.130 -0.130 0.130 0.130"
#: The gf180mcu routing stack, bottom to top, with each layer's LEF ``TYPE``.
_STACK = (
    ("Metal1", "ROUTING"),
    ("Via1", "CUT"),
    ("Metal2", "ROUTING"),
    ("Via2", "CUT"),
    ("Metal3", "ROUTING"),
    ("Via3", "CUT"),
    ("Metal4", "ROUTING"),
    ("Via4", "CUT"),
    ("Metal5", "ROUTING"),
)


def _layer(name: str, kind: str) -> str:
    body = (
        "  TYPE ROUTING ;\n  DIRECTION HORIZONTAL ;\n  PITCH 0.56 ;\n"
        if kind == "ROUTING"
        else "  TYPE CUT ;\n  WIDTH 0.26 ;\n  SPACING 0.26 ;\n"
    )
    return f"LAYER {name}\n{body}END {name}\n\n"


def _via_rule(
    name: str,
    bottom: str,
    top: str,
    cut: str,
    rect: str | None,
    *,
    gf180_order: bool = False,
) -> str:
    """One ``VIARULE ... GENERATE`` block. ``rect=None`` omits the cut
    ``RECT``. ``gf180_order`` writes the real gf180mcu tech LEF's statement
    order (bottom routing, top routing, cut) instead of the LEF reference's
    (bottom routing, cut, top routing); both must resolve the same way."""
    cut_block = f"    RECT {rect} ;\n" if rect is not None else ""
    cut_block += "    SPACING 0.520 BY 0.520 ;\n"
    bottom_block = f"  LAYER {bottom} ;\n    ENCLOSURE 0.060 0.010 ;\n"
    top_block = f"  LAYER {top} ;\n    ENCLOSURE 0.060 0.010 ;\n"
    cut_layer = f"  LAYER {cut} ;\n{cut_block}"
    body = (
        bottom_block + top_block + cut_layer
        if gf180_order
        else bottom_block + cut_layer + top_block
    )
    return f"VIARULE {name} GENERATE\n{body}END {name}\n\n"


def _gf180_rules(
    via2: str | None = _CUT_026,
    via3: str | None = _CUT_026,
    *,
    gf180_order: bool = False,
    **overrides: str | None,
) -> str:
    """The gf180mcu shape: four generate rules per cut layer (one per wire
    direction pair), each carrying its layer's cut ``RECT``. ``via2``/``via3``
    set every rule of that cut layer; an ``overrides`` key names one rule
    (``Via2_GEN_VV=...``) individually."""
    blocks = []
    for cut, bottom, top, rect in (
        ("Via2", "Metal2", "Metal3", via2),
        ("Via3", "Metal3", "Metal4", via3),
    ):
        for suffix in ("HH", "HV", "VH", "VV"):
            name = f"{cut}_GEN_{suffix}"
            blocks.append(
                _via_rule(
                    name,
                    bottom,
                    top,
                    cut,
                    overrides.get(name, rect),
                    gf180_order=gf180_order,
                )
            )
    return "".join(blocks)


def _tech_lef(
    *,
    grid: str | None = "0.0050",
    via_rules: str | None = None,
    gf180_order: bool = False,
) -> str:
    units = "UNITS\n  DATABASE MICRONS 2000 ;\nEND UNITS\n\n"
    grid_stmt = f"MANUFACTURINGGRID {grid} ;\n" if grid is not None else ""
    rules = _gf180_rules(gf180_order=gf180_order) if via_rules is None else via_rules
    return (
        "VERSION 5.8 ;\n"
        + units
        + grid_stmt
        + "".join(_layer(*entry) for entry in _STACK)
        + rules
        + "END LIBRARY\n"
    )


def _write_lef(tmp_path, **kwargs) -> str:
    path = tmp_path / f"tech{len(list(tmp_path.iterdir()))}.tlef"
    path.write_text(_tech_lef(**kwargs), encoding="utf-8")
    return str(path)


def _connect(
    split_layer: str = "Metal3", width_um: float = 0.128, layers=_M1_M4
) -> dict:
    return {
        "layers": list(layers),
        "max_columns": 5,
        "ongrid": ["Metal2", "Metal3", "Metal4"],
        "split_cuts": {"layer": split_layer, "width_um": width_um},
    }


def _power(*connects: dict) -> dict:
    """The validated ``request.power`` block, reduced to the field read."""
    return {"connects": list(connects)}


def _warnings(tmp_path, *connects: dict, **lef_kwargs) -> list[str]:
    return input_warnings(_power(*connects), _write_lef(tmp_path, **lef_kwargs))


# --------------------------------------------------------------------------- #
# The reported shape
# --------------------------------------------------------------------------- #


def test_reported_orfs_split_is_below_both_cut_sizes_and_off_grid(tmp_path):
    """``-split_cuts {Metal3 0.128}`` on the ``Metal1``-``Metal4`` connect
    against the gf180mcu tech LEF: both stacks sandwiching ``Metal3`` flag
    the pitch, and 0.128 is not a multiple of the 0.005 um grid."""
    overlap, grid = _warnings(tmp_path, _connect())

    assert overlap.startswith("split_cuts pitch warning (issue #9239): ")
    assert (
        "request.power.connects entry Metal1-Metal4 applies "
        "add_pdn_connect -split_cuts {Metal3 0.128}"
    ) in overlap
    assert "requested pitch 0.128 um is below" in overlap
    assert "Metal2-Metal3: 0.26 x 0.26 um cut (Via2_GEN_HH, " in overlap
    assert "Metal3-Metal4: 0.26 x 0.26 um cut (Via3_GEN_HH, " in overlap
    assert "overlapping cuts" in overlap
    assert "omit split_cuts" in overlap
    assert grid.startswith("split_cuts pitch warning (issue #9239): ")
    assert "requested pitch 0.128 um is not a multiple of the tech LEF " in grid
    assert "MANUFACTURINGGRID 0.005 um" in grid
    assert "use a multiple of 0.005 um" in grid
    assert "omit split_cuts" in grid


def test_diagnostics_report_each_stack_and_the_grid():
    diagnostics = diagnose_split_cuts([_connect()], _tech_lef())

    assert len(diagnostics) == 1
    assert diagnostics[0]["layers"] == _M1_M4
    assert diagnostics[0]["split_layer"] == "Metal3"
    assert diagnostics[0]["width_um"] == 0.128
    assert diagnostics[0]["grid_status"] == "off_grid"
    assert str(diagnostics[0]["grid_um"]) == "0.005"
    assert [
        (stack["status"], [str(side.normalize()) for side in stack["cut_um"]])
        for stack in diagnostics[0]["stacks"]
    ] == [("overlap", ["0.26", "0.26"]), ("overlap", ["0.26", "0.26"])]


def test_real_tech_lef_statement_order_resolves_the_same_stacks():
    """The gf180mcu tech LEF writes ``LAYER <bottom> ; LAYER <top> ; LAYER
    <cut>`` -- the cut block last -- where the LEF reference puts it in the
    middle. Both orders name the same two stacks with the same cut."""
    reordered = diagnose_split_cuts([_connect()], _tech_lef(gf180_order=True))

    assert reordered == diagnose_split_cuts([_connect()], _tech_lef())
    assert [stack["layers"] for stack in reordered[0]["stacks"]] == [
        ["Metal2", "Metal3"],
        ["Metal3", "Metal4"],
    ]


# --------------------------------------------------------------------------- #
# Below, at and above the cut size
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("width_um", [0.128, 0.2001, 0.2599])
def test_pitch_below_the_cut_size_overlaps(tmp_path, width_um):
    warnings = _warnings(tmp_path, _connect(width_um=width_um))

    assert any("below the tech LEF via-rule cut size" in w for w in warnings)


def test_pitch_exactly_at_the_cut_size_does_not_overlap(tmp_path):
    """Test-plan edge case: 0.26 is the cut size, so the spacing is zero,
    not negative -- and it is on the 0.005 um grid, so nothing is flagged."""
    assert _warnings(tmp_path, _connect(width_um=0.26)) == []


@pytest.mark.parametrize("width_um", [0.265, 0.52, 1.04])
def test_pitch_above_the_cut_size_is_clean(tmp_path, width_um):
    assert _warnings(tmp_path, _connect(width_um=width_um)) == []


def test_each_adjacent_stack_is_compared_against_its_own_cut_size(tmp_path):
    """Via2's four rules carry a 0.26 um cut and Via3's a 0.19 um one: a
    0.2 um pitch (on the grid) is below only the first."""
    (overlap,) = _warnings(
        tmp_path,
        _connect(width_um=0.2),
        via_rules=_gf180_rules(via3="-0.095 -0.095 0.095 0.095"),
    )

    assert "Metal2-Metal3: 0.26 x 0.26 um cut" in overlap
    assert "Metal3-Metal4" not in overlap


def test_non_square_cut_is_compared_per_axis(tmp_path):
    """A 0.19 x 0.32 um cut: the 0.2 um pitch clears the narrow axis and is
    below the wide one, so it still overlaps."""
    (overlap,) = _warnings(
        tmp_path,
        _connect(width_um=0.2),
        via_rules=_gf180_rules(via2="-0.095 -0.160 0.095 0.160"),
    )

    assert "Metal2-Metal3: 0.19 x 0.32 um cut" in overlap


# --------------------------------------------------------------------------- #
# The manufacturing grid
# --------------------------------------------------------------------------- #


def test_grid_is_read_from_the_tech_lef(tmp_path):
    """Test-plan edge case (nondefault grid): 0.525 um is on the default
    0.005 um grid and off a declared 0.01 um one."""
    assert _warnings(tmp_path, _connect(width_um=0.525)) == []

    (grid,) = _warnings(tmp_path, _connect(width_um=0.525), grid="0.01")

    assert "MANUFACTURINGGRID 0.01 um" in grid


@pytest.mark.parametrize("width_um", [0.1299999, 0.1300001, 0.12800000001])
def test_off_grid_pitch_cannot_round_onto_the_grid(tmp_path, width_um):
    """Test-plan edge case: a value within float noise of 0.13 um is still
    not 0.13 um, so the check is exact rather than tolerance-based."""
    warnings = _warnings(tmp_path, _connect(width_um=width_um))

    assert any(
        "is not a multiple of the tech LEF MANUFACTURINGGRID" in w for w in warnings
    )


@pytest.mark.parametrize("width_um", [0.26, 0.3, 0.52, 1.3])
def test_on_grid_pitch_raises_no_false_off_grid_alarm(tmp_path, width_um):
    assert _warnings(tmp_path, _connect(width_um=width_um)) == []


def test_missing_grid_is_reported_independently_of_the_cut_check(tmp_path):
    """Test-plan edge case: with no ``MANUFACTURINGGRID`` the cut check still
    runs (0.52 um clears both stacks) and only the grid is unverifiable."""
    (unresolved,) = _warnings(tmp_path, _connect(width_um=0.52), grid=None)

    assert "could not verify the pitch against the tech LEF" in unresolved
    assert (
        "manufacturing grid: the tech LEF declares no MANUFACTURINGGRID" in unresolved
    )
    assert "stack" not in unresolved


# --------------------------------------------------------------------------- #
# Unavailable and ambiguous checks
# --------------------------------------------------------------------------- #


def test_stack_without_a_generate_rule_is_unavailable(tmp_path):
    (unresolved,) = _warnings(tmp_path, _connect(width_um=0.52), via_rules="")

    assert "could not verify the pitch against the tech LEF" in unresolved
    assert (
        "Metal2-Metal3 stack: the tech LEF has no VIARULE GENERATE that connects "
        "Metal2 and Metal3"
    ) in unresolved
    assert (
        "Metal3-Metal4 stack: the tech LEF has no VIARULE GENERATE that connects "
        "Metal3 and Metal4"
    ) in unresolved
    assert "run klt drc on gds_path" in unresolved


def test_generate_rule_without_a_cut_rect_is_unavailable(tmp_path):
    (unresolved,) = _warnings(
        tmp_path, _connect(width_um=0.52), via_rules=_gf180_rules(via2=None)
    )

    assert (
        "Metal2-Metal3 stack: VIARULE Via2_GEN_HH, Via2_GEN_HV, Via2_GEN_VH, "
        "Via2_GEN_VV connects Metal2 and Metal3 but declares no cut RECT"
    ) in unresolved


def test_disagreeing_candidate_rules_are_ambiguous_not_clean(tmp_path):
    """Which candidate pdngen generates depends on the strap geometry, so a
    pitch above the smaller cut is not reported clean."""
    (unresolved,) = _warnings(
        tmp_path,
        _connect(width_um=0.28),
        via_rules=_gf180_rules(Via2_GEN_VV="-0.150 -0.150 0.150 0.150"),
    )

    assert (
        "Metal2-Metal3 stack: candidate via rules disagree on the cut size"
        in unresolved
    )
    assert "Via2_GEN_HH: 0.26 x 0.26 um" in unresolved
    assert "Via2_GEN_VV: 0.3 x 0.3 um" in unresolved
    assert "Metal3-Metal4" not in unresolved


def test_ambiguous_stack_still_checks_the_grid(tmp_path):
    """The grid check does not depend on the cut size."""
    grid, unresolved = _warnings(
        tmp_path,
        _connect(width_um=0.128),
        via_rules=_gf180_rules(
            Via2_GEN_VV="-0.150 -0.150 0.150 0.150",
            Via3_GEN_VV="-0.150 -0.150 0.150 0.150",
        ),
    )

    assert "MANUFACTURINGGRID 0.005 um" in grid
    assert "candidate via rules disagree" in unresolved


def test_non_generate_via_rule_is_not_a_candidate(tmp_path):
    """A ``VIARULE ... DEFAULT`` cannot generate a via, so it does not
    resolve the stack."""
    default_rule = (
        "VIARULE Via2_DEFAULT DEFAULT\n  LAYER Metal2 ;\n  LAYER Via2 ;\n"
        "  LAYER Metal3 ;\nEND Via2_DEFAULT\n\n"
    )
    (unresolved,) = _warnings(tmp_path, _connect(width_um=0.52), via_rules=default_rule)

    assert "has no VIARULE GENERATE that connects Metal2 and Metal3" in unresolved


def test_unreadable_tech_lef_is_reported_not_raised(tmp_path):
    (unresolved,) = input_warnings(_power(_connect()), str(tmp_path / "missing.tlef"))

    assert "could not verify the pitch against the tech LEF" in unresolved
    assert "tech LEF could not be read" in unresolved


# --------------------------------------------------------------------------- #
# Which stacks a split touches
# --------------------------------------------------------------------------- #


def test_split_layer_outside_the_connection_span_is_reported(tmp_path):
    """``-split_cuts {Metal5 0.52}`` on ``Metal1``-``Metal4``: no via stack
    of that connect touches ``Metal5``."""
    (unresolved,) = _warnings(tmp_path, _connect(split_layer="Metal5", width_um=0.52))

    assert (
        "Metal5 is outside the Metal1-Metal4 span, so no via stack of this "
        "connection touches it"
    ) in unresolved


def test_split_layer_missing_from_the_routing_stack_is_reported(tmp_path):
    (unresolved,) = _warnings(tmp_path, _connect(split_layer="met9", width_um=0.52))

    assert "split layer met9 is not a routing layer in the tech LEF" in unresolved


def test_strap_layer_missing_from_the_routing_stack_is_reported(tmp_path):
    (unresolved,) = _warnings(
        tmp_path, _connect(width_um=0.52, layers=["MetX", "Metal4"])
    )

    assert "MetX is not a routing layer in the tech LEF" in unresolved


def test_split_on_a_strap_layer_of_the_connect_checks_only_the_inner_stack():
    """``Metal3``-``Metal5`` with a ``Metal3`` split spans only the
    ``Metal3``-``Metal4`` stack; ``Metal2``-``Metal3`` belongs to no connect
    here."""
    (diagnostic,) = diagnose_split_cuts(
        [_connect(width_um=0.128, layers=["Metal3", "Metal5"])], _tech_lef()
    )

    assert [stack["layers"] for stack in diagnostic["stacks"]] == [["Metal3", "Metal4"]]


def test_layer_names_match_case_insensitively(tmp_path):
    warnings = _warnings(tmp_path, _connect(split_layer="metal3", width_um=0.128))

    assert len(warnings) == 2
    assert "Metal2-Metal3: 0.26 x 0.26 um cut" in warnings[0]


# --------------------------------------------------------------------------- #
# Effective connects
# --------------------------------------------------------------------------- #


def test_preset_override_is_checked_from_the_effective_connects(tmp_path):
    """Test-plan edge case: a preset plus a ``connects`` override is
    validated into the same effective entry an explicit request produces."""
    power = _validate_power(
        {"preset": "gf180mcu_9t_6M", "connects": [_connect()]},
        "gf180mcu_fd_sc_mcu9t5v0",
    )
    assert power["connects_overridden"] is True

    warnings = input_warnings(power, _write_lef(tmp_path))

    assert [warning.split(";")[0] for warning in warnings] == [
        "split_cuts pitch warning (issue #9239): request.power.connects entry "
        "Metal1-Metal4 applies add_pdn_connect -split_cuts {Metal3 0.128}"
    ] * 2


def test_preset_without_split_cuts_has_no_pitch_warnings(tmp_path):
    """The ``gf180mcu_*_6M`` presets omit ``split_cuts`` deliberately."""
    power = _validate_power({"preset": "gf180mcu_9t_6M"}, "gf180mcu_fd_sc_mcu9t5v0")

    assert input_warnings(power, _write_lef(tmp_path)) == []


def test_every_tuned_pair_is_checked_once_in_request_order(tmp_path):
    first = _connect(split_layer="Metal5", width_um=0.52)
    second = _connect(split_layer="Metal4", width_um=0.52, layers=["Metal2", "Metal5"])

    warnings = _warnings(tmp_path, first, second)

    assert len(warnings) == 2
    assert "entry Metal1-Metal4 " in warnings[0] and "Metal2-Metal5" not in warnings[0]
    assert "entry Metal2-Metal5 " in warnings[1] and "Metal1-Metal4" not in warnings[1]
    assert "Metal4-Metal5 stack: the tech LEF has no VIARULE GENERATE" in warnings[1]


def test_untuned_connects_and_power_omitted_never_warn(tmp_path):
    lef = _write_lef(tmp_path)
    untuned = {**_connect(), "split_cuts": None}

    assert input_warnings({"connects": [untuned]}, lef) == []
    assert input_warnings({"connects": []}, lef) == []
    assert input_warnings(None, lef) == []
