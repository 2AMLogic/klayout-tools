"""Fit a *value* a text renderer prints to the terminal (issues #9706, #10263).

``output._printable_stdout`` gives a **strict** stream a ``backslashreplace``
fallback so a text render never dies half-written, and deliberately leaves any
handler the caller or runtime already chose (``replace``, a registered custom
handler, ``surrogateescape``) alone. That policy has a gap a renderer of
arbitrary payload values must close itself for exactly one handler:
``surrogateescape`` -- the runtime's handler under a C locale with UTF-8 mode
off -- encodes only lone-surrogate bytes, so it still raises on an ``é`` an
ASCII stream cannot hold, and ``repr()`` keeps printable non-ASCII.

The division of responsibility: ``_printable_stdout`` owns the strict-stream
fallback and never overrides a caller-selected handler; :func:`encodable_on_stdout`
owns the unencodable characters in the values a renderer prints under
``surrogateescape`` and nothing else. Any other handler -- including one a
caller registered, which would run an extra time here and show it -- is left
for ``print`` to apply, once.

:func:`escaped` answers a different question: not what the stream can hold,
but what a terminal should be given. A ``--check`` renders strings a committed
report recorded -- paths, deck names, field names -- and a report read from an
evidence store or a contributor's PR is untrusted input: written raw, an ESC
in a recorded path drives the terminal and a newline forges an output line.
``klt signoff --attest -o ENVELOPE --skip-local-only`` prints strings carried
from ``ENVELOPE`` (issue #10302) -- a committed file, so one a contributor's
PR can shape -- and written raw, an ESC in a carried ``error`` drives the
terminal and a CR in a carried output tail forges an output row. So each
control character in such a value, and each invisible format character or
separator beside them (issue #10444), is shown as the escape ``repr`` gives
it, before ``print`` and whatever the stream's handler is; the renderers are
:func:`klayout_tools.cli.output.render_check_text`,
:func:`klayout_tools.cli.output.render_rerun_drift`, ``klt sim --check``'s
own ``error`` / ``diagnosis`` / ``note`` lines, the lines
``klt signoff --attest --check`` adds after the drift render, and
``klt signoff --attest``'s generate-mode text report, whose ``description:``
line shows a disclosure from a committed inventory (issue #10332).
"""

from __future__ import annotations

import codecs
import sys
from collections.abc import Sequence
from typing import cast

#: The one handler this module fits a value for; see the module docstring.
_FITTED_HANDLER = "surrogateescape"

#: The characters outside ``Cc`` that a terminal shows as nothing (issue
#: #10444): the soft hyphen; the bidi marks, embeddings, overrides and
#: isolates; the zero-width space, word joiner and ``FEFF``; and the line and
#: paragraph separators. :func:`escaped` says which, and why it leaves the
#: two joiners out.
_INVISIBLE_CODES: tuple[int, ...] = (
    0x00AD,
    0x061C,
    0x200B,
    0x200E,
    0x200F,
    0x2028,
    0x2029,
    *range(0x202A, 0x202F),
    0x2060,
    *range(0x2066, 0x206A),
    0xFEFF,
)

#: Every Unicode ``Cc`` character -- C0, DEL, then C1 -- and every character
#: in ``_INVISIBLE_CODES``, each as the escape ``repr`` gives it: ``\t``,
#: ``\n``, ``\x1b``, ``\x7f``, ``\x9b``, ``\u202e``, ``\u200b``, ``\u2028``
#: (issues #10263, #10302, #10444).
_CONTROL_ESCAPES: dict[int, str] = {
    code: repr(chr(code))[1:-1]
    for code in (*range(0x20), 0x7F, *range(0x80, 0xA0), *_INVISIBLE_CODES)
}


