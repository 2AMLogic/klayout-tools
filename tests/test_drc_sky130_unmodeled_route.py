"""Which PDK-native route checks which untranscribed sky130 rule (issue #11721).

The curated sky130 deck's `coverage.skipped` record for an unmodeled family
(`hvi`, `capm`, `cap2m`) used to send every reader to `klt drc --engine
klayout --pdk sky130A --deck-var feol=true`, which runs `sky130A_mr.drc` --
a deck that declares only 2 of the 30 `hvi` ids and 3 of the 10 `capm` ids.
The rest exist only in `sky130A.lydrc`'s disabled `FEOL` block, and
`hv.poly.6` in neither deck. The text is now derived per family from a table
of what each deck declares (`decks/unmodeled_families.py`); these tests hold
that text to the family's own rules and, where sky130A is installed, to the
deck sources. Family membership and the verdict are
`tests/test_drc_sky130_unmodeled_families.py`.
"""

from __future__ import annotations

import bisect
import json
import re
from pathlib import Path

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools import pdk
from klayout_tools.decks import unmodeled_families
from klayout_tools.decks.unmodeled_families import get_unmodeled_families
from klayout_tools.pdk_native_drc import native_drc_sibling_deck
from test_drc_sky130_unmodeled_families import _APPLICABLE, _family_skips, _run

pytestmark = pytest.mark.usefixtures("pdk_isolation")


# --------------------------------------------------------------------------- #
# The native-deck route each family's text names (issue #11721)
# --------------------------------------------------------------------------- #

_FEOL_ROUTE = "klt drc --engine klayout --pdk sky130A --deck-var feol=true"
_DEFINE_ROUTE = "klt drc --engine klayout --pdk sky130A --deck-define FEOL=true"
_COUNT_RE = re.compile(r"declares (\d+) of the (\d+) listed ids")
_FEOL_COUNT_RE = re.compile(r"(\d+) of them exist only in sky130A\.lydrc's FEOL block")


def _partition(rules):
    """Each family rule into the deck that declares it, per the static table."""
    maintained = {r for r in rules if r in unmodeled_families._SKY130A_MR_DRC}
    legacy = {r for r in rules if r in unmodeled_families._SKY130A_LYDRC_FEOL}
    return maintained, legacy, set(rules) - maintained - legacy


@pytest.mark.parametrize("family_id", ["hvi", "capm", "cap2m"])
def test_route_text_names_what_the_feol_route_runs_and_misses(family_id):
    """The text is derived from the family's own rules and the deck table
    (issue #11721): every id the `--deck-var feol=true` route runs is named,
    the count it does not run is the rest, the `sky130A.lydrc`-only count
    matches, and every id the table does not place is a known-undeclared one
    -- so a new id that nobody classified fails here, not silently as
    'declared by neither deck'."""
    (family,) = [f for f in get_unmodeled_families("sky130") if f.id == family_id]
    maintained, legacy, undeclared = _partition(family.rules)
    text = family.description

    assert f"{_FEOL_ROUTE} runs sky130A_mr.drc" in text
    counts = _COUNT_RE.search(text)
    if maintained == set(family.rules):
        assert f"declares all {len(family.rules)} listed ids" in text
    else:
        assert counts and (int(counts[1]), int(counts[2])) == (
            len(maintained),
            len(family.rules),
        )
        assert f"and not the other {len(family.rules) - len(maintained)}" in text
        for rule in maintained:  # what the route does run is named, the rest is not
            assert rule in text
    if legacy:
        feol = _FEOL_COUNT_RE.search(text)
        assert feol and int(feol[1]) == len(legacy)
        assert _DEFINE_ROUTE in text
    else:
        assert _DEFINE_ROUTE not in text
    assert undeclared <= unmodeled_families._SKY130A_UNDECLARED
    for rule in undeclared:
        assert f"{rule} is declared by neither deck" in text
        assert "no klt drc route checks it" in text


def test_cap2m_sends_readers_to_sky130a_lydrc_for_none_of_its_ids():
    (cap2m,) = [f for f in get_unmodeled_families("sky130") if f.id == "cap2m"]
    route = cap2m.description.split(_FEOL_ROUTE, 1)[1]

    assert "declares all 4 listed ids" in route
    assert "sky130A.lydrc" not in route and _DEFINE_ROUTE not in route


def test_hvi_poly_6_is_described_as_run_by_neither_deck():
    (hvi,) = [f for f in get_unmodeled_families("sky130") if f.id == "hvi"]
    maintained, legacy, undeclared = _partition(hvi.rules)

    assert (len(maintained), len(legacy), undeclared) == (
        2,
        27,
        {"hv.poly.6"},
    )
    assert maintained == {"hvi.1", "hvi.2a"}
    assert (
        "hv.poly.6 is declared by neither deck in that install (its only line "
        "in sky130A.lydrc is commented out), so no klt drc route checks it."
        in hvi.description
    )


