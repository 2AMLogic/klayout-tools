"""Fit a *value* a text renderer prints to what stdout can encode (issue #9706).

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
"""

from __future__ import annotations

import codecs
import sys
from typing import cast

#: The one handler this module fits a value for; see the module docstring.
_FITTED_HANDLER = "surrogateescape"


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
