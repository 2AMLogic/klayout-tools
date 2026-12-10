"""Fit a *value* a text renderer prints to what stdout can encode (issue #9706).

``output._printable_stdout`` gives a **strict** stream a ``backslashreplace``
fallback so a text render never dies half-written, and deliberately leaves any
handler the caller or runtime already chose (``replace``, ``surrogateescape``)
alone. That policy has a gap a renderer of arbitrary payload values must close
itself: ``surrogateescape`` -- the runtime's handler under a C locale with UTF-8
mode off -- encodes only lone-surrogate bytes, so it still raises on an ``é``
an ASCII stream cannot hold, and ``repr()`` keeps printable non-ASCII.

The division of responsibility: ``_printable_stdout`` owns the strict-stream
fallback and never overrides a caller-selected handler; :func:`encodable_on_stdout`
owns the unencodable characters in the values a renderer prints, and likewise
leaves the handler -- and everything it can encode -- alone.
"""

from __future__ import annotations

import codecs
import sys
from typing import cast


def encodable_on_stdout(text: str) -> str:
    """``text``, with only the characters stdout's own handler cannot encode
    escaped as ``\\xNN`` / ``\\uXXXX``.

    Text the stream can write as it is -- the whole string on a UTF-8 stdout,
    ``?`` for a ``replace`` handler, a lone surrogate under ``surrogateescape``
    -- is returned unchanged: the caller's handler is neither replaced nor
    second-guessed, and readable Unicode stays readable. A stream with no known
    encoding (``StringIO``) is left alone too. The escape is the codec's own
    ``backslashreplace``, the format ``output._printable_stdout`` gives a strict
    stream, so both fallbacks read the same."""
    stream = sys.stdout
    encoding = getattr(stream, "encoding", None)
    errors = getattr(stream, "errors", None)
    if not encoding or not errors:
        return text
    try:
        text.encode(encoding, errors)
    except UnicodeEncodeError:
        pass
    else:
        return text
    escape = codecs.lookup_error("backslashreplace")
    parts: list[str] = []
    for char in text:
        try:
            char.encode(encoding, errors)
        except UnicodeEncodeError as exc:
            error = UnicodeEncodeError(encoding, char, 0, 1, exc.reason)
            # ``backslashreplace`` answers an encode error with ``str``.
            parts.append(cast(str, escape(error)[0]))
        else:
            parts.append(char)
    return "".join(parts)
