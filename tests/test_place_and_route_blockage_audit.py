"""What `tapcell` places inside a macro `halo`/`keepout` placement blockage
(issue #10925): the blockage binds the placer only, so the response measures
the tap and end-cap instances that landed in it instead of staying silent."""

from __future__ import annotations

from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import place_and_route_blockage_audit as blockage_audit
from klayout_tools import place_and_route_power_audit as power_audit
from klayout_tools import place_and_route_warnings as pnr_warnings
from klayout_tools.place_and_route_macro_halo import _macro_blockage_regions
from klayout_tools.place_and_route_script import _macro_blockage_lines
from test_place_and_route_keepout import _macros

# --- The blockage does not restrict `tapcell` (issue #10925) ---------------


def test_blockage_regions_are_the_rectangles_the_tcl_emits(tmp_path):
    """One function sizes the `create_blockage` Tcl and the rectangle the
    audit measures against, so the two cannot drift: a sideways-placed
    5 x 3 um macro at (10, 20) spans 10..13 x 20..25, grown by (3, 0, 6, 2)."""
    macros = _macros(
        tmp_path,
        halo={"left": 1, "right": 6},
        keepout={"left": 3, "top": 2},
        orientation="R90",
    )
    assert _macro_blockage_regions(macros) == [(7.0, 20.0, 19.0, 27.0)]
    region = " ".join(str(value) for value in _macro_blockage_regions(macros)[0])
    assert _macro_blockage_lines(macros) == [f"create_blockage -region {{{region}}}"]
    assert _macro_blockage_regions(_macros(tmp_path)) == []


#: The blockage under test, in um.
_BLOCKAGE = (10.0, 20.0, 30.0, 40.0)
_TAP = "sky130_fd_sc_hd__tapvpwrvgnd_1"
_ENDCAP = "acme_fd_sc_hd__endcap"
#: ``(master, width, height)`` as a merged cell LEF declares them.
_TAP_SIZE = (_TAP, "0.46", "2.72")
_ENDCAP_SIZE = (_ENDCAP, "1.84", "2.72")


def _plc(name: str, master: str, x_dbu: int, y_dbu: int) -> str:
    """One placed component record, as OpenROAD's DEF writer spells it."""
    return f"- {name} {master} + SOURCE DIST + FIXED ( {x_dbu} {y_dbu} ) FS ;"


# Component records against `_BLOCKAGE` at 1000 DEF units per um. A tap cell
# is 460 x 2720 units, an end cap 1840 x 2720.
_TAP_RECORDS = [
    _plc("t_inside", _TAP, 15000, 30000),  # 15000..15460 x 30000..32720: inside
    _plc("t_straddle", _TAP, 9800, 30000),  # 9800..10260: crosses the left edge
    _plc("t_abut_left", _TAP, 9540, 30000),  # 9540..10000: shares the left edge
    _plc("t_abut_top", _TAP, 15000, 40000),  # 40000..42720: shares the top edge
    _plc("t_outside", _TAP, 60000, 60000),
    f"- t_unplaced {_TAP} + SOURCE NETLIST ;",
]
_ENDCAP_RECORDS = [
    _plc("e_inside", _ENDCAP, 20000, 25000),  # 20000..21840 x 25000..27220
    _plc("e_outside", _ENDCAP, 50000, 50000),
]
_RECORDS = [
    *_TAP_RECORDS,
    _plc("u0", "acme_fd_sc_hd__nand2_1", 20000, 30000),
    *_ENDCAP_RECORDS,
]


def _cell_lef(tmp_path: Path, *macros: tuple[str, str, str]) -> str:
    """A merged cell LEF with one ``MACRO`` per ``(name, width, height)``;
    an empty ``width`` omits the ``SIZE`` statement."""
    path = tmp_path / "lib.lef"
    path.write_text(
        "VERSION 5.8 ;\nUNITS\n  DATABASE MICRONS 1000 ;\nEND UNITS\n"
        + "".join(
            f"MACRO {name}\n  CLASS CORE ;\n  ORIGIN 0.000 0.000 ;\n"
            + (f"  SIZE {width} BY {height} ;\n" if width else "")
            + f"END {name}\n"
            for name, width, height in macros
        )
        + "END LIBRARY\n",
        encoding="utf-8",
    )
    return str(path)


