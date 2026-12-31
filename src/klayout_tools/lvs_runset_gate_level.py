"""``reference.form: "gate-level-verilog"`` for the ``klayout-runset`` engine
(issue #11284).

A process with no curated extraction deck can run LVS only through its own
runset, and a routed digital block on such a process had no way to an
instance-level ``power_connectivity`` verdict: this engine refused a
gate-level reference, and flattening the Verilog into a transistor-level SPICE
reference by hand left the power walk ``unchecked`` (a flat extraction has no
instance pins). The engine now converts the Verilog exactly as the
``klayout`` engine does -- each instantiated library cell a pin-only
``.SUBCKT`` stub, its signal pins in the PDK's own declared order -- and
hands the converted SPICE to the runset as its schematic. The runset must
itself keep the layout's named cells as subcircuits that carry supply pins;
``power_connectivity`` then grades that extracted netlist as before.

Split from :mod:`lvs_runset_reference` to keep that module under the
file-size ratchet. ``lvs`` is imported lazily: it imports the runset engine.
"""

from __future__ import annotations

import os
from typing import Any, NamedTuple

from .lvs_base import LvsError
from .lvs_gate_level_convert import _convert_gate_level_reference
from .lvs_gzip_input import read_netlist_text
from .lvs_netgen_sources import portable_pin_order_files, portable_pin_order_sources
from .lvs_runset_dropped_cards import ReferenceFilter
from .lvs_runset_net_ties import NetTies
from .lvs_runset_passthrough import Passthrough
from .lvs_runset_top import prepare_reference_top, rename_top_subckt
from .verilog_module_names import reference_module_names_from_text

GATE_LEVEL_FORM = "gate-level-verilog"

#: ``reference.form`` values the runset engine accepts.
REFERENCE_FORMS = ("plain-element", "subckt-call", GATE_LEVEL_FORM)

#: ``request.reference`` keys the gate-level form reads on this engine: the
#: pin-order inputs the ``klayout`` engine resolves. The SPICE pre-passes
#: (``source_cards``, ``ideal_passives``, ``deck``, ``device_map``) do not
#: apply to Verilog.
GATE_LEVEL_REFERENCE_FIELDS = (
    "netlist",
    "top",
    "form",
    "library",
    "pdk",
    "pdk_root",
    "pin_order_files",
)


class GateLevelReference(NamedTuple):
    """A staged gate-level reference: what its report echoes and ``--check``
    re-hashes. ``pdk_info`` is the ``find_pdk`` record ``reference.library``
    resolved (``None`` for ``pin_order_files`` alone); ``module_names`` maps
    each Verilog module declared under an escaped identifier to the
    SPICE-legal name the conversion gave it (issue #4810)."""

    pin_order_files: list[str]
    sources: list[dict[str, Any]]
    pdk_info: dict[str, Any] | None
    module_names: dict[str, str]


def is_gate_level(ref_spec: dict[str, Any]) -> bool:
    """Whether ``request.reference`` selects the gate-level Verilog form."""
    return ref_spec.get("form", "plain-element") == GATE_LEVEL_FORM


def pin_order_files_echo(staged: GateLevelReference, repo_root: Any) -> list[Any]:
    """``reference_conversion.pin_order_files``: the resolved sources in the
    ``$PDK_ROOT``/repo-relative spelling the ``klayout`` engine writes."""
    return portable_pin_order_files(
        staged.pin_order_files, _pdk_root(staged), repo_root
    )


def module_names_echo(staged: GateLevelReference | None) -> dict[str, Any]:
    """``{"reference_module_names": {...}}`` for a Verilog reference that
    declared a module under an escaped identifier, else ``{}``."""
    if staged is None or not staged.module_names:
        return {}
    return {"reference_module_names": staged.module_names}


def gate_provenance(
    layout: str, application_version: str | None, staged: GateLevelReference | None
) -> tuple[dict[str, Any], Any]:
    """``runset_launch.runset_provenance`` for a runset report, pinning a
    gate-level reference's resolved PDK (``provenance.pdk``) and every
    pin-order source read (``provenance.pin_order_sources``, which ``--check``
    re-hashes) the way the ``klayout`` engine does for the same form; and the
    checkout root the report's path fields are measured against."""
    from . import runset_launch
    from .env_provenance_repo import checkout_root_for

    block = runset_launch.runset_provenance(
        layout, application_version, pdk=staged and staged.pdk_info
    )
    repo_root = checkout_root_for(layout)
    if staged:
        block["pin_order_sources"] = portable_pin_order_sources(
            staged.sources, _pdk_root(staged), repo_root
        )
    return block, repo_root


