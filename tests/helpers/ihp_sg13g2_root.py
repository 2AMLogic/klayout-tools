"""Shared discovery of a fetched IHP-Open-PDK ``ihp-sg13g2`` variant root.

``find_ihp_sg13g2()`` is the canonical answer to "where is the fetched IHP
variant on this host" for the test suite (issue #7327). The previous inline
copy in ``tests/test_characterize_vendor_comparison.py`` matched parent
directory names to find the main checkout from a Loom worktree, which misses
nested layouts (``.loom/worktrees/<repo>/pr-<N>``), and kept a relative
``$KLT_IHP_SG13G2_ROOT`` relative. Here the shared checkout is resolved from
git's own worktree metadata (``git rev-parse --git-common-dir``, the parent
of the resolved common ``.git``), so it holds wherever the worktree lives,
and the override is ``.resolve()``d before use.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Iterator
from pathlib import Path

from klayout_tools import pdk

#: The fetched variant's path relative to a checkout root.
VARIANT = Path("pdks/ihp-open-pdk/ihp-sg13g2")

#: Files whose presence makes a candidate root a complete install: the
#: compiled OSDI model, ngspice corner card and optional vendor Liberty tree.
OSDI_MODEL = Path("libs.tech/ngspice/osdi/psp103.osdi")
CORNER_MOS_LIB = Path("libs.tech/ngspice/models/cornerMOSlv.lib")
STDCELL_LIB = Path("libs.ref/sg13g2_stdcell/lib")
MAXIMAL_DECK = Path("libs.tech/klayout/tech/drc/rule_decks/sg13g2_maximal.drc")


def _shared_checkout(repo: Path) -> Path | None:
    """Root of the main checkout when ``repo`` is a linked git worktree.

    Git's own metadata names the main checkout, so this holds wherever the
    worktree lives (``.loom/worktrees/<name>``, ``.loom/worktrees/<repo>/pr-<N>``).
    """
    try:
        out = subprocess.run(
            ["git", "-C", str(repo), "rev-parse", "--git-common-dir"],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    common = (repo / out).resolve()
    return common.parent if out and common.name == ".git" else None


def _complete(root: Path, require_stdcell: bool) -> bool:
    return (
        (root / OSDI_MODEL).is_file()
        and (root / CORNER_MOS_LIB).is_file()
        and (not require_stdcell or (root / STDCELL_LIB).is_dir())
    )


def _variant_roots(repo: Path | None) -> Iterator[Path]:
    """Yield the override, active and main checkouts, then host PDK installs."""
    override = os.environ.get("KLT_IHP_SG13G2_ROOT")
    if override:
        yield Path(override).resolve()
    if repo is None:
        repo = Path(__file__).resolve().parents[2]
    yield repo / VARIANT
    shared = _shared_checkout(repo)
    if shared is not None and shared != repo.resolve():
        yield shared / VARIANT

    # Resolve each CLI prefix separately so a partial install cannot hide a
    # later one that has the files this caller needs.
    for prefix, _ in pdk._candidate_roots(None):
        try:
            variant = pdk.find_pdk(variant=VARIANT.name, root=prefix)
        except (pdk.PdkNotFoundError, OSError):
            continue
        directory = pdk.variant_dir_of(variant)
        if directory is not None:
            yield Path(directory)


def find_ihp_sg13g2(
    repo: Path | None = None, *, require_stdcell: bool = True
) -> Path | None:
    """Find a simulation install with both models and, by default, vendor Liberty."""
    for root in _variant_roots(repo):
        if _complete(root, require_stdcell):
            return root
    return None


def find_sg13g2_maximal_deck(repo: Path | None = None) -> Path | None:
    """Find the first maximal DRC deck, including installs with no simulation files."""
    for root in _variant_roots(repo):
        deck = root / MAXIMAL_DECK
        if deck.is_file():
            return deck
    return None
