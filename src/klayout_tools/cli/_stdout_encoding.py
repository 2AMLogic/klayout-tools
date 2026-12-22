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
So each control character in such a value is shown as the escape ``repr``
gives it, before ``print`` and whatever the stream's handler is; the
renderers are :func:`klayout_tools.cli.output.render_check_text`,
:func:`klayout_tools.cli.output.render_rerun_drift`, ``klt sim --check``'s
own ``error`` / ``diagnosis`` / ``note`` lines and the lines
``klt signoff --attest --check`` adds after the drift render.

A command that render prints for the user to run is the one case escaping
cannot serve: :func:`shell_word` quotes a recorded value so the line holds no
control character and the shell still gets the value back.
"""

from __future__ import annotations

import codecs
import shlex
import sys
from typing import cast

#: The one handler this module fits a value for; see the module docstring.
_FITTED_HANDLER = "surrogateescape"

#: Every Unicode ``Cc`` character -- C0, DEL, then C1 -- as the escape ``repr``
#: gives it: ``\t``, ``\n``, ``\x1b``, ``\x7f``, ``\x9b`` (issue #10263).
_CONTROL_ESCAPES: dict[int, str] = {
    code: repr(chr(code))[1:-1] for code in (*range(0x20), 0x7F, *range(0x80, 0xA0))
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
    """``value`` as ``str`` shows it, each control character as a visible
    escape (issue #10263).

    Exactly the C0, DEL and C1 characters (Unicode ``Cc``) are replaced, by
    the escape ``repr`` gives them: a recorded path holding an ANSI sequence
    shows ``a\\x1b[0m.gds``, one holding a newline shows ``x\\n.gds`` on the
    line it was printed on. Every other character is left as it is, printable
    non-ASCII included, so ``café.gds`` stays ``café.gds``. The escapes are
    ASCII, so they pass a strict legacy stdout and any handler unchanged, and
    they compose with :func:`encodable_on_stdout`, which is about what the
    stream can encode rather than what a terminal should be given.

    A renderer fits each report-derived value on its own, as here, never the
    line it prints: the line breaks ``klt`` itself writes stay line breaks.
    A value printed through ``repr()`` needs no fitting -- ``repr`` escapes a
    control character itself, and would only show this escape's backslash
    doubled."""
    return str(value).translate(_CONTROL_ESCAPES)


def shell_word(value: str) -> str:
    """``value`` as one shell word holding no raw control character (issue
    #10263): ``shlex.quote``'s form for a value without one, else ``$'...'``
    (bash, zsh, ksh), from which the shell rebuilds the recorded value.
    :func:`escaped` cannot be applied to an already quoted word -- inside
    ``'...'`` the escape stays literal and names a different file."""
    if escaped(value) == value:
        return shlex.quote(value)
    return "$'" + "".join(map(_ansi_c_quoted, value)) + "'"


def _ansi_c_quoted(char: str) -> str:
    """One character of a ``$'...'`` word."""
    code = ord(char)
    if 0x80 <= code < 0xA0:
        # The shell reads ``\x9b`` as one byte: spell out both UTF-8 bytes.
        return f"\\xc2\\x{code:02x}"
    if char in "\\'":
        return "\\" + char
    return _CONTROL_ESCAPES.get(code, char)
