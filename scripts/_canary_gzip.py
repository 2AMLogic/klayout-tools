"""What a layout stream is once its transport compression is off (#12446).

KLayout reads a gzipped stream whatever its filename, so gzip is detected by
content here: by the staging limit, which counts a layout as produced, and by
the release check, which hashes the uncompressed GDS.
"""

from __future__ import annotations

import gzip
import hashlib
import zlib
from collections.abc import Iterator
from pathlib import Path

_GZIP_MAGIC = b"\x1f\x8b"
_CHUNK = 1 << 20

#: What reading a truncated, corrupt or mislabelled gzip raises.
DAMAGED_GZIP = (EOFError, gzip.BadGzipFile, zlib.error)


def _is_gzip(path: Path) -> bool:
    with path.open("rb") as handle:
        return handle.read(len(_GZIP_MAGIC)) == _GZIP_MAGIC


def _chunks(path: Path, *, inflate: bool) -> Iterator[bytes]:
    with gzip.open(path, "rb") if inflate else path.open("rb") as handle:
        while chunk := handle.read(_CHUNK):
            yield chunk


def _sha256(path: Path, *, inflate: bool) -> str:
    digest = hashlib.sha256()
    for chunk in _chunks(path, inflate=inflate):
        digest.update(chunk)
    return digest.hexdigest()


def served_and_inflated_digests(path: Path) -> tuple[str, str]:
    """sha256 of the bytes served and of what they inflate to when they are
    gzip; the same digest for a plain stream."""
    served = _sha256(path, inflate=False)
    return served, _sha256(path, inflate=True) if _is_gzip(path) else served


def exceeds(path: Path, limit: int) -> bool | None:
    """Whether `path` is over `limit` bytes, as the file it is or as produced.

    Inflating stops at the first chunk past the limit. None when a gzip
    within the limit does not inflate, so its produced size is unknown.
    """
    if path.stat().st_size > limit:
        return True
    if not _is_gzip(path):
        return False
    produced = 0
    try:
        for chunk in _chunks(path, inflate=True):
            produced += len(chunk)
            if produced > limit:
                return True
    except DAMAGED_GZIP:
        return None
    return False
