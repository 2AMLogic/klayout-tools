"""Deck-list unit ids that would share one unit directory (issue #10418).

A deck unit's ``id`` is its directory name under the output directory
(``<outdir>/<id>/``). The planner used to refuse exact repeats only, so ``A``
and ``a`` were both accepted. On a case-insensitive filesystem (the macOS
default; Windows and SMB shares) the two are one directory: the later unit's
run removed and recreated it, the earlier unit's outputs were gone, and the
report still listed both units as ``pass`` with their declared ``outputs``.

:func:`claim_deck_id` is the planner's uniqueness check. Two ids are one id
when they are a *canonical caseless match* (Unicode D145): equal after NFD,
``casefold()`` and NFD again, which is the comparison :mod:`output_lock`
makes for a name on a case-insensitive filesystem. Deck ids are not limited
to ASCII (any single path segment is accepted), so letter case is not the
only difference such a filesystem can ignore: the precomposed and the
decomposed spelling of ``é`` are distinct strings that ``casefold()`` alone
keeps apart, and Apple documents APFS as treating them as one name. A
matching pair is refused on every filesystem and every backend, so whether a
request is valid does not depend on the host it is submitted from.

The match is wider than some filesystems' own (``straße`` and ``STRASSE``
match), which only refuses a pair that would have been safe there. It is
narrower in one measured case: uppercasing maps dotless ``ı`` (U+0131) and
``i`` to the same ``I``, so a filesystem that folds names through an
uppercase table can merge those two, and this comparison keeps them apart.

Imports :mod:`sim_errors` at load time; :mod:`sim_decks` imports this module
at load time.
"""

from __future__ import annotations

import unicodedata

from .sim_errors import SimError


def _caseless_key(unit_id: str) -> str:
    """``unit_id``'s canonical caseless form: NFD, ``casefold()``, NFD."""
    folded = unicodedata.normalize("NFD", unit_id).casefold()
    return unicodedata.normalize("NFD", folded)


def claim_deck_id(seen: dict[str, tuple[str, str]], unit_id: str, where: str) -> None:
    """Record the deck id declared at ``where``, refusing one an earlier deck
    already took -- exactly, or as a canonical caseless match.

    ``seen`` maps each claimed id's caseless form to the ``(where, id)`` that
    claimed it; the planner keeps one per request. The refusal of a match
    names both entries, and prints both ids with non-ASCII characters escaped:
    two spellings of one accented letter are otherwise the same on screen.
    """
    key = _caseless_key(unit_id)
    earlier = seen.get(key)
    if earlier is None:
        seen[key] = (where, unit_id)
        return
    earlier_where, earlier_id = earlier
    if earlier_id == unit_id:
        raise SimError(
            f"{where}.id ({unit_id!r}) duplicates an earlier deck id -- "
            "unit ids must be unique"
        )
    difference = "letter case"
    if not (unit_id.isascii() and earlier_id.isascii()):
        difference = "letter case or Unicode normalization"
    raise SimError(
        f"{where}.id ({unit_id!a}) differs only by {difference} from "
        f"{earlier_where}.id ({earlier_id!a}): a unit id names the unit's "
        "directory under the output directory, and on a case-insensitive "
        "filesystem the two can be one directory -- give each deck a distinct "
        "id"
    )
