"""Native-engine deck resolution for ``klt drc`` (issue #4002).

Split out of :mod:`klayout_tools.cli.drc_cmd` to keep that module under its
per-file size ceiling.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import Any

from .. import pdk
from .._drc_gf180_3lm import configure_prelude
from ..drc import KLAYOUT_ENGINE_DEFAULT_TIMEOUT_S, DrcError
from ..drc_deck_define import validated_defines
from ..pdk_native_drc import (
    OPT_IN_OFF_VALUES,
    OPT_IN_SIBLING_DECKS,
    native_drc_main_script,
    native_drc_sibling_deck,
)
from ..pdk_root_token import expand_pdk_root_token_suffix, place_pdk_root_token
from . import _request_document as reqdoc
from ._parsing import parse_deck_options


def _family_variant(args: argparse.Namespace) -> tuple[str | None, str | None]:
    """``(variant, error)``: the PDK variant constrained to ``--deck``'s family
    (issue #5211). ``error`` carries the :class:`pdk.PdkNotFoundError` message
    when no install of the deck's family exists (or ``--pdk`` is another
    family); a deck-less or unknown-family request is unconstrained."""
    deck_name = getattr(args, "deck", None)
    if not deck_name:
        return args.pdk, None
    try:
        info = pdk.find_pdk_for_deck(deck_name, variant=args.pdk, root=args.pdk_root)
    except pdk.PdkNotFoundError as exc:
        return None, str(exc)
    return info.get("variant", args.pdk), None


def native_family_error(args: argparse.Namespace) -> str | None:
    """Why the native engine cannot run for ``--deck`` (issue #5211), or
    ``None``. ``--deck-file`` bypasses the constraint."""
    if args.deck_file is not None:
        return None
    return _family_variant(args)[1]


def no_deck_message(args: argparse.Namespace) -> str:
    """The ``DrcError`` text for ``--engine klayout`` finding no deck script."""
    family_error = native_family_error(args)
    if family_error is not None:
        return f"no PDK-native klayout DRC deck: {family_error}"
    return (
        "no PDK-native klayout DRC deck script found for this PDK "
        "variant -- pass --deck-file to point at one directly (see "
        "docs/cli/drc.md, 'Engine' -> 'klayout')"
    )


def _opt_in_sibling(
    variant: str | None, root: str | None, deck_vars: dict[str, str]
) -> tuple[str, dict[str, str]] | None:
    """``(sibling_deck_file, effective_deck_vars)`` for the sibling deck a
    truthy ``--deck-var`` opts into (issue #9294), or ``None`` to keep the
    default resolution. The effective globals are the entry's defaults with
    the caller's own globals merged over them, so an explicit value wins.

    ``variant``/``root`` resolve exactly as they do for the variant-named
    deck, so the opt-in keys on the variant that deck comes from: a variant
    with no entry, or the global unset or explicitly off, changes nothing.
    Raises :class:`DrcError` when the opt-in is requested and the resolved
    install ships no readable sibling.
    """
    if not deck_vars:
        return None
    info = pdk.find_pdk(variant=variant, root=root)
    entry = OPT_IN_SIBLING_DECKS.get(info["variant"])
    if entry is None:
        return None
    requested = deck_vars.get(entry["global"])
    if requested is None or requested.lower() in OPT_IN_OFF_VALUES:
        return None
    sibling = native_drc_sibling_deck(
        entry["sibling"], variant=info["variant"], root=root
    )
    if sibling is None:
        raise DrcError(
            f"--deck-var {entry['global']}={requested} selects the PDK-native "
            f"deck {entry['sibling']!r} for {info['variant']}, but the resolved "
            f"install ({info['root']}) ships no readable {entry['sibling']} in "
            "its KLayout DRC deck directory. Pass --deck-file <path> to point "
            "at a deck directly (see docs/cli/drc.md, 'Engine' -> 'klayout')"
        )
    return sibling, {**entry["deck_vars_defaulted"], **deck_vars}


def request_deck_file(
    request: dict[str, Any], resolve: Callable[[str], str | None]
) -> str | None:
    """A request document's ``deck_file`` for ``args.deck_file`` (issue
    #11018): a ``$PDK_ROOT/`` token is kept, unbraced and with the ``$VAR``s
    after it expanded (issue #11043), for :func:`resolve_native_deck` to
    place -- against the request's own ``pdk_root`` exactly as
    ``--pdk-root`` pins the flag, and never joined onto the document's
    directory -- and any other value goes through ``resolve``, the path
    resolution every other request field gets."""
    token = expand_pdk_root_token_suffix(
        reqdoc.get_str(request, "deck_file", verb="drc", error_cls=DrcError)
    )
    return token if token is not None else resolve("deck_file")


def deck_timeout_s(args: argparse.Namespace) -> float:
    """The ``klayout`` subprocess budget a local run launches with:
    ``--timeout-s`` / request ``timeout_s`` when stated, else
    :data:`~klayout_tools.drc.KLAYOUT_ENGINE_DEFAULT_TIMEOUT_S`.

    The parser default is ``None``, never that default, so a stated ``300``
    and an unstated budget are distinguishable: ``--backend batch`` derives
    the latter from ``--batch-timeout-s`` (:mod:`klayout_tools.drc_batch`)
    instead of forwarding the local default (issue #11420)."""
    timeout_s = args.timeout_s
    return KLAYOUT_ENGINE_DEFAULT_TIMEOUT_S if timeout_s is None else timeout_s


def check_define_engine(args: argparse.Namespace) -> None:
    """Refuse ``--deck-define`` under ``--engine curated``, which launches no
    native deck to override (issue #11721): an error, never a silent no-op."""
    if getattr(args, "deck_define", None) is not None and args.engine == "curated":
        raise DrcError("--deck-define requires --engine klayout or both")


def deck_defines(args: argparse.Namespace) -> dict[str, str] | None:
    """``--deck-define NAME=VALUE`` (issue #11721) as the mapping the native
    engine derives the launched deck from, or ``None`` when none was given.
    Parsed by the shared :func:`._parsing.parse_deck_options` like
    ``--deck-var``; the values are normalised by
    :func:`~klayout_tools.drc_deck_define.validated_defines`, so a name that
    is not a Ruby identifier or a value that is not ``true``/``false`` is a
    clean exit 1 before the deck is read."""
    raw = getattr(args, "deck_define", None)
    if raw is None:
        return None
    return validated_defines(parse_deck_options(raw, DrcError, flag="--deck-define"))


def resolve_native_deck(
    args: argparse.Namespace,
) -> tuple[str | None, dict[str, str], str | None, dict | None]:
    """Resolve ``(deck_file, deck_vars, min_klayout_version, native_deck)``
    for the native engine (issue #4002).

    ``--deck-file`` wins: a ``$PDK_ROOT/`` token in it is placed first, against
    ``--pdk-root`` alone when given, else the host's own roots (issue #11018),
    and the placed path is what runs. Otherwise an opt-in ``--deck-var`` (issue
    #9294, :data:`OPT_IN_SIBLING_DECKS`) selects the PDK's sibling deck with its
    defaulted sections merged under the caller's globals. Otherwise the
    variant-named deck (:func:`pdk.drc_deck_file`, unchanged for
    sky130/IHP) is tried, then the PDK's family main script (gf180mcu), whose
    default ``variant`` global and version floor apply unless the caller set
    them (``--deck-var`` and ``--min-klayout-version`` override).
    ``native_deck`` is the additive report block, ``None`` when the family
    script was not used.

    Repeatable ``--deck-var NAME=VALUE`` (issue #1302) becomes the
    ``deck_vars`` mapping the engine threads through as extra ``-rd`` script
    globals. It is parsed by the shared
    :func:`._parsing.parse_deck_options` (issue #6738), so ``klt drc``,
    ``klt lvs`` and ``klt extract`` accept one spelling and raise
    :class:`DrcError` (a clean exit 1) for a malformed entry. Only the
    klayout engine reaches this resolver, so under ``--engine curated`` the
    flag is ignored, not rejected -- the treatment ``--deck-file`` and
    ``--timeout-s`` get too.
    """
    deck_vars = parse_deck_options(args.deck_var, DrcError, flag="--deck-var") or {}
    min_version = args.min_klayout_version
    if args.deck_file is not None:
        explicit = place_pdk_root_token(args.deck_file, args.pdk_root)
        return explicit, deck_vars, min_version, None
    variant, error = _family_variant(args)
    if error is not None:
        return None, deck_vars, min_version, None
    sibling = _opt_in_sibling(variant, args.pdk_root, deck_vars)
    if sibling is not None:
        sibling_file, sibling_vars = sibling
        return sibling_file, sibling_vars, min_version, None
    deck_file = pdk.drc_deck_file(variant=variant, root=args.pdk_root)
    if deck_file is not None:
        return deck_file, deck_vars, min_version, None
    found = native_drc_main_script(variant=variant, root=args.pdk_root)
    if found is None:
        return None, deck_vars, min_version, None
    defaulted = {k: v for k, v in found["deck_vars"].items() if k not in deck_vars}
    deck_vars = {**defaulted, **deck_vars}
    floor_defaulted = min_version is None
    if floor_defaulted:
        min_version = found["min_klayout_version"]
    native = {
        "kind": found["kind"],
        "variant": found["variant"],
        "deck_file": found["deck_file"],
        "deck_vars_defaulted": defaulted,
        "min_klayout_version": min_version,
        "min_klayout_version_defaulted": floor_defaulted,
    }
    configure_prelude(native, deck_vars)
    return found["deck_file"], deck_vars, min_version, native


def attach_native_deck(result: dict, native: dict | None) -> dict:
    """Add the additive ``native_deck`` report block when one was resolved.

    Its ``deck_file`` is the ``$PDK_ROOT/<relative>`` token the native report
    itself recorded (issue #8493) whenever that report ran, so an
    ``--engine both`` envelope and its ``reports.native`` side agree."""
    if native is not None and isinstance(result, dict):
        side = (result.get("reports") or {}).get("native") or {}
        run = side.get("native_deck") if isinstance(side, dict) else None
        if isinstance(run, dict) and "deck_file" in run:
            native = {**native, "deck_file": run["deck_file"]}
        result["native_deck"] = {**native, **result.get("native_deck", {})}
    return result
