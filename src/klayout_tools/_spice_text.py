"""The SPICE line pre-processing every netlist-reading ``klt`` verb shares.

Reading a SPICE netlist lexically -- which `klt pex`, `klt sim`,
`klt characterize`, `klt op-sanity` and the flatten/normalize passes all do,
none of them a full SPICE parser -- starts with the same two steps, in this
order:

1. :func:`strip_spice_inline_comment` -- drop a ``;``/``$`` inline comment;
2. :func:`fold_spice_continuations` -- fold ``+`` continuation lines onto the
   card they continue.

Both began as per-module copies. The fold was consolidated first (issues
#1741, #3703); the comment strip followed once six copies had drifted into
four different rules about what a ``$`` means (issue #5417), only one of
which stated the rule it implemented. One documented rule beats six
near-misses: a ``$`` glued to the next token is a ``$PDK_ROOT``-style
variable reference, and four of those copies silently truncated
``.include $PDK_ROOT/...`` to a bare ``.include``.

What is deliberately *not* shared: what each caller does about full-line
``*`` comments and orphan ``+`` continuations. Those differ per caller for
real reasons, recorded in :func:`fold_spice_continuations`.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator, Sequence

#: The characters ngspice splits a line's tokens on: C ``isspace`` in the "C"
#: locale (verified on ngspice 47), a narrower set than Python's ``\s``.
SPICE_WS = " \t\n\v\f\r"

#: The package's shared inline-comment rule, as one pattern for every
#: netlist reader (issue #5417). Two markers:
#:
#: * ``;`` anywhere on the line;
#: * ``$`` that *begins a token* (start of line, or preceded by whitespace)
#:   **and** ends one (followed by whitespace or end of line).
#:
#: This is deliberately **not** ngspice's whole element-card story, which
#: is ``ngbehavior``-dependent: in the default mode a ``$`` that begins a
#: token starts a comment *whatever follows it*, so ngspice reads
#: ``R1 a $1 1k`` as ``r1 a`` -- the ``$1`` tail is already comment. The
#: PSpice compatibility families (``ngbehavior=ps``/``psa``) instead keep
#: ``$1`` as a node name. Verified against ngspice-47 directly -- default
#: plus every other documented family (``hs``, ``ltc``, ``ltcy``,
#: ``lta``, ``ltx``, ``compat``, ``all``) drops it; ``ps``/``psa`` keep
#: it -- and pinned live by
#: ``tests/test_spice_text_ngspice.py``. On the disputed shape this rule
#: therefore *matches* ngspice's PSpice-compat reading and is stricter
#: than its default one. Two further ngspice behaviours agree with the
#: pattern in every mode: a ``$`` inside a token is part of its name
#: (``R$3 a 0 2k`` parses), and ``.include``/``.lib`` keep a ``$VAR``
#: filename and expand the environment variable themselves -- the
#: expansion as measured on ngspice-47; ngspice-42 instead drops the
#: token outright, so that half is *version*-, not mode-, dependent
#: (``tests/test_spice_text_ngspice.py`` capability-gates its pin).
#:
#: The stricter token-delimited ``$`` is load-bearing against what klt's
#: readers actually consume:
#:
#: * a ``$`` glued to the next token is a shell-style variable reference,
#:   not a comment -- ``.include $PDK_ROOT/...`` and ``.lib $SKY130/... tt``
#:   must survive intact; ngspice-47's include handling expands them
#:   itself, and on a non-expanding build (ngspice-42 drops the token)
#:   no klt-side stripping could rescue the card anyway -- it is
#:   unreadable to the simulator either way there;
#: * a ``$`` glued to the *previous* token is part of that token's name --
#:   KLayout writes cards as ``X$1``/``M$1``/``C$1`` (issue #2972) and
#:   anonymous-net names as ``.subckt cell $1 $2`` (``extract.py``'s
#:   ``"$5"``-style placeholder note). ngspice would comment these away,
#:   but they are klt's interchange with KLayout, not ngspice decks.
#:
#: The accepted consequence: on a card such as ``R1 a $1 1k`` this rule
#: keeps text that a default-mode ngspice discards (a PSpice-mode ngspice
#: keeps it too) -- the one known divergence, pinned test-first so it
#: cannot silently widen.
_SPICE_INLINE_COMMENT = re.compile(r"(?:^|\s)\$(?=\s|$)|;")


def strip_spice_inline_comment(line: str) -> str:
    """``line`` with a trailing SPICE inline comment removed, right-stripped.

    Implements the package's shared rule (:data:`_SPICE_INLINE_COMMENT` --
    see there for the evidence that it is deliberately stricter than
    ngspice's default element-card reading): everything
    from the first ``;``, or from the first token-delimited ``$``, is
    dropped. A line that is nothing but a comment returns ``""``; a line
    with no comment marker comes back only right-stripped.

    This is deliberately *line*-level and lexical -- it knows nothing about
    quoting or ``{...}``/``(...)`` nesting, so a ``;`` inside a quoted
    expression would still cut the line. No netlist this package reads puts
    one there, and keeping the rule a single regex is what lets every caller
    share it instead of re-deriving a near-miss of their own.

    Callers differ in what they do about *full-line* ``*`` comments and
    orphan ``+`` continuations; those stay per-caller choices (see
    :func:`fold_spice_continuations`), and only the inline rule is shared.
    """
    return _SPICE_INLINE_COMMENT.split(line, maxsplit=1)[0].rstrip()


def fold_spice_continuations(
    lines: list[str], *, strip_continued_comment: bool = False
) -> list[str]:
    """Fold SPICE ``+`` continuation lines onto the entry they continue.

    With ``strip_continued_comment``, an inline comment on one physical line
    ends before the continuation starts. Comments on standalone lines survive.

    ``lines`` is whatever a caller's own pre-pass has already produced (raw
    lines, comment-stripped lines, or comment-stripped-and-filtered lines --
    this function does not care). For each entry, if it starts with ``+``
    (after left-stripping) *and* there is already a previous entry to fold
    onto, that previous entry is replaced with itself plus a single space
    plus the continuation's own content (the ``+`` and any leading/trailing
    whitespace around it dropped); otherwise the entry is appended as-is.

    A ``+``-prefixed entry with nothing preceding it to fold onto (the first
    entry in ``lines`` starts with ``+``, or every entry before it was
    itself folded away) is appended verbatim, ``+`` prefix intact, rather
    than raising or being silently dropped -- callers that want an orphan
    continuation line dropped (``op_sanity.py``, ``sim.py``) filter such
    unfolded ``+``-prefixed entries out of this function's return value
    themselves; callers that want it kept as a literal line (``pex.py``,
    ``netlist_normalize.py``) use the return value as-is.
    """
    return [
        card
        for _, card in numbered_spice_cards(
            lines, strip_continued_comment=strip_continued_comment
        )
    ]


def numbered_spice_cards(
    lines: Iterable[str], *, strip_continued_comment: bool = False
) -> Iterator[tuple[int, str]]:
    """Yield each folded card with its first physical line number (one-based)."""
    start = 0
    card = ""
    for number, line in enumerate(lines, 1):
        stripped = line.lstrip()
        if start and stripped.startswith("+"):
            if strip_continued_comment:
                card = strip_spice_inline_comment(card)
            card = f"{card} {stripped[1:].strip()}"
        else:
            if start:
                yield start, card
            start, card = number, line
    if start:
        yield start, card


def logical_lines(text: str) -> list[str]:
    """Netlist lines with ``+`` continuations joined and comments removed.

    The alter scanner and device-multiplier lint use this pre-pass (#5779)
    to read cards. Each line is stripped, a blank or full-line ``*``
    comment is dropped, :func:`strip_spice_inline_comment` removes an inline
    comment, and :func:`fold_spice_continuations` joins the ``+`` lines. An
    orphan ``+`` continuation (nothing above it to fold onto) is dropped, as
    ``sim.py`` has always done -- see :func:`fold_spice_continuations` for why
    that choice stays per-caller.

    Deliberately lexical, not a complete SPICE parser: ``.include``/``.lib``
    are not followed, and a ``$`` glued to the next token
    (``.include $PDK_ROOT/...``) survives, per the shared inline-comment rule.
    """
    kept: list[str] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("*"):
            continue
        line = strip_spice_inline_comment(line)
        if line:
            kept.append(line)
    return [line for line in fold_spice_continuations(kept) if not line.startswith("+")]


def circuit_lines(lines: Iterable[str]) -> Iterator[str]:
    """Yield nonblank, stripped cards outside ngspice control blocks."""
    in_control = False
    for line in lines:
        card = line.strip()
        if not card:
            continue
        keyword = card.split(None, 1)[0].lower()
        if keyword == ".control":
            in_control = True
        elif keyword == ".endc":
            in_control = False
        elif not in_control:
            yield card


#: A quoted argument of a directive line: a quote that starts an argument, up
#: to the first matching quote that ends one. A quote inside a bare filename
#: (``O'Brien.inc``) opens nothing. :func:`spice_directive_text` masks these before
#: applying the package's shared comment rule, which is quote-blind.
_QUOTED_SPAN = re.compile(r"""(?<!\S)(["']).*?\1(?=[\s;$]|$)""")


def spice_directive_text(body: str) -> str:
    """``body`` up to a trailing ``;``/``$`` comment, or all of ``body``
    when it carries none (issue #10268).

    The rule is the package's shared one
    (:func:`~klayout_tools._spice_text.strip_spice_inline_comment`), read on
    ``body`` with every quoted span masked out. That rule is quote-blind, and
    a quoted ``.include``/``.lib`` filename may legitimately hold a ``;``, a
    ``$`` or whitespace. Masking keeps every character's offset, so the cut
    found on the masked line lands at the same place on ``body``; what
    follows it is the comment, appended again after a rewrite. The mask is
    only built for a line that quotes something.
    """
    masked = body
    if '"' in body or "'" in body:
        masked = _QUOTED_SPAN.sub(lambda span: "~" * len(span.group()), body)
    stripped = strip_spice_inline_comment(masked)
    if len(stripped) == len(masked.rstrip()):
        return body
    return body[: len(stripped)]


def _lib_card_rows(lines: Sequence[str], index: int, library: bool) -> Iterator[int]:
    """Physical lines of a card. In a library, comments can separate its lines."""
    for row in range(index, len(lines)):
        text = lines[row].lstrip()
        if row == index or text.startswith("+"):
            yield row
        elif not library or (text and not text.startswith(("*", "//", "$", ";"))):
            break


def spice_lib_tokens(
    lines: Sequence[str], index: int, *, library: bool = False
) -> list[tuple[int, re.Match[str]]]:
    """Token spans on a library card, including continuation lines.

    One UTF-8 BOM may open the card, as in the readers' directive
    patterns."""
    tokens: list[tuple[int, re.Match[str]]] = []
    for row in _lib_card_rows(lines, index, library):
        line = lines[row].rstrip("\r\n")
        # The shared comment rule is quote-blind, so quoted words are masked.
        masked = _LIB_QUOTED.sub(lambda word: "~" * len(word.group()), line)
        if library:
            masked = masked.partition("//")[0]
        line = line[: len(strip_spice_inline_comment(masked))]
        text = line.removeprefix("\ufeff") if row == index else line
        start = len(line) - len(text.lstrip())
        start += len(text.split(None, 1)[0]) if row == index and text.strip() else 1
        for token in _LIB_TOKEN.finditer(line, start):
            word = token.group()
            # A library reader strips these comments on each physical line;
            # keep a leading $VAR filename for the executing host to resolve.
            if library and tokens and word.startswith("$"):
                break
            tokens.append((row, token))
    return tokens


#: ngspice-47's words on a ``.lib`` card: a quoted word runs to the next quote
#: of either kind, and a bare word ends at a space or at any quote, which it uses
#: up. So ``m.lib'tt``, ``m.lib""tt`` and ``"m.lib'tt"`` are all two words, and
#: ``O'Brien.lib`` is too.
_LIB_QUOTED = re.compile(r"""(?<![^\s"'])["'][^"']*["']""")
_LIB_TOKEN = re.compile(_LIB_QUOTED.pattern + r"""|[^\s"']+""")


def spice_lib_section(token: str) -> str:
    """A ``.lib`` section name as ngspice compares it: quotes and case ignored."""
    return token.strip("\"' \t").lower()
