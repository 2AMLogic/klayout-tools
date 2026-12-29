"""Every native gf180mcu DRC rule id is transcribed, aliased or disclosed (#10165).

``coverage.unmodeled_rules`` is the deck's disclosure of what a ``clean``
verdict does not cover. The PDK's own runset reported ``DF.9``, ``DF.18``,
``PP.9`` and the density ids on generated cells that read ``clean`` here,
while none of them was listed. This test diffs the native rule-id set (a
checked-in snapshot of ``rule_decks/*.rb``, so it runs without an installed
PDK) against the ids the curated deck cites in rule ``provenance``, the ids
:mod:`helpers.gf180mcu_native_aliases` credits, and ``UNMODELED_RULES``. An
id in none of the three fails here, so a new native id or a removed
disclosure cannot pass silently. The per-file tables of the new ids are held
to the snapshot too: every id spelled as its ``rule_decks/<file>.rb`` emits
it, under that file.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from helpers.gf180mcu_native_aliases import NATIVE_ALIASES
from klayout_tools.decks import get_unmodeled_rules
from klayout_tools.decks import gf180mcu as deck_mod
from klayout_tools.decks.gf180mcu_unmodeled import UNMODELED_NATIVE_RULES
from klayout_tools.decks.gf180mcu_unmodeled_beol import UNMODELED_BEOL_RULES
from klayout_tools.decks.gf180mcu_unmodeled_feol import UNMODELED_FEOL_RULES

FIXTURES = Path(__file__).parent / "fixtures"
SNAPSHOT = FIXTURES / "gf180mcu_native_rule_ids.txt"
_GENERATOR = Path(__file__).resolve().parents[1] / "scripts/gf180mcu_native_rule_ids.py"
#: How the snapshot is regenerated from an installed runset.
REGENERATE = (
    "python scripts/gf180mcu_native_rule_ids.py"
    " > tests/fixtures/gf180mcu_native_rule_ids.txt"
)


def _entries(text: str) -> dict[str, str]:
    """``{native rule id: rule_decks/<file>.rb}`` from a snapshot body, the
    checked-in one or a rendering of an installed runset."""
    entries = {}
    for line in text.splitlines():
        if line.strip() and not line.startswith("#"):
            rule_id, file = line.split("\t")
            entries[rule_id] = file
    return entries


def _snapshot() -> dict[str, str]:
    """``{native rule id: rule_decks/<file>.rb}`` from the snapshot body."""
    return _entries(SNAPSHOT.read_text())


NATIVE = _snapshot()
_DECK_BY_ID = {rule.id: rule for rule in deck_mod.DECK}
IMPLEMENTED = {r.provenance.rule_id for r in deck_mod.DECK if r.provenance is not None}
IMPLEMENTED |= {n for n, deck_id in NATIVE_ALIASES.items() if deck_id in _DECK_BY_ID}
UNMODELED = set(deck_mod.UNMODELED_RULES)


def test_snapshot_header_records_pdk_version_and_command():
    header = "\n".join(
        ln for ln in SNAPSHOT.read_text().splitlines() if ln.startswith("#")
    )
    assert "open_pdks f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7" in header
    assert "scripts/gf180mcu_native_rule_ids.py" in header


def test_snapshot_expands_the_interpolated_families():
    """The runset builds some ids by interpolation; the fixture carries every
    id the fixed 5LM stack emits, each via level with its own rule set."""
    assert {f"M{n}.{r}" for n in range(1, 6) for r in ("1", "2a", "2b", "3")} <= set(
        NATIVE
    )
    assert "V1.3a" in NATIVE and {f"V{n}.3b" for n in range(2, 5)} <= set(NATIVE)
    assert not {"V1.3b", "V2.3a", "V5.1"} & set(NATIVE)
    assert {f"MSLOT{n}.1" for n in range(1, 6)} <= set(NATIVE)
    assert {f"DM{n}.8" for n in range(1, 6)} <= set(NATIVE)
    assert not {"MSLOT6.1", "DM6.8"} & set(NATIVE)
    assert {"ANT.16_iii_ANT.15_V3_MIMA", "ANT.16_iii_ANT.15_V3_MIMB"} <= set(NATIVE)
    assert sum(1 for rule_id in NATIVE if rule_id.endswith("_ACUTE")) == 99
    assert sum(1 for rule_id in NATIVE if rule_id.endswith("_OFFGRID")) == 99
    assert NATIVE["DBU"] == "geom.rb"


def test_native_aliases_resolve_to_deck_rules():
    missing = {n: d for n, d in NATIVE_ALIASES.items() if d not in _DECK_BY_ID}
    assert not missing, f"alias targets absent from the deck: {missing}"
    assert set(NATIVE_ALIASES) <= set(NATIVE)


def test_issue_reproductions_are_disclosed():
    """The ids the native runset reports on generated cells that read `clean`.
    The `PRES.*` ids it reported before issue #10168 are transcribed since
    #11191, so they are no longer disclosed but checked."""
    disclosed = {
        "DF.9",
        "DF.18",
        "PP.9",
        "DCF.1b",
        "PL.8",
        "DBU",
    }
    disclosed |= {f"M{n}.4" for n in range(1, 6)}
    assert disclosed <= UNMODELED
    assert not disclosed & IMPLEMENTED
    assert {
        f"{chapter}.{n}"
        for chapter in ("PRES", "LRES")
        for n in "1 2 3 4 5 6 7 9a 9b".split()
    } <= IMPLEMENTED


