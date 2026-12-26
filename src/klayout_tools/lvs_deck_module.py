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
:func:`merge_deck_flags`, :func:`deck_hash_check` and
:func:`replay_deck_module`, and wraps ``_run_loaded_lvs`` -- the function that
runs in ``klt lvs``'s supervised worker process -- in :func:`user_deck_scope`.
"""

from __future__ import annotations

import contextlib
import functools
import os
from collections.abc import Callable, Mapping
from typing import Any

from ._report_verify import hash_check, resolve_committed_path
from .deck_module_replay import replay_deck_file
from .decks import deck_content_hash
from .decks.user_deck import (
    UserDeckError,
    open_user_deck,
    registered_user_deck,
    user_deck_content_hash,
)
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
    scope: contextlib.ExitStack,
    request: dict[str, Any],
    layout_spec: dict[str, Any],
    engine: str,
    request_dir: str,
) -> None:
    """Enter the verified module's lifetime after validating the request shape."""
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
        deck = scope.enter_context(
            open_user_deck(
                deck_file, base_dir=request_dir, pin=request.get("_deck_pin")
            )
        )
    except UserDeckError as exc:
        raise LvsError(str(exc)) from exc
    scope.enter_context(registered_user_deck(deck))
    layout_spec["deck"] = deck.name


def user_deck_scope(
    func: Callable[..., dict[str, Any]],
) -> Callable[..., dict[str, Any]]:
    """Open an independent scope in the process that executes the compare."""

    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        with registered_user_deck(None), contextlib.ExitStack() as scope:
            return func(*args, **kwargs, deck_scope=scope)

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
    resolved = replay_deck_file(committed, report_path, LvsError)
    if resolved is None:
        return
    layout_spec.pop("deck", None)
    request["deck_file"] = resolved
