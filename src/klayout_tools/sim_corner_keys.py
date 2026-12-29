"""Refuse unknown ``corners`` keys; warn about unknown top-level and ``remote``
request keys."""

from __future__ import annotations

from collections.abc import Collection
from difflib import get_close_matches
from typing import Any

from . import _warn
from .sim_errors import SimError

#: Keys accepted in the ``corners`` object across both forms of a sweep.
KNOWN_CORNER_KEYS = frozenset(
    {
        "options",
        "params",
        "process",
        "supply_v",
        "supply_waveforms",
        "temperature_c",
        "temperature_param",
        "units",
        "variants",
    }
)


#: Keys ``klt sim`` reads (or documents) in the ``remote`` object, whichever
#: backend runs the request. A new read of ``request.remote`` adds its key here.
KNOWN_REMOTE_KEYS = frozenset(
    {
        "ami_manifest",
        "hosts",
        "key_name",
        "launcher_cidr",
        "launcher_cidrs",
        "max_hourly_cost_usd",
        "provider",
        "region",
        "security_group_id",
        "spot",
        "ssh_key_path",
        "ssh_ready_timeout_s",
        "ssh_timeout_s",
        "ssh_user",
        "subnet_id",
    }
)


def _unknown_corner_key_message(key: str) -> str:
    message = f"unknown key {key!r} under corners"
    if key == "exclude":
        return f"{message} ('exclude' belongs at the top level of the request)"
    matches = get_close_matches(key, KNOWN_CORNER_KEYS, n=1)
    if matches:
        return f"{message} (did you mean {matches[0]!r}?)"
    return message


def validate_corner_keys(corners: dict[str, Any]) -> None:
    """Refuse misspelled axes before they can silently select default points."""
    unknown = sorted(corners.keys() - KNOWN_CORNER_KEYS, key=str)
    if unknown:
        errors = ", ".join(_unknown_corner_key_message(str(key)) for key in unknown)
        supported = ", ".join(sorted(KNOWN_CORNER_KEYS))
        raise SimError(f"{errors}. Supported keys under corners are {supported}.")


def unknown_key_warnings(
    request: dict[str, Any], known_request_keys: Collection[str]
) -> list[str]:
    """Warnings for unknown top-level and ``remote`` request keys."""
    return [
        f"unknown top-level request key '{key}' (ignored by klt sim)"
        for key in sorted(set(request) - set(known_request_keys))
    ] + remote_key_warnings(request)


def _unknown_remote_key_message(key: str, *, command_list: bool) -> str:
    message = f"unknown request key 'remote.{key}' (ignored by klt sim)"
    if key == "max_units_per_job":
        if command_list:  # one job whatever the cap says, on either key or flag
            return (
                f"{message}; a batch command list runs as one job, so no per-job "
                "unit cap applies to it"
            )
        return (
            f"{message}; the per-job unit cap is 'batch.max_units_per_job' "
            "(or --max-units-per-job)"
        )
    matches = get_close_matches(key, KNOWN_REMOTE_KEYS, n=1)
    return f"{message}; did you mean 'remote.{matches[0]}'?" if matches else message


def remote_key_warnings(request: dict[str, Any]) -> list[str]:
    """Warnings for unknown keys under ``remote``. A ``remote`` that is not an
    object is left to the rules that read it."""
    remote = request.get("remote")
    if not isinstance(remote, dict):
        return []
    command_list = "commands" in request
    return [
        _unknown_remote_key_message(key, command_list=command_list)
        for key in sorted(remote.keys() - KNOWN_REMOTE_KEYS)
    ]


def warn_unknown_remote_keys(request: dict[str, Any]) -> list[str]:
    """Put :func:`remote_key_warnings` on stderr, so a real run says it too, and
    return them. Under ``--format json`` a run that ends in the error envelope
    (perhaps after its job was submitted) carries them in ``error.warnings``."""
    warnings = remote_key_warnings(request)
    if not warnings:  # a quiet library run must not load the CLI and klayout.db
        return warnings
    from .cli._stdout_encoding import escaped  # ``cli`` imports this module

    for warning in warnings:
        _warn.warn(f"klt sim: warning: {escaped(warning)}", retain=warning)
    return warnings


def plan_remote_key_warnings(
    request: dict[str, Any], plan_out: dict[str, Any] | None
) -> list[str]:
    """The warnings of a ``--batch-set`` member's preflight. Only a dry run
    (``plan_out`` given) warns here: no ``run_sim``, which warns, follows it."""
    return [] if plan_out is None else warn_unknown_remote_keys(request)
