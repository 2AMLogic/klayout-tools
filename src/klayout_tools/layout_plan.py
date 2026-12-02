"""``klt.layout_plan.request/1``: the plan-JSON contract + a pure reference
validator (issue #1131, Phase B of
``docs/design/netlist-driven-layout-spike.md`` -- read that document's
section 2 ("Proposed declarative plan contract") first; it settles the
request/response shape this module implements).

**Scope: contract + validation only.** This module never generates
geometry, never calls :func:`klayout_tools.gen.generate`/
:func:`klayout_tools.gen_compose.compose`, and never writes a GDS/OASIS
stream. Executing a plan (resolving a group's netlist-derived sizing,
compiling ``rows``/``abutment`` onto ``gen_compose``'s ``"explicit"``
placement, deriving ``connectivity[]`` from the netlist) is Phase C
(the spike's §3/§4), implemented separately in
:mod:`klayout_tools.layout_plan_execute` (issue #1155). Everything here
answers one question: *is this plan document internally consistent and
does every reference it makes actually resolve* -- nothing more.

**Built on Phase A, not a second netlist reader.** :func:`validate_layout_plan`
takes an already-built netlist digest (:mod:`klayout_tools.netlist_digest`,
issue #1130) rather than parsing SPICE itself -- a plan's device references
are checked against that digest's own ``devices[]`` entries, by
``(name, device_class)`` (see the per-class note below).
:func:`validate_layout_plan_document` is the convenience wrapper that builds
the digest for the caller, from the plan's own ``netlist.path``/``top``/
``form``/``deck``/``device_map`` fields, via
:func:`klayout_tools.netlist_digest.build_netlist_digest`
-- the same ``klt lvs`` reference-side ingestion path Phase A itself reuses,
never a private parse.

**A digest device ``name`` is per-class, so a bare name can be ambiguous
-- and an ambiguous reference is an error, never a silent first match.**
Per :mod:`klayout_tools.netlist_digest`'s own module docstring ("Device
``name`` is per-class"), ``NetlistSpiceReader`` strips the leading SPICE
element-type letter from an instance token (``"M1"`` -> ``"1"``, ``"R1"``
-> ``"1"``), so ``"1"`` can be a legitimate, simultaneous name for one MOS
device, one resistor, and one capacitor in the same circuit -- a real
schematic's ordinary per-element-type SPICE counters make that the common
case, not a contrived one. A validator resolving ``device_groups[].devices``
against a flat ``{d["name"] for d in digest["devices"]}`` set would
therefore report "resolves" for a plan that names the resistor when its
author meant the MOS, which is a false pass on exactly the check this
module exists to perform.

So a ``device_groups[].devices`` entry is **either** the spike's §2 bare
string (``"1"``) **or** a class-qualified object
(``{"name": "1", "device_class": "PFET"}``) -- the same ``name`` + ``class``
pairing ``klt lvs``'s own ``mismatches[].device`` already uses
(``docs/cli/lvs.md``) and the digest's own ``devices[]`` entries already
carry. Resolution rules:

* a **qualified** entry must match a digest device on *both* ``name`` and
  ``device_class`` (an unmatched pair is an application error naming the
  classes that name does have);
* an **unqualified** entry must match exactly one digest device *class* for
  that name -- unique, it resolves (and the response echoes the resolved
  ``device_class``, so a validated plan states which device it bound to);
  ambiguous across two or more classes, it is an application error telling
  the author to qualify it, rather than a coin-flip binding.

A bare-string plan against a single-class netlist -- the spike's own §2
worked example -- therefore keeps working exactly as written; qualification
is only ever *required* where it is actually load-bearing. This is a
strictly additive sharpening of the spike's shape, not a divergence from
it (issue #1131's curator review flagged the same collision from reading
Phase A's merged digest module).

**What is still deferred**: whether every device in one group belongs to
the *same* class, and whether that class is one the group's named
generator can actually draw, are not checked here -- "full shape-class
consistency checking is deferred" per this issue's own acceptance
criteria, and the generator-side device-class mapping does not exist until
Phase C compiles a group into a real ``klt gen`` call.

**Exit-code trichotomy, and why it splits differently from every other
``klt`` verb.** Per ``docs/json-contract.md``, exit code ``2`` is normally
argparse's own territory -- reserved for a CLI usage mistake, produced
before any subcommand handler runs, and never raised by library code. This
module adds **no** ``klt`` subcommand (see "No CLI subcommand" below), so
there is no argparse layer to own that boundary; instead, ``2`` and ``1``
split the space this module *does* own, using the same distinction
``klt gen-compose``'s own validation already draws structurally --

* :class:`LayoutPlanUsageError` (exit ``2``) -- the plan document itself
  does not conform to the ``klt.layout_plan.request/1`` shape: invalid
  JSON syntax, a field with the wrong JSON type, a required field missing,
  or an enum-like field (``netlist.form``, ``device_groups[].topology``,
  ``device_groups[].orientation`` (#1166 -- the same
  ``klayout_tools.gen_compose.blocks[].orientation`` enum, imported
  directly as :data:`klayout_tools.gen_compose._ORIENTATIONS`), ``rows[].align``,
  ``abutment[].edge``) holding a value outside its known literal set. Every
  one of these is checkable by reading the request document alone -- no
  netlist digest, no generator table, no sibling ``device_groups[]`` entry
  is needed to know the document is malformed.
* :class:`LayoutPlanError` (exit ``1``) -- the document is shaped
  correctly, but a value that is supposed to *reference* something does
  not resolve: a ``device_groups[].devices`` name absent from the netlist
  digest, a ``device_groups[].generator`` naming a generator ``klt gen``
  does not have, a ``device_groups[].topology`` value the named generator
  does not document supporting (see "Topology support" below), a
  ``device_groups[].encloses``/``rows[].order``/``abutment[].a``/``.b`` id
  absent from the request's own ``device_groups[].id`` set, or an
  ``abutment[]`` entry naming the same group for both sides. This is
  exactly the "an unresolvable name is an application error, exit code 1"
  convention this issue asks to mirror from
  :func:`klayout_tools.gen_compose._parse_connectivity`/
  :func:`klayout_tools.gen_compose._validate_block_port` -- generalised
  here to reference sets a plan can point at (the digest, the generator
  table, or a sibling ``device_groups[].id``), not just a same-request
  block/port pair.

:class:`LayoutPlanUsageError` subclasses :class:`LayoutPlanError`, so a
caller that only wants "did this fail" can catch the base class; a caller
that wants the exit code distinguishes with :func:`exit_code_for`.

**Topology support: hard-reject, not flagged-but-accepted.** The spike's
§2 field table names four ``device_groups[].topology`` values
(``"array"``, ``"common_centroid"``, ``"interdigitated"``, ``"single"``)
but is explicit that only two of them, and only for two generators, exist
in ``klt gen`` today: ``mos_array``/``bjt_array``'s own ``params.topology``
accepts exactly ``"array"``/``"common_centroid"`` (``docs/cli/gen.md``).
``"interdigitated"``/``"single"`` are values the spike *proposes*
generators grow support for later (§4 Phase E, deliberately deferred) --
declaring either today, on any generator, cannot possibly compile to a
real ``klt gen`` call. This module chooses to raise
:class:`LayoutPlanError` (exit ``1``) rather than accept the plan with a
``warnings[]`` note, for the same reason ``gen_compose.py`` hard-rejects an
unsupported ``placement.strategy`` instead of silently ignoring it: a
"validated" plan that names a topology no generator can execute is not a
usable increment of work for whatever calls this validator next (a human,
or Phase C once it exists) -- surfacing it as an error a caller must fix
now is more useful than a warning a caller can (and likely will) ignore
until Phase C fails on it anyway. ``diff_pair`` is treated as supporting
only ``"common_centroid"`` even though it accepts no ``params.topology``
of its own -- it always lays out a common-centroid cross-quad pattern
(``docs/cli/gen.md``'s ``diff_pair`` section), so that is the one topology
value consistent with what it actually draws; every other generator this
module recognises documents no ``topology`` concept at all, so any
``device_groups[].topology`` value declared against it is unsupported.

**PDK resolution happens in Phase C, not here.** ``request.pdk`` is
validated for shape only (``variant``/``root``, the same
:data:`klayout_tools.gen_compose._ALLOWED_PDK_KEYS` allow-list every other
``klt gen``-family verb already uses) -- this module never calls
:func:`klayout_tools.pdk.find_pdk`. A plan's PDK does not need to resolve
on disk to be a structurally/referentially valid *plan*; it resolves once
:mod:`klayout_tools.layout_plan_execute` (issue #1155) actually calls
``klt gen``/``klt gen compose`` (``pdk_spec = validated["pdk"]`` at
``layout_plan_execute.py:803``), which is exactly where that check
belongs, and keeps this module's own tests hermetic (no PDK install
required to validate a plan document).

**No ``klt`` CLI subcommand is added.** Per this issue's own acceptance
criteria, a library-level validator alone satisfies Phase B --
:func:`validate_layout_plan`/:func:`validate_layout_plan_document`/
:func:`validate_layout_plan_json` are the complete public surface. A
``klt plan validate``-shaped verb would need to decide how a caller
supplies the digest (build it inline from ``request.netlist``, as
:func:`validate_layout_plan_document` already does, or accept a
pre-built one) with no clear win over calling this module directly from
Python -- there is no rendering/formatting value a CLI wrapper would add
that a caller integrating this into a larger pipeline (the whole point of
a "plan" sitting between ingestion and generation) actually needs today.
Revisit this if a caller wants to validate a plan from the shell before
handing it to :mod:`klayout_tools.layout_plan_execute` (issue #1155) to
compile.
"""

