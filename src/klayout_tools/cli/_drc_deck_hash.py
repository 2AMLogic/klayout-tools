"""``klt drc --print-deck-hash``: the deck a request resolves, without a run
(issue #11421).

``klt deck hash`` identifies a built-in deck by name. The ``klayout``
engine's deck is whichever script the request's ``--pdk``/``--deck``/
``--deck-file``/``--deck-var`` resolve on this host, so only the resolving
klt can name it: a batch DRC job asks the runner's klt for it before the
deck runs (:mod:`klayout_tools._drc_batch_deck_pin`), and a pinned hash the
runner cannot honour fails in seconds instead of after the whole run. A
``--deck-define`` override leaves the hash the installed deck's (the pin
names the deck, not the scratch copy) and is validated here for the same
reason (issue #11721).
"""

from __future__ import annotations

import argparse
import os

from .. import pdk
from .._paths import looks_like_request_document
from .._provenance import UnknownProvenanceDeckError, deck_block, deck_identity
from ..drc import DrcError
from ..drc_deck_define import validate_deck_defines
from . import _drc_native as native_deck
from .output import emit_error, emit_success

#: The modes that read no deck the way a run does.
_INCOMPATIBLE = (
    ("--check", "check"),
    ("--rerun", "rerun"),
    ("--list-rules", "list_rules"),
    ("--list-rule-categories", "list_rule_categories"),
)


def maybe_run(args: argparse.Namespace) -> int | None:
    """The exit code of ``klt drc --print-deck-hash``, or ``None`` without the
    flag: a deck hash is resolved where the request is, so this precedes the
    backend dispatch and never submits a job."""
    if not args.print_deck_hash:
        return None
    try:
        payload = _resolve(args)
    except DrcError as exc:
        return emit_error("drc", str(exc), args.format, **vars(exc))
    except (pdk.PdkNotFoundError, UnknownProvenanceDeckError) as exc:
        return emit_error("drc", str(exc), args.format)
    emit_success(payload, args.format, _print_text)
    return 0


def _print_text(payload: dict) -> None:
    """The lines ``klt deck hash`` prints for the same payload."""
    released = payload["released"]
    print(f"deck: {payload['deck']}")
    print(f"content_hash: {payload['content_hash']}")
    print(f"released: {released if released is not None else 'unknown'}")


def _resolve(args: argparse.Namespace) -> dict:
    """``klt deck hash``'s flat payload for the deck ``args`` resolves. The
    positional is the request -- a document, or a layout plus the selection
    flags -- exactly as a run takes it; every other field is ignored and the
    layout is not read."""
    from . import drc_cmd  # runtime import: drc_cmd imports this module

    given = [flag for flag, dest in _INCOMPATIBLE if getattr(args, dest, None)]
    if given:
        raise DrcError(f"{', '.join(given)} is not supported with --print-deck-hash")
    if args.file is not None and looks_like_request_document(args.file):
        args = drc_cmd._apply_request(args)
    if args.engine == "both":
        raise DrcError(
            "--print-deck-hash is not supported with --engine both: the "
            "cross-check runs two decks -- name one with --engine klayout or "
            "--engine curated"
        )
    native_deck.check_define_engine(args)
    block: dict | None
    if args.engine == "curated":
        if not args.deck:
            raise DrcError("argument --deck is required for --engine curated")
        block = deck_identity(args.deck)
    else:
        defines = native_deck.deck_defines(args)
        deck_file, _, _, _ = native_deck.resolve_native_deck(args)
        name = os.path.basename(deck_file) if deck_file is not None else None
        block = deck_block(name, deck_file)
        if block is None or deck_file is None:
            raise DrcError(native_deck.no_deck_message(args))
        # The pin names the installed deck; a --deck-define the runner cannot
        # honour fails here, before the whole run (issue #11721).
        validate_deck_defines(deck_file, defines)
    return {
        "schema_version": 1,
        "deck": block["name"],
        "content_hash": block["content_hash"],
        "released": block["released"],
    }