def _def_text(
    records: list[str], *, declared: int | None = None, units: int | None = 1000
) -> str:
    """A DEF whose ``COMPONENTS`` section holds exactly ``records``, over a
    complete power grid so nothing but the blockage counts has to warn.
    ``declared`` overrides the header's record count and ``units`` the
    database units per um, for the shapes the audit must refuse to grade."""
    header = len(records) if declared is None else declared
    return (
        "VERSION 5.8 ;\nDESIGN tiny ;\n"
        + ("" if units is None else f"UNITS DISTANCE MICRONS {units} ;\n")
        + f"COMPONENTS {header} ;\n"
        + "".join(f"    {record}\n" for record in records)
        + "END COMPONENTS\n"
        + _SPECIALNETS
        + "END DESIGN\n"
    )


#: The same two-net grid `test_place_and_route.py` grades `complete`.
_SPECIALNETS = """SPECIALNETS 2 ;
- VPWR ( * VPWR )
  + ROUTED met1 10 + SHAPE FOLLOWPIN ( 0 0 ) ( 10 0 ) via_M1M4_PDN
    NEW met4 10 + SHAPE STRIPE ( 0 0 ) ( 0 100 ) via_M1M4_PDN
  + USE POWER
  ;
- VGND + USE GROUND
  + ROUTED met1 10 + SHAPE FOLLOWPIN ( 0 20 ) ( 10 20 ) via_M1M4_PDN
    NEW met4 10 + SHAPE STRIPE ( 0 20 ) ( 0 120 ) via_M1M4_PDN
  ;
END SPECIALNETS
"""


def _counts(
    text: str, lef: str | None, *, blockages=(_BLOCKAGE,), tap=_TAP, endcap=_ENDCAP
):
    return blockage_audit.in_blockage_counts(
        text,
        blockages=blockages,
        cell_lef=lef,
        tapcell_master=tap,
        endcap_master=endcap,
    )


def test_in_blockage_counts_inside_and_straddling_cells(tmp_path):
    """Inside counts, a cell crossing an edge counts, a logic cell under the
    same blockage is not the audit's subject, and an unplaced instance has
    no footprint to overlap anything."""
    assert _counts(
        _def_text(_RECORDS), _cell_lef(tmp_path, _TAP_SIZE, _ENDCAP_SIZE)
    ) == {
        "tapcells_in_blockage": 2,
        "endcaps_in_blockage": 1,
    }


@pytest.mark.parametrize("record", _TAP_RECORDS[2:4], ids=["left edge", "top edge"])
def test_in_blockage_does_not_count_a_cell_that_only_abuts(tmp_path, record):
    """A cell that shares an edge with the blockage has a zero-area
    intersection."""
    assert _counts(_def_text([record]), _cell_lef(tmp_path, _TAP_SIZE)) == {
        "tapcells_in_blockage": 0,
        "endcaps_in_blockage": 0,
    }


def test_in_blockage_abutment_is_decided_in_database_units(tmp_path):
    """`0.1 + 0.2` is `0.30000000000000004` in binary floating point, so in
    microns a cell abutting a blockage edge at 0.3 um would overlap it by
    4e-17 um. Every edge is snapped to the DEF's own unit before the
    comparison, so this cell is outside."""
    lef = _cell_lef(tmp_path, (_TAP, "0.2", "2.72"))
    counts = _counts(
        _def_text([_plc("t_abut", _TAP, 100, 25000)]),
        lef,
        blockages=[(0.3, 20.0, 30.0, 40.0)],
    )
    assert counts["tapcells_in_blockage"] == 0


def test_in_blockage_counts_a_cell_in_any_blockage(tmp_path):
    lef = _cell_lef(tmp_path, _TAP_SIZE)
    second = (60.0, 55.0, 70.0, 65.0)
    counts = _counts(_def_text(_TAP_RECORDS), lef, blockages=[_BLOCKAGE, second])
    assert counts["tapcells_in_blockage"] == 3  # t_outside at 60..60.46 x 60..62.72


def test_in_blockage_follows_the_def_units(tmp_path):
    """The same geometry written at 2000 units per um counts the same
    against the same blockage in um."""
    doubled = [_plc("t_inside", _TAP, 30000, 60000)]
    counts = _counts(_def_text(doubled, units=2000), _cell_lef(tmp_path, _TAP_SIZE))
    assert counts["tapcells_in_blockage"] == 1


