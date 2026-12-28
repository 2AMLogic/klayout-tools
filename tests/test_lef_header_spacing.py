"""``layers[].spacing_um`` in ``klayout_tools.lef_header`` (issue #10902):
the plain ``SPACING <v> ;`` statement, and, where a layer declares none, the
zero-width row of a ``SPACINGTABLE PARALLELRUNLENGTH`` table (issue #10970).
Split from ``tests/test_lef_header.py``, which sits at its file-size
ratchet ceiling; the full layer dict is covered there.
"""

from __future__ import annotations

from typing import Any

import pytest

from klayout_tools.lef_header import parse_lef_header


def _layer(statements: str, layer_type: str = "ROUTING") -> dict[str, Any]:
    text = f"LAYER met1\n  TYPE {layer_type} ;\n{statements}END met1\n"
    return parse_lef_header(text)["layers"][0]


def test_plain_spacing_is_parsed():
    assert _layer("  WIDTH 0.14 ;\n  SPACING 0.14 ;\n")["spacing_um"] == 0.14


def test_malformed_scalar_is_skipped_but_scientific_notation_is_valid():
    layer = _layer("  WIDTH . ; SPACING 1e+ ; WIDTH +.2 ; SPACING 2.5e-1 ;\n")
    assert (layer["width_um"], layer["spacing_um"]) == (0.2, 0.25)


def test_plain_layer_rules_after_a_quoted_multiline_property():
    layer = _layer(
        '  PROPERTY rule "prefix # ;\n  WIDTH 0.8 ; SPACING 0.9 ;\nEND met1\n" ; '
        "WIDTH 0.2 ; SPACING\n  0.25 ; # SPACING 0.4 ;\n"
    )
    assert (layer["width_um"], layer["spacing_um"]) == (0.2, 0.25)


def test_range_form_alone_is_not_read():
    """``SPACING <v> RANGE <lo> <hi> ;`` opens a width-dependent table; its
    first number is not read as the layer's spacing."""
    assert _layer("  SPACING 0.3 RANGE 0.07 0.3 ;\n")["spacing_um"] is None


def test_plain_statement_is_read_beside_a_range_statement():
    """The real sky130/gf180mcu shape: a plain rule and a ``RANGE`` table on
    one layer. The plain rule is the spacing."""
    text = "  WIDTH 0.14 ;\n  SPACING 0.3 RANGE 0.07 0.3 ;\n  SPACING 0.14 ;\n"
    assert _layer(text)["spacing_um"] == 0.14


def test_adjacent_cuts_and_by_variants_are_not_read():
    """Shapes from IHP sg13g2's tech LEF: a cut layer's ``ADJACENTCUTS``
    rule and a two-axis ``BY`` form. Neither states a plain spacing."""
    assert (
        _layer("  SPACING 0.29 ADJACENTCUTS 3 WITHIN 0.311 ;\n", "CUT")["spacing_um"]
        is None
    )
    assert _layer("  SPACING 0.480 BY 0.480 ;\n")["spacing_um"] is None


def test_tab_separated_plain_spacing_is_parsed():
    """``SPACING<TAB>0.22 ;`` -- sg13g2's own ``Via1`` spelling, followed
    by its ``ADJACENTCUTS`` rule."""
    text = "  SPACING\t0.22 ;\n  SPACING 0.29 ADJACENTCUTS 3 WITHIN 0.311 ;\n"
    assert _layer(text, "CUT")["spacing_um"] == 0.22


@pytest.mark.parametrize(
    "table",
    [
        "  ACCURRENTDENSITY RMS FREQUENCY 100 ; WIDTH 0.05 ; TABLEENTRIES 1.0 ;\n",
        "  ACCURRENTDENSITY PEAK\n    FREQUENCY 1 100 ;\n    CUTAREA 0.04 ;\n"
        "    TABLEENTRIES 1.0 0.9 ;\n",
        "  DCCURRENTDENSITY AVERAGE\n    WIDTH 0.05 ;\n    TABLEENTRIES 1.0 ;\n",
        # LEF keywords ignore case, in a table as anywhere else (issue #11123).
        "  accurrentdensity rms frequency 100 ; width 0.05 ; tableentries 1.0 ;\n",
    ],
)
def test_current_density_table_axes_are_not_layer_rules(table):
    rules = "  WIDTH 0.2 ;\n  SPACING 0.25 ;\n"
    for statements in (table + rules, rules + table):
        layer = _layer(statements)
        assert (layer["width_um"], layer["spacing_um"]) == (0.2, 0.25)


