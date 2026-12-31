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
from collections.abc import Iterable, Iterator
from typing import Any

from . import (
    sim_osdi_pin,
    sim_param_file,
    sim_staging,
    sim_stimulus,
    sim_subckt_override,
)
from ._provenance import sha256_file
from .sim_corner_point import CornerPoint
from .sim_errors import SimError
from .sim_reassess_evidence import SectionLibs

#: Measurement fields a legacy archive can confirm: ``spice``/``expr`` from the
#: retained deck, the grading fields from the report's ``measurements[]``.
_DECK_ATTESTED_FIELDS = frozenset(
    "name spice expr unit limits plausible_range spec_row case on_unreached "
    "optional".split()
)


def per_shard(value: Any) -> list[Any]:
    """An ``environment`` value per shard: ``klt sim-merge`` keeps an array
    where shards differ."""
    return value if isinstance(value, list) else [value]


def _recorded(environment: dict[str, Any], key: str) -> list[Any]:
    """The archived values of ``key``, from the shards that record it."""
    return [v for v in per_shard(environment.get(key)) if v is not None]


def _check_netlist_file(
    request: dict[str, Any], request_path: str, environment: dict[str, Any]
) -> None:
    """Refuse a netlist other than the one the report pins. The normalised
    identity covers the include closure; a report without one is compared by
    the digests of its file bytes."""
    shards = list(
        _netlist_shards(
            environment.get("netlist_identity"),
            environment.get("netlist_sha256"),
            environment.get("netlist_closure"),
        )
    )
    identities = {identity for identity, _, _ in shards if identity is not None}
    fallbacks = [
        (digest, closure) for identity, digest, closure in shards if identity is None
    ]
    digests = {digest for digest, _ in fallbacks if digest is not None}
    closures = [closure for _, closure in fallbacks if closure is not None]
    if not (identities or digests or closures):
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
    if (
        (
            identities
            and identities != {sim_staging.netlist_identity(request, netlist_path)[0]}
        )
        or (digests and digests != {sha256_file(netlist_path)})
        or (closures and not _same_closure(request, netlist_path, closures))
    ):
        raise SimError(
            "the request netlist does not match the netlist the report was "
            f"produced from: {netlist_path}",
            carried=(netlist_path,),
        )


def _netlist_shards(
    identity: Any, digest: Any, closure: Any
) -> Iterator[tuple[str | None, str | None, list[dict[str, Any]] | None]]:
    """Align each merge's per-shard arrays with its shared values.

    A closure is itself a list of objects. Only an outer list of closures
    (or nulls) has one slot per shard.
    """
    values = (identity, digest, closure)
    arrays = (
        isinstance(identity, list),
        isinstance(digest, list),
        isinstance(closure, list)
        and any(not isinstance(entry, dict) for entry in closure),
    )
    if not any(arrays):
        yield identity, digest, closure
        return
    if (
        (arrays[0] or (identity is None and arrays[2]))
        and arrays[1]
        and digest
        and all(isinstance(entry, list) for entry in digest)
    ):
        # Merging merges can collapse identical inner arrays to one shared
        # value. Without that boundary, the outer slots cannot distinguish a
        # shared inner array from separate evidence for each input report.
        raise SimError(
            "the report cannot associate netlist evidence with nested shards"
        )
    sizes = {len(value) for value, array in zip(values, arrays, strict=True) if array}
    if len(sizes) != 1:
        raise SimError(
            "the report's per-shard netlist evidence has inconsistent lengths"
        )
    for index in range(sizes.pop()):
        yield from _netlist_shards(
            *(
                value[index] if array else value
                for value, array in zip(values, arrays, strict=True)
            )
        )


def _same_closure(
    request: dict[str, Any], netlist_path: str, closures: list[list[dict[str, Any]]]
) -> bool:
    try:
        current = sim_staging.netlist_closure(request, netlist_path)
    except sim_staging.IncludeStagingError:
        return False
    digests = [e.get("sha256") for e in current]
    return all([e.get("sha256") for e in closure] == digests for closure in closures)


def check_netlist(
    request: dict[str, Any], request_path: str, environment: dict[str, Any]
) -> None:
    """Refuse a netlist, or a model input it is simulated with, other than what
    the report records."""
    _check_netlist_file(request, request_path, environment)
    _check_model_inputs(request, request_path, environment)


def check_echoed_settings(
    request: dict[str, Any],
    analysis: dict[str, Any],
    points: Iterable[CornerPoint],
    environment: dict[str, Any],
) -> None:
    """For a report without a request identity: refuse a stimulus or solver
    options other than the ones it echoes. A retained deck is not compared for
    either."""
    from . import sim

    options = sim._validate_ngspice_options(
        (request.get("options") or {}).get("ngspice_options")
    )
    recorded = per_shard(environment.get("ngspice_options"))
    if any((value or None) != (options or None) for value in recorded):
        raise SimError(
            "the request's options.ngspice_options does not match what the "
            "report records it was produced with"
        )

    try:
        current = {
            point.corner_id: sim_stimulus.deck_lines(
                sim_stimulus.resolve_stimulus(request, analysis, point.supply_v)
            )
            for point in points
        }
    except sim_stimulus.StimulusError as exc:
        raise SimError(str(exc), code=exc.code) from exc
    for echo in per_shard(environment.get("stimulus")):
        for corner_id, signals in _echoed_signals(echo, current):
            if current.get(corner_id) != sim_stimulus.deck_lines(signals):
                raise SimError(
                    f"corner {corner_id!r}: the request's stimulus does not match "
                    "what the report records it was produced with"
                )


def _echoed_signals(
    echo: dict[str, Any] | None, corner_ids: Iterable[str]
) -> list[tuple[str, list[dict[str, Any]]]]:
    """``(corner_id, signals)`` of one ``environment.stimulus`` echo: one
    schedule for every corner, or (supply-relative) one per corner."""
    if echo and echo.get("supply_relative"):
        return [(c["corner_id"], c["signals"]) for c in echo["corners"]]
    return [(corner_id, echo["signals"] if echo else []) for corner_id in corner_ids]


def section_libs(
    request: dict[str, Any], request_path: str, points: Iterable[CornerPoint]
) -> SectionLibs:
    """The model library each corner's sections read, resolved as sim does."""
    from . import sim

    points = list(points)
    request_dir = os.path.dirname(os.path.abspath(request_path))
    models = sim._model_resolution_models(request, request.get("models") or {})
    sim.resolve_corner_section_libs(points, models, request_dir)
    models_lib = None
    if any(sim.needs_models_lib(point) for point in points):
        models_lib = sim.resolve_models_lib(models, request_dir)
    by_corner = {
        point.corner_id: [
            point.section_lib(index, models_lib)
            for index in range(len(point.process_sections or [point.process]))
        ]
        for point in points
        if point.process is not None
    }
    paths = {path for libs in by_corner.values() for path in libs}
    return SectionLibs(by_corner, {path: sha256_file(path) for path in paths})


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
    """The ``sha256`` of each file entry, however ``klt sim-merge`` nested the
    lists. An entry is a leaf: its ``build`` block (issue #12279) holds source
    digests, not loaded files."""
    if isinstance(value, list):
        return set().union(*(_file_digests(item) for item in value))
    digest = value.get("sha256") if isinstance(value, dict) else None
    return {digest} if digest else set()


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
