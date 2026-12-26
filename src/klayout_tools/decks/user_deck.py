"""A user-supplied extraction deck: ``klt extract --deck-file <deck.py>``
(issue #11060).

The pip engine could only run the decks compiled into the package, so a
private or unlisted process had to go through ``--engine klayout-runset``
-- the standalone ``klayout`` binary, an ``X`` call per device and a
reduced ``klt lvs`` option set. A **deck module** gives it the built-in
decks' own path instead: a Python file that defines ``EXTRACTION_DECK``, an
:class:`~klayout_tools.decks.ExtractionDeck` or
:class:`~klayout_tools.decks.FinFETExtractionDeck` built exactly as
``decks/sky130.py`` or ``decks/asap7.py`` builds theirs.

The file is imported and **registered for the current run under its file
stem**: ``my_deck.py`` is deck ``my_deck``, so every
:func:`~klayout_tools.decks.get_extraction_deck` call the extractors and
``klt lvs`` already make resolves it unchanged, and nothing downstream has
to learn that the deck came from a file. The registration lasts exactly as
long as :func:`registered_user_deck`'s ``with`` block (or, for ``klt lvs``,
the ``run_lvs`` compare, in whichever process runs it): it never joins the
build-time registries
:func:`~klayout_tools.decks.deck_names` /
:func:`~klayout_tools.decks.known_extraction_deck_names` list, which
describe what this install ships.

**Loading a deck module runs its Python code.** There is no sandbox and no
data format: the file is trusted the way the built-in decks are. That is why
:func:`load_user_deck` hashes the file *before* importing it, and why every
``--check`` path (:func:`user_deck_content_hash`) hashes without importing
-- a committed report is verified against bytes, never by executing them.
``--check --rerun`` refuses to import an edited module for the same reason.

A stem that is not a Python identifier, names a built-in deck or names a
``klayout_tools.decks`` sibling module is refused: it would shadow a deck
(``deck_source_path`` resolves a stem to a sibling ``<stem>.py``, which is
also what would hash the wrong file for provenance).
"""

from __future__ import annotations

import contextlib
import importlib.util
import keyword
import os
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from types import ModuleType
from typing import Any

from .extraction import ExtractionDeck

#: The module-level name a deck file assigns its deck to -- the same name
#: every built-in deck module uses.
DECK_ATTRIBUTE = "EXTRACTION_DECK"

#: Prefix of the ``sys.modules`` key a deck file is executed under, so a
#: module defining a dataclass can resolve its own annotations.
_MODULE_PREFIX = "klt_user_deck."


class UserDeckError(Exception):
    """A deck file could not be used: missing, badly named, failing to
    import, or not defining a usable ``EXTRACTION_DECK``. ``extract.py`` and
    ``lvs.py`` re-raise it as their own ``ExtractError``/``LvsError``."""


@dataclass(frozen=True)
class UserDeck:
    """A loaded deck module: the name it is registered under (its file
    stem), the resolved file, the deck itself and the file's bare SHA-256
    -- taken before the import, so the recorded hash is of the bytes that
    ran."""

    name: str
    path: str
    deck: ExtractionDeck
    sha256: str


def resolve_deck_file(path: str, base_dir: str | None = None) -> str:
    """``path`` with ``~`` and ``$VAR`` expanded and a relative value joined
    to ``base_dir`` (the current directory by default) -- the convention a
    ``--deck-file`` flag follows on both verbs."""
    expanded = os.path.expanduser(os.path.expandvars(path))
    if os.path.isabs(expanded):
        return expanded
    return os.path.join(base_dir or os.getcwd(), expanded)


def deck_name_for(path: str) -> str:
    """The deck name a deck file registers under: its file stem, which must
    be a ``.py`` file whose stem is a Python identifier naming neither a
    built-in deck nor a ``klayout_tools.decks`` sibling module."""
    stem, ext = os.path.splitext(os.path.basename(path))
    if ext != ".py":
        raise UserDeckError(
            f"--deck-file {path!r} is not a Python file: a deck module is a "
            ".py file that defines EXTRACTION_DECK"
        )
    if not stem.isidentifier() or keyword.iskeyword(stem):
        raise UserDeckError(
            f"--deck-file {path!r}: the file stem {stem!r} cannot name a "
            "deck -- a deck is named after its file, so the stem must be a "
            "Python identifier (e.g. my_deck.py for deck 'my_deck')"
        )
    from . import deck_names, deck_source_path

    if stem in deck_names() or deck_source_path(stem) is not None:
        raise UserDeckError(
            f"--deck-file {path!r}: the file stem {stem!r} is the name of a "
            "built-in deck or of a klayout_tools.decks module -- rename the "
            "file; its stem is the deck's name and must not shadow either"
        )
    return stem


def user_deck_content_hash(path: str | None) -> str | None:
    """The ``sha256:``-prefixed digest of the deck file at ``path`` (``None``
    when it cannot be read), for ``--check``. Never imports the file."""
    from .._digest import content_hash

    return content_hash(path)


