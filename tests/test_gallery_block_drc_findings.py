"""Each gallery block's documented DRC findings stay true to its staged GDS.

Issue #10427: since #10413 the curated sky130 deck checks the
two-adjacent-edges contact-enclosure rules li.5, licon.7 and m1.5, and three
layouts mirrored from upstream canary repos fail them. A mirror is a
byte-exact copy this repo never edits, so the fix belongs upstream and, until
it lands, the findings are *documented* per block in ``blocks/<slug>/NOTE.md``
-- a ``## Known DRC findings`` section holding one ``- Staged GDS sha256:
`sha256:<64 hex>` `` line and one table row per rule (``| `<rule id>` ... |
<count> |``) -- not patched or waived here (``docs/cli/drc.md``, the
``require_containment`` opt-in recipe; ``blocks/README.md`` documents the
format).

This module keeps that record honest, the way ``tests/test_em_block_exports.py``
keeps an EM export honest: an artifact must not quietly outlive the layout it
describes.

- The staged GDS still hashes to the recorded sha256, so a refresh through
  ``scripts/ingest-canary.py`` cannot leave counts describing a file that is
  no longer staged.
- Running exactly the documented rules on that GDS lists them all in
  ``coverage.rules_checked`` and reproduces each documented count, so a deck
  change that moves a count fails here until the NOTE is re-measured.
- A record that names one of the three enclosure rules names all three, so
  no block of #10427 can drop a rule from its table.

Every ``blocks/*/NOTE.md`` carrying the section is discovered, so adding a
block needs no test edit. Three cheap rules run on each staged layout (about
two seconds over the three blocks of #10427); the full deck never runs here.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import pytest

from klayout_tools.drc import run_drc

REPO_ROOT = Path(__file__).resolve().parent.parent
BLOCKS_DIR = REPO_ROOT / "blocks"
DECK = "sky130"

#: The rules issue #10427 tracks. A record that documents one of them
#: documents all three (they were enforced together by #10413); a record on
#: some other rule owes them nothing.
ENCLOSURE_RULES = frozenset(
    {
        "li1.enclosing_adjacent.licon1.1",  # li.5
        "met1.enclosing_adjacent.mcon.1",  # m1.5
        "tap.enclosing_adjacent.licon.1",  # licon.7
    }
)

_HEADING = re.compile(r"^## Known DRC findings", re.MULTILINE)
_NEXT_HEADING = re.compile(r"^## ", re.MULTILINE)
_SHA256 = re.compile(r"^- Staged GDS sha256: `sha256:([0-9a-f]{64})`", re.MULTILINE)
_ROW = re.compile(r"^\|\s*`([a-z0-9_.]+)`[^|]*\|\s*(\d+)\s*\|", re.MULTILINE)


def _section(text: str) -> str:
    """The ``## Known DRC findings`` section, up to the next ``## `` heading."""
    start = _HEADING.search(text)
    if start is None:
        return ""
    end = _NEXT_HEADING.search(text, start.end())
    return text[start.end() : end.start() if end else len(text)]


def _record(note: Path) -> tuple[str, dict[str, int]]:
    """``(sha256, {rule id: documented count})`` from `note`'s section."""
    section = _section(note.read_text(encoding="utf-8"))
    digest = _SHA256.search(section)
    assert digest, (
        f"{note}: the section has no `- Staged GDS sha256: `sha256:<64 hex>`` line"
    )
    counts = {rule: int(count) for rule, count in _ROW.findall(section)}
    assert counts, f"{note}: the section records no `| `<rule id>` ... | <count> |` row"
    return digest.group(1), counts


def _staged_gds(note: Path) -> Path:
    """The block's staged layout, as named by its ``output/layout.json``."""
    manifest = note.parent / "output" / "layout.json"
    layout = json.loads(manifest.read_text(encoding="utf-8"))
    return note.parent / "output" / layout["layout_file"]


NOTES = sorted(
    note
    for note in BLOCKS_DIR.glob("*/NOTE.md")
    if _HEADING.search(note.read_text(encoding="utf-8"))
)
NOTE_SLUGS = [note.parent.name for note in NOTES]


def test_a_block_records_its_findings() -> None:
    """Discovery is not silently empty (a renamed heading would hide a block)."""
    assert NOTES, "no blocks/*/NOTE.md carries a '## Known DRC findings' section"


@pytest.mark.parametrize("note", NOTES, ids=NOTE_SLUGS)
def test_documented_findings_match_the_staged_gds(note: Path) -> None:
    digest, counts = _record(note)
    gds = _staged_gds(note)

    assert hashlib.sha256(gds.read_bytes()).hexdigest() == digest, (
        f"{gds} no longer matches the sha256 recorded in {note.name}: the mirror "
        "was refreshed. Re-run the documented rules on the new file and update "
        "the section (counts, digest, revision)."
    )
    if counts.keys() & ENCLOSURE_RULES:
        missing = ENCLOSURE_RULES - counts.keys()
        assert not missing, f"{note}: no table row for {sorted(missing)}"

    report = run_drc(str(gds), DECK, rules=sorted(counts))
    checked = set(report["coverage"]["rules_checked"])
    assert counts.keys() <= checked, f"{note}: rules not checked by the {DECK} deck"
    measured = {rule: report["rule_counts"].get(rule, 0) for rule in counts}
    assert measured == counts, (
        f"{note}: documented counts {counts} differ from the {DECK} deck's "
        f"{measured} on the staged GDS. Re-measure and update the section."
    )