@pytest.mark.parametrize("shape", ["no_units", "miscounted"])
def test_in_blockage_is_null_when_the_def_cannot_be_measured(tmp_path, shape):
    """A DEF without `UNITS` cannot place a cell in microns, and a
    `COMPONENTS` section whose header disagrees with its records may have
    lost the very instances being counted: both are `null`, never `0`."""
    text = (
        _def_text(_RECORDS, units=None)
        if shape == "no_units"
        else _def_text(_RECORDS, declared=99)
    )
    assert _counts(text, _cell_lef(tmp_path, _TAP_SIZE, _ENDCAP_SIZE)) == {
        "tapcells_in_blockage": None,
        "endcaps_in_blockage": None,
    }


def test_in_blockage_is_null_without_a_lef_size_for_the_master(tmp_path):
    """A master the cell LEF does not declare, or declares without a
    `SIZE`, has no footprint to test: that count is `null`, while a master
    the LEF does size is still measured."""
    expected = {"tapcells_in_blockage": None, "endcaps_in_blockage": 1}
    undeclared = _cell_lef(tmp_path, _ENDCAP_SIZE)
    assert _counts(_def_text(_RECORDS), undeclared) == expected
    unsized = _cell_lef(tmp_path, (_TAP, "", "2.72"), _ENDCAP_SIZE)
    assert _counts(_def_text(_RECORDS), unsized) == expected


@pytest.mark.parametrize("lef", [None, "missing"])
def test_in_blockage_is_null_when_the_lef_cannot_be_read(tmp_path, lef):
    path = None if lef is None else str(tmp_path / "gone.lef")
    assert _counts(_def_text(_RECORDS), path) == {
        "tapcells_in_blockage": None,
        "endcaps_in_blockage": None,
    }


def test_in_blockage_is_zero_with_nothing_to_count(tmp_path):
    """No blockage is a measured zero -- nothing for a cell to overlap, and
    no LEF is read to say so. So is a library with no master of that kind,
    matching `tapcells`/`endcaps`, which are `0` for it as well."""
    zero = {"tapcells_in_blockage": 0, "endcaps_in_blockage": 0}
    assert _counts(_def_text(_RECORDS), None, blockages=()) == zero
    lef = _cell_lef(tmp_path, _TAP_SIZE, _ENDCAP_SIZE)
    assert _counts(_def_text(_RECORDS), lef, tap=None, endcap=None) == zero
    assert _counts(_def_text(_RECORDS), lef, tap=None) == {
        "tapcells_in_blockage": 0,
        "endcaps_in_blockage": 1,
    }


def _audit(def_path: str | None, lef: str | None, **extra) -> dict:
    return power_audit.audit_power_delivery(
        def_path=def_path,
        unavailable_reason=(
            None if def_path else "no DEF is written at the 'floorplan' stage"
        ),
        tapcell_master=_TAP,
        endcap_master=_ENDCAP,
        filler_masters=(),
        power_net="VPWR",
        ground_net="VGND",
        expect_fillers=False,
        **extra,
    )


def _klayout_origins(def_path: str, lef: str, master: str) -> list[tuple[int, int]]:
    """Where KLayout's own DEF reader places ``master``, in units of 1 nm."""
    options = kdb.LoadLayoutOptions()
    options.lefdef_config.lef_files = [lef]
    options.lefdef_config.read_lef_with_def = False  # `lef` sits beside the DEF
    layout = kdb.Layout()
    layout.read(def_path, options)
    return [
        (inst.trans.disp.x, inst.trans.disp.y)
        for inst in layout.top_cell().each_inst()
        if inst.cell.name == master
    ]


def test_power_audit_carries_the_blockage_counts(tmp_path):
    """`power.placed` gains the two counts and nothing else moves: the
    sibling instance counts and the `status`/`missing` grading are the same
    with and without a blockage."""
    lef = _cell_lef(tmp_path, _TAP_SIZE, _ENDCAP_SIZE)
    def_path = tmp_path / "tiny.place.def"
    def_path.write_text(_def_text(_RECORDS), encoding="utf-8")
    blocked = _audit(str(def_path), lef, blockages=[_BLOCKAGE], cell_lef=lef)
    assert blocked["tapcells_in_blockage"] == 2
    assert blocked["endcaps_in_blockage"] == 1
    plain = _audit(str(def_path), lef)
    assert plain["tapcells_in_blockage"] == 0
    assert plain["endcaps_in_blockage"] == 0
    # The block carries the same keys with and without a blockage.
    assert set(blocked) == set(plain)
    graded = ("evidence", "status", "missing", "components", "tapcells", "endcaps")
    assert {key: blocked[key] for key in graded} == {key: plain[key] for key in graded}
    assert blocked["status"] == plain["status"] == "complete"
    assert plain["missing"] == []


