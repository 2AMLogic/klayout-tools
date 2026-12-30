"""``klt.layout_plan.request/1``: the plan-JSON contract + a pure reference
validator.

The shipped contract -- request fields, device references, supported
topologies, the validation boundary, the response shape -- is
``docs/cli/layout-plan.md``; where this docstring and that document
disagree, the document (and the code) win. Executing a validated plan is
:mod:`klayout_tools.layout_plan_execute`, reachable from the shell as
``klt layout-plan execute`` (``docs/cli/layout-plan-execute.md``).

**Validator entry points.** Each answers one question -- *is this plan
document internally consistent, and does every reference it makes
actually resolve?* -- and nothing more:

* :func:`validate_layout_plan` ``(request, digest)`` -- the pure
  function; no file I/O. ``digest`` is a
  :func:`klayout_tools.netlist_digest.build_netlist_digest` result.
* :func:`validate_layout_plan_document` ``(request, request_dir=None)``
  -- builds the digest itself from the plan's own ``netlist`` fields.
* :func:`validate_layout_plan_json` ``(raw_json, request_dir=None)``
  -- the same, from JSON text; invalid JSON syntax is a
  :class:`LayoutPlanUsageError`.

**Scope: contract + validation only.** This module never generates
geometry, never calls :func:`klayout_tools.gen.generate`/
:func:`klayout_tools.gen_compose.compose`, and never writes a GDS/OASIS
stream. Netlist ingestion goes through ``klt lvs``'s own reference-side
reader (via :mod:`klayout_tools.netlist_digest`), never a private SPICE
parse. ``request.pdk`` is validated for shape only (the same
:data:`klayout_tools.gen_compose_request_keys._ALLOWED_PDK_KEYS` allow-list every
``klt gen``-family verb uses); this module never calls
:func:`klayout_tools.pdk.find_pdk`, so validating a plan needs no PDK on
disk. Whether a group's devices all share one device class, and whether
that class is one its generator can draw, are likewise left to execution,
which compiles each group to one ``gen_compose`` ``blocks[]`` entry.

**A digest device ``name`` is per-class, so a bare name can be ambiguous
-- and an ambiguous reference is an error, never a silent first match.**
``NetlistSpiceReader`` strips the leading SPICE element-type letter from
an instance token (``"M1"`` -> ``"1"``, ``"R1"`` -> ``"1"``), so ``"1"``
can name a MOS device, a resistor, and a capacitor in the same circuit.
A ``device_groups[].devices`` entry is therefore **either** a bare
string (``"1"``) **or** a class-qualified object
(``{"name": "1", "device_class": "PFET"}``). Resolution rules:

* a **qualified** entry must match a digest device on *both* ``name`` and
  ``device_class`` (an unmatched pair is an application error naming the
  classes that name does have);
* an **unqualified** entry must match exactly one digest device *class*
  for that name -- unique, it resolves (and the response echoes the
  resolved ``device_class``); ambiguous across two or more classes, it
  is an application error telling the author to qualify it.

**Exit-code trichotomy.** ``docs/json-contract.md`` normally reserves
exit ``2`` for argparse's own CLI usage mistakes, but this module adds
no ``klt`` subcommand, so ``2`` and ``1`` split the space it does own:

* :class:`LayoutPlanUsageError` (exit ``2``) -- the document does not
  conform to the ``klt.layout_plan.request/1`` shape: invalid JSON
  syntax, a wrong JSON type, a missing required field, or an enum-like
  field (``netlist.form``, ``device_groups[].topology``,
  ``device_groups[].orientation``, ``rows[].align``, ``abutment[].edge``)
  outside its known literal set -- all decidable from the request
  document alone.
* :class:`LayoutPlanError` (exit ``1``) -- the document is shaped
  correctly, but a reference does not resolve: a ``devices`` name absent
  from the netlist digest (or ambiguous, above), a ``generator`` ``klt
  gen`` does not have, a ``topology`` the named generator does not
  support, an ``encloses``/``rows[].order``/``abutment[].a``/``.b`` id
  absent from the request's own ``device_groups[].id`` set, or an
  ``abutment[]`` entry naming the same group for both sides.

:class:`LayoutPlanUsageError` subclasses :class:`LayoutPlanError`, so a
caller that only wants "did this fail" can catch the base class; a caller
that wants the exit code distinguishes with :func:`exit_code_for`.

**Topology support: hard-reject, not flagged-but-accepted.** Which of the
four contract ``topology`` values each generator supports today is
tabulated in ``docs/cli/layout-plan.md`` ("Topology support") and encoded
in :data:`klayout_tools.layout_plan_groups._GENERATOR_TOPOLOGY_SUPPORT`.
A declared topology the named generator does not support raises
:class:`LayoutPlanError` (exit ``1``), never a ``warnings[]`` note.
"""

