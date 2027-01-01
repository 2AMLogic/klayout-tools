"""Read one JSON request or spec file, raising the caller's own exception type.

Split out of :mod:`klayout_tools._paths`, which re-exports
``load_request_json`` and ``load_spec_json`` for the verb modules.
"""

from __future__ import annotations

import json
import os
from typing import Any

from ._digest import content_hash_bytes


def _read_json_file(
    path: str, *, noun: str, missing: str, error_cls: type[Exception]
) -> tuple[Any, str]:
    """The checks, UTF-8 JSON decode and error wrapping shared by
    :func:`load_request_json` and :func:`load_spec_json`. ``noun`` names the
    file in the read/parse messages; ``missing`` prefixes the missing-file one.

    Returns ``(document, digest)``: the file is read **once**, so the
    ``sha256:`` digest is over the exact bytes parsed."""
    if not os.path.exists(path):
        raise error_cls(f"{missing}: {path}")
    if os.path.isdir(path):
        raise error_cls(f"not a file: {path}")

    try:
        with open(path, "rb") as handle:
            raw = handle.read()
        return json.loads(raw.decode("utf-8")), content_hash_bytes(raw)
    except (OSError, UnicodeDecodeError) as exc:
        raise error_cls(f"could not read {noun} '{path}': {exc}") from exc
    except (ValueError, RecursionError) as exc:
        # json's over-long-int parse error is a plain ValueError (issue #6233).
        raise error_cls(f"{noun} '{path}' is not valid JSON: {exc}") from exc


def load_request_json(request_path: str, error_cls: type[Exception]) -> Any:
    """Read ``request_path`` and decode it as JSON, raising ``error_cls`` for
    every failure mode a ``load_request`` needs to report: missing file, a
    directory instead of a file, an unreadable/undecodable file, or invalid
    JSON.

    Returns whatever :func:`json.loads` produced, unvalidated -- callers
    still own the "is this a JSON object" and "are the required fields
    present" checks (their exact wording is module-specific, and some
    callers reuse them across stdin/inline sources that never reach here).
    """
    return load_request_json_with_digest(request_path, error_cls)[0]


def load_request_json_with_digest(
    request_path: str, error_cls: type[Exception]
) -> tuple[Any, str]:
    """:func:`load_request_json` plus the ``sha256:`` digest of the bytes it
    parsed, for a caller that records which request it worked from (#12425)."""
    return _read_json_file(
        request_path, noun="request", missing="file not found", error_cls=error_cls
    )


def load_spec_json(spec_path: str, error_cls: type[Exception]) -> dict[str, Any]:
    """Read ``spec_path`` and decode it as a JSON object, raising
    ``error_cls`` for every failure mode ``erc.py``/``power.py``/``mom.py``'s
    ``run_*`` entry points report: missing file, a directory instead of a
    file, an unreadable/undecodable file, invalid JSON, or a non-object.

    Unlike :func:`load_request_json`, this also enforces "is this a JSON
    object" itself -- all three callers need that exact check, folded in
    here rather than left to each caller.
    """
    return load_spec_json_with_digest(spec_path, error_cls)[0]


def load_spec_json_with_digest(
    spec_path: str, error_cls: type[Exception]
) -> tuple[dict[str, Any], str]:
    """:func:`load_spec_json` plus the ``sha256:`` digest of the bytes it
    parsed, for a caller that pins the spec in its report (issue #12244)."""
    spec, digest = _read_json_file(
        spec_path, noun="spec", missing="spec file not found", error_cls=error_cls
    )
    if not isinstance(spec, dict):
        raise error_cls(f"spec '{spec_path}' must be a JSON object")
    return spec, digest