def test_approximated_siblings_of_aliased_ids_stay_listed():
    """An alias credits only a rule the deck checks on the same drawn layer at
    the same threshold. ``DF.4d_LV`` checks NCOMP, which
    ``nwell.enclosing.comp.1`` approximates with all of COMP, and the array
    and different-potential companions of the aliased metal, via and Nwell
    rules carry a threshold or context the deck lacks."""
    for rule_id in (
        "DF.4d_LV",
        "DF.4d_MV",
        "V1.2b",
        "V2.2b",
        "NW.2b_LV",
        "NW.2a_MV",
        "PL.1_MV",
    ):
        assert rule_id in UNMODELED, rule_id
        assert rule_id not in IMPLEMENTED, rule_id


def test_no_native_rule_is_silently_uncovered():
    missing = sorted(set(NATIVE) - IMPLEMENTED - UNMODELED)
    assert not missing, (
        f"native gf180mcu ids neither transcribed nor in UNMODELED_RULES: {missing}"
    )


def test_added_ids_are_spelled_as_emitted_and_grouped_by_runset_file():
    """Each per-file table holds only ids the snapshot attributes to that
    ``rule_decks/<file>.rb``, and none the deck already credits."""
    tables = (UNMODELED_BEOL_RULES, UNMODELED_FEOL_RULES)
    for by_file in tables:
        for file, ids in by_file.items():
            misplaced = {rule_id for rule_id in ids if NATIVE.get(rule_id) != file}
            assert not misplaced, f"{file}: not defined there: {sorted(misplaced)}"
    added = set(UNMODELED_NATIVE_RULES)
    assert added == {
        rule_id for by_file in tables for ids in by_file.values() for rule_id in ids
    }
    assert added <= UNMODELED
    assert not added & IMPLEMENTED


def test_unmodeled_list_is_sorted_and_unique():
    assert list(deck_mod.UNMODELED_RULES) == sorted(set(deck_mod.UNMODELED_RULES))
    assert get_unmodeled_rules("gf180mcu") == list(deck_mod.UNMODELED_RULES)


