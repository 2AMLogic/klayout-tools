"""The inherited extraction deck of a pre-extracted ``layout.netlist`` (issue #11045).

A two-step LVS flow writes the layout netlist with ``klt extract --deck
<deck>`` and compares it with ``klt lvs``. The compare involves no deck, so
its ``provenance.deck`` is ``null`` and a ``klt signoff`` citation of that
report read ``deck_drift: "unverifiable"`` whether the extraction deck was
current or a version behind -- although the deck is recorded one envelope
away, and the two envelopes are already joined by a hash:
``lvs.environment.layout_sha256 == extract.netlist_sha256``.

``request.layout.extract_report`` names that ``klt extract`` report. The deck
it records is inherited into ``provenance.extraction_deck`` -- ``name`` and
``content_hash`` as the extract report records them, plus ``report``, where
that report was read, in the committable ``{path, scope}`` shape -- once the
join holds:

- :func:`parse_extract_report` validates the request key: a path string,
  given only with ``layout.netlist``, resolved against the request
  document's directory.
- :func:`read_extraction_deck` reads the report before the compare runs and
  refuses one that cannot be read, is not an extract report, was written by
  an engine other than the curated-deck one or with a deck module, records no
  ``netlist_sha256``,
  no ``provenance.deck`` or a ``content_hash`` that is not
  ``sha256:<64 hex>``, or whose ``netlist_sha256`` is not the layout
  netlist's digest.
- :func:`extraction_deck_provenance` places the block in ``provenance``.
- :func:`deck_hash_checks` gives ``klt lvs --check`` its rows for that block
  and for ``provenance.deck``, the same comparison ``klt signoff``'s
  ``deck_drift`` makes, so a ``stale`` citation reads ``DRIFTED`` here too.
- :func:`extraction_deck_replay` names the extract report again for
  ``--check --rerun``, so the block survives a rerun with nothing changed.

``provenance.deck`` keeps its meaning -- the LVS-time deck a ``layout.deck``
names -- and a request without ``layout.extract_report`` produces the report
it always did.

Only a curated-deck report can be inherited. A runset-engine report's
``provenance.deck.name`` is the runset's filename, and a deck module's
(``deck_file``, issue #11060) is the user file's stem; neither names a deck
this install ships, so ``--check`` could only ever read the inherited row
``unverifiable``
(:func:`~klayout_tools.extract_runset_flags.provenance_hash_check`).
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from typing import Any, NamedTuple

from . import env_provenance
from ._digest import sha256_file
from ._jsongz import READ_ERRORS, open_text
from ._paths import resolve_relative
from ._report_verify import get_path, hash_check, resolve_committed_path
from .deck_hash_assertion import EXPECTED_FORM
from .decks import deck_content_hash
from .extract_runset_flags import DEFAULT_ENGINE
from .lvs_base import LvsError

EXTRACT_REPORT_STATUS = "extracted"
_EXTRACTION_DECK_PATH = ("provenance", "extraction_deck")


class ExtractionDeck(NamedTuple):
    """The deck a ``klt extract`` report records, and the report it was
    read from (an absolute path)."""

    name: str
    content_hash: str
    report_path: str


def _recorded_string(report: Mapping[str, Any], *path: str) -> str | None:
    """The string ``report`` records at ``path``, or ``None`` when it is
    absent, empty or not a string."""
    value = get_path(report, path)
    return value if isinstance(value, str) and value else None


def parse_extract_report(layout_spec: dict[str, Any], request_dir: str) -> str | None:
    """``request.layout.extract_report`` resolved against ``request_dir``, or
    ``None`` when the request names none (absent or ``null``).

    The key is valid only on the pre-extracted ``layout.netlist`` shape: it
    names the report that wrote that netlist, so an inline-extraction
    (``layout.file``) request has nothing for it to describe.
    """
    raw = layout_spec.get("extract_report")
    if raw is None:
        return None
    if not isinstance(raw, str) or not raw:
        raise LvsError(
            "request.layout.extract_report must be a klt extract report path string"
        )
    if "netlist" not in layout_spec:
        raise LvsError(
            "request.layout.extract_report requires the pre-extracted "
            "request.layout.netlist shape: it names the klt extract report "
            "that wrote layout.netlist, and a request.layout.file run "
            "extracts inline under request.layout.deck instead"
        )
    return resolve_relative(raw, request_dir)


def _load_extract_report(path: str) -> dict[str, Any]:
    """The ``klt extract`` report at ``path``, gzip-transparent like every
    committed report a ``--check`` reads; every failure names the request
    key that led here."""
    if not os.path.exists(path):
        raise LvsError(f"request.layout.extract_report: file not found: {path}")
    if os.path.isdir(path):
        raise LvsError(f"request.layout.extract_report: not a file: {path}")
    try:
        with open_text(path) as handle:
            report = json.load(handle)
    except READ_ERRORS as exc:
        raise LvsError(
            f"request.layout.extract_report: could not read extract report "
            f"'{path}': {exc}"
        ) from exc
    except (ValueError, RecursionError) as exc:
        raise LvsError(
            f"request.layout.extract_report: extract report '{path}' is not "
            f"valid JSON: {exc}"
        ) from exc
    if not isinstance(report, dict):
        raise LvsError(
            f"request.layout.extract_report: extract report '{path}' must be "
            "a JSON object"
        )
    if report.get("status") != EXTRACT_REPORT_STATUS:
        raise LvsError(
            f"request.layout.extract_report: '{path}' is not a klt extract "
            f"report (status: {report.get('status')!r}, expected "
            f"{EXTRACT_REPORT_STATUS!r})"
        )
    # The curated engine writes no ``engine`` key.
    engine = report.get("engine", DEFAULT_ENGINE)
    if engine != DEFAULT_ENGINE:
        raise LvsError(
            f"request.layout.extract_report: '{path}' was written with engine "
            f"{engine!r}, whose provenance.deck names no deck klt ships, so "
            "klt lvs --check could not verify an inherited hash. Extract with "
            "klt extract --deck, or omit layout.extract_report"
        )
    # Issue #11060: a deck module's report carries no ``engine`` key either.
    if report.get("deck_file") is not None:
        raise LvsError(
            f"request.layout.extract_report: '{path}' was extracted with a "
            "deck module (deck_file), whose provenance.deck names no deck klt "
            "ships, so klt lvs --check could not verify an inherited hash. "
            "Omit layout.extract_report"
        )
    return report


def _deck_identity(path: str, report: Mapping[str, Any]) -> tuple[str, str]:
    """``(name, content_hash)`` of the deck ``report`` records under
    ``provenance.deck``."""
    name = _recorded_string(report, "provenance", "deck", "name")
    content_hash = _recorded_string(report, "provenance", "deck", "content_hash")
    if name is None or content_hash is None:
        raise LvsError(
            f"request.layout.extract_report: '{path}' records no "
            "provenance.deck name and content_hash, so it names no deck to "
            "inherit"
        )
    if not EXPECTED_FORM.fullmatch(content_hash):
        raise LvsError(
            f"request.layout.extract_report: '{path}' records "
            f"provenance.deck.content_hash {content_hash!r}, which is not the "
            "'sha256:<64 hex>' form klt extract writes"
        )
    return name, content_hash


def read_extraction_deck(
    report_path: str | None, layout_hash_source: str
) -> ExtractionDeck | None:
    """The deck ``report_path`` (``layout.extract_report``, already resolved)
    records, once it is bound to the layout netlist ``layout_hash_source``
    names: the report's ``netlist_sha256`` must be that file's digest.
    ``None`` when the request named no report.

    Raises :class:`LvsError`, naming ``request.layout.extract_report``, for a
    report that cannot be read, is not an extract report, came from another
    engine than the curated-deck one, records no ``netlist_sha256``, records
    no deck or a malformed deck hash, or was written for another netlist
    -- the inherited deck must be the one that extracted the netlist this
    compare reads, never one merely placed beside it.
    """
    if report_path is None:
        return None
    report = _load_extract_report(report_path)
    netlist_sha256 = _recorded_string(report, "netlist_sha256")
    if netlist_sha256 is None:
        raise LvsError(
            f"request.layout.extract_report: '{report_path}' records no "
            "netlist_sha256 (klt extract --no-netlist writes none), so it "
            "cannot be bound to the layout netlist"
        )
    name, content_hash = _deck_identity(report_path, report)
    layout_sha256 = sha256_file(layout_hash_source)
    if netlist_sha256 != layout_sha256:
        raise LvsError(
            f"request.layout.extract_report: '{report_path}' names a netlist "
            f"with netlist_sha256 {netlist_sha256}, but the layout netlist "
            f"'{layout_hash_source}' hashes to {layout_sha256} -- that "
            "extract report did not produce this layout.netlist"
        )
    return ExtractionDeck(name, content_hash, report_path)


def extraction_deck_provenance(
    deck: ExtractionDeck | None, repo_root: Any
) -> dict[str, Any]:
    """``{"extraction_deck": {name, content_hash, report}}`` for a resolved
    :class:`ExtractionDeck`, else ``{}`` so a report without one is unchanged.
    ``report`` is where the extract report was read, scoped by
    ``repo_root`` the way the report's own ``layout`` and ``reference`` are."""
    if deck is None:
        return {}
    return {
        "extraction_deck": {
            "name": deck.name,
            "content_hash": deck.content_hash,
            "report": env_provenance.repo_relative_path(
                deck.report_path, repo_root=repo_root
            ),
        }
    }