def _pdk_root(staged: GateLevelReference) -> str | None:
    return (staged.pdk_info or {}).get("root")


def reference_fields(ref_spec: dict[str, Any], request: dict[str, Any]) -> list[str]:
    """The ``reference`` keys ``ref_spec``'s form admits on this engine,
    refusing what only a SPICE reference can carry.

    ``hints.short_nets.nets`` rewrites element cards of a SPICE reference;
    a Verilog reference has none, so the hint is refused with the form rather
    than applied to text it cannot match. ``hints.layout_short_nets`` (issue
    #11557) acts on the extracted *layout* netlist and is taken with the form.
    """
    ref_form = ref_spec.get("form", "plain-element")
    if ref_form == GATE_LEVEL_FORM:
        others = [
            key for key in (request.get("hints") or {}) if key != "layout_short_nets"
        ]
        if others:
            raise LvsError(
                f"request.hints.{others[0]} is not supported with reference.form "
                f"'{GATE_LEVEL_FORM}' (the reference is Verilog, not SPICE: "
                "there is no element card whose nets could be tied)"
            )
        return list(GATE_LEVEL_REFERENCE_FIELDS)
    allowed = ["netlist", "top", "form", "source_cards", "ideal_passives"]
    if ref_form == "subckt-call":
        allowed.extend(("deck", "device_map"))
    return allowed


#: What :func:`.lvs_runset_reference.prepare_reference` returns: the staged
#: path, scan and source tops, DEVICE_LIST passthrough, removed-card disclosures,
#: applied net ties and the gate-level evidence (``None`` for a SPICE form).
PreparedReference = tuple[
    str,
    str | None,
    str | None,
    Passthrough,
    ReferenceFilter,
    NetTies,
    GateLevelReference | None,
]


def stage(
    reference: str,
    request: dict[str, Any],
    work_dir: str,
    request_dir: str,
) -> PreparedReference:
    """Convert the gate-level Verilog ``reference`` and stage it as the runset's
    schematic, as :func:`.lvs_runset_reference.prepare_reference` does for
    SPICE, the last value naming the pin-order evidence.

    The pin orders resolve exactly as for the ``klayout`` engine
    (:func:`.lvs._resolve_gate_level_pin_orders`), the conversion is the same
    one, and a Verilog file the converter rejects fails with the same
    "could not convert gate-level-verilog reference netlist" diagnostic. The
    selected top is renamed to the layout's, as for a SPICE reference.
    """
    from . import lvs as _lvs

    text = read_netlist_text(reference, "reference netlist")
    ref_spec = request["reference"]
    layout_top = request["layout"].get("top")
    pin_order_files = _lvs._resolve_reference_pin_order_files(ref_spec, request_dir)
    resolved = _lvs._resolve_gate_level_pin_orders(
        ref_spec.get("library"),
        ref_spec.get("pdk"),
        ref_spec.get("pdk_root"),
        pin_order_files=pin_order_files,
    )
    try:
        converted = _convert_gate_level_reference(text, resolved.pin_orders, False)
    except _lvs.VerilogNetlistError as exc:
        raise LvsError(
            f"could not convert gate-level-verilog reference netlist "
            f"'{reference}' to plain-element form: {exc}"
        ) from exc
    prepared, effective_top, source_top, _ = prepare_reference_top(
        converted, layout_top=layout_top, ref_top=ref_spec.get("top")
    )
    if layout_top and effective_top and layout_top != effective_top:
        # The runset pairs tops by name: give the reference top the layout's.
        prepared = rename_top_subckt(prepared, effective_top, layout_top)
    scan_top = source_top and (layout_top or effective_top)
    out = os.path.join(work_dir, "reference_converted.sp")
    with open(out, "w", encoding="utf-8") as handle:
        handle.write(prepared)
    return (
        out,
        scan_top,
        source_top,
        Passthrough([], 0),
        ReferenceFilter(None, []),
        NetTies(prepared, [], []),
        GateLevelReference(
            pin_order_files,
            resolved.sources,
            resolved.pdk_info,
            reference_module_names_from_text(text).get("reference_module_names", {}),
        ),
    )
