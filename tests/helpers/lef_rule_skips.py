"""Shared assertion for the real-OpenROAD ``klt place-and-route`` runs
(issue #10982): a report's ``status`` follows the technology-LEF rules its own
``lef_rule_coverage`` lists as skipped. Used by ``test_place_and_route``'s
live integration tier and by the ``test_place_and_route_lef_warnings*``
suites, so the three cannot drift apart.
"""

from __future__ import annotations

#: OpenROAD ``26Q3-1510-g6cb3f2b704`` reports each cut layer's end-of-line
#: enclosure in the real gf180mcu tech LEF as ``[INFO ODB-0388] unsupported``,
#: so a gf180mcu run is ``ok_partial``. The sky130hd and sg13g2 tech LEFs
#: disclose none.
GF180MCU_SKIPPED_LEF_RULES = [
    (f"Via{index}", "LEF58_EOLENCLOSURE") for index in (1, 2, 3, 4)
]


def assert_lef_rule_skips(
    report: dict,
    expected: list[tuple[str, str]],
    *other_warnings: str,
    check_warnings: bool = True,
) -> None:
    """``status`` is ``ok_partial`` naming exactly ``expected`` ``(layer,
    property)`` pairs, else ``ok``. With ``check_warnings``, ``warnings``
    holds one entry announcing them plus exactly the ``other_warnings`` other
    checks are expected to raise, each named by its text before `` (``."""
    rules = report["lef_rule_coverage"]["skipped_rules"]
    assert [(rule["layer"], rule["property"]) for rule in rules] == expected
    assert report["status"] == ("ok_partial" if expected else "ok")
    if check_warnings:
        others = [w for w in report["warnings"] if "technology LEF rule" not in w]
        assert tuple(w.split(" (")[0] for w in others) == other_warnings
        assert len(report["warnings"]) - len(others) == (1 if expected else 0)