def deck_hash_checks(
    committed: Mapping[str, Any], path: tuple[str, ...], *, skip: bool = False
) -> list[dict[str, Any]]:
    """``klt lvs --check``'s row for the deck a committed report records under
    ``path`` (``provenance.deck`` or ``provenance.extraction_deck``): its
    recorded ``content_hash`` against the hash this install records for the
    deck it names -- the comparison ``klt signoff``'s ``deck_drift`` makes for
    the same block. ``[]`` when ``skip`` is set or the block names no deck."""
    deck = get_path(committed, path)
    if skip or not isinstance(deck, Mapping) or deck.get("name") is None:
        return []
    return [
        hash_check(
            ".".join((*path, "content_hash")),
            deck.get("content_hash"),
            deck_content_hash(deck["name"]),
        )
    ]


def extraction_deck_replay(
    committed: Mapping[str, Any], report_path: str | None
) -> dict[str, Any]:
    """``{"extract_report": <path>}`` naming, on this checkout, the extract
    report a committed report's ``provenance.extraction_deck.report``
    records -- what lets ``--check --rerun`` rebuild the block. ``{}`` for a
    report that records none.

    A location this checkout cannot resolve (``scope: "external"``) is
    refused rather than dropped: the rerun would otherwise report the block
    it never rebuilt as drift.
    """
    deck = get_path(committed, _EXTRACTION_DECK_PATH)
    if not isinstance(deck, Mapping):
        return {}
    report = resolve_committed_path(deck.get("report"), report_path=report_path)
    if report is None:
        raise LvsError(
            "committed report records provenance.extraction_deck.report as "
            f"{deck.get('report')!r}, which names no location on this "
            "checkout: --rerun re-reads the klt extract report the layout "
            "netlist was bound to. Verify this report with cheap mode "
            "instead: klt lvs --check <report> (without --rerun)"
        )
    return {"extract_report": report}