def load_user_deck(path: str, *, base_dir: str | None = None) -> UserDeck:
    """Import the deck module at ``path`` and return it as a :class:`UserDeck`.

    The file is resolved (:func:`resolve_deck_file`), named
    (:func:`deck_name_for`), hashed and only then imported, so a file that
    fails to import is never mistaken for one that ran. Raises
    :class:`UserDeckError` for a missing file, a bad stem, any exception the
    module raises, a module with no ``EXTRACTION_DECK``, or one whose
    ``EXTRACTION_DECK`` is not an :class:`ExtractionDeck`.
    """
    resolved = resolve_deck_file(path, base_dir)
    if not os.path.isfile(resolved):
        raise UserDeckError(f"--deck-file not found: {resolved}")
    name = deck_name_for(resolved)
    from .._digest import sha256_file

    digest = sha256_file(resolved)
    module = _import_deck_module(resolved, name)
    deck = getattr(module, DECK_ATTRIBUTE, None)
    if deck is None:
        raise UserDeckError(
            f"--deck-file {resolved!r} defines no {DECK_ATTRIBUTE}: the "
            "module must assign an ExtractionDeck or FinFETExtractionDeck "
            "to that name, as the built-in decks do (klayout_tools.decks)"
        )
    if not isinstance(deck, ExtractionDeck):
        raise UserDeckError(
            f"--deck-file {resolved!r}: {DECK_ATTRIBUTE} must be an "
            "ExtractionDeck or FinFETExtractionDeck instance "
            f"(got {type(deck).__name__})"
        )
    return UserDeck(name=name, path=resolved, deck=deck, sha256=digest or "")


def _import_deck_module(path: str, name: str) -> ModuleType:
    """Execute the deck file under its own module name and return it.

    The module stays registered in ``sys.modules`` under
    ``klt_user_deck.<name>`` (a later load of the same stem replaces it) so
    a dataclass the file defines can resolve its annotations. Bytecode is
    not written beside the user's file.
    """
    spec = importlib.util.spec_from_file_location(f"{_MODULE_PREFIX}{name}", path)
    if spec is None or spec.loader is None:
        raise UserDeckError(
            f"--deck-file {path!r} could not be read as a Python module"
        )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    write_bytecode = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(module)
    except Exception as exc:
        raise UserDeckError(
            f"--deck-file {path!r} could not be imported: {type(exc).__name__}: {exc}"
        ) from exc
    finally:
        sys.dont_write_bytecode = write_bytecode
    return module


_REGISTERED: dict[str, UserDeck] = {}


def registered_decks() -> dict[str, ExtractionDeck]:
    """Every deck module registered for the current run, by name -- what
    :func:`klayout_tools.decks.get_extraction_deck` resolves over the
    built-in decks."""
    return {name: deck.deck for name, deck in _REGISTERED.items()}


def registered_deck(name: object) -> UserDeck | None:
    """The :class:`UserDeck` registered under ``name`` for the current run,
    or ``None`` when ``name`` is no deck module's stem."""
    return _REGISTERED.get(name) if isinstance(name, str) else None


@contextlib.contextmanager
def registered_user_deck(deck: UserDeck) -> Iterator[UserDeck]:
    """Register ``deck`` under its name for the duration of the ``with``
    block, replacing any earlier registration of that name and removing it
    again however the block exits."""
    register_user_deck(deck)
    try:
        yield deck
    finally:
        _REGISTERED.pop(deck.name, None)


def register_user_deck(deck: UserDeck) -> None:
    """Register ``deck`` under its name until
    :func:`clear_registered_user_decks` runs -- the form for a caller whose
    body cannot hold a ``with`` block (``klt lvs``, whose request names the
    deck module only once the request document is loaded)."""
    _REGISTERED[deck.name] = deck


def clear_registered_user_decks() -> None:
    """Drop every deck module registered for the current run."""
    _REGISTERED.clear()


def resolved_deck_source(name: object) -> str | None:
    """The file behind deck ``name``: a registered deck module's, else the
    built-in deck's own primary module
    (:func:`klayout_tools.decks.deck_source_path`)."""
    deck = registered_deck(name)
    if deck is not None:
        return deck.path
    from . import deck_source_path

    return deck_source_path(name) if isinstance(name, str) else None


def deck_provenance_overrides(deck_name: object) -> dict[str, Any]:
    """:func:`klayout_tools._provenance.build_provenance` keyword arguments
    that pin ``provenance.deck.content_hash`` of the deck module registered
    under ``deck_name`` to its hash as taken before the import -- or ``{}``
    for a built-in deck, whose call is byte-identical to before. Pass
    :func:`resolved_deck_source` as that call's ``deck_path``."""
    deck = registered_deck(deck_name)
    if deck is None:
        return {}
    return {"deck_sha256": deck.sha256}


def deck_provenance_fixup(
    provenance: dict[str, Any], deck_name: object
) -> dict[str, Any]:
    """``provenance`` with ``deck.released`` pinned to ``false`` when
    ``deck_name`` is a registered deck module: no release ships a user file,
    whatever the deck history table says. Any other block comes back
    unchanged."""
    if registered_deck(deck_name) is not None and isinstance(
        provenance.get("deck"), dict
    ):
        provenance["deck"]["released"] = False
    return provenance
