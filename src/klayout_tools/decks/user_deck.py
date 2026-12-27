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

Loading a deck module executes its Python code. :func:`open_user_deck` hashes
and compiles the same source buffer. A replay verifies that buffer against
its report before compilation. Cheap ``--check`` only hashes the file.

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
from contextvars import ContextVar
from dataclasses import dataclass
from importlib.machinery import SourceFileLoader
from pathlib import Path
from typing import Any
from uuid import uuid4

from .. import _warn
from .._digest import content_hash_bytes
from .._process_output import discard_process_output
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
    to ``base_dir`` (the current directory by default). The one rule for every
    form of a deck module (flag, request field, MCP argument): ``..`` is never
    folded lexically, so the OS follows a symlink before the ``..`` after it."""
    if not isinstance(path, (str, os.PathLike)):
        raise UserDeckError("--deck-file must be a path string")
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
    return _validated_name(stem, path)


def _validated_name(stem: str, path: str) -> str:
    if not isinstance(stem, str) or not stem.isidentifier() or keyword.iskeyword(stem):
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


@dataclass(frozen=True)
class DeckPin:
    """Identity recorded by the original run, including a symlink's logical name."""

    name: str
    content_hash: str | None


class DeckChanged(Exception):
    """The source read by the executor differs from the report's pin."""

    def __init__(self, pin: DeckPin, actual: str):
        super().__init__(pin, actual)  # The LVS worker transports this exception.
        self.pin = pin
        self.actual = actual


@contextlib.contextmanager
def open_user_deck(
    path: str, *, base_dir: str | None = None, pin: DeckPin | None = None
) -> Iterator[UserDeck]:
    """Read, optionally verify, and execute one source buffer for this run."""
    given = resolve_deck_file(path, base_dir)
    if not os.path.isfile(given):
        raise UserDeckError(f"--deck-file not found: {given}")
    resolved = os.path.realpath(given)
    name = deck_name_for(given) if pin is None else _validated_name(pin.name, resolved)
    try:
        source = Path(resolved).read_bytes()
    except OSError as exc:
        raise UserDeckError(
            f"--deck-file {resolved!r} could not be read: {exc}"
        ) from exc
    digest = content_hash_bytes(source)
    if pin is not None and pin.content_hash != digest:
        raise DeckChanged(pin, digest)

    # Dataclasses with string annotations consult sys.modules during import.
    # Give even simultaneous loads of the same stem independent namespaces.
    module_name = f"{_MODULE_PREFIX}{uuid4().hex}.{name}"
    spec = importlib.util.spec_from_loader(
        module_name, SourceFileLoader(module_name, resolved)
    )
    assert spec is not None  # A SourceFileLoader always supplies a spec.
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        try:
            with contextlib.ExitStack() as streams:
                # The JSON CLI and its LVS worker both arm warning deferral.
                # Reserve stdout for the report and stderr for its error envelope.
                if _warn.is_armed():
                    streams.enter_context(discard_process_output())
                # Compiling warns too (``SyntaxWarning``), so it is inside.
                code = compile(source, resolved, "exec", dont_inherit=True)
                # The deck is executable Python. Execute the bytes we hashed.
                exec(code, module.__dict__)  # noqa: S102
                value = getattr(module, DECK_ATTRIBUTE, None)
        except (Exception, SystemExit) as exc:
            raise UserDeckError(
                f"--deck-file {resolved!r} could not be imported: "
                f"{type(exc).__name__}: {exc}"
            ) from exc
        deck = _extraction_deck(value, resolved)
        yield UserDeck(name, resolved, deck, digest.removeprefix("sha256:"))
    finally:
        sys.modules.pop(module_name, None)


def load_user_deck(path: str, *, base_dir: str | None = None) -> UserDeck:
    """Load a deck without registering it for extraction."""
    with open_user_deck(path, base_dir=base_dir) as deck:
        return deck


def _extraction_deck(deck: object, resolved: str) -> ExtractionDeck:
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
    return deck


_CURRENT_DECK: ContextVar[UserDeck | None] = ContextVar("user_deck", default=None)


def registered_decks() -> dict[str, ExtractionDeck]:
    """The deck available to lookups within this invocation."""
    deck = _CURRENT_DECK.get()
    return {} if deck is None else {deck.name: deck.deck}


def registered_deck(name: object) -> UserDeck | None:
    deck = _CURRENT_DECK.get()
    return deck if deck is not None and deck.name == name else None


@contextlib.contextmanager
def registered_user_deck(deck: UserDeck | None) -> Iterator[None]:
    """Bind this call's deck and restore the enclosing call on every exit."""
    token = _CURRENT_DECK.set(deck)
    try:
        yield
    finally:
        _CURRENT_DECK.reset(token)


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
