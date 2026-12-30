"""Extract a routed layout's power grid as a resistive network, solve it for
its static (DC) IR drop, and emit a per-net EM (electromigration)
current-density verdict (``klt power``, issues #844/#845/#846, Phases
1a/1b/1c of the power/IR-drop + EM signoff epic #712).

Pure library: :func:`run_power` returns plain Python data (a JSON-
serialisable ``dict``) and never prints -- serialisation and human-readable
formatting live in ``cli/power_cmd.py``, matching every other ``klt`` verb
(see ``layers.py``'s docstring on the same convention).

Scope of this module (see ``docs/cli/power.md`` for the full picture):
``klt power`` is defined end to end as JSON in (a routed layout + a
power-net definition + a per-instance current model) / JSON out (an IR-drop
map + worst-case droop + a per-net EM verdict). All three phases have
landed:

- **#844, Phase 1a** -- the interface and the resistive-network extraction:
  turning a routed layout's named power/ground nets into a graph of nodes +
  segment resistances (``networks[]`` below).
- **#845, Phase 1b** -- the static IR-drop solve: given ``pads`` (where the
  supply is delivered) and a ``current_model`` (what each instance draws),
  solve that network for its DC node voltages, and report an IR-drop map +
  the worst-case droop (``ir_drop_map``/``worst_case_droop_mv``). The linear
  algebra lives in :mod:`klayout_tools.ir_solver`, deliberately geometry-free
  so it can be validated against closed-form resistive networks with no
  layout involved; this module is the geometry-to-network binding.
- **#846, Phase 1c** -- the per-net EM (electromigration) current-density
  verdict: each ``stackup``/``vias`` role may additionally declare its own
  EM current-density limit (``current_limit_a_per_um``/``current_limit_a``,
  expressed the same way a real PDK's own tech LEF already expresses it --
  see :func:`_compute_em_verdict`'s docstring) plus a free-text
  ``current_limit_source`` citation. ``em_verdict`` compares every solved
  edge's branch current (1b's ``ir_drop_map``) against its own cited limit
  and rolls the result up per net -- ``None`` when there was no IR-drop
  solve at all (nothing to compare).
- **#1320, epic #712's Phase 2** -- the activity-weighted current mode: a
  ``current_model.instances[]`` entry may set an ``activity`` object
  (``toggle_rate_hz`` * ``capacitance_f`` * ``vdd_v``, a synthesis/P&R
  switching-activity estimate) instead of a static ``current_a`` -- see
  :func:`_validate_activity`. Additive to Phase 1b's static-only model: a
  spec that only ever set ``current_a`` behaves exactly as before.

Connectivity: geometry is traced with ``klayout.db.LayoutToNetlist`` used
purely for wire/via connectivity (no device recognition registered -- but
see the optional ``devices`` spec section below, issue #2260, which lets a
spec declare where a drawn device body sits so it stops reading as wire) --
exactly the same API ``extract.py``'s ``_extract_netlist`` uses for its
metal/via connectivity graph, scoped down to only the caller-declared power-
grid layers.

Device bodies (``devices``, issue #2260, mirroring ``klt erc``'s #2183): a
declared ``stackup``/``vias`` role carries more than wire. A supply-
referenced analog block routinely draws a device body straight onto a role
the spec *must* declare -- a silicide-blocked poly load resistor running
rail-to-node on the same ``Poly2`` a poly riser needs, a MiM capacitor
whose top-plate strap is the drawn via role. Without a carve-out the
connectivity model conducts across that body, and ``klt power`` does not
merely mislabel the resulting net: it **solves** it. The body becomes a
low-resistance path in the R network, and the IR-drop and EM verdicts are
computed on a rail that does not exist. The optional ``devices`` array is
how a spec says where those bodies are -- each entry names a device-body
marker layer plus the role it sits on, and that region is subtracted from
the role's conductor region before connectivity is traced and before the
resistor network is built. The declaration is deliberately narrow: it says
"this drawn body is not wire", not "this is a 3.4 kOhm resistor" --
modelling the device's own impedance in the network is a separate, larger
question. What was subtracted is echoed per declaration in the top-level
``devices`` report block (see :func:`run_power`), so a declaration that
matched nothing is a visible ``body_area_um2`` of ``0.0`` rather than a
silent no-op. The whole fragment lives in
:mod:`klayout_tools._devices`, shared verbatim with ``klt erc`` so a caller
can hand the same declaration to either verb.

A net's *name* comes from text labels on a caller-declared
``label_layer`` per metal role (the routed layout's own pin/net-name text,
e.g. sky130's ``met1.pin``/``68/5`` datatype convention) -- there is no
naming without at least one labelled layer in the spec's ``stackup``.

A named power net commonly resolves to **several disconnected islands**, not
one connected mesh: ``klt par`` (issue #700) deliberately does not run PDN
(power-grid) generation (see ``place_and_route.py``'s own "Deliberately out
of scope for this v1" note), so a routed design's power/ground geometry is
whatever the standard-cell rows themselves contribute -- typically many
un-strapped per-row rail segments. This is not a bug to paper over: each
island is reported separately (an ``island_id`` per electrically distinct
cluster), because that is exactly the real electrical topology a later
IR-drop solve (#845) needs to reason about (an un-strapped island has no
path to a pad and cannot be solved for droop without saying so).

Resistor-network model (MVP, stated plainly):

- Each layer's net geometry, read via ``LayoutToNetlist.polygons_of_net``
  and merged into maximal polygons, becomes **one metal edge per
  rectangular merged polygon** between two endpoint nodes at the polygon's
  ends along its longer axis -- ``resistance_ohm =
  sheet_resistance_ohm_per_sq * length / width``. Every merged polygon in
  this module's own real-fixture validation
  (``tests/corpus/place_and_route/gcd.gds.gz``, a genuine ``klt par``
  output) is an axis-aligned box, matching this model exactly.
- A **non-rectangular** merged polygon -- the normal shape of a real PDN
  ring or an L/T/comb-shaped bus -- is *decomposed*, not approximated
  (issue #2171). It is cut into the grid of rectangles formed by extending
  every one of its own vertex coordinates across it, and each rectangle
  becomes its own resistor: a centre node, a shared port node on every
  boundary it has with a neighbouring rectangle, and a terminal port node
  at each free end of its longer axis, with
  ``sheet_resistance_ohm_per_sq * (half the cell's extent along the flow
  direction) / (its conducting width)`` per centre-to-port edge. The
  previous behaviour -- one resistor sized by the polygon's *bounding box*
  -- was silently **non-conservative** on any such shape: an L whose arms
  are 20 um wide inside a 100x100 um bounding box was modelled as a single
  square of metal, understating resistance (and droop) roughly nine-fold
  while overstating the per-edge EM limit.
- A merged polygon with **45-degree edges** (a mitred bus) is modelled as a
  centreline graph (issue #11992, :mod:`klayout_tools._power_octilinear`).
- A merged polygon neither model covers -- another angle, an uncovered
  octilinear shape, or so many-vertexed that it would exceed the spec's
  ``max_decomposition_cells`` cap (default
  :data:`MAX_DECOMPOSITION_CELLS`) -- makes its island **unsolved**: the
  island is reported with an ``unsolved_reason`` and no nodes/edges at all,
  plus a ``warnings`` entry. Refusing is honest; approximating would move
  the IR/EM verdict in the unsafe direction.
- Each via layer's net geometry becomes **one via edge** per merged via
  polygon. Each end is the node nearest the via's centre **on the merged
  polygon the via actually lands on** for that role -- so a tap partway
  along a rail snaps to one of *that rail's own* ends, not to a true
  T-junction split at the via's position. This is a documented v1
  simplification (see ``docs/cli/power.md``'s "Scope and limitations"):
  it preserves every island's real connectivity and rail resistance, at the
  cost of a small positional error in exactly where along a rail a tap
  lands. Searching the whole net's nodes instead (the pre-#2259 behaviour)
  was not a positional approximation but a connectivity error: on a
  trunk-and-stub rail it orphaned the trunk and shorted unrelated segments
  together. A via landing on no modelled segment of a role it declares is
  skipped with a warning, never wired to a rail it does not touch.
- The invariant that guards the above: an island's emitted network must be
  **one connected component**, because the connectivity model already
  decided its geometry is one island. More than one is reported as a
  warning -- normally an undeclared via layer -- because orphaned nodes are
  silently dropped from the droop and EM verdicts.
"""

