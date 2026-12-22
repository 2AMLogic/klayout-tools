"""Resolve caller-supplied SPEFs and record their identities in STA reports."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from ._digest import content_hash_required
from ._sta_artifact_inputs import StoredInputs, names_stored_object
from .post_route_sta_errors import PostRouteStaError

_INTERCONNECT_CORNERS = ("min", "nom", "max")


def resolve_spef_map(spef_field: dict[str, Any], request_dir: str) -> dict[str, str]:
    """Issue #3228: validate map-form ``request.spef`` and return the engine
    paths keyed by interconnect corner in canonical min/nom/max order. An
    ``artifact:`` URI (issue #10185) is returned as it is, for
    :meth:`StoredInputs.fetch_map` to exchange for its fetched copy."""
    if not spef_field:
        raise PostRouteStaError(
            "request.spef must be a non-empty object when given as a map"
        )
    unknown = [key for key in spef_field if key not in _INTERCONNECT_CORNERS]
    if unknown:
        raise PostRouteStaError(
            f"request.spef has unknown interconnect corner '{unknown[0]}' "
            f"-- allowed keys are {', '.join(_INTERCONNECT_CORNERS)}"
        )
    resolved: dict[str, str] = {}
    for key in _INTERCONNECT_CORNERS:
        if key not in spef_field:
            continue
        value = spef_field[key]
        if not isinstance(value, str) or not value:
            raise PostRouteStaError(
                f"request.spef.{key} must be a non-empty string when given"
            )
        if names_stored_object(f"spef.{key}", value):
            resolved[key] = value
            continue
        path = value if os.path.isabs(value) else os.path.join(request_dir, value)
        if not os.path.isfile(path):
            raise PostRouteStaError(f"spef not found for request.spef.{key}: {value}")
        resolved[key] = os.path.realpath(path)
    return resolved


def resolve_spef(spef_field: Any, request_dir: str) -> str | None:
    """The engine path of a scalar ``request.spef`` -- or, for an ``artifact:``
    URI (issue #10185), the URI itself, for :meth:`StoredInputs.fetch`."""
    if spef_field is None:
        return None
    if not isinstance(spef_field, str) or not spef_field:
        raise PostRouteStaError("request.spef must be a non-empty string when given")
    if names_stored_object("spef", spef_field):
        return spef_field
    path = (
        spef_field
        if os.path.isabs(spef_field)
        else os.path.join(request_dir, spef_field)
    )
    if not os.path.isfile(path):
        raise PostRouteStaError(f"spef not found: {spef_field}")
    return os.path.realpath(path)


def _file_state(path: str) -> tuple[int, ...]:
    stat = os.stat(path)
    # Ignore access time, which OpenROAD's own reads may advance.
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


@contextmanager
def stable_input_hashes(
    scalar: str | None, mapped: dict[str, str] | None
) -> Iterator[dict[str | None, str]]:
    """Hash each input once and reject the run if its bytes change before engine exit.

    The file's stat tuple is only the cheap trigger for the recheck; the digest
    decides. Metadata that moves while the bytes stay put (``touch``, ``chmod``,
    a byte-identical rewrite) leaves the recorded digest correct, so it must not
    discard a completed run. Same predicate as the DEF guard in ``post_route_sta``.
    """
    paths: dict[str | None, str] = dict((mapped or {}).items())
    if scalar is not None:
        paths[None] = scalar
    try:
        before = {path: _file_state(path) for path in dict.fromkeys(paths.values())}
        by_path = {path: content_hash_required(path) for path in before}
    except OSError as exc:
        raise PostRouteStaError(f"could not hash SPEF input: {exc}") from exc

    yield {corner: by_path[path] for corner, path in paths.items()}

    for path, initial in before.items():
        try:
            # Short-circuit: an untouched file costs one stat, not a re-read.
            changed = _file_state(path) != initial and (
                content_hash_required(path) != by_path[path]
            )
        except OSError as exc:
            raise PostRouteStaError(
                f"could not recheck SPEF input '{path}': {exc}"
            ) from exc
        if changed:
            raise PostRouteStaError(f"SPEF input '{path}' changed during STA")


def request_hashes(
    spef_field: Any, request_dir: str, stored: StoredInputs
) -> dict[str | None, str]:
    """Digest each SPEF a request's ``spef`` field names, without running STA.

    Resolves exactly as :func:`post_route_sta.run_sta` does (same validation,
    same ``realpath``, an ``artifact:`` URI fetched and verified through
    ``stored``) and returns the shape :func:`stable_input_hashes` yields
    and :func:`attach_hashes` records: ``{None: digest}`` for a scalar,
    ``{interconnect_corner: digest}`` for the map form, ``{}`` when the request
    has no ``spef``. This is the one-shot re-hash ``klt sta --check`` compares
    against the report; it carries no run-time stability guard. Raises
    :class:`PostRouteStaError` for an invalid or missing SPEF, or one that
    cannot be read.
    """
    paths: dict[str | None, str]
    if isinstance(spef_field, dict):
        mapped = stored.fetch_map("spef", resolve_spef_map(spef_field, request_dir))
        paths = dict((mapped or {}).items())
    else:
        scalar = stored.fetch("spef", resolve_spef(spef_field, request_dir))
        paths = {} if scalar is None else {None: scalar}
    try:
        by_path = {path: content_hash_required(path) for path in set(paths.values())}
    except OSError as exc:
        raise PostRouteStaError(f"could not hash SPEF input: {exc}") from exc
    return {corner: by_path[path] for corner, path in paths.items()}


def attach_hashes(response: dict[str, Any], hashes: dict[str | None, str]) -> None:
    if None in hashes:
        response["spef_content_hash"] = hashes[None]
    elif hashes:
        for entry in response["corners"]:
            entry["spef_content_hash"] = hashes[entry["interconnect_corner"]]
