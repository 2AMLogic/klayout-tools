"""Cheap-mode ``klt lvs --check`` verification of ``provenance.pin_order_sources``
(issues #8306, #9886).

Each recorded library, and each file those libraries include, is re-hashed at
its recorded path and compared with its digest. ``$PDK_ROOT`` tokens and
repo-scoped envelopes resolve on the verifying host; a path that resolves
nowhere is ``unverifiable``, which is what ``portable_paths: true`` leaves for
a file outside every scope it can name:
``{"path": null, "scope": "external"}``. Two ``--check`` options handle those
without relaxing the default:

- ``--pin-order-file INDEX=PATH`` (:func:`parse_pin_order_file_overrides`)
  hashes ``PATH`` against the digest of source ``INDEX``, whatever the report
  recorded for its path;
- ``--skip-external-pin-order`` waives each redacted digest, listing it under
  the result's ``skipped``.

Split from :mod:`~klayout_tools.lvs_netgen_sources`, which records the
sources, for the 500-line per-file ceiling.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from typing import Any

from ._digest import sha256_file
from ._report_verify import get_path, hash_check, resolve_committed_path
from ._report_verify_hints import input_hash_check, input_not_found_entry
from .lvs_base import LvsError
from .pdk_root_token import expand_pdk_root_token, is_pdk_root_token

#: The ``--check`` option supplying one pin-order file explicitly (issue #9886).
PIN_ORDER_FILE_FLAG = "--pin-order-file"
_SKIP_FLAG = "--skip-external-pin-order"
_REDACTED = '{"path": null, "scope": "external"}'


def parse_pin_order_file_overrides(
    raw: Sequence[str] | None,
) -> dict[int, str] | None:
    """``--pin-order-file INDEX=PATH`` entries into ``{index: path}``, or
    ``None`` when the flag was not given.

    Raises :class:`LvsError` for an entry that is not ``INDEX=PATH`` (``INDEX``
    a zero-based decimal integer, ``PATH`` non-empty) or that names one index
    twice: which file stands in for a source would be ambiguous. Which sources
    exist is the report's to say, so an index is matched against it by
    :func:`pin_order_source_checks`.
    """
    if raw is None:
        return None
    overrides: dict[int, str] = {}
    for entry in raw:
        index_text, sep, path = entry.partition("=")
        path = path.strip()
        if not sep or not _is_index(index_text) or not path:
            raise LvsError(
                f"{PIN_ORDER_FILE_FLAG} entry {entry!r} is not INDEX=PATH -- e.g. "
                f"{PIN_ORDER_FILE_FLAG} 0=pinned/pin.spice, where INDEX is the "
                "zero-based position in provenance.pin_order_sources"
            )
        index = int(index_text)
        if index in overrides:
            raise LvsError(
                f"{PIN_ORDER_FILE_FLAG} names index {index} twice: "
                f"{overrides[index]!r} and {path!r}"
            )
        overrides[index] = path
    return overrides


def _is_index(text: str) -> bool:
    # A decimal integer short enough for ``int()`` to accept on every build.
    return text.isdecimal() and len(text) < 10


def _validated_overrides(
    overrides: Mapping[int, str] | None, sources: Any
) -> dict[int, str]:
    """Reject an override whose index names no source with a recorded digest:
    ignored, it would leave the report ``unverifiable`` for that digest with
    the caller believing the file had been supplied."""
    for index, path in (overrides or {}).items():
        entry = (
            sources[index]
            if isinstance(sources, list) and 0 <= index < len(sources)
            else None
        )
        if not (isinstance(entry, dict) and "sha256" in entry):
            raise _override_target_error(index, path, sources)
    return dict(overrides or {})


def _override_target_error(index: int, path: str, sources: Any) -> LvsError:
    if isinstance(sources, list) and 0 <= index < len(sources):
        detail = f"provenance.pin_order_sources[{index}] records no sha256"
    else:
        count = len(sources) if isinstance(sources, list) else 0
        plural = "" if count == 1 else "s"
        detail = f"the report records {count} pin-order source{plural}"
    return LvsError(f"{PIN_ORDER_FILE_FLAG} {index}={path!r} is invalid: {detail}")


def _is_redacted(path: Any) -> bool:
    """Whether a recorded path is the redacted ``portable_paths`` spelling,
    ``{"path": null, "scope": "external"}``, and nothing else."""
    return (
        isinstance(path, Mapping)
        and path.get("path") is None
        and path.get("scope") == "external"
    )


def _waived(field: str, what: str) -> dict[str, str]:
    return {
        "field": field,
        "reason": f"recorded path is {_REDACTED}: the report names no location "
        f"for this {what}, so its digest is waived by {_SKIP_FLAG}",
    }


def _readable_sha256(path: str | None) -> str | None:
    try:
        return sha256_file(path)
    except OSError:
        return None


def _override_check(
    field: str,
    expected: Any,
    echoed: Any,
    report_path: str,
    override: str,
) -> dict[str, Any]:
    """``field`` re-hashed from the ``--pin-order-file`` override instead of
    the recorded path. A file that cannot be read is ``unverifiable``, like
    any other missing input -- never a traceback -- and ``file`` names the
    override, the file actually hashed."""
    check = input_hash_check(
        field,
        expected,
        echoed,
        report_path,
        override=override,
        hasher=_readable_sha256,
        override_hint=f"{PIN_ORDER_FILE_FLAG} INDEX=an absolute path",
        include_repo_root=True,
    )
    check["file"] = override
    if check["actual"] is None and "input_not_found" not in check:
        check["reason"] = (
            f"could not read the {PIN_ORDER_FILE_FLAG} override {override!r}"
        )
    return check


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


def _include_checks(
    includes: Any,
    base: str,
    report_path: str,
    resolved_root: str | None,
    skip_external: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """The digest checks of one source's includes, and the ``skipped`` entries
    for those the report never hashed or the caller waived."""
    checks: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    for position, include in enumerate(includes if isinstance(includes, list) else []):
        include = include if isinstance(include, dict) else {}
        field = f"{base}.includes[{position}].sha256"
        digest = include.get("sha256")
        if digest is None:
            skipped.append(
                {
                    "field": field,
                    "reason": f"include {include.get('target')!r} was recorded "
                    f"unhashed ({include.get('unhashed_reason')}); its content "
                    "was never pinned, so it cannot be verified",
                }
            )
        elif skip_external and _is_redacted(include.get("path")):
            skipped.append(_waived(field, "include"))
        else:
            checks.append(
                _source_check(
                    field,
                    digest,
                    include.get("path"),
                    report_path,
                    resolved_root,
                )
            )
    return checks, skipped


def pin_order_source_checks(
    committed: dict[str, Any],
    report_path: str,
    pin_order_files: Mapping[int, str] | None = None,
    skip_external: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Cheap-mode ``--check`` entries for ``provenance.pin_order_sources[].sha256``
    (issue #8306) and for each file those libraries include, plus ``skipped``
    entries for includes the report never pinned (recorded unhashed: a ``$VAR``
    target, or one missing or unreadable when the report was written), the
    layout closure's convention. Legacy reports whose entries carry no
    ``sha256`` key add nothing and therefore replay identically to before.

    ``pin_order_files`` (issue #9886, ``--pin-order-file``) maps a source's
    zero-based index to a file hashed in place of its recorded path; an index
    naming no recorded digest is an :class:`LvsError`. ``skip_external``
    (``--skip-external-pin-order``) waives each source or include recorded
    ``{"path": null, "scope": "external"}`` -- a digest that cannot be checked
    here -- as a ``skipped`` entry. An explicit override is checked either way.
    """
    sources = get_path(committed, ("provenance", "pin_order_sources"))
    overrides = _validated_overrides(pin_order_files, sources)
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
        override = overrides.get(index)
        if override is not None:
            checks.append(
                _override_check(
                    f"{base}.sha256",
                    entry["sha256"],
                    entry.get("path"),
                    report_path,
                    override,
                )
            )
        elif skip_external and _is_redacted(entry.get("path")):
            skipped.append(_waived(f"{base}.sha256", "pin-order source"))
        else:
            checks.append(
                _source_check(
                    f"{base}.sha256",
                    entry["sha256"],
                    entry.get("path"),
                    report_path,
                    resolved_root,
                )
            )
        include_checks, include_skipped = _include_checks(
            entry.get("includes"), base, report_path, resolved_root, skip_external
        )
        checks.extend(include_checks)
        skipped.extend(include_skipped)
    return checks, skipped
