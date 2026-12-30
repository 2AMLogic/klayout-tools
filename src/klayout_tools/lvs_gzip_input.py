"""Gzip-transparent reads of ``klt lvs``'s gate-level reference and pin-order
files (issue #12282).

A routed netlist is usually archived as ``.v.gz``. Detection is by the gzip
magic bytes, never the suffix (:mod:`._jsongz`'s rule). Only what gets *parsed*
is decompressed: every digest stays over the bytes as stored, so ``klt lvs
--check`` and ``klt signoff`` verify the committed file itself.
"""

from __future__ import annotations

import gzip
import zlib
from pathlib import Path

from ._jsongz import GZIP_MAGIC
from .lvs_base import LvsError


def decompressed(data: bytes, path: str) -> bytes:
    """``data``, the stored bytes of ``path``, decompressed if they are gzip."""
    if not data.startswith(GZIP_MAGIC):
        return data
    try:
        return gzip.decompress(data)
    except (OSError, EOFError, zlib.error) as exc:
        # The exception's own text can quote the file's bytes: leave it out.
        raise LvsError(
            f"could not decompress '{path}': truncated or corrupt gzip stream"
        ) from exc


def decode_netlist(data: bytes, path: str, *, allow_gzip: bool = True) -> str:
    """``data`` as netlist text: optionally decompress gzip, then use UTF-8 with
    undecodable bytes replaced and universal newlines."""
    if allow_gzip:
        data = decompressed(data, path)
    return (
        data.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    )


def read_netlist_text(path: str, what: str) -> str:
    """:func:`decode_netlist` of the file at ``path``; ``what`` names the input
    in the error for a file that cannot be read."""
    try:
        data = Path(path).read_bytes()
    except OSError as exc:
        raise LvsError(f"could not read {what} '{path}': {exc}") from exc
    return decode_netlist(data, path)
