"""Load and scope a file deck around ``run_extract`` for fresh runs and replays.
The cheap ``--check`` verifier lives in ``extract_runset_flags``.
"""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable
from typing import Any

from . import extract_runset_flags
from .decks.user_deck import (
    UserDeckError,
    open_user_deck,
    registered_user_deck,
)
from .extract_base import ExtractError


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
    refused by name (:data:`extract_runset_flags.USER_DECK_REFUSED_FLAG_BY_PARAM`).

    Every other call -- a built-in deck, or the runset engine with its own
    ``deck_file`` -- reaches ``func`` with its arguments untouched.
    """
    signature = inspect.signature(func)

    @functools.wraps(func)
    @registered_user_deck(None)
    def wrapper(*args: Any, **kwargs: Any) -> dict[str, Any]:
        bound = signature.bind(*args, **kwargs)
        if extract_runset_flags.is_user_deck_run(
            _argument(bound, "engine"), _argument(bound, "deck_file")
        ):
            extract_runset_flags.refuse_user_deck_unsupported(
                {
                    param: _argument(bound, param)
                    for param in extract_runset_flags.USER_DECK_REFUSED_FLAG_BY_PARAM
                }
            )
            if _argument(bound, "deck_name") is not None:
                raise ExtractError(
                    "--deck and --deck-file are mutually exclusive under "
                    "--engine klayout: --deck-file is a deck module that "
                    "supplies the deck (omit --deck)"
                )
            try:
                with (
                    open_user_deck(
                        _argument(bound, "deck_file"),
                        pin=bound.arguments.get("_deck_pin"),
                    ) as deck,
                    registered_user_deck(deck),
                ):
                    bound.arguments["deck_name"] = deck.name
                    bound.arguments["deck_file"] = None
                    return func(*bound.args, **bound.kwargs)
            except UserDeckError as exc:
                raise ExtractError(str(exc)) from exc
        if bound.arguments.get("_deck_pin") is not None and (
            _argument(bound, "engine") == extract_runset_flags.DEFAULT_ENGINE
        ):
            raise ExtractError("a deck module replay pin requires --deck-file")
        return func(*args, **kwargs)

    return wrapper