def _load_generator():
    spec = importlib.util.spec_from_file_location(
        "_gf180mcu_native_rule_ids", _GENERATOR
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_generator_refuses_a_template_it_cannot_expand(tmp_path):
    """A new interpolation in a pin bump must fail the regeneration, not
    drop the id."""
    (tmp_path / "new.rb").write_text('l.output("X#{idx}.9", "...")\n')
    with pytest.raises(SystemExit, match="template 'X#\\{idx\\}\\.9'"):
        _load_generator().native_rule_ids(tmp_path)


def test_generator_reports_a_missing_runset(capsys):
    assert _load_generator().main(["--runset", "/nonexistent/rule_decks"]) == 2
    assert "runset directory not found" in capsys.readouterr().err


def _assert_matches_snapshot(rendered: str, snapshot: str) -> None:
    """The rule ids first, each one named. The cross-check job runs this
    module under ``-v``, where pytest truncates the diff of two long texts
    to their shared header, so the byte comparison alone cannot say which
    ids a pin bump added or removed (issue #10318). It stays for what leaves
    the ids unchanged: the header or the line layout."""
    installed, checked_in = _entries(rendered), _entries(snapshot)
    added = sorted(installed.keys() - checked_in.keys())
    removed = sorted(checked_in.keys() - installed.keys())
    moved = sorted(
        f"{rule_id}: {checked_in[rule_id]} -> {installed[rule_id]}"
        for rule_id in installed.keys() & checked_in.keys()
        if installed[rule_id] != checked_in[rule_id]
    )
    assert not (added or removed or moved), (
        f"{SNAPSHOT.name} is stale against the installed runset; regenerate it"
        f" with `{REGENERATE}`. added {added}, removed {removed}, moved {moved}"
    )
    assert rendered == snapshot, (
        f"{SNAPSHOT.name} differs from the installed runset in its header or"
        f" line layout; regenerate it with `{REGENERATE}`"
    )


def _check_runset(runset: Path) -> None:
    """Regenerate from ``runset`` and hold it to the checked-in snapshot;
    skips when there is no runset to read."""
    generator = _load_generator()
    if not runset.is_dir():
        pytest.skip(f"no gf180mcuD runset installed at {runset}")
    _assert_matches_snapshot(
        generator.render(generator.native_rule_ids(runset)), SNAPSHOT.read_text()
    )
    assert generator.main(["--runset", str(runset), "--check"]) == 0


def test_installed_runset_matches_the_snapshot():
    """With the pinned PDK installed, regenerating from it reproduces the
    fixture byte for byte."""
    _check_runset(_load_generator().DEFAULT_RUNSET)


def test_installed_runset_drift_failure_names_every_changed_id(tmp_path):
    """Issue #10318. The cross-check job runs this module under ``-v``,
    where pytest truncates the diff of the two long texts to their shared
    header, so a pin bump that adds, removes, renames or moves an id has to
    fail naming each one. The runset is rebuilt from the snapshot with one
    id added, one removed, one renamed and one moved to another file, so
    those edits are the whole drift and no PDK is needed."""
    ids = {
        **NATIVE,
        "DF.1cX": "comp.rb",
        "ZZ.98": "geom.rb",
        "DF.2a_LV": "density.rb",
    }
    del ids["DF.1c"], ids["DF.2b"]
    runset = tmp_path / "rule_decks"
    runset.mkdir()
    for file in set(ids.values()):
        (runset / file).write_text(
            "".join(
                f'.output("{rule_id}", 0.0)\n'
                for rule_id, where in ids.items()
                if where == file
            )
        )
    with pytest.raises(AssertionError) as excinfo:
        _check_runset(runset)
    message = str(excinfo.value)
    assert "added ['DF.1cX', 'ZZ.98']" in message
    assert "removed ['DF.1c', 'DF.2b']" in message
    assert "moved ['DF.2a_LV: comp.rb -> density.rb']" in message


def test_snapshot_mismatch_outside_the_rule_ids_still_fails():
    """The byte comparison stays, for a difference that leaves the ids
    unchanged."""
    snapshot = SNAPSHOT.read_text()
    with pytest.raises(AssertionError, match="header or line layout"):
        _assert_matches_snapshot(snapshot.replace("# Native", "# Nativex", 1), snapshot)
