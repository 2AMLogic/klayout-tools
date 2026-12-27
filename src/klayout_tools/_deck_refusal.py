"""The deck registry's refusals of caller input.

``get_extraction_deck`` -- through the deck methods and RC-table lookups
behind it -- refuses a caller's ``deck_options`` entry or ``label_layers``
role by raising one of the two exceptions here. Each names that input in its
message, and each retains where, as :class:`RegistryRefusal` fields, so a
``klt --format text`` error line escapes just those without searching the
message for substrings (issues #10859, #10875).

Shared by ``decks/extraction.py`` and ``decks/parasitics.py``, which do not
reference one another (issue #1821), and by the error-line renderers. It stays
outside the ``decks`` package on purpose: every module stem there is reserved
from ``--deck-file`` user decks (``decks.deck_source_path``), so a sibling
added for shared plumbing would reject a deck file that used to run.
``klayout_tools.decks`` re-exports the two exceptions.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TypeVar

#: The subclass :meth:`RegistryRefusal.with_fields` is called on, and returns.
_Refusal = TypeVar("_Refusal", bound="RegistryRefusal")


class RegistryRefusal(Exception):
    """A registry refusal whose message interpolates the input it refuses.

    ``prefix`` / ``fields`` retain that input's positions in the message, so
    the ``klt --format text`` error line escapes just those, without searching
    the message for substrings (issues #10859, #10875). Both are empty on a
    refusal raised without them, which text leaves as it is.
    """

    prefix = ""
    fields: tuple[tuple[str, str], ...] = ()

    @classmethod
    def with_fields(
        cls: type[_Refusal], prefix: str, *fields: tuple[object, str]
    ) -> _Refusal:
        """Build the raw message from pairs of caller input and following prose.

        Retain the pairs so text rendering can escape just the inserted fields
        without searching the message for substrings (issue #10859).
        """
        # A saved report can supply a non-string JSON value. Keep its display
        # spelling in both the raw diagnostic and the fields for text rendering.
        text_fields = tuple((str(value), suffix) for value, suffix in fields)
        error = cls(prefix + "".join(value + suffix for value, suffix in text_fields))
        error.prefix = prefix
        error.fields = text_fields
        return error


class InvalidDeckOptionError(RegistryRefusal):
    """An unknown deck-option key or a value the deck does not accept.

    Built through :meth:`RegistryRefusal.with_fields`, which retains the deck
    name and the rejected key or value at their positions in the diagnostic,
    for text rendering (issue #10859).
    """


class InvalidLabelLayerError(RegistryRefusal):
    """Raised by :meth:`~klayout_tools.decks.ExtractionDeck.with_label_layers`
    (and so by :func:`~klayout_tools.decks.get_extraction_deck`) for a
    label-layer override naming a role this deck has no label slot for, or
    carrying a malformed ``(layer, datatype)`` pair (issue #2656).

    ``extract.py`` turns this into an
    :class:`~klayout_tools.extract.ExtractError` (a clean exit-1 message, not
    a traceback), the same treatment it already gives
    :class:`~klayout_tools.decks.UnknownExtractionDeckError` and
    :class:`InvalidDeckOptionError`. An unknown role is retained as fields,
    the way a rejected option is (issue #10875); the malformed-pair message
    quotes through ``repr`` and retains nothing.
    """


def refuse_unknown_label_roles(
    overrides: Mapping[str, tuple[int, int] | None],
    roles: tuple[str, ...],
    deck_name: str | None,
) -> None:
    """Raise :class:`InvalidLabelLayerError` naming every role in ``overrides``
    that ``roles`` does not name, or return when there is none.

    The message quotes ``deck_name`` first when given, then each unknown role
    in sorted order, then the roles the deck has; each of those is a retained
    field (issue #10875).
    """
    unknown = sorted(role for role in overrides if role not in roles)
    if not unknown:
        return
    # Each rejected role and the prose after it; the available list follows
    # the last.
    named = [(role, ", ") for role in unknown]
    named[-1] = (unknown[-1], f" (available: {', '.join(roles)})")
    prefix, head = (
        ("deck '", ((deck_name, "' has no label-layer role(s) named "),))
        if deck_name
        else ("this deck has no label-layer role(s) named ", ())
    )
    raise InvalidLabelLayerError.with_fields(prefix, *head, *named)