def test_blockage_counts_are_measured_on_the_section_the_power_audit_counts(
    tmp_path,
):
    """The shared reader keeps a wrapped `WEIGHT` property inside the
    component record, so both audits see the records that follow it."""
    lef = _cell_lef(tmp_path, _TAP_SIZE, _ENDCAP_SIZE)
    wrapped = "- u0 acme_fd_sc_hd__nand2_1 + PLACED ( 20000 30000 ) N +\nWEIGHT\n3 ;"
    def_path = tmp_path / "tiny.place.def"
    def_path.write_text(_def_text([wrapped, *_RECORDS]), encoding="utf-8")

    placed = _audit(str(def_path), lef, blockages=[_BLOCKAGE], cell_lef=lef)

    assert placed["evidence"] == "def"
    assert placed["components"] == len(_RECORDS) + 1
    assert (placed["tapcells"], placed["tapcells_in_blockage"]) == (6, 2)
    assert (placed["endcaps"], placed["endcaps_in_blockage"]) == (2, 1)


@pytest.mark.parametrize(
    "properties",
    [
        'rev "a;b"',
        r"rev x\;",
        'rev "a ; + FIXED ( 0 0 ) N"',
        r"rev x\; END NETS",  # END and NETS are names within a statement
    ],
)
def test_placement_after_a_property_with_a_semicolon_is_measured(tmp_path, properties):
    lef = _cell_lef(tmp_path, _TAP_SIZE, _ENDCAP_SIZE)
    records = [
        f"- in {_TAP} + PROPERTY {properties} "
        "+ PLACED ( 15000 30000 ) N +\nWEIGHT\n3 ;",
        _plc("e", _ENDCAP, 50000, 50000),
    ]
    def_path = tmp_path / "tiny.place.def"
    def_path.write_text(_def_text(records), encoding="utf-8")

    placed = _audit(str(def_path), lef, blockages=[_BLOCKAGE], cell_lef=lef)

    assert (placed["tapcells"], placed["tapcells_in_blockage"]) == (1, 1)
    assert placed["endcaps_in_blockage"] == 0
    assert blockage_audit.blockage_overlap_warning(placed)


@pytest.mark.parametrize(
    ("value", "inside"),
    [
        ('"x"+ PLACED', 1),  # a closing quote ends its token ...
        ("'x'+ PLACED", 1),
        ('"a;b"+ PLACED', 1),
        ('x"+ PLACED', 0),  # ... and a quote inside a bare name does not
        ('x"+ PLACED ( 0 0 ) N + PLACED', 1),
    ],
)
def test_placement_right_after_a_property_value_reads_as_klayout_does(
    tmp_path, value, inside
):
    """Missing a `+` that touches a closing quote reports a false zero for an
    overlapping tap. KLayout places the same instance, or leaves it out."""
    lef = _cell_lef(tmp_path, _TAP_SIZE, _ENDCAP_SIZE)
    record = f"- t {_TAP} + PROPERTY rev {value} ( 15000 30000 ) N ;"
    definitions = (
        "PROPERTYDEFINITIONS\nCOMPONENT rev STRING ;\nEND PROPERTYDEFINITIONS\n"
    )
    text = _def_text([record]).replace("COMPONENTS 1", definitions + "COMPONENTS 1")
    def_path = tmp_path / "tiny.place.def"
    def_path.write_text(text, encoding="utf-8")

    placed = _audit(str(def_path), lef, blockages=[_BLOCKAGE], cell_lef=lef)

    assert (placed["tapcells"], placed["tapcells_in_blockage"]) == (1, inside)
    assert bool(blockage_audit.blockage_overlap_warning(placed)) is bool(inside)
    assert _klayout_origins(str(def_path), lef, _TAP) == [(15000, 30000)] * inside


