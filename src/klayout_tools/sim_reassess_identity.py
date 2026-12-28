"""Does a ``klt sim-reassess`` request correspond to the archived report?

A report records its netlist's digests and the identity of the request that
produced it (:func:`sim_netlist_identity.request_identity`). Either one
differing is a detectable mismatch that refuses the reassessment. A report
that predates the request identity leaves only the retained deck, which spells
out ``spice`` and ``expr`` measurements and nothing else.
"""

from __future__ import annotations

import os
from typing import Any

from . import sim_staging
from ._provenance import sha256_file
from .sim_errors import SimError

#: Measurement fields a legacy archive can confirm: ``spice``/``expr`` from the
#: retained deck, the grading fields from the report's ``measurements[]``.
_DECK_ATTESTED_FIELDS = frozenset(
    "name spice expr unit limits plausible_range spec_row case on_unreached "
    "optional".split()
)


def _recorded(environment: dict[str, Any], key: str) -> list[Any]:
    """The archived values of ``key``: ``klt sim-merge`` keeps one per shard."""
    value = environment.get(key)
    values = value if isinstance(value, list) else [value]
    return [v for v in values if v is not None]


def check_netlist(
    request: dict[str, Any], request_path: str, environment: dict[str, Any]
) -> None:
    """Refuse a netlist other than the one the report pins. The normalised
    identity covers the include closure; a report without one is compared by
    the digests of its file bytes."""
    identities = _recorded(environment, "netlist_identity")
    digests = _recorded(environment, "netlist_sha256")
    if not identities and not digests:
        return
    from . import sim

    netlist_path = sim.resolve_relative(
        request["netlist"], os.path.dirname(os.path.abspath(request_path))
    )
    if not os.path.isfile(netlist_path):
        raise SimError(
            f"netlist not found: {netlist_path} -- the report pins its netlist, "
            "so the request cannot be verified without it",
            carried=(netlist_path,),
        )
    if identities:
        current, _ = sim_staging.netlist_identity(request, netlist_path)
        same = all(value == current for value in identities)
    else:
        same = all(value == sha256_file(netlist_path) for value in digests)
        same = same and _same_closure(request, netlist_path, environment)
    if not same:
        raise SimError(
            "the request netlist does not match the netlist the report was "
            f"produced from: {netlist_path}",
            carried=(netlist_path,),
        )


def _same_closure(
    request: dict[str, Any], netlist_path: str, environment: dict[str, Any]
) -> bool:
    archived = environment.get("netlist_closure")
    if not isinstance(archived, list):
        return True
    try:
        current = sim_staging.netlist_closure(request, netlist_path)
    except sim_staging.IncludeStagingError:
        return False
    return [e.get("sha256") for e in archived] == [e.get("sha256") for e in current]


def check_request(identity: str, environment: dict[str, Any]) -> bool:
    """``True`` when the report records this request's identity, ``False`` when
    it records none; another identity is refused."""
    recorded = environment.get("request_identity")
    values = recorded if isinstance(recorded, list) else [recorded]
    if any(value is not None and value != identity for value in values):
        raise SimError(
            "the request does not correspond to the report: it differs from the "
            "request that produced it (only measurements[].on_unreached may "
            "change; corners and exclude are checked against corners[])"
        )
    return all(value == identity for value in values)


def unattested_by_deck(
    request: dict[str, Any], environment: dict[str, Any]
) -> tuple[str, ...] | None:
    """What a retained deck cannot confirm, for a report with no request
    identity: any other measurement form, and a netlist override. ``None``
    for a report that records one, which :func:`check_request` compares."""
    if environment.get("request_identity") is not None:
        return None
    names = [
        str(spec["name"])
        for spec in request.get("measurements") or []
        if not _DECK_ATTESTED_FIELDS.issuperset(spec)
    ]
    if request.get("netlist_overrides") or environment.get("netlist_overrides"):
        names.append("netlist_overrides")
    return tuple(names)
