"""Does a ``klt sim-reassess`` request correspond to the archived report?

A report records the digests of its netlist and model inputs and the identity
of the request that produced it
(:func:`sim_netlist_identity.request_identity`). Any of them differing is a
detectable mismatch that refuses the reassessment. A report that predates the
request identity leaves only the retained deck, which spells out ``spice`` and
``expr`` measurements and nothing else.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from typing import Any

from . import sim_osdi_pin, sim_param_file, sim_staging, sim_subckt_override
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


def _check_netlist_file(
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


def check_netlist(
    request: dict[str, Any], request_path: str, environment: dict[str, Any]
) -> None:
    """Refuse a netlist, or a model input it is simulated with, other than what
    the report records."""
    _check_netlist_file(request, request_path, environment)
    _check_model_inputs(request, request_path, environment)


def _dicts(value: Any) -> Iterator[dict[str, Any]]:
    """Every object inside ``value``, however ``klt sim-merge`` nested it."""
    if isinstance(value, dict):
        yield value
        value = list(value.values())
    if isinstance(value, list):
        for item in value:
            yield from _dicts(item)


def _check_model_inputs(
    request: dict[str, Any], request_path: str, environment: dict[str, Any]
) -> None:
    """Refuse a model library, parameter file, per-section library or subckt
    replacement whose contents differ from what the report records. The request
    identity covers how each is named, not what it holds."""
    from . import sim

    request_dir = os.path.dirname(os.path.abspath(request_path))
    models = sim._model_resolution_models(request, request.get("models") or {})
    points = sim.expand_corners(
        request.get("corners") or {}, request.get("exclude") or []
    )
    lib = set(_recorded(environment, "models_lib_sha256"))
    if lib and any(sim.needs_models_lib(point) for point in points):
        _same_inputs(
            "models.lib",
            {sha256_file(sim.resolve_models_lib(models, request_dir))},
            lib,
        )

    param = sim_param_file.resolve_param_file([], models, request_dir)
    _same_inputs(
        "models.param_file",
        {sha256_file(param)} if param else set(),
        set(_recorded(environment, "models_param_file_sha256")),
    )

    _same_inputs(
        "corners.process section library",
        {
            sha256_file(p)
            for p in sim.resolve_corner_section_libs(points, models, request_dir)
        },
        _file_digests(environment.get("corner_section_libs")),
    )

    if compiled := _file_digests(environment.get("osdi_preload")):
        # A runner resolves some entries itself: compare what was hashed.
        present = sim_osdi_pin.resolve_request_osdi(request, request_dir)
        _same_inputs(
            "options.osdi_preload",
            compiled & {sha256_file(p) for p in present},
            compiled,
        )

    replaced: set[tuple[str, str | None]] = set()
    if "netlist_overrides" in request:
        try:
            overrides = sim_subckt_override.parse_spec(
                request["netlist_overrides"], request_dir
            )
        except sim_subckt_override.OverrideError as exc:
            raise SimError(str(exc)) from exc
        replaced = {(o.name.lower(), sha256_file(o.replacement)) for o in overrides}
    _same_inputs(
        "netlist_overrides replacement",
        replaced,
        {
            (str(d.get("name")).lower(), d["replacement_sha256"])
            for d in _dicts(environment.get("netlist_overrides"))
            if "replacement_sha256" in d
        },
    )


def _file_digests(value: Any) -> set[str]:
    return {d["sha256"] for d in _dicts(value) if d.get("sha256")}


def _same_inputs(label: str, current: set[Any], recorded: set[Any]) -> None:
    if current != recorded:
        raise SimError(
            f"the request's {label} does not match what the report records it was "
            "produced with"
        )


def _identities(environment: dict[str, Any]) -> list[Any]:
    """One recorded identity per shard; ``None`` for a shard that predates it."""
    recorded = environment.get("request_identity")
    return recorded if isinstance(recorded, list) else [recorded]


def is_attested(identity: str, environment: dict[str, Any]) -> bool:
    """``True`` when every shard of the report records this request's identity."""
    return all(value == identity for value in _identities(environment))


def check_request(identity: str, environment: dict[str, Any]) -> bool:
    """:func:`is_attested`, after refusing a report that records another
    request's identity."""
    if any(v is not None and v != identity for v in _identities(environment)):
        raise SimError(
            "the request does not correspond to the report: it differs from the "
            "request that produced it (only measurements[].on_unreached may "
            "change; corners and exclude are checked against corners[])"
        )
    return is_attested(identity, environment)


def unattested_by_deck(
    request: dict[str, Any], environment: dict[str, Any], identity: str
) -> tuple[str, ...] | None:
    """What a retained deck cannot confirm, for a report with any shard that
    records no request identity: any other measurement form, and a netlist
    override. ``None`` for an :func:`is_attested` report."""
    if is_attested(identity, environment):
        return None
    names = [
        str(spec["name"])
        for spec in request.get("measurements") or []
        if not _DECK_ATTESTED_FIELDS.issuperset(spec)
    ]
    if request.get("netlist_overrides") or environment.get("netlist_overrides"):
        names.append("netlist_overrides")
    return tuple(names)