def test_record_missing_text_carries_the_route(tmp_path):
    """The `coverage.skipped[].missing` string is where a reader meets it."""
    report = _run(tmp_path, "hvi_route", {"TOP": _APPLICABLE["hvi"][0]}, top="TOP")

    (record,) = _family_skips(report)
    (missing,) = record["missing"]
    assert _FEOL_ROUTE in missing and _DEFINE_ROUTE in missing
    assert (
        "declares 2 of the 30 listed ids (hvi.1, hvi.2a) and not the other 28"
        in missing
    )
    (hvi,) = [f for f in get_unmodeled_families("sky130") if f.id == "hvi"]
    assert missing.endswith(f"Not transcribed: {', '.join(hvi.rules)}.")


def _live_sky130a() -> tuple[str, str] | None:
    """``(sky130A_mr.drc, sky130A.lydrc)`` of the installed sky130A, or None."""
    try:
        root = pdk.find_pdk(variant="sky130A")["root"]
    except pdk.PdkNotFoundError:
        return None
    found = tuple(
        native_drc_sibling_deck(name, variant="sky130A", root=root)
        for name in ("sky130A_mr.drc", "sky130A.lydrc")
    )
    return found if all(found) else None


_LIVE_SKY130A = _live_sky130a()


def _deck_ids(path) -> tuple[set[str], set[str]]:
    """``(every id, ids inside a top-level ``if FEOL`` block)`` a deck
    declares: comment-stripped, ``output("<id>"`` matched across lines (the
    maintained deck's calls span lines), the block by a column-0 ``if``/
    ``end`` stack -- the decks nest their other conditionals the same way."""
    lines = [
        line
        for line in Path(path).read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    ]
    text = "\n".join(lines)
    starts = [m.start() for m in re.finditer(r"^", text, re.MULTILINE)]
    stack: list[str] = []
    in_feol: list[bool] = []
    for line in lines:
        if re.match(r"^if\s", line):
            stack.append(line)
        in_feol.append(any(cond.startswith("if FEOL") for cond in stack))
        if re.match(r"^end\b", line) and stack:
            stack.pop()
    every: set[str] = set()
    feol: set[str] = set()
    for match in re.finditer(r'output\(\s*"([^"]+)"', text):
        index = bisect.bisect_right(starts, match.start()) - 1
        every.add(match[1])
        if in_feol[index]:
            feol.add(match[1])
    return every, feol


@pytest.mark.skipif(_LIVE_SKY130A is None, reason="no sky130A install")
def test_route_table_agrees_with_the_installed_deck_sources():
    """Where sky130A is installed, the static table is checked against the
    decks themselves (open_pdks pin at the time of the table: a drift here
    means the PDK moved and the text must be re-curated)."""
    mr, lydrc = _LIVE_SKY130A
    mr_ids, _ = _deck_ids(mr)
    lydrc_ids, lydrc_feol = _deck_ids(lydrc)
    lydrc_text = Path(lydrc).read_text(encoding="utf-8")

    assert re.search(r"^FEOL\s*=\s*false\b", lydrc_text, re.MULTILINE)
    assert "$feol" in Path(mr).read_text(encoding="utf-8")
    assert not re.search(r"\$feol", lydrc_text)
    assert "hv.poly.6" not in lydrc_ids
    assert "hv.poly.6" in lydrc_text  # its only mention is a comment

    for family in get_unmodeled_families("sky130"):
        maintained, legacy, undeclared = _partition(family.rules)
        for rule in family.rules:
            # `capm.3 (sky130A.lydrc)` is the legacy deck's *definition* of an
            # id both decks declare; the unqualified ids are in one deck only.
            deck_id = rule.removesuffix(" (sky130A.lydrc)")
            qualified = rule != deck_id
            if rule in maintained:
                assert deck_id in mr_ids, (family.id, rule)
            elif rule in legacy:
                assert deck_id in lydrc_feol, (family.id, rule)
                assert qualified or deck_id not in mr_ids, (family.id, rule)
            else:
                assert deck_id not in mr_ids | lydrc_ids, (family.id, rule)
        assert maintained and not (undeclared - unmodeled_families._SKY130A_UNDECLARED)


def test_docs_quote_the_runtime_route_text():
    """`docs/cli/drc.md`'s JSON example quotes the runtime `missing` string
    verbatim, so the two cannot drift apart."""
    (capm,) = [f for f in get_unmodeled_families("sky130") if f.id == "capm"]
    docs = Path(__file__).resolve().parents[1] / "docs" / "cli" / "drc.md"
    section = docs.read_text(encoding="utf-8").split(
        "#### Geometry-scoped unmodeled rule families", 1
    )[1]
    section = section.split("#### `coverage.deck_scope`", 1)[0]
    expected = f"{capm.description} Not transcribed: {', '.join(capm.rules)}."
    assert json.dumps(expected) in section
    assert _DEFINE_ROUTE in section and "hv.poly.6" in section
