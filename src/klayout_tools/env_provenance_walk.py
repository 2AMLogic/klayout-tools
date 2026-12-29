"""Field walker for the absolute-path lint in :mod:`klayout_tools.env_provenance`.

Split out so ``env_provenance.py`` stays under its per-file size ceiling.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping
from typing import Any

#: A value starting like this is rooted: ``/x``, ``\\x`` or a drive letter.
_ROOTED_RE = re.compile(r"\s*(?:[\\/]|[A-Za-z]:)")


def _worker_environment_parent(parts: tuple[str | int, ...]) -> bool:
    """Match a remote environment from sim or one of PEX's two simulation sides.

    A split deck-list run keeps each shard's own remote block under
    ``environment.remote.shards[<i>].remote`` (issue #10200): the same
    worker observation, one level further down."""
    if len(parts) >= 2 and parts[-2] == "fleet" and isinstance(parts[-1], int):
        parts = parts[:-2]
    match parts:
        case ("environment", "remote"):
            return True
        case ("environment", "remote", "shards", int(), "remote"):
            return True
        case (
            "testbenches",
            int(),
            "sides",
            "schematic" | "extracted",
            "environment",
            "remote",
        ):
            return True
        case _:
            return False


def _worker_observation(key: object, parts: tuple[str | int, ...]) -> bool:
    """Whether ``key`` under ``parts`` holds worker-observed facts to skip.

    ``worker_environment`` is the worker's whole capture
    (:func:`_worker_environment_parent`). A split deck-list run also keeps
    each slice's observed PDK block on its shard summary as ``worker_pdk``
    (issue #9399), so ``environment.remote.shards[<i>].worker_pdk`` -- whose
    ``root`` is a path on the execution host -- is the same observation under
    a second name. Only that exact location is exempt.
    """
    if key == "worker_environment":
        return _worker_environment_parent(parts)
    return key == "worker_pdk" and (
        len(parts) == 4
        and parts[:3] == ("environment", "remote", "shards")
        and isinstance(parts[3], int)
    )


def _single_path_field(parts: tuple[str | int, ...]) -> bool:
    """Whether a report defines the field at ``parts`` as one filesystem path."""
    match parts:
        case ("netlist" | "models_lib",):  # a dry run's plain strings
            return True
        case ("staged_files" | "staged_includes", int(), "source_path"):
            return True
        case ("plots", int(), "path") | ("measurements", int(), "plot"):
            return True
        case ("requests", int(), "report" | "expected_report"):
            return True
        case ("corners", int(), "artifacts", str()):
            return True
        case ("corners", int(), "artifacts", "plots", int(), "path"):
            return True
        case ("corners", int(), "passes", int(), "raw"):
            return True
        case _:
            return False


def _relative_path_value(
    holder: Mapping, parts: tuple[str | int, ...], value: object
) -> bool:
    """Whether ``value`` is, as a whole, a relative path (issue #10968): an
    unrooted single line in a single-path field, or the ``path`` of a
    ``{path, scope: "repo"}`` object. A ``/`` further along such a value --
    ``results (rev A)/plots/x.svg`` -- is a separator, not a root, which the
    text scan cannot tell. Prose is never exempted.
    """
    if not isinstance(value, str) or "\n" in value or _ROOTED_RE.match(value):
        return False
    if parts[-1] == "path" and holder.get("scope") == "repo":
        return True
    return _single_path_field(parts)


def walk_string_fields(value: Any, path: str) -> Iterable[tuple[str, str]]:
    """Every string in a JSON-decoded ``value`` as ``(dotted_field, text)``.

    Mapping *keys* are yielded too (a dict keyed by an absolute path leaks
    just as thoroughly as one valued by it), and list elements are addressed
    by index -- the same dotted-path convention ``_report_verify
    .diff_verdict_fields`` reports drift under, so a field named by one tool
    is findable with the other.
    """
    return _walk(value, path, None)


def _walk(
    value: Any, path: str, lint_parts: tuple[str | int, ...] | None
) -> Iterable[tuple[str, str]]:
    """Keep JSON keys and array indices distinct when scoping the lint exemption."""
    if isinstance(value, Mapping):
        for key, item in value.items():
            if lint_parts is not None and _worker_observation(key, lint_parts):
                continue
            child = f"{path}.{key}" if path else str(key)
            if isinstance(key, str):
                yield child, key
            parts = (*lint_parts, str(key)) if lint_parts is not None else None
            if parts is not None and _relative_path_value(value, parts, item):
                continue
            yield from _walk(item, child, parts)
        return
    if isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            child = f"{path}.{index}" if path else str(index)
            yield from _walk(
                item, child, (*lint_parts, index) if lint_parts is not None else None
            )
        return
    if isinstance(value, str):
        yield (path or "<root>"), value


def walk_lintable_string_fields(payload: Any) -> Iterable[tuple[str, str]]:
    """:func:`walk_string_fields` minus the remote-worker observations and the
    values that are relative paths as a whole (:func:`_relative_path_value`)."""
    return _walk(payload, "", ())


def common_repo_root(
    paths: Iterable[str | os.PathLike[str] | None],
    *,
    find_repo_root: Any,
) -> str | None:
    """One repo root for a run that records several input paths (#5631).

    Each non-``None`` path contributes ``find_repo_root`` of its own directory
    (``None`` results are dropped, so an input outside every repo never
    constrains the others). Returns the candidate that contains every other
    candidate -- the outermost when repos are nested -- so ``{path, scope}``
    fields of one report all share one anchor. When no candidate contains the
    rest (unrelated sibling repos) the first path's root wins and the others
    normalise to ``scope: "external"``. ``None`` when no path has a root.

    The returned root is whatever ``find_repo_root`` produced, so a finder that
    returns :class:`~klayout_tools.env_provenance_repo.CheckoutRoot`
    (``find_checkout_root``) hands its per-path exclusion verdicts through
    (issue #9457).
    """
    roots: list[str] = []
    for path in paths:
        if path is None:
            continue
        root = find_repo_root(os.path.dirname(os.path.abspath(path)))
        if root is not None:
            roots.append(root)
    if not roots:
        return None
    for cand in roots:
        if all(r == cand or r.startswith(cand.rstrip(os.sep) + os.sep) for r in roots):
            return cand
    return roots[0]
