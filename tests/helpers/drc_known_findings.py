"""Known `klt gen` findings against the gf180mcu curated deck (issues #3001,
#9059).

Issue #3001 transcribed the PDK runset's `OFFGRID` group into the gf180mcu
deck, so `klt drc --deck gf180mcu` flags user-supplied off-grid dimensions the
previous, less complete deck read as `clean`.

Issue #9059 transcribed `SB.13` (`sab.area.1`, minimum SAB area 2um^2), which
`res_array`'s gf180mcu output violates at its defaults: each unit's SAB is
`length_um` by `width_um + 2 * 0.22`, 1.72um^2 at `length_um=2.0` and
`width_um=0.42` (tracked in #9085). Tests that asserted a plain
`status == "clean"` on that cell call `assert_gen_drc_clean`, and a tripwire
test in `tests/test_gen_res_array_gf180mcu_sab_area.py` fails when the finding
disappears so the allowance is deleted together with the fix.
"""

from __future__ import annotations

from typing import Any

from klayout_tools.decks import get_deck

#: Every `<layer>.ongrid.1` rule id in the gf180mcu deck.
GF180MCU_OFFGRID_RULES: frozenset[str] = frozenset(
    rule.id for rule in get_deck("gf180mcu") if rule.check == "ongrid"
)

#: The salicide-block finding the default gf180mcu `res_array` draws today:
#: `SB.13` on every unit (#9085).
GF180MCU_RES_ARRAY_SB_RULES: frozenset[str] = frozenset({"sab.area.1"})


def assert_gen_drc_clean(report: dict[str, Any], deck: str, generator: str) -> None:
    """`status == "clean"` on `generator`'s output, minus the known findings
    its `(deck, generator)` carries: every violation must then be one of those
    rule ids, and the failure message lists the unexpected ones."""
    allowed = (
        GF180MCU_RES_ARRAY_SB_RULES
        if (deck, generator) == ("gf180mcu", "res_array")
        else ()
    )
    if not allowed:
        assert report["status"] == "clean", report["violations"]
        return
    unexpected = [v for v in report["violations"] if v["rule"] not in allowed]
    assert not unexpected, unexpected
