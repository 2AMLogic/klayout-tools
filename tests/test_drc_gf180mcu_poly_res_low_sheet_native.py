"""The native tier of `test_drc_gf180mcu_poly_res_low_sheet.py`: the runsets'
own `pres.rb` and `lres.rb` (issue #11191) on the same cases, through a real
`klayout` binary, reporting the ids each case names. Skipped without a
gf180mcuD install and a standalone `klayout` >= 0.30.9, like the repo's other
real-binary tiers (CI downloads no PDK).
"""

from __future__ import annotations

import pytest

# `native` is that module's fixture: an imported fixture is registered
# under its import name, so it is re-exported under its own.
from test_drc_gf180mcu_poly_res import native as native
from test_drc_gf180mcu_poly_res_low_sheet import (
    _BARE_BAR_ROWS,
    _CASES,
    _IMPLANT_OF,
    _bare_bar,
    _case_geometry,
    _spell,
    _write,
)

_DECK_VARS = {"threads": "2", "run_mode": "deep"}


@pytest.fixture(scope="module")
def native_deck(request):
    """The HRES module's ``native`` fixture under a name of this module's
    own: an imported fixture is registered under its import name."""
    return request.getfixturevalue("native")


def _native_counts(script, path):
    """``{runset id: count}`` over `pres.rb` and `lres.rb` together."""
    from klayout_tools.drc_klayout_engine import run_drc_klayout_engine

    counts = {}
    for deck in ("pres", "lres"):
        report = run_drc_klayout_engine(
            path,
            script["deck_file"],
            deck_vars={**script["deck_vars"], **_DECK_VARS, "decks": deck},
            min_klayout_version=script["min_klayout_version"],
            deck_name=f"gf180mcu-native-{deck}",
        )
        counts.update(report["rule_counts"])
    return counts


@pytest.mark.parametrize("chapter", [c for c, _ in _IMPLANT_OF.items()])
@pytest.mark.parametrize("name", _CASES)
def test_native_low_sheet_decks_agree(tmp_path, native_deck, name, chapter):
    _, _, expected = _CASES[name]
    geometry = _case_geometry(name, _IMPLANT_OF[chapter])

    counts = _native_counts(native_deck, _write(tmp_path / "cell.gds", geometry))

    assert set(counts) == _spell(expected, chapter)


@pytest.mark.parametrize("chapter", [c for c, _ in _IMPLANT_OF.items()])
@pytest.mark.parametrize("row", ["whole-bar", "heads-bare", "past-the-ends"])
def test_native_low_sheet_decks_agree_on_the_issue_table(
    tmp_path, native_deck, row, chapter
):
    boxes, _, expected = _BARE_BAR_ROWS[row]
    geometry = _bare_bar(_IMPLANT_OF[chapter], boxes)

    counts = _native_counts(native_deck, _write(tmp_path / "cell.gds", geometry))

    assert set(counts) == _spell(expected, chapter)