from __future__ import annotations

from typing import Any, TextIO

from ._devices import validate_devices
from ._layout import load_layout, select_top_cells
from ._paths import load_spec_json, reject_unknown_keys
from ._power_connectivity import _extract_power_networks
from ._power_em import _compute_em_verdict, _em_coverage, _em_overall_status
from ._power_ir_drop import _solve_ir_drop
from ._power_loads import _validate_current_model, _validate_pads
from ._power_spec import (
    _SPEC_KEYS,
    _apply_deck_via_resistance,
    _resolve_resistance_corner,
    _validate_max_decomposition_cells,
    _validate_max_ir_iterations,
    _validate_power_nets,
    _validate_stackup,
    _validate_vias,
)
from ._power_spec import PowerError as PowerError
from ._provenance import INPUT_ROLE_LAYOUT, build_provenance, content_hash
from .build_identity import require_supported_klayout

#: `1` -- the resistive-network extraction (issue #844, Phase 1a of epic
#: #712), the static IR-drop solve (#845, Phase 1b), and the per-net EM
#: verdict (#846, Phase 1c). Each phase added its fields **additively** --
#: every field an earlier phase documented is unchanged -- so no bump was
#: needed for any of them (see docs/cli/power.md and
#: docs/json-contract.md's additive-envelope design).
#:
#: Issue #2260 adds the optional `devices[]` spec section and the top-level
#: `devices` echo of what it subtracted -- additive on both sides: a spec
#: that declares no `devices[]` produces a byte-identical report except for
#: the new (empty) `devices` list, so no bump here either.
#:
#: Issues #2349 (the shared `provenance` block) and #2345 (per-edge
#: `length_um`/`cross_um`/`area_um2`, plus `ir_drop_map`'s derived
#: `current_density_a_per_um`) are likewise purely additive new keys on an
#: unchanged shape -- no bump.
SCHEMA_VERSION = 1

