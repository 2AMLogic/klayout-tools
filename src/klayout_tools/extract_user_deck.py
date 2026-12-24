"""A user-supplied deck module in ``klt extract`` (issue #11060): the
:func:`user_deck_run` wrapper that loads and registers one around
:func:`klayout_tools.extract.run_extract`, and the ``--check --rerun`` gate
that verifies a deck-module report's file by hashing it -- never by
importing it.

Split out of ``extract.py`` (file-size ratchet), which applies the wrapper
and calls :func:`rerun_deck_module`; the cheap ``--check`` half lives in
:mod:`klayout_tools.extract_runset_flags.provenance_hash_check`, the one
engine-aware deck check. What a deck module *is* -- the file contract, the
per-run registry, the import -- is :mod:`klayout_tools.decks.user_deck`.
"""

from __future__ import annotations

import functools
import inspect
import os
from collections.abc import Callable, Mapping
from typing import Any

from . import extract_runset
from ._report_verify import get_path, resolve_committed_path
from .decks.user_deck import (
    UserDeckError,
    load_user_deck,
    registered_user_deck,
    user_deck_content_hash,
)
from .evidence_canonicalize import rerun_not_run_result
from .extract_base import ExtractError

_DECK_HASH_FIELD = "provenance.deck.content_hash"


def _argument(bound: inspect.BoundArguments, name: str) -> Any:
    """``name``'s value in a bound call -- the argument the caller gave, or
    the parameter's own default when it was omitted."""
    if name in bound.arguments:
        return bound.arguments[name]
    return bound.signature.parameters[name].default


def user_deck_run(
    func: Callable[..., dict[str, Any]],
) -> Callable[..., dict[str, Any]]:
    """Wrap :func:`~klayout_tools.extract.run_extract` for a user-supplied
    deck module (issue #11060).

    Under the default engine, ``deck_file`` names a Python file defining
    ``EXTRACTION_DECK`` rather than a runset. It is hashed, imported and
    registered under its file stem for exactly this call, and the wrapped
    function then runs with ``deck_name`` set to that stem and ``deck_file``
    cleared -- so every ``get_extraction_deck(deck_name)`` the extractors
    already make resolves the registered deck, and nothing inside the body
    needs to know the deck came from a file. ``deck_name`` (``--deck``)
    alongside it is a conflict, and the flags a module cannot honour are
    refused by name (:data:`extract_runset.USER_DECK_REFUSED_FLAG_BY_PARAM`).

    Every other call -- a built-in deck, or the runset engine with its own
    ``deck_file`` -- reaches ``func`` with its arguments untouched.
    """
    signature = inspect.signature(func)

    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        bound = signature.bind(*args, **kwargs)
        if extract_runset.is_user_deck_run(
            _argument(bound, "engine"), _argument(bound, "deck_file")
        ):
            extract_runset.refuse_user_deck_unsupported(
                {
                    param: _argument(bound, param)
                    for param in extract_runset.USER_DECK_REFUSED_FLAG_BY_PARAM
                }
            )
            if _argument(bound, "deck_name") is not None:
                raise ExtractError(
                    "--deck and --deck-file are mutually exclusive under "
                    "--engine klayout: --deck-file is a deck module that "
                    "supplies the deck (omit --deck)"
                )
            try:
                user_deck = load_user_deck(_argument(bound, "deck_file"))
            except UserDeckError as exc:
                raise ExtractError(str(exc)) from exc
            bound.arguments["deck_name"] = user_deck.name
            bound.arguments["deck_file"] = None
            with registered_user_deck(user_deck):
                return func(*bound.args, **bound.kwargs)
        return func(*args, **kwargs)

    return wrapper


def rerun_deck_module(
    committed: Mapping[str, Any], report_path: str
) -> tuple[str | None, dict[str, Any] | None]:
    """The deck module a committed report was made with, for
    ``klt extract --check --rerun`` (issue #11060).

    Returns ``(path, None)`` when the file still hashes to the recorded
    ``provenance.deck.content_hash`` and may therefore be imported again;
    ``(None, result)`` when it does not -- ``result`` is the drifted payload
    to return *instead of re-running*, because importing an edited module
    would execute code the report never vouched for; and ``(None, None)``
    for a report made with a built-in deck (or by the runset engine, whose
    ``deck_file`` is a runset). A deck module that cannot be located is the
    same clean "not found" error a fresh run gives.
    """
    deck_file = committed.get("deck_file")
    if deck_file is None or committed.get("engine") == extract_runset.RUNSET_ENGINE:
        return None, None
    resolved = resolve_committed_path(deck_file, report_path=report_path)
    if resolved is None or not os.path.isfile(resolved):
        raise ExtractError(f"--deck-file not found: {resolved or deck_file}")
    recorded = get_path(committed, ("provenance", "deck", "content_hash"))
    live = user_deck_content_hash(resolved)
    if live == recorded:
        return resolved, None
    return None, rerun_not_run_result(
        report_path,
        field=_DECK_HASH_FIELD,
        committed=recorded,
        fresh=live,
        reason=(
            f"the deck module {deck_file} no longer hashes to the recorded "
            f"{_DECK_HASH_FIELD}, so it was not imported and the extraction "
            "was not re-run"
        ),
    )