def test_scalar_current_density_is_kept_beside_a_table():
    layer = _layer(
        "  DCCURRENTDENSITY AVERAGE 2.8 ;\n"
        "  ACCURRENTDENSITY RMS FREQUENCY 100 ; WIDTH 0.05 ; TABLEENTRIES 1.0 ;\n"
        "  WIDTH 0.2 ;\n"
    )
    assert (layer["width_um"], layer["dc_current_density"]) == (0.2, 2.8)


#: sky130's ``met1`` rule (``sky130_fd_sc_hd__nom.tlef``): a plain ``WIDTH``,
#: the plain ``SPACING`` commented out -- here with another value, to tell
#: it from the table's -- and a ``SPACINGTABLE``.
_SKY130_MET1 = (
    "  WIDTH 0.14 ;\n  # SPACING 0.99 ;\n"
    "  SPACINGTABLE\n    PARALLELRUNLENGTH 0\n    WIDTH 0 0.14\n"
    "    WIDTH 3 0.28 ;\n"
)
#: IHP sg13g2's ``Metal1`` rule (``sg13g2_tech.lef``): three run-length
#: columns, a tab-separated width and further rows up to the semicolon.
_SG13G2_METAL1 = (
    "  WIDTH\t\t0.16 ;\n  SPACINGTABLE\n"
    "  PARALLELRUNLENGTH 0.00    1.00    10.00\n"
    "  WIDTH 0.00        0.18    0.18    0.18\n"
    "  WIDTH 0.30        0.18    0.22    0.22\n"
    "  WIDTH 10.0        0.18    0.22    0.60 ;\n"
)


@pytest.mark.parametrize(
    ("statements", "expected"),
    [
        (_SKY130_MET1, 0.14),
        (_SG13G2_METAL1, 0.18),
        # Keywords in any case; a zero and a spacing however LEF spells them.
        ("  spacingtable parallelrunlength 0 width .0 1.4e-1 ;\n", 0.14),
        # An INFLUENCE part after the rows does not hide them.
        (
            "  SPACINGTABLE\n    PARALLELRUNLENGTH 0\n    WIDTH 0 0.14\n"
            "    INFLUENCE WIDTH 0.4 WITHIN 1.0 SPACING 0.5 ;\n",
            0.14,
        ),
        # A plain statement is still the first choice.
        ("  SPACING 0.3 ;\n" + _SKY130_MET1, 0.3),
    ],
)
def test_zero_width_table_row_is_read_without_a_plain_statement(statements, expected):
    assert _layer(statements)["spacing_um"] == expected


@pytest.mark.parametrize(
    "statements",
    [
        "  SPACINGTABLE\n    INFLUENCE WIDTH 0.4 WITHIN 1.0 SPACING 0.5 ;\n",
        "  SPACINGTABLE TWOWIDTHS WIDTH 0.2 RUNLENGTH1 0 WIDTH 0.2 RUNLENGTH2 0"
        " SPACING 0.1 ;\n",
        # Only the first row is read, and only at width zero: a row of
        # nonzero width is not the narrowest wire's rule.
        "  SPACINGTABLE PARALLELRUNLENGTH 0 WIDTH 0.1 0.2 ;\n",
        "  SPACINGTABLE PARALLELRUNLENGTH 0 WIDTH 0.1 0.2 WIDTH 0 0.14 ;\n",
    ],
)
def test_other_table_forms_alone_are_not_read(statements):
    assert _layer(statements)["spacing_um"] is None
