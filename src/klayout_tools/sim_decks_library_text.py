"""What one read of a deck-list file says about libraries, and the selection
of one library section from it (:mod:`klayout_tools.sim_decks_closure`)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Site:
    """Where a directive stands: the unit-relative name of its file and its
    line there, for messages, and its place in the deck's own order -- the
    line path from the deck through its includes and library sections --
    which the results are listed by."""

    name: str
    index: int
    order: tuple[int, ...]


@dataclass(frozen=True)
class LibraryReference:
    """A ``.lib <file> <section>`` reference, expanded after the deck."""

    carrier: str
    site: Site
    target: str
    section: str
    library: str | None  # the library it is expanded from
    rooted: bool  # whether ngspice opened the carrier by an absolute name


@dataclass(frozen=True)
class Marker:
    """A ``.lib <section>`` line, or ``.endl`` (``None``)."""

    section: str | None


@dataclass(frozen=True, eq=False)
class Text:
    """What one read of a file says about libraries, in order. A repeated
    include shares it; ``eq=False`` keeps it hashable by identity."""

    items: tuple[LibraryReference | Marker | Text, ...]


#: ``None`` before the section, ``True`` inside it, ``False`` after it.
State = bool | None
Selections = dict[tuple[Text, str, State], tuple[Text, State]]


def select(
    text: Text, section: str, state: State, memo: Selections
) -> tuple[Text, State]:
    """The references of ``text`` inside ``section``, and the state after it.
    As ngspice does, take the first header of that name, up to the next
    ``.endl``. ``memo`` keeps shared includes shared."""
    key = (text, section, state)
    if key not in memo:
        chosen: list[LibraryReference | Text] = []
        for item in text.items:
            if isinstance(item, Marker):
                if state is None and item.section == section:
                    state = True
                elif state and item.section is None:
                    state = False
            elif isinstance(item, Text):
                inner, state = select(item, section, state, memo)
                if inner.items:
                    chosen.append(inner)
            elif state:
                chosen.append(item)
        memo[key] = (Text(tuple(chosen)), state)
    return memo[key]