@pytest.mark.parametrize(
    "broken", ["split_dash", "split_master", "split_pins", "unterminated_before_nets"]
)
def test_ambiguous_components_leave_blockage_counts_unavailable(tmp_path, broken):
    """Skipping the only inside tap or borrowing a pin or net as a component
    would satisfy the wrong count and report a false zero for overlap."""
    lef = _cell_lef(tmp_path, _TAP_SIZE, _ENDCAP_SIZE)
    outside = [_plc("t", _TAP, 60000, 60000), _plc("e", _ENDCAP, 50000, 50000)]
    if broken == "unterminated_before_nets":
        text = _def_text(outside, declared=3).replace(
            " ;\nEND COMPONENTS", "\nNETS\n1 ;\n- sig ( t A ) ;\nEND NETS"
        )
    elif broken == "split_pins":
        text = _def_text(outside, declared=3).replace(
            "END COMPONENTS",
            "PINS\n1 ;\n- gpio + NET p + PLACED ( 15000 30000 ) N ;\nEND PINS",
        )
    else:
        inside = _plc("t_inside", _TAP, 15000, 30000)
        split_at = "-" if broken == "split_dash" else "t_inside"
        split = inside.replace(split_at + " ", split_at + "\n")
        text = _def_text([*outside, split], declared=2)
    def_path = tmp_path / "tiny.place.def"
    def_path.write_text(text, encoding="utf-8")

    placed = _audit(str(def_path), lef, blockages=[_BLOCKAGE], cell_lef=lef)

    assert placed["evidence"] == "unavailable"
    assert placed["components"] is None
    assert placed["tapcells"] is placed["endcaps"] is None
    assert placed["tapcells_in_blockage"] is placed["endcaps_in_blockage"] is None
    assert _counts(text, lef) == blockage_audit.IN_BLOCKAGE_UNMEASURED


def test_power_audit_blockage_counts_are_null_on_unavailable_evidence(tmp_path):
    """No DEF at this stage, and a DEF whose own grid cannot be measured
    although its `COMPONENTS` parsed, both leave the counts `null`."""
    absent = _audit(None, None, blockages=[_BLOCKAGE])
    assert absent["evidence"] == "unavailable"
    assert absent["tapcells_in_blockage"] is None
    assert absent["endcaps_in_blockage"] is None
    text = _def_text(_RECORDS)
    truncated = tmp_path / "truncated.def"
    truncated.write_text(
        text[: text.rindex("+ SHAPE STRIPE")] + "+ SHAPE STRIPE\n", encoding="utf-8"
    )
    lef = _cell_lef(tmp_path, _TAP_SIZE)
    broken = _audit(str(truncated), lef, blockages=[_BLOCKAGE], cell_lef=lef)
    assert broken["evidence"] == "unavailable"
    assert broken["tapcells_in_blockage"] is None
    assert broken["endcaps_in_blockage"] is None


def _placed(tapcells_in_blockage, endcaps_in_blockage) -> dict:
    return {
        "evidence": "def",
        "def_path": "/host/elsewhere/out/tiny.place.def",
        "status": "complete",
        "tapcells_in_blockage": tapcells_in_blockage,
        "endcaps_in_blockage": endcaps_in_blockage,
    }


def test_blockage_warning_names_the_counts_and_the_control():
    (entry,) = blockage_audit.blockage_overlap_warning(_placed(14, 0))
    assert "14 tapcell(s) and 0 endcap(s)" in entry
    assert "'tiny.place.def'" in entry  # the file name, never its host path
    assert "/host/elsewhere" not in entry
    assert "tapcells_in_blockage" in entry
    assert "endcaps_in_blockage" in entry
    assert "row_cut_halo" in entry
    (entry,) = blockage_audit.blockage_overlap_warning(_placed(14, None))
    assert "14 tapcell(s) and unknown endcap(s)" in entry


@pytest.mark.parametrize("counts", [(0, 0), (None, None), (None, 0)])
def test_blockage_warning_is_absent_without_a_nonzero_count(counts):
    assert blockage_audit.blockage_overlap_warning(_placed(*counts)) == []


@pytest.mark.parametrize("tapcells", [0, 14])
def test_blockage_warning_rides_the_response_warnings(tapcells):
    placed = _placed(tapcells, 0)
    power = {"placed": placed, "pdn": True, "row_rail": {"emitted": False}}
    stages = [
        {"unconnected_supplies": {"count": 1, "sample": ["blk/VPWR"], "reason": None}}
    ]

    supply_warning, *blockage_warnings = pnr_warnings._response_warnings(
        power, stages=stages
    )

    assert "blk/VPWR" in supply_warning
    assert "power.unconnected_supplies" in supply_warning
    assert blockage_warnings == blockage_audit.blockage_overlap_warning(placed)