from __future__ import annotations

import json
import os
from typing import Any

from ._paths import _resolve_relative
from .gen import _GENERATOR_SPECS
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
    """Map a raised :class:`LayoutPlanError` to the exit code a caller
    (e.g. a future CLI wrapper) should use: ``2`` for
    :class:`LayoutPlanUsageError`, ``1`` for any other
    :class:`LayoutPlanError`.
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
        raw_groups, group_ids, classes_by_name, _GENERATOR_SPECS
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
    ``klt lvs``'s ``load_request_arg``/``_resolve_relative`` convention);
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
    resolved_path = _resolve_relative(netlist_spec["path"], request_dir or os.getcwd())

    digest = ingest_netlist(netlist_spec, resolved_path)

    return validate_layout_plan(request, digest)


def validate_layout_plan_json(
    raw_json: str, request_dir: str | None = None
) -> dict[str, Any]:
    """:func:`validate_layout_plan_document`, parsing ``raw_json`` (a JSON
    document as text) first. A :class:`json.JSONDecodeError` is wrapped as
    :class:`LayoutPlanUsageError` (exit 2) -- invalid JSON syntax is the
    most basic "the document does not conform to the shape" case this
    module's own usage-error bucket exists for.
    """
    try:
        request = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise LayoutPlanUsageError(f"plan document is not valid JSON: {exc}") from exc
    return validate_layout_plan_document(request, request_dir)