def encodable_on_stdout(text: str) -> str:
    """``text``, with only the characters a ``surrogateescape`` stdout cannot
    encode escaped as ``\\xNN`` / ``\\uXXXX`` / ``\\UXXXXXXXX``.

    Text the stream can write as it is -- the whole string on a UTF-8 stdout, a
    lone surrogate byte, a character sequence the codec encodes only as a unit
    (``shift_jis_2004``'s ``か`` + combining ``゚``) -- is returned unchanged, so
    readable Unicode stays readable. A stream on any other handler (``replace``,
    a caller-registered one, ``backslashreplace``) or with no known encoding
    (``StringIO``) is left alone as well. The escape is the codec's own
    ``backslashreplace``, the format ``output._printable_stdout`` gives a strict
    stream, so both fallbacks read the same."""
    stream = sys.stdout
    encoding = getattr(stream, "encoding", None)
    if not encoding or getattr(stream, "errors", None) != _FITTED_HANDLER:
        return text
    escape = codecs.lookup_error("backslashreplace")
    parts: list[str] = []
    rest = text
    while rest:
        try:
            rest.encode(encoding, _FITTED_HANDLER)
        except UnicodeEncodeError as exc:
            # The encoder reports the span it could not write; everything
            # before it -- multi-character sequences included -- is fine as is.
            parts.append(rest[: exc.start])
            # A failing run can still hold a character the handler writes on
            # its own (a lone surrogate beside an ``é``): judge each alone.
            for char in rest[exc.start : exc.end]:
                try:
                    char.encode(encoding, _FITTED_HANDLER)
                except UnicodeEncodeError as char_exc:
                    error = UnicodeEncodeError(encoding, char, 0, 1, char_exc.reason)
                    # ``backslashreplace`` answers an encode error with ``str``.
                    parts.append(cast(str, escape(error)[0]))
                else:
                    parts.append(char)
            rest = rest[exc.end :]
        else:
            parts.append(rest)
            break
    return "".join(parts)


def escaped(value: object) -> str:
    """``value`` as ``str`` shows it, each control character and each invisible
    character as a visible escape (issues #10263, #10302, #10444).

    Exactly these are replaced, by the escape ``repr`` gives them:

    - the C0, DEL and C1 characters (Unicode ``Cc``): a recorded path holding
      an ANSI sequence shows ``a\\x1b[0m.gds``, one holding a newline shows
      ``x\\n.gds`` on the line it was printed on, a carried output tail's CR
      shows ``\\r`` on the row it was printed on;
    - the bidi controls, which reorder the text after them: the embeddings,
      overrides and pops U+202A to U+202E, the isolates U+2066 to U+2069, and
      the marks U+200E, U+200F and U+061C. An attestation ``description:``
      line holding a U+202E showed the rest of the disclosure reversed, and
      now shows ``\\u202e``;
    - the zero-width space U+200B, the word joiner U+2060 and U+FEFF, which
      made two different values look alike, and the soft hyphen U+00AD, each
      invisible on a terminal: ``\\u200b``;
    - the line and paragraph separators U+2028 and U+2029, which split the
      line for a reader using ``str.splitlines``: ``\\u2028``.

    Everything else is left as it is. The zero-width joiner U+200D and the
    zero-width non-joiner U+200C are left as they are everywhere: emoji
    sequences and Persian and Indic text are built on them, and nothing tells
    one inside such a sequence from a stray one, so an emoji sequence keeps
    its joiner and ``café.gds`` stays ``café.gds``. This is a list of
    characters, not a category: the ``Cf`` tag characters of a flag emoji
    sequence pass. The escapes are ASCII, so they pass a strict legacy stdout
    and any handler unchanged, and they compose with
    :func:`encodable_on_stdout`, which is about what the stream can encode
    rather than what a terminal should be given.

    A renderer fits each recorded value or carried row on its own, as here, never the
    line it prints: the line breaks ``klt`` itself writes stay line breaks.
    A value printed through ``repr()`` needs no fitting -- ``repr`` escapes a
    control character itself, and would only show this escape's backslash
    doubled."""
    return str(value).translate(_CONTROL_ESCAPES)


def escaped_within(message: str, carried: Sequence[str]) -> str:
    """``message`` with every occurrence of each string in ``carried`` as
    :func:`escaped` shows it (issue #10481).

    A text error line is one a caller's strings reach: ``klt extract -o
    PATH`` cannot write its netlist, and the message names ``PATH`` -- taken,
    in an agent pipeline, from an untrusted request file. Printed raw, an ESC
    in the path drove the terminal and a newline in it split the line. The
    composition names what it interpolated, and this fits each occurrence, a
    writer that echoes the path in its own error included. The rest of the
    message is the CLI's own and is left as it is, so a line break the CLI
    wrote stays a line break. The JSON envelope is handed the message as
    composed, and keeps the original string.

    Every occurrence of every string is found in ``message`` as composed,
    and each character any of them covers is escaped once, so the order of
    ``carried`` does not matter. Strings that hold or overlap one another --
    a path inside a writer's message that is carried beside it, or two values
    of a request file (issue #10770) -- are each still found: rewriting one
    string at a time would break the match of the next and leave the rest of
    its control characters raw.
    """
    covered = bytearray(len(message))
    for value in carried:
        start = message.find(value) if value else -1
        while start != -1:
            covered[start : start + len(value)] = b"\x01" * len(value)
            start = message.find(value, start + 1)
    return "".join(
        escaped(char) if hit else char
        for char, hit in zip(message, covered, strict=True)
    )