#: The most mesh cells one non-rectangular merged polygon may be decomposed
#: into (issue #2171). A polygon's rectangular decomposition is the grid
#: formed by extending every vertex coordinate across it, so a pathological
#: segment (thousands of vertices -- fill-like or stair-stepped geometry)
#: could otherwise explode into a network no consumer can read and no solve
#: can finish. Over the cap the island is reported with an
#: ``unsolved_reason`` instead, never with a bounding-box approximation:
#: refusing is honest, approximating understates resistance and overstates
#: EM headroom. Deliberately module-level so an operator (or a test) can
#: raise it without a spec change. It is the *default* for the spec's own
#: optional ``max_decomposition_cells`` field (issue #3124), which is how a
#: CLI user raises (or lowers) it for one run.
MAX_DECOMPOSITION_CELLS = 4096


def _power_provenance(file: str, deck: str | None) -> dict[str, Any]:
    """The shared ``provenance`` block; with ``--deck`` (issue #3400) the deck
    that defaulted the via resistances is recorded, else ``deck`` stays
    ``null``."""
    if deck is None:
        return build_provenance(input_path=file, input_role=INPUT_ROLE_LAYOUT)
    from .decks import deck_source_path

    return build_provenance(
        deck_name=deck,
        deck_path=deck_source_path(deck),
        input_path=file,
        input_role=INPUT_ROLE_LAYOUT,
    )


def _deck_via_report(vias: list[dict[str, Any]], corner: str) -> dict[str, Any]:
    """The ``--deck``-only report keys (issue #3400): the corner in force and
    each via's resolved resistance and where it came from."""
    return {
        "resistance_corner": corner,
        "vias": [
            {
                "name": via["name"],
                "layer": f"{via['layer'][0]}/{via['layer'][1]}",
                "resistance_ohm": via["resistance_ohm"],
                "resistance_source": via["resistance_source"],
            }
            for via in vias
        ],
    }


