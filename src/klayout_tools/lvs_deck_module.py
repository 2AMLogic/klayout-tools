"""Deck-file request handling for :func:`klayout_tools.lvs.run_lvs`: the
``--deck-file``/``--deck-var``/``--deck`` flags folded into a request, and a
deck module's whole life in ``klt lvs`` (issue #11060).

Under ``engine: klayout`` a ``deck_file`` is a **deck module** -- a Python
file defining ``EXTRACTION_DECK`` in the built-in decks' own form
(:mod:`klayout_tools.decks.user_deck`) -- imported on the pip engine as the
layout-side deck, so a private or unlisted process gets the same ``klt lvs``
as a built-in deck: ``M`` cards with device parameters, pin anchoring and
every hint. Under ``engine: klayout-runset`` it stays the PDK's runset
(:mod:`klayout_tools.lvs_runset`).

Split out of ``lvs.py`` (file-size ratchet). ``lvs.py`` calls
:func:`merge_deck_flags`, :func:`register_deck_module`,
:func:`deck_hash_check`, :func:`deck_module_rerun_gate` and
:func:`replay_deck_module`, and wraps ``_run_loaded_lvs`` -- the function that
runs in ``klt lvs``'s supervised worker process -- in :func:`user_deck_scope`.
"""

from __future__ import annotations

import functools
import os
from collections.abc import Callable, Mapping
from typing import Any

from ._report_verify import get_path, hash_check, resolve_committed_path
from .decks import deck_content_hash
from .decks.user_deck import (
    UserDeckError,
    clear_registered_user_decks,
    load_user_deck,
    register_user_deck,
    user_deck_content_hash,
)
from .evidence_canonicalize import rerun_not_run_result
from .lvs_base import LvsError
from .lvs_runset import RUNSET_ENGINE

#: Issue #5795: the caller-given relative ``--deck-file`` string, so the
#: runset report echoes the caller's own form like ``layout``/``reference``
#: already do; popped by ``run_lvs_klayout_runset`` before any echo.
_DECK_FILE_GIVEN_KEY = "_deck_file_given"

#: The engines that read ``deck_file``: ``klayout-runset`` runs it as the
#: PDK's runset, ``klayout`` imports it as a deck module (issue #11060).
DECK_FILE_ENGINES = ("klayout", RUNSET_ENGINE)

_DECK_HASH_FIELD = "provenance.deck.content_hash"


def merge_deck_flags(
    request: dict[str, Any],
    engine: str,
    deck_file: str | None,
    deck_vars: dict[str, str] | None,
) -> None:
    """Fold ``--deck-file``/``--deck-var`` CLI values into ``request`` in
    place (issue #3206). A relative ``deck_file`` is made absolute against the
    current directory first -- the request's own relative paths resolve
    against the request file's directory, which is not what a flag means.

    Under ``engine: klayout`` a ``--deck-file`` is a deck module (issue
    #11060), folded in the same way; only ``--deck-var`` stays runset-only.
    """
    if deck_file is None and not deck_vars:
        return
    runset_only = [
        flag
        for flag, given in (
            (
                "--deck-file",
                deck_file is not None and engine not in DECK_FILE_ENGINES,
            ),
            ("--deck-var", deck_vars),
        )
        if given
    ]
    if engine != RUNSET_ENGINE and runset_only:
        raise LvsError(
            f"{'/'.join(runset_only)} only applies to engine '{RUNSET_ENGINE}' "
            f"(this request uses engine '{engine}')"
        )
    if deck_file is not None:
        if request.get("deck_file") is not None:
            raise LvsError(
                "--deck-file conflicts with request.deck_file: set one, not "
                "both (a flag never silently overrides the request document)"
            )
        request["deck_file"] = os.path.abspath(deck_file)
        if not os.path.isabs(deck_file):
            request[_DECK_FILE_GIVEN_KEY] = deck_file
    if deck_vars:
        if request.get("deck_vars") is not None:
            raise LvsError(
                "--deck-var conflicts with request.deck_vars: set one, not "
                "both (a flag never silently overrides the request document)"
            )
        request["deck_vars"] = dict(deck_vars)


def merge_layout_deck(request: dict[str, Any], deck: str | None) -> None:
    """Fold ``--deck`` (issue #5733) into ``request["layout"]["deck"]`` in place."""
    if deck is None:
        return
    layout = request.get("layout")
    if not isinstance(layout, dict):
        raise LvsError("request.layout must be a JSON object")
    if layout.get("deck") is not None:
        raise LvsError(
            "--deck conflicts with request.layout.deck: set one, not "
            "both (a flag never silently overrides the request document)"
        )
    layout["deck"] = deck


