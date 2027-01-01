"""Stage a pinned public layout for the klt verify composite Action.

Run from the action checkout, even when klt-version selects an older CLI.
Only print the staged path once the entire uncompressed stream is verified.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import os
import re
import sys
import zlib
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener

_GZIP_MAGIC = b"\x1f\x8b"


class _HTTPRedirects(HTTPRedirectHandler):
    """Allow release redirects to asset hosts, excluding urllib's FTP support."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urlsplit(newurl).scheme not in ("http", "https"):
            raise ValueError("layout-url redirected outside HTTP(S)")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _public_path(url: str) -> str:
    # The original URL appears verbatim in Markdown, including release notes.
    parts = urlsplit(url)
    if (
        parts.scheme not in ("http", "https")
        or not parts.hostname
        or "@" in parts.netloc
        or not re.fullmatch(r"[!-~]+", url)
        or any(char in url for char in "?#`")
    ):
        raise ValueError(
            "layout-url must be a public, percent-encoded HTTP(S) URL "
            "without credentials, query or fragment"
        )
    return parts.path.lower()


def fetch(url: str, expected: str, directory: Path) -> Path:
    if not re.fullmatch(r"[0-9a-fA-F]{64}", expected):
        raise ValueError("layout-sha256 must contain exactly 64 hex digits")
    path = _public_path(url)
    # Use a preferred layout-metrics filename, never a server-supplied path.
    oasis = path.removesuffix(".gz").endswith((".oas", ".oasis"))
    target = directory / ("layout.oas" if oasis else "layout.gds")
    digest = hashlib.sha256()
    opener = build_opener(_HTTPRedirects)
    with opener.open(url, timeout=60) as response, io.BufferedReader(response) as raw:
        stream = raw
        # A server may gzip an already compressed asset again in transit.
        for layer in range(2):
            named_gzip = layer == 0 and path.endswith(".gz")
            if named_gzip or stream.peek(2).startswith(_GZIP_MAGIC):
                # On Python 3.11 and 3.12 the previous GzipFile's mode is an integer.
                stream = io.BufferedReader(gzip.GzipFile(fileobj=stream, mode="rb"))
        with target.open("xb") as output:
            while chunk := stream.read(1024 * 1024):
                # KLayout would decompress these bytes again, so their digest
                # would not identify the layout that the verbs read.
                if not output.tell() and chunk.startswith(_GZIP_MAGIC):
                    raise ValueError("layout is still gzip data after decoding twice")
                output.write(chunk)
                digest.update(chunk)
            if not output.tell():
                raise ValueError("empty layout download")
        # Reading past a dropped connection looks like a normal end of file.
        if response.length:
            raise ValueError(f"incomplete response, {response.length} bytes missing")
    if digest.hexdigest() != expected.lower():
        raise ValueError(
            f"uncompressed layout SHA-256 mismatch: expected {expected}, "
            f"got {digest.hexdigest()}"
        )
    return target


if __name__ == "__main__":
    try:
        layout = fetch(
            os.environ["LAYOUT_URL"], os.environ["EXPECTED_SHA256"], Path(sys.argv[1])
        )
    except (EOFError, HTTPException, OSError, ValueError, zlib.error) as exc:
        sys.exit(f"::error::klt-action: could not verify layout-url: {exc}")
    print(layout)
