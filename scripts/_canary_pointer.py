"""Which `reports/LATEST` pointer a canary *refresh* follows first (issue #8586).

`scripts/ingest-canary.py` treats the first `<block>/reports/LATEST` pointer
that resolves as final, and on a first ingest "first" is sorted-path order.
A repo with several components (`sky130-sar-adc`: `cdac-array/`, whose run
holds only sub-block exports, sorts ahead of `sar-sequencer/`, the layout the
card ships) must not lose its card to that ordering on a refresh. The card
already staged for the block records which component it was built from, in
`source.path` (`layout/sar-sequencer/reports/<run>/sar_sequencer.gds`), so a
refresh follows that component's current pointer first; the sorted order only
applies when the card names none (a first ingest, a flat-layout card, a
different source repo) or the named component's pointer no longer resolves.
"""

from __future__ import annotations

import json
from pathlib import Path


def recorded_component(repo_dir: Path, block_dir: Path, repo: str) -> Path | None:
    """The clone directory holding the `reports/` tree that the card staged
    under `block_dir` was built from -- the part of its `source.path` before
    `reports` -- or `None` when there is nothing usable to prefer: no card,
    an unreadable or malformed one, one built from a different `repo`, or a
    `source.path` that did not come through a `reports/` run directory."""
    card = block_dir / "output" / "layout.json"
    try:
        source = json.loads(card.read_text())["source"]
        if source["repo"] != repo:
            return None
        parts = Path(source["path"]).parts
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if "reports" not in parts:
        return None
    return repo_dir.joinpath(*parts[: parts.index("reports")])
