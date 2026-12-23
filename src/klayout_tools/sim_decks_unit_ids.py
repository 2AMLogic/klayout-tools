"""Deck-list unit ids that would share one unit directory (issue #10418).

A deck unit's ``id`` is its directory name under the output directory
(``<outdir>/<id>/``). The planner used to refuse exact repeats only, so ``A``
and ``a`` were both accepted. On a case-insensitive filesystem (the macOS
default; Windows and SMB shares) the two are one directory: the later unit's
run removed and recreated it, the earlier unit's outputs were gone, and the
report still listed both units as ``pass`` with their declared ``outputs``.

The planner refuses ids that match under plain ``casefold()`` or Unicode's
canonical caseless match (NFD, ``casefold()``, NFD). The canonical comparison
also catches the precomposed and decomposed spellings of ``é``, which can
name one directory on APFS. Both comparisons are needed because decomposing
before folding can reorder combining marks in Greek ids. The planner uses
the same rules on every filesystem and backend.

The filesystem may recognize a case pair newer than Python's Unicode tables.
The planner therefore refuses even a single id containing a code point that
the running Python classifies as unassigned (category ``Cn``).

The match is wider than some filesystems' own (``straße`` and ``STRASSE``
match), which only refuses a pair that would have been safe there. Uppercasing
maps dotless ``ı`` (U+0131) and ``i`` to the same ``I``, so a filesystem
that folds names through an uppercase table can merge those two, and this
comparison keeps them apart.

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


class DeckIdClaims:
    """Index the original spelling and location of each id in one request."""

    def __init__(self) -> None:
        self._by_casefold: dict[str, tuple[str, str]] = {}
        self._by_canonical: dict[str, tuple[str, str]] = {}

    def claim(self, unit_id: str, where: str) -> None:
        for char in unit_id:
            if unicodedata.category(char) == "Cn":
                raise SimError(
                    f"{where}.id ({unit_id!a}) contains U+{ord(char):04X}, which "
                    "is unassigned in this Python's Unicode "
                    f"{unicodedata.unidata_version} tables -- use assigned characters"
                )
        folded = unit_id.casefold()
        canonical = _caseless_key(unit_id)
        earlier = self._by_casefold.get(folded) or self._by_canonical.get(canonical)
        if earlier is None:
            self._by_casefold[folded] = self._by_canonical[canonical] = (where, unit_id)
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
