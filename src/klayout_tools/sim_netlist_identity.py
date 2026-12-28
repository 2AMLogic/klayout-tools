"""Netlist-identity gate and report stamp for ``klt sim`` (issue #3074).

Split out of :mod:`klayout_tools.sim` (file-size ratchet, issue #6878). The
identity itself is computed by :func:`klayout_tools.sim_staging.netlist_identity`;
the two helpers here act on its ``(identity, error)`` result: one refuses to
simulate when the request's ``expect_netlist_identity`` does not match, the
other records the identity (or why it is unavailable) on the report.
:func:`request_identity` (issue #11395) is the request's counterpart, and
:func:`corner_record` the per-corner one, both of which ``klt sim-reassess``
compares.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from ._provenance import sha256_file
from .sim_errors import SimError


def check_expected_netlist_identity(
    expect_identity: Any,
    netlist_identity: str | None,
    netlist_identity_error: str | None,
    netlist_ref: str,
) -> None:
    """Issue #3074: refuse to simulate when the request's
    ``expect_netlist_identity`` does not match the netlist's stamp."""
    if expect_identity is None:
        return
    if not isinstance(expect_identity, str) or not expect_identity:
        raise SimError("expect_netlist_identity must be a non-empty string")
    if netlist_identity is None:
        raise SimError(
            "expect_netlist_identity was given but the netlist identity "
            f"could not be computed: {netlist_identity_error}"
        )
    if expect_identity != netlist_identity:
        raise SimError(
            "netlist identity mismatch: request expects "
            f"{expect_identity} but '{netlist_ref}' has {netlist_identity} "
            "(the referenced record was produced from a different netlist)"
        )


#: Request keys that say which corners run and where, not what is measured.
_NOT_A_DEFINITION = frozenset({"corners", "exclude", "backend", "remote", "batch"})


def request_identity(request: dict[str, Any]) -> str:
    """``"sha256:<hex>"`` of the loaded request, before any defaults are
    resolved into it. Left out: ``measurements[].on_unreached`` (the policy a
    reassessment changes), the corner grid (checked against ``corners[]``, and
    split between merged shards), where it ran (``backend``, ``remote``,
    ``batch``) and ``options.require_pdk_match`` (a CLI flag writes it)."""
    normal = {k: v for k, v in request.items() if k not in _NOT_A_DEFINITION}
    options = dict(normal.pop("options", None) or {})
    options.pop("require_pdk_match", None)
    if options:
        normal["options"] = options
    if isinstance(measurements := normal.get("measurements"), list):
        normal["measurements"] = [
            {k: v for k, v in spec.items() if k != "on_unreached"}
            if isinstance(spec, dict)
            else spec
            for spec in measurements
        ]
    text = json.dumps(normal, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def corner_record(
    point: Any, fail_on_diagnostic: Any, models_lib: str | None
) -> dict[str, Any]:
    """Additive ``corners[]`` fields a later reassessment reads: the grading
    policy, and the model sections a ``corners.process`` bundle's name selected
    with the digest of the library each was read from, in order (neither the
    name nor the report-wide digests say which)."""
    record: dict[str, Any] = {"fail_on_diagnostic": list(fail_on_diagnostic)}
    if point.process_sections is not None:
        record["process_sections"] = list(point.process_sections)
        record["process_section_lib_sha256"] = [
            sha256_file(point.section_lib(index, models_lib))
            for index in range(len(point.process_sections))
        ]
    return record


def stamp_netlist_identity(
    environment: dict[str, Any],
    netlist_identity: str | None,
    netlist_identity_error: str | None,
    request_identity: str,
) -> None:
    """Issue #3074: record the netlist identity (or why it is unavailable),
    and the request's (issue #11395)."""
    environment["request_identity"] = request_identity
    environment["netlist_identity"] = netlist_identity
    if netlist_identity_error is not None:
        environment["netlist_identity_error"] = netlist_identity_error