def register_deck_module(
    request: dict[str, Any],
    layout_spec: dict[str, Any],
    engine: str,
    request_dir: str,
) -> None:
    """Import the deck module ``request.deck_file`` names under
    ``engine: klayout`` (issue #11060) and register it for the current
    :func:`klayout_tools.lvs.run_lvs` call, in ``layout.deck``'s place.

    The module *is* the layout-side deck, so giving ``layout.deck`` (or
    ``--deck``) too is a conflict, and ``layout.deck`` becomes the module's
    file stem -- every deck lookup below then resolves the registered deck
    exactly as it would a built-in one, inline extraction and the
    pre-extracted ``layout.netlist`` shape alike. ``deck_vars`` is a runset's
    knob and is refused. No ``deck_file``, the runset engine (its own
    ``deck_file`` is a runset) and every other engine leave the request
    untouched. The registration is made in the process that runs the compare
    and lasts until that run returns (:func:`user_deck_scope`).
    """
    deck_file = request.get("deck_file")
    if deck_file is None or engine != "klayout":
        return
    if request.get("deck_vars"):
        raise LvsError(
            f"deck_vars only applies to engine '{RUNSET_ENGINE}' (this request "
            f"uses engine '{engine}')"
        )
    if layout_spec.get("deck") is not None:
        raise LvsError(
            "deck_file conflicts with layout.deck (or --deck): under engine "
            "'klayout' --deck-file is a deck module that supplies the "
            "layout-side deck -- set one, not both"
        )
    request.pop(_DECK_FILE_GIVEN_KEY, None)
    try:
        deck = load_user_deck(deck_file, base_dir=request_dir)
    except UserDeckError as exc:
        raise LvsError(str(exc)) from exc
    register_user_deck(deck)
    layout_spec["deck"] = deck.name


def user_deck_scope(
    func: Callable[..., dict[str, Any]],
) -> Callable[..., dict[str, Any]]:
    """Clear every deck module the wrapped :mod:`klayout_tools.lvs` run
    registered, however it returns (issue #11060): the registration is per
    run, never per process."""

    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        try:
            return func(*args, **kwargs)
        finally:
            clear_registered_user_decks()

    return wrapper


def deck_hash_check(
    committed: Mapping[str, Any], deck: Mapping[str, Any], report_path: str
) -> dict[str, Any]:
    """The ``provenance.deck.content_hash`` check of a default-engine report:
    the deck module's recorded file when the report was made with one (issue
    #11060 -- hashed, never imported), else the built-in deck's own rule
    sources."""
    deck_file = committed.get("deck_file")
    if deck_file is not None:
        return hash_check(
            _DECK_HASH_FIELD,
            deck.get("content_hash"),
            user_deck_content_hash(
                resolve_committed_path(deck_file, report_path=report_path)
            ),
        )
    return hash_check(
        _DECK_HASH_FIELD, deck.get("content_hash"), deck_content_hash(deck["name"])
    )


def deck_module_path(
    committed: Mapping[str, Any], report_path: str | None
) -> str | None:
    """The deck module a committed default-engine report was made with (issue
    #11060), resolved on this checkout -- or ``None`` for a built-in deck or
    a runset report (whose ``deck_file`` is a runset). One that cannot be
    located is the same clean "not found" error a fresh run gives."""
    deck_file = committed.get("deck_file")
    if deck_file is None or committed.get("engine") == RUNSET_ENGINE:
        return None
    resolved = resolve_committed_path(deck_file, report_path=report_path)
    if resolved is None or not os.path.isfile(resolved):
        raise LvsError(f"--deck-file not found: {resolved or deck_file}")
    return resolved


def deck_module_rerun_gate(
    committed: Mapping[str, Any], report_path: str
) -> dict[str, Any] | None:
    """The drifted payload :func:`klayout_tools.lvs.rerun_lvs_report` returns
    *instead of re-running* when a report's deck module no longer hashes to
    its recorded ``provenance.deck.content_hash`` (issue #11060): an edited
    module is never imported. ``None`` when the file matches or the report
    used none."""
    resolved = deck_module_path(committed, report_path)
    if resolved is None:
        return None
    recorded = get_path(committed, ("provenance", "deck", "content_hash"))
    live = user_deck_content_hash(resolved)
    if live == recorded:
        return None
    return rerun_not_run_result(
        report_path,
        field=_DECK_HASH_FIELD,
        committed=recorded,
        fresh=live,
        reason=(
            f"the deck module {committed['deck_file']} no longer hashes to the "
            f"recorded {_DECK_HASH_FIELD}, so it was not imported and the "
            "compare was not re-run"
        ),
    )


def replay_deck_module(
    committed: Mapping[str, Any],
    layout_spec: dict[str, Any],
    request: dict[str, Any],
    report_path: str | None,
) -> None:
    """Name the committed report's deck module in a reconstructed request
    (issue #11060): ``run_lvs`` then imports and registers it again. The
    module supplies the layout-side deck, so the replayed ``layout.deck``
    stem comes off -- the two name one deck."""
    resolved = deck_module_path(committed, report_path)
    if resolved is None:
        return
    layout_spec.pop("deck", None)
    request["deck_file"] = resolved
