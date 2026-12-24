"""Refuse a Magic layout as input to any ``klt`` verb (issue #10749).

A Magic file does not state its unit; its technology does. KLayout's reader
takes a ``lambda`` option for it and defaults to 1 µm, and ``klt`` sets none,
so a file written at another unit reads at a size wrong by that factor, with
exit 0 and nothing said. A 6 × 1 µm box written at ``lambda`` 0.01 reads as
600 × 100 µm, and a DRC deck passes a strip that should fail. Magic's own
GDSII export applies the unit and maps the layer names to GDS numbers, so
the remedy is to export GDSII from Magic. Every verb refuses Magic input.

The refusal follows the file's content, never its name. KLayout reads a
stream as Magic when its first line is ``magic``, gzipped or not, and reads a
GDSII stream named ``x.mag`` as GDSII. :func:`is_magic_stream` applies that
rule to the first bytes, so :func:`refuse_magic_input` also guards the reads
that hand KLayout a path rather than a layout: ``klt render``
(``LayoutView.load_layout``) and the standalone ``klayout`` process a PDK
runset runs in. A path that cannot be opened, or is not a regular file, is
left alone by the header check. For a pipe the shared reader checks KLayout's
transient ``lambda`` metadata after the read, so the stream is read only once.
GDSII and OASIS may carry their own persisted ``lambda`` metadata.

A ``--backend batch`` run reads the layout on a runner whose ``klt`` may
predate this module, so each batch packager refuses Magic before any upload.
"""

from __future__ import annotations

import gzip
import os
import zlib
from collections.abc import Callable

#: The first line of every Magic file. KLayout reads a stream as Magic when
#: its first line is exactly this, with LF or CRLF line ends or none at all.
_MAGIC_HEADER = b"magic"

#: Enough of a stream to hold its first line when that line is the header.
#: A longer first line is not one KLayout reads as Magic.
_HEAD_BYTES = 64

_GZIP_MAGIC = b"\x1f\x8b"


class MagicInputError(ValueError):
    """A request names a Magic layout as its input."""


def magic_input_message(path: str) -> str:
    """The refusal for a Magic layout at ``path``."""
    return (
        f"Magic input is not supported: '{path}' is a Magic layout, and a "
        "Magic file does not state its unit, so it would be read at an "
        "unknown scale -- export GDSII from Magic instead"
    )


def is_magic_stream(path: str) -> bool:
    """Whether KLayout reads ``path`` as a Magic layout: its first line is
    ``magic``, after gzip decompression, whatever the file is named."""
    return _leading_bytes(path).split(b"\n", 1)[0].rstrip(b"\r") == _MAGIC_HEADER


def refuse_magic_input(path: str, error_cls: Callable[[str], Exception]) -> None:
    """Raise ``error_cls``, constructed with one message string, when ``path``
    is a Magic layout; return otherwise."""
    if is_magic_stream(path):
        raise error_cls(magic_input_message(path))


def _leading_bytes(path: str) -> bytes:
    """The first bytes of ``path``, decompressed when it is gzip; empty when
    there are none to read. A gzip stream cut short keeps what it yields
    before the cut, because KLayout reads that much."""
    head = b""
    if not os.path.isfile(path):
        return head
    try:
        with open(path, "rb") as raw:
            gzipped = raw.read(len(_GZIP_MAGIC)) == _GZIP_MAGIC
            raw.seek(0)
            if not gzipped:
                return raw.read(_HEAD_BYTES)
            with gzip.GzipFile(fileobj=raw) as zipped:
                # ``read1``, not ``read``: ``read`` drops what it already has
                # when the stream fails before the requested length.
                while len(head) < _HEAD_BYTES and (
                    chunk := zipped.read1(_HEAD_BYTES - len(head))
                ):
                    head += chunk
    except (OSError, EOFError, zlib.error):
        pass
    return head
