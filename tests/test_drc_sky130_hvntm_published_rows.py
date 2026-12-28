"""Check the curated sky130 deck against the published W11 hvntm rows (#10997)."""

from helpers.sky130_native_aliases import IMPLEMENTED
from klayout_tools.decks.sky130 import UNMODELED_RULES

#: Every numbered row of the published W11 ``hvntm`` block
#: (``docs/rules/periphery/periphery.csv``, ``(hvntm.-)`` at skywater-pdk
#: ``9039be3779b9``, lines 1349-1358) as ``<block>.<row>``. ``X.1`` is a
#: drawing statement, not a rule, and the table has no row 8. Literal on
#: purpose (issue #10997): no open KLayout runset emits ``hvntm.6b``,
#: ``hvntm.7`` or ``hvntm.10``, so the native snapshot cannot see one
#: of them dropped from the disclosure.
PUBLISHED_HVNTM_ROWS: frozenset[str] = frozenset(
    {
        "hvntm.1",
        "hvntm.2",
        "hvntm.3",
        "hvntm.4",
        "hvntm.5",
        "hvntm.6a",
        "hvntm.6b",
        "hvntm.7",
        "hvntm.9",
        "hvntm.10",
    }
)


def test_published_hvntm_rows_are_disclosed_or_implemented_exactly():
    """The ``hvntm.<row>`` ids the deck implements or discloses equal the
    published W11 rows (issue #10997). Exact equality: a published row dropped
    from ``UNMODELED_RULES`` fails, and so does an id no published row carries.
    The deck's ongrid/angle rules cite the native ``hvntm_OFFGRID`` /
    ``hvntm_angle`` ids, so they do not count for any row."""
    covered = {
        row for row in IMPLEMENTED.union(UNMODELED_RULES) if row.startswith("hvntm.")
    }
    assert covered == PUBLISHED_HVNTM_ROWS, (
        f"published hvntm rows not implemented or disclosed: "
        f"{sorted(PUBLISHED_HVNTM_ROWS - covered)}; "
        f"hvntm ids with no published row: {sorted(covered - PUBLISHED_HVNTM_ROWS)}"
    )