from __future__ import annotations

import json
import os
from typing import Any

from ._paths import resolve_relative
from .gen import GENERATOR_SPECS
from .layout_plan_fields import (
    ingest_netlist,
    net_echo,
    parse_abutment,
    parse_netlist,
    parse_options,
    parse_pdk,
    parse_rows,
    validate_group_nets,
)
from .layout_plan_groups import (
    parse_device_groups_shape,
    validate_device_group_references,
)

#: Contract identifier for the request envelope (spike section 2).
REQUEST_SCHEMA = "klt.layout_plan.request/1"

#: Bumped only on a non-additive (breaking) change to this module's own
#: response JSON shape -- see docs/json-contract.md.
SCHEMA_VERSION = 1


class LayoutPlanError(Exception):
    """Application error (exit code 1): the plan document is shaped
    correctly, but a reference it makes -- a netlist device name, a
    generator name, a topology value, or a sibling ``device_groups[].id``
    -- does not resolve. See the module docstring's "Exit-code trichotomy"
    note for the full rule distinguishing this from
    :class:`LayoutPlanUsageError`.
    """


class LayoutPlanUsageError(LayoutPlanError):
    """Usage error (exit code 2): the plan document itself is malformed --
    invalid JSON, a field of the wrong type, a required field missing, or
    an enum-like field holding a value outside its known literal set. See
    the module docstring's "Exit-code trichotomy" note.
    """


def exit_code_for(exc: LayoutPlanError) -> int:
    """Map a raised :class:`LayoutPlanError` to the exit code a Python
    caller should use: ``2`` for :class:`LayoutPlanUsageError`, ``1`` for
    any other :class:`LayoutPlanError`. The shipped ``klt layout-plan
    execute`` verb does not use this split -- it reports either class as
    exit ``1`` and leaves ``2`` to argparse.
    """
    return 2 if isinstance(exc, LayoutPlanUsageError) else 1