def run_power(
    file: str,
    spec_path: str,
    *,
    top: str | None = None,
    deck: str | None = None,
    resistance_corner: str | None = None,
    max_iterations: int | None = None,
    progress: TextIO | None = None,
) -> dict[str, Any]:
    """Run ``klt power``'s resistive-network extraction (and, when the spec
    asks for one, the static IR-drop solve) end to end.

    ``file`` is a routed GDSII/OASIS layout (e.g. a ``klt par`` output);
    ``spec_path`` is a JSON file with:

    - ``power_nets`` (required, non-empty array): net names to extract, e.g.
      ``["VPWR", "VGND"]``. An entry is either a bare string -- matched
      against the labels the layout's own nets carry, so ``"VDD_CORE"``
      still matches a pad-connected net KLayout named ``"DVDD,VDD_CORE"``
      (issue #2171) -- or ``{"name": ..., "match": "label"|"exact"}``,
      where ``"exact"`` restricts matching to the whole comma-joined name.
    - ``stackup`` (required, non-empty array): each entry declares one
      metal role -- ``{"name", "layer": "<layer>/<datatype>",
      "label_layer": "<layer>/<datatype>" (optional),
      "sheet_resistance_ohm_per_sq"}``. At least one entry must set
      ``label_layer`` (the routed layout's own pin/net-name text on that
      layer), or no net can ever be matched by name.
    - ``vias`` (optional array, default ``[]``): each entry bridges two
      ``stackup`` names -- ``{"name" (optional, defaults to "via<index>"),
      "layer": "<layer>/<datatype>", "between": ["<metal>", "<metal>"],
      "resistance_ohm"}``.
    - ``devices`` (optional array, default ``[]``, issue #2260): where a
      drawn *device body* sits on an already-declared role, so it stops
      being read as wire -- ``{"name" (optional, defaults to
      "device<index>"), "body_layer": "<layer>/<datatype>", "on":
      "<stackup or vias name>"}``. Identical in shape and semantics to
      ``klt erc``'s own ``devices[]`` (issue #2183) -- the same declaration
      can be handed to both verbs. Each body's geometry is subtracted from
      its role before connectivity is traced and before the resistor
      network is built; what was actually subtracted is echoed in the
      report's top-level ``devices`` block.
    - ``pads`` (optional array, default ``[]``): where each net's supply is
      delivered -- ``{"name" (optional), "net", "x_um", "y_um",
      "voltage_v"}``.
    - ``current_model`` (optional object): what each instance draws --
      ``{"supply_net"/"ground_net" (optional per-model defaults), "vdd_v"
      (optional per-model default supply voltage for ``activity`` below),
      "instances": [{"name" (optional), "x_um", "y_um", "current_a" *or*
      "activity": {"toggle_rate_hz", "capacitance_f", "vdd_v" (optional,
      falls back to the model-level default)} -- exactly one of
      "current_a"/"activity" per instance (issue #1320's activity-weighted
      current mode, additive to the static "current_a"),
      "supply_net"/"ground_net" (optional per-instance overrides)}]}``.

    ``max_decomposition_cells`` (optional positive integer, default
    :data:`MAX_DECOMPOSITION_CELLS`; issue #3124) is the mesh-cell cap a
    non-rectangular merged polygon may need before its island is declared
    unsolved. The effective value is echoed as a top-level key.

    ``max_ir_iterations`` (optional positive integer; issue #11561) caps the
    IR solve's conjugate-gradient iterations per component; an island that
    runs out comes back ``unsolved_reason: "not_converged"`` instead of
    running until the caller kills it.

    ``top`` selects the top cell to analyse when the stream has more than
    one (required in that case, matching ``select_top_cells``'s convention
    -- see ``docs/cli/layers.md``'s ``--top``).

    ``deck`` (issue #3400) names a built-in parasitics deck (``klt extract
    --deck``'s name space) that supplies ``vias[].resistance_ohm`` for any
    via whose spec entry omits it, at ``resistance_corner`` (``nominal``,
    ``high`` or ``low``; default ``nominal``). An explicit spec value always
    wins. ``resistance_corner`` without ``deck`` is an error. With ``deck``,
    the report gains ``resistance_corner`` and a top-level ``vias`` block
    recording each via's ``resistance_ohm`` and ``resistance_source``, and
    ``provenance.deck`` is populated; without it the report is unchanged.

    ``max_iterations`` (``--max-ir-iterations``) overrides the spec's
    ``max_ir_iterations``. ``progress`` is a text stream (``klt power``
    passes stderr) that a solve running longer than a few seconds reports
    its iteration count and residual to, once per interval; ``None`` keeps
    the library silent.

    Returns a dict matching the documented ``klt power`` JSON schema (see
    ``docs/cli/power.md``), including ``schema_version``.

    ``devices`` echoes what each ``devices[]`` declaration actually
    subtracted -- ``{"name", "body_layer", "on", "body_area_um2"}`` per
    declaration, in declaration order, ``[]`` when the spec declares none.
    It is a **top-level** key rather than ``klt erc``'s
    ``provenance.devices`` because the echo predates this verb's own
    ``provenance`` block (added later by issue #2349): moving it under
    ``provenance`` now would remove the field existing callers read, which
    the additive-envelope rule (``docs/json-contract.md``) forbids -- so
    the differently-placed key carrying the identical four fields stays.
    See ``docs/cli/power.md``'s "Device bodies are not wires".

    ``provenance`` (issue #2349) is the shared reproducibility block every
    verdict-bearing verb emits -- see ``docs/json-contract.md``'s "Shared
    `provenance` block" -- pinning the layout (``input.content_hash``) and
    the spec (``spec.content_hash``, ``klt erc``'s #2036 verb-local shape)
    contents, the ``klt``/KLayout builds, and the top cell the connectivity
    model ran on.

    ``ir_drop_map`` and
    ``worst_case_droop_mv`` are ``None`` when the spec declares neither
    ``pads`` nor a ``current_model`` (extraction only -- there is nothing to
    solve). Raises :class:`PowerError` for a malformed spec, an unresolvable
    layout/top cell, an imported ``klayout`` module below the supported floor
    (issue #10842: the per-net geometry each network is built from is 0.30
    API), or a request whose declared power nets match no geometry at all
    (every requested net individually unmatched is reported in
    ``warnings`` rather than raised, as long as at least one net resolved
    to at least one island).
    """
    corner = _resolve_resistance_corner(deck, resistance_corner)
    spec = load_spec_json(spec_path, PowerError)
    reject_unknown_keys(spec, _SPEC_KEYS, spec_path, "", PowerError)
    power_net_entries = _validate_power_nets(spec, spec_path)
    power_nets = [entry["name"] for entry in power_net_entries]
    stackup = _validate_stackup(spec, spec_path)
    stackup_names = [entry["name"] for entry in stackup]
    vias = _validate_vias(spec, spec_path, stackup_names, deck_given=deck is not None)
    if deck is not None:
        _apply_deck_via_resistance(vias, deck, corner, spec_path)
    # The `devices[]` fragment is shared verbatim with `klt erc` (issue
    # #2260), so it lives in `_devices.py` and takes the flat list of
    # conductor role names -- `stackup` first, then `vias`.
    devices = validate_devices(
        spec,
        spec_path,
        stackup_names + [via["name"] for via in vias],
        PowerError,
    )
    max_decomposition_cells = _validate_max_decomposition_cells(
        spec, spec_path, MAX_DECOMPOSITION_CELLS
    )
    # The CLI cap wins over the spec's (issue #11561).
    cli_cap = _validate_max_ir_iterations(max_iterations, "--max-ir-iterations")
    spec_cap = _validate_max_ir_iterations(
        spec.get("max_ir_iterations"), f"spec '{spec_path}': 'max_ir_iterations'"
    )
    max_iterations = cli_cap if cli_cap is not None else spec_cap
    pads = _validate_pads(spec, spec_path, power_nets)
    instances = _validate_current_model(spec, spec_path, power_nets)

    require_supported_klayout(PowerError)
    layout = load_layout(file, PowerError)
    top_cells = select_top_cells(layout, top, PowerError)
    if len(top_cells) != 1:
        raise PowerError(
            f"klt power needs exactly one top cell to analyse ({len(top_cells)} "
            f"found in '{file}'); pass --top to select one"
        )
    top_cell = top_cells[0]
    networks, net_extents, devices_applied, warnings = _extract_power_networks(
        file,
        layout,
        top_cell,
        devices,
        stackup,
        vias,
        power_net_entries,
        max_decomposition_cells,
    )

    ir_drop_map = None
    worst_case_droop_mv = None
    if pads or instances is not None:
        ir_drop_map = _solve_ir_drop(
            networks,
            pads,
            instances,
            net_extents,
            warnings,
            max_iterations,
            progress,
        )
        worst_case = ir_drop_map["worst_case"]
        worst_case_droop_mv = worst_case["droop_mv"] if worst_case else None

    # Issues #2108/#2109/#2116: the versioned checked-work coverage block,
    # built ahead of `em_verdict` because its edge-level classification
    # (`checked`/`skipped`/`inapplicable`) is what the common
    # `coverage_rollup()` table below reads to decide *both* `em_verdict`'s
    # own overall status and, when there was no solve at all, the top-level
    # `status` fallback -- see `_em_coverage`'s docstring.
    coverage = _em_coverage(networks, ir_drop_map)

    # Issue #846, Phase 1c: the per-net EM current-density verdict, built
    # from this same `ir_drop_map`'s per-segment currents (`None` when there
    # was no solve at all -- see `_compute_em_verdict`'s own docstring).
    em_verdict = _compute_em_verdict(networks, ir_drop_map, coverage)
    if em_verdict and em_verdict["fail_count"]:
        warnings.append(
            f"{em_verdict['fail_count']} of {em_verdict['checked_edge_count']} "
            "EM-checked edge(s) exceed their declared current-density limit "
            "-- see em_verdict for the cited limit each failed against"
        )

    status = _em_overall_status(em_verdict, coverage)

    # Issue #2349: the same shared `provenance` block `klt erc` emits
    # (#1968/#2036), same field names, so a caller reads both verbs
    # identically and a committed IR/EM report can be re-verified against
    # the exact layout and spec bytes it was solved from. A power report's
    # numbers are a joint function of the layout, the spec's
    # sheet-resistance/EM declarations, its `pads`, and its
    # `current_model` -- pin all of the file-backed ones or the report is
    # an unfalsifiable claim. `klt power` resolves no PDK (the spec
    # declares sheet resistances and EM limits directly) and applies no
    # deck, so `pdk`/`deck` are always `null` -- never fabricated.
    # `provenance.spec` is #2036's verb-local second-input shape, attached
    # here rather than via a `build_provenance` parameter exactly the way
    # `klt erc` attaches it. `top_cell` is this verb's own addition: the
    # solved network *is* `LayoutToNetlist`'s output for that one cell, so
    # the KLayout build and the cell it ran on are both part of what the
    # numbers depend on (`klayout_version` itself comes from the shared
    # block, for the same reason `klt erc` records it).
    # Issue #3400: with `--deck`, the deck that defaulted the via
    # resistances is recorded; without it `deck` stays `null`.
    provenance = _power_provenance(file, deck)
    provenance["spec"] = {"content_hash": content_hash(spec_path)}
    provenance["top_cell"] = top_cell.name

    report: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "file": file,
        "spec": spec_path,
        "power_nets": power_nets,
        "networks": networks,
        "node_count": sum(net_entry["node_count"] for net_entry in networks),
        "edge_count": sum(net_entry["edge_count"] for net_entry in networks),
        "island_count": sum(net["island_count"] for net in networks),
        "ir_drop_map": ir_drop_map,
        "worst_case_droop_mv": worst_case_droop_mv,
        "em_verdict": em_verdict,
        "status": status,
        "coverage": coverage,
        "devices": devices_applied,
        "max_decomposition_cells": max_decomposition_cells,
        "warnings": warnings,
        "provenance": provenance,
    }
    if deck is not None:
        report.update(_deck_via_report(vias, corner))
    return report
