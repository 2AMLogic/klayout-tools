"""Run a PDK-native deck with one of its hard-coded constants overridden:
``klt drc --engine klayout --deck-define NAME=VALUE`` (issue #11721).

``--deck-var`` reaches only ``-rd`` globals. A deck that gates its rule
sections on Ruby constants is out of its reach -- sky130A's default
``sky130A.lydrc`` ships ``FEOL = false`` and reads no ``$feol`` -- so a
``--deck-var feol=true`` beside it was accepted, recorded under
``provenance.deck.options`` and had no effect, and the only route that worked
was a hand-edited copy of the installed deck. This module derives that copy:
the named constants' literals replaced in the deck's own text, written to the
run's scratch directory for ``klayout -r`` to launch instead of the installed
file, which is never written. ``provenance.deck.defines`` records the source
deck's hash, the derived deck's hash and each exact change with its line.

Only what the flag can honour is accepted, and every refusal is a
:class:`klayout_tools.drc.DrcError` before anything launches:

- the value is a Ruby boolean literal, ``true`` or ``false``;
- the name is a Ruby identifier assigned exactly once in the deck, as
  ``NAME = true`` or ``NAME = false`` and nothing else, at the start of a
  line -- not a comparison, an ``op=`` assignment, a namespaced constant or a
  comment. A deck that sets a switch in both branches of an ``if``
  (``sky130A_mr.drc``'s ``FEOL``) is refused, and so is a name the deck
  assigns to anything but a lone boolean literal (``sky130A.lydrc``'s
  ``backend_flow = AL``);
- the deck is a single file: the derived copy lives in a scratch directory,
  where a ``# %include`` or ``__dir__``-relative include would not resolve.

A static text rewrite, not a Ruby parser. The exactly-once rule is what keeps
it honest, and each change's line number is recorded so a reviewer can read
the rewrite off the deck.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from ._digest import content_hash_bytes
from .drc import DrcError
from .pdk_native_drc import gf180_main_path

FLAG = "--deck-define"

_SEE_DOCS = (
    " See docs/cli/drc.md, 'Engine' -> 'klayout' -> 'Overriding a deck constant'."
)

_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


@dataclass(frozen=True)
class DeckDefineChange:
    """One constant rewritten: ``name``, the literal it held (``from_value``)
    and the literal it holds now (``to_value``), at 1-based ``line``."""

    name: str
    from_value: str
    to_value: str
    line: int

    def as_record(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "from": self.from_value,
            "to": self.to_value,
            "line": self.line,
        }


@dataclass(frozen=True)
class DerivedDeck:
    """What ``klayout -r`` launches for ``source``: ``source`` itself when
    nothing is overridden (``changes`` empty), else the derived ``path``."""

    source: str
    path: str
    changes: tuple[DeckDefineChange, ...] = ()
    source_content_hash: str | None = None
    launched_content_hash: str | None = None


def validated_defines(defines: Mapping[str, str] | None) -> dict[str, str]:
    """``defines`` with each value normalised to Ruby's ``true``/``false``.

    Raises :class:`DrcError` for a name that is not a Ruby identifier or a
    value that is not a boolean literal -- before any deck is read.
    """
    normalized: dict[str, str] = {}
    for name, value in (defines or {}).items():
        if not _IDENTIFIER.fullmatch(name):
            raise DrcError(
                f"{FLAG} {name}={value}: NAME must be a Ruby identifier "
                f"(letters, digits and underscores), got {name!r}.{_SEE_DOCS}"
            )
        literal = value.strip().lower()
        if literal not in ("true", "false"):
            raise DrcError(
                f"{FLAG} {name}={value}: VALUE must be true or false -- a Ruby "
                f"boolean literal, the only assignment {FLAG} can rewrite "
                f"(got {value!r}).{_SEE_DOCS}"
            )
        normalized[name] = literal
    return normalized


def _boolean_assignment(name: str) -> re.Pattern[str]:
    r"""``NAME = true|false`` and nothing else, at the start of a line.

    ``NAME`` follows only the line's indent; ``=`` is followed by neither
    ``=`` (a comparison) nor ``>`` (a hash rocket), and the literal ends the
    statement: a trailing comment may follow, another operand may not.
    """
    return re.compile(
        rf"^[ \t]*{re.escape(name)}[ \t]*=(?![=>])[ \t]*"
        r"(?P<value>true|false)(?=\s*(?:#.*)?\r?$)",
        re.MULTILINE,
    )


def _any_assignment(name: str) -> re.Pattern[str]:
    """``NAME =`` at the start of a line, whatever the right-hand side is."""
    return re.compile(rf"^[ \t]*{re.escape(name)}[ \t]*=(?![=>])", re.MULTILINE)


def _line_of(text: str, offset: int) -> int:
    return text.count("\n", 0, offset) + 1


def _lines(text: str, pattern: re.Pattern[str]) -> str:
    return ", ".join(str(_line_of(text, m.start())) for m in pattern.finditer(text))


def _refusal(deck_file: str, name: str, value: str, text: str) -> str:
    deck = os.path.basename(deck_file)
    head = f"{FLAG} {name}={value}: {deck}"
    boolean = _boolean_assignment(name)
    count = len(list(boolean.finditer(text)))
    if count > 1:
        return (
            f"{head} assigns {name} as a boolean constant {count} times (lines "
            f"{_lines(text, boolean)}); {FLAG} needs exactly one assignment, so "
            f"the rewrite is unambiguous. A deck that reads a global instead "
            f"takes --deck-var.{_SEE_DOCS}"
        )
    assigned = _lines(text, _any_assignment(name))
    if assigned:
        return (
            f"{head} assigns {name} at line(s) {assigned}, but not as a lone "
            f"boolean constant (NAME = true or NAME = false at the start of a "
            f"line); only that form can {FLAG} rewrite.{_SEE_DOCS}"
        )
    return (
        f"{head} assigns {name} nowhere; {FLAG} overrides an existing boolean "
        f"constant assignment and adds none.{_SEE_DOCS}"
    )


def _require_single_file(deck_file: str) -> None:
    from .drc_deck_includes import _deck_script_files

    if gf180_main_path(deck_file) is not None:
        raise DrcError(
            f"{FLAG} is not supported for the gf180mcu family script: it loads "
            f"a directory of rule decks and selects through -rd globals, so "
            f"pass --deck-var instead.{_SEE_DOCS}"
        )
    others = len(_deck_script_files(deck_file)) - 1
    if others > 0:
        raise DrcError(
            f"{FLAG} is not supported for a deck that includes other files: "
            f"{os.path.basename(deck_file)} loads {others} more, and the derived "
            f"copy is written to a scratch directory where those includes would "
            f"not resolve. Copy the deck tree and pass --deck-file.{_SEE_DOCS}"
        )


def plan_defines(
    deck_file: str, defines: Mapping[str, str]
) -> tuple[str, list[DeckDefineChange]]:
    """Read ``deck_file`` and plan every override in ``defines``.

    Returns the deck's text and one :class:`DeckDefineChange` per name, in
    line order. Raises :class:`DrcError` for a multi-file deck, an unreadable
    one, or a name the deck does not assign exactly once as a boolean
    constant -- all before anything is written or launched.
    """
    _require_single_file(deck_file)
    try:
        with open(deck_file, "rb") as handle:
            text = handle.read().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise DrcError(f"cannot read deck {deck_file!r} for {FLAG}: {exc}") from exc
    changes = []
    for name, to_value in defines.items():
        matches = list(_boolean_assignment(name).finditer(text))
        if len(matches) != 1:
            raise DrcError(_refusal(deck_file, name, to_value, text))
        changes.append(
            DeckDefineChange(
                name,
                matches[0].group("value"),
                to_value,
                _line_of(text, matches[0].start()),
            )
        )
    return text, sorted(changes, key=lambda change: change.line)


def validate_deck_defines(deck_file: str, defines: Mapping[str, str] | None) -> None:
    """Refuse an override :func:`derive_deck` could not carry out."""
    defines = validated_defines(defines)
    if defines:
        plan_defines(deck_file, defines)


def derive_deck(
    deck_file: str, defines: Mapping[str, str] | None, work_dir: str
) -> DerivedDeck:
    """The deck ``klayout -r`` launches for ``deck_file`` under ``defines``.

    Without ``defines`` it is ``deck_file`` itself: nothing is read or
    written. With them, the copy whose literals are replaced is written
    under the source's own basename in ``work_dir`` beside the run's other
    scratch files, and both hashes are taken -- ``launched_content_hash``
    over the exact bytes written. The installed deck is never written.
    """
    defines = validated_defines(defines)
    if not defines:
        return DerivedDeck(source=deck_file, path=deck_file)
    text, changes = plan_defines(deck_file, defines)
    # Spans are read off the source text and applied last line first, so the
    # earlier offsets hold; plan_defines has seen exactly one match per name.
    rewrites = [
        (match, change.to_value)
        for change in changes
        for match in _boolean_assignment(change.name).finditer(text)
    ]
    for match, to_value in reversed(rewrites):
        text = text[: match.start("value")] + to_value + text[match.end("value") :]
    derived_bytes = text.encode("utf-8")
    path = os.path.join(work_dir, os.path.basename(deck_file))
    try:
        with open(path, "wb") as handle:
            handle.write(derived_bytes)
    except OSError as exc:
        raise DrcError(f"cannot write the derived deck {path!r}: {exc}") from exc
    with open(deck_file, "rb") as handle:
        source_hash = content_hash_bytes(handle.read())
    return DerivedDeck(
        deck_file,
        path,
        tuple(changes),
        source_content_hash=source_hash,
        launched_content_hash=content_hash_bytes(derived_bytes),
    )


def record_defines(provenance: dict[str, Any], derived: DerivedDeck) -> None:
    """Add ``provenance.deck.defines`` for a derived deck; a no-op otherwise.

    ``content_hash`` stays the *source* deck's, so ``--check``'s re-hash,
    ``--expect-deck-hash`` and ``klt deck resolve --content-hash`` all keep
    naming the installed deck; the block says what was launched instead.
    """
    if not derived.changes:
        return
    provenance["deck"]["defines"] = {
        "source_content_hash": derived.source_content_hash,
        "launched_content_hash": derived.launched_content_hash,
        "changes": [change.as_record() for change in derived.changes],
    }