def validate_layout_plan(request: Any, digest: dict[str, Any]) -> dict[str, Any]:
    """Pure validation pass over a ``klt.layout_plan.request/1`` document --
    no generation, no file I/O beyond what the caller already did to build
    ``digest``. Returns the response envelope on success; raises
    :class:`LayoutPlanUsageError`/:class:`LayoutPlanError` otherwise (see
    the module docstring's "Exit-code trichotomy" note).

    ``digest`` is a :func:`klayout_tools.netlist_digest.build_netlist_digest`
    result (or any dict of that shape) -- ``device_groups[].devices``
    entries are resolved against its ``devices[*]``
    ``("name", "device_class")`` pairs, never ``name`` alone (see the module
    docstring). Prefer :func:`validate_layout_plan_document` when the caller
    has not already built the digest.

    The response echoes every ``device_groups[].devices`` entry in its fully
    qualified ``{"name", "device_class"}`` form -- including the class a
    bare-string reference resolved to -- and reports every digest device no
    group claimed in ``unmapped_devices`` (the same shape, always present,
    empty when the plan covers the whole netlist).

    An empty ``device_groups`` array is valid (no groups to place yet, not
    an error) -- the acceptance criteria's own edge case.
    """
    if not isinstance(request, dict):
        raise LayoutPlanUsageError("request must be a JSON object")

    for field in ("netlist", "device_groups"):
        if field not in request:
            raise LayoutPlanUsageError(f"request is missing required field: {field}")

    netlist_spec = parse_netlist(request["netlist"])
    pdk_spec = parse_pdk(request.get("pdk"))
    raw_groups = parse_device_groups_shape(request["device_groups"])
    group_ids = {g["id"] for g in raw_groups}

    digest_devices = digest.get("devices") if isinstance(digest, dict) else None
    if not isinstance(digest_devices, list):
        digest_devices = []
    # `(name -> {device_class, ...})`: a digest device name is unique only
    # *within* a class (netlist_digest's own "Device `name` is per-class"
    # note), so the reference check keys on the pair, never the name alone.
    classes_by_name: dict[str, set[str]] = {}
    for entry in digest_devices:
        if not isinstance(entry, dict):
            continue
        name = entry.get("name")
        device_class = entry.get("device_class")
        if isinstance(name, str) and isinstance(device_class, str):
            classes_by_name.setdefault(name, set()).add(device_class)
    digest_nets = digest.get("nets") if isinstance(digest, dict) else None
    net_count = len(digest_nets) if isinstance(digest_nets, list) else 0
    circuit_name = digest.get("circuit") if isinstance(digest, dict) else None

    validate_device_group_references(
        raw_groups, group_ids, classes_by_name, GENERATOR_SPECS
    )
    validate_group_nets(raw_groups, digest_nets)

    rows = parse_rows(request.get("rows"), group_ids)
    abutment = parse_abutment(request.get("abutment"), group_ids)
    options = parse_options(request.get("options"))

    referenced_devices = {
        (d["name"], d["device_class"]) for g in raw_groups for d in g["devices"]
    }
    unmapped_devices = [
        {"name": name, "device_class": device_class}
        for name, device_class in sorted(
            {
                (name, device_class)
                for name, classes in classes_by_name.items()
                for device_class in classes
            }
            - referenced_devices
        )
    ]

    return {
        "schema_version": SCHEMA_VERSION,
        "valid": True,
        "netlist": {
            **netlist_spec,
            "circuit": circuit_name,
            "device_count": len(digest_devices),
            "net_count": net_count,
        },
        "pdk": pdk_spec,
        "device_groups": [
            {
                "id": g["id"],
                "generator": g["generator"],
                "topology": g["topology"],
                "devices": g["devices"],
                "encloses": g["encloses"],
                "orientation": g["orientation"],
                **net_echo(g),
            }
            for g in raw_groups
        ],
        "rows": rows,
        "abutment": abutment,
        "options": options,
        "unmapped_devices": unmapped_devices,
        "warnings": [],
    }


def validate_layout_plan_document(
    request: Any, request_dir: str | None = None
) -> dict[str, Any]:
    """:func:`validate_layout_plan`, but ingesting ``request.netlist``
    itself (via :func:`klayout_tools.netlist_digest.build_netlist_digest`)
    rather than requiring the caller to have already built a digest.

    ``request_dir`` resolves a relative ``request.netlist.path`` (mirrors
    ``klt lvs``'s ``load_request_arg``/``resolve_relative`` convention);
    defaults to the current working directory, matching every other
    ``klt``-family request loader's own default.

    A netlist that fails to ingest (missing file, unparseable SPICE, an
    unresolvable ``form="subckt-call"`` device name) is a
    :class:`LayoutPlanError` (exit 1, an application error) -- the request
    document itself was well-formed; it is the *referenced netlist file*
    that could not be read, the same class of failure as an unresolvable
    ``device_groups[].devices`` name.
    """
    if not isinstance(request, dict):
        raise LayoutPlanUsageError("request must be a JSON object")
    if "netlist" not in request:
        raise LayoutPlanUsageError("request is missing required field: netlist")

    netlist_spec = parse_netlist(request["netlist"])
    resolved_path = resolve_relative(netlist_spec["path"], request_dir or os.getcwd())

    digest = ingest_netlist(netlist_spec, resolved_path)

    return validate_layout_plan(request, digest)


def validate_layout_plan_json(
    raw_json: str, request_dir: str | None = None
) -> dict[str, Any]:
    """:func:`validate_layout_plan_document`, parsing ``raw_json`` (a JSON
    document as text) first. A document ``json`` cannot decode is wrapped as
    :class:`LayoutPlanUsageError` (exit 2) -- invalid JSON syntax is the
    most basic "the document does not conform to the shape" case this
    module's own usage-error bucket exists for. That includes the two
    failures that are not a :class:`json.JSONDecodeError`: an over-long
    integer literal (a plain ``ValueError``) and a too-deep document
    (``RecursionError``).
    """
    try:
        request = json.loads(raw_json)
    except (ValueError, RecursionError) as exc:
        raise LayoutPlanUsageError(f"plan document is not valid JSON: {exc}") from exc
    return validate_layout_plan_document(request, request_dir)
