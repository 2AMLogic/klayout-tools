"""Cheap-mode ``klt lvs --check`` verification of ``provenance.pin_order_sources``
(issue #8306).

Each recorded library, and each file those libraries include, is re-hashed at
its recorded path and compared with its digest. ``$PDK_ROOT`` tokens and
repo-scoped envelopes resolve on the verifying host; a path that resolves
nowhere is ``unverifiable``.

Split from :mod:`~klayout_tools.lvs_netgen_sources`, which records the
sources, for the 500-line per-file ceiling.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from typing import Any

from ._digest import sha256_file
from ._report_verify import get_path, hash_check, resolve_committed_path
from ._report_verify_hints import input_not_found_entry
from .pdk_root_token import expand_pdk_root_token, is_pdk_root_token


def _file_label(echoed: Any) -> str | None:
    if isinstance(echoed, str):
        return echoed
    if isinstance(echoed, Mapping) and isinstance(echoed.get("path"), str):
        return echoed["path"]
    return None


def _resolve_pin_order_source_path(
    echoed: Any, report_path: str, resolved_root: str | None
) -> str | None:
    # An existing recorded root stays authoritative (a library deleted from it
    # reports unverifiable rather than silently matching a host copy); a root
    # recorded on another host that is absent here falls through to
    # ``$PDK_ROOT`` and the host's PDK stores, as docs/cli/lvs.md documents.
    if (
        resolved_root
        and isinstance(echoed, str)
        and is_pdk_root_token(echoed)
        and os.path.isdir(resolved_root)
    ):
        return expand_pdk_root_token(echoed, resolved_root)
    pdk_roots = (resolved_root,) if resolved_root else ()
    return resolve_committed_path(echoed, report_path=report_path, pdk_roots=pdk_roots)


def _attach_missing_source_hint(
    check: dict[str, Any], path: str, report_path: str, echoed: Any
) -> None:
    found_rel: str | None = None
    if not os.path.isabs(path):
        cand = os.path.join(os.path.dirname(os.path.abspath(report_path)), path)
        if os.path.isfile(cand):
            found_rel = os.path.abspath(cand)
    check["input_not_found"] = input_not_found_entry(
        path,
        report_path,
        found_rel,
        override_hint=None,
        include_repo_root=True,
        echoed=echoed,
    )


def _source_check(
    field: str,
    expected: Any,
    echoed: Any,
    report_path: str,
    resolved_root: str | None,
) -> dict[str, Any]:
    """One digest check for a recorded library or included file, naming it in
    ``file``: ``drifted`` when edited, ``unverifiable`` when missing or when
    its recorded path resolves nowhere here."""
    label = _file_label(echoed)
    path = _resolve_pin_order_source_path(echoed, report_path, resolved_root)
    if path is None:
        check = hash_check(field, expected, None)
        check["reason"] = (
            "pin-order source names no path resolvable from this checkout; "
            "cannot verify it"
        )
    else:
        check = hash_check(field, expected, sha256_file(path))
        if not os.path.isfile(path):
            _attach_missing_source_hint(check, path, report_path, echoed)
    if label:
        check["file"] = label
    return check


def pin_order_source_checks(
    committed: dict[str, Any], report_path: str
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Cheap-mode ``--check`` entries for ``provenance.pin_order_sources[].sha256``
    (issue #8306) and for each file those libraries include, plus ``skipped``
    entries for includes the report never pinned (recorded unhashed: a ``$VAR``
    target, or one missing or unreadable when the report was written), the
    layout closure's convention. Legacy reports whose entries carry no
    ``sha256`` key add nothing and therefore replay identically to before."""
    sources = get_path(committed, ("provenance", "pin_order_sources"))
    if not isinstance(sources, list):
        return [], []
    raw_root = get_path(committed, ("reference_conversion", "pdk_root"))
    resolved_root = (
        resolve_committed_path(raw_root, report_path=report_path)
        if raw_root is not None
        else None
    )
    checks: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for index, entry in enumerate(sources):
        if not isinstance(entry, dict) or "sha256" not in entry:
            continue
        base = f"provenance.pin_order_sources[{index}]"
        checks.append(
            _source_check(
                f"{base}.sha256",
                entry.get("sha256"),
                entry.get("path"),
                report_path,
                resolved_root,
            )
        )
        includes = entry.get("includes")
        for position, include in enumerate(
            includes if isinstance(includes, list) else []
        ):
            include = include if isinstance(include, dict) else {}
            field = f"{base}.includes[{position}].sha256"
            if include.get("sha256") is None:
                skipped.append(
                    {
                        "field": field,
                        "reason": f"include {include.get('target')!r} was recorded "
                        f"unhashed ({include.get('unhashed_reason')}); its content "
                        "was never pinned, so it cannot be verified",
                    }
                )
                continue
            checks.append(
                _source_check(
                    field,
                    include["sha256"],
                    include.get("path"),
                    report_path,
                    resolved_root,
                )
            )
    return checks, skipped
