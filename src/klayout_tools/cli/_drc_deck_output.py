"""``klt drc --omit-deck-output`` / ``request.omit_deck_output`` (issue #11117).

``deck_output`` (issue #6613) is the native deck's own log. KLayout logs carry
elapsed-time and memory values, so two otherwise identical runs write reports
that differ in that field alone. The flag drops the field from the finished
report rather than rewriting the log: what a deck prints is deck-specific, so
normalising it could not promise identical bytes.

The engine always captures the field, and everything derived from the log (the
verdict, ``engine_deck_errors``, ``provenance.deck.options_effective``) is
computed before this runs. Kept out of :mod:`.drc_cmd`, which is under a
file-size ceiling, like :mod:`._drc_portable`.
"""

from __future__ import annotations

import argparse
from typing import Any

from ..drc import DrcError
from . import _request_document as reqdoc


def request_field(request: dict[str, Any]) -> bool:
    """``request.omit_deck_output``: absent/``null`` is ``False``, the same
    default as the ``store_true`` flag it mirrors; any other non-boolean is a
    :class:`DrcError`."""
    return reqdoc.get_bool(request, "omit_deck_output", verb="drc", error_cls=DrcError)


def check_engine(args: argparse.Namespace) -> None:
    """Refuse the flag for the curated engine, which has no deck log: an
    error rather than a silent no-op."""
    if args.omit_deck_output and args.engine == "curated":
        raise DrcError("--omit-deck-output requires --engine klayout or both")


def apply(report: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    """``report`` without the native ``deck_output`` when
    ``args.omit_deck_output`` is set (under ``--engine both``, from
    ``reports.native``); ``report`` itself otherwise, so a default run's bytes
    are unchanged. Applied to the collected report under ``--backend batch``
    too, the field being caller-side."""
    if not args.omit_deck_output:
        return report
    if report.get("mode") != "crosscheck":
        return _without_deck_output(report)
    native = report["reports"]["native"]
    if native is None:  # the native deck did not produce a report
        return report
    reports = {**report["reports"], "native": _without_deck_output(native)}
    return {**report, "reports": reports}


def _without_deck_output(report: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in report.items() if key != "deck_output"}
