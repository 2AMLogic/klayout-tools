"""Opt-in name-binding overlay for ``"klayout-runset"`` abstract cells (#8560).

The boundary-only ``layout.abstract_cells`` verdict (#8427) takes the foundry
runset's own compare, which binds no net names: a die-side swap of two pad
pins landing on otherwise-equivalent parent nets matches. With
``options.abstract_cell_name_binding`` klt instead runs the same runset behind
a generated wrapper script. The wrapper overrides the engine's ``compare``:
immediately before the foundry compare it reads every instance of a selected
cell type off the extracted netlists and binds, with ``same_nets!``, each
labelled parent net that a CDL port of such an instance connects to -- by
parent circuit and net name, deduplicated. It records what it bound, then
includes the foundry runset by absolute path, so neither that file nor the
rule decks it pulls in is copied or changed.

The runset silently ignores a ``same_nets!`` it cannot resolve, so the wrapper
resolves each binding against the reference first and records the failures;
:func:`name_binding_findings` turns those into errors. The report names the
mode that produced the verdict (:func:`record_name_binding`).
"""

from __future__ import annotations

import json
import os
from typing import Any

from .lvs_base import LvsError
from .lvs_mismatch import _mismatch

#: The request option, and the only ``options`` key this module contributes.
NAME_BINDING_OPTION = "abstract_cell_name_binding"

#: ``mismatches[].category`` of a labelled parent net the overlay could not
#: bind: the reference carries no same-named net (or parent circuit).
CATEGORY_PARENT_NET_UNBOUND = "abstract_cell.parent_net_unbound"

#: ``provenance.runset.comparison_mode``: the verdict came from the foundry
#: runset alone -- the default, also for a pattern matching no instance.
COMPARISON_MODE_FOUNDRY = "foundry_runset"

#: ``provenance.runset.comparison_mode``: the verdict came from the foundry
#: runset included behind klt's name-binding wrapper (#8560).
COMPARISON_MODE_OVERLAY = "foundry_runset_plus_overlay"

#: The wrapper's basename, and the JSON file it writes into the run directory
#: with the bindings it made and the labelled parent nets it could not bind.
NAME_BINDING_SCRIPT = "abstract_name_binding.lvs"
NAME_BINDING_RECORD = "abstract_name_binding.json"

#: The wrapper's record, as :func:`read_name_binding` returns it.
NameBinding = dict[str, list[dict[str, str]]]

_WRAPPER = """require "json"

def compare(*args)
  selected = %(selected)s
  bound = []
  unbound = []
  seen = {}
  netlist.each_circuit do |circuit|
    circuit.each_subcircuit do |inst|
      ports = selected[inst.circuit_ref.name.to_s.upcase]
      next unless ports
      inst.circuit_ref.each_pin do |pin|
        next unless ports.include?(pin.name.to_s.upcase)
        net = inst.net_for_pin(pin.id)
        next if net.nil? || net.name.to_s.empty?
        key = [circuit.name, net.name]
        next if seen[key]
        seen[key] = true
        reference = schematic.circuit_by_name(circuit.name)
        if reference && reference.net_by_name(net.name)
          same_nets!(circuit.name, net.name)
          bound << key
        else
          unbound << [circuit.name, net.name, reference ? "net" : "circuit"]
        end
      end
    end
  end
  File.write(%(record)s, JSON.generate({"bound" => bound, "unbound" => unbound}))
  super(*args)
end

# %%include %(deck)s
"""


def validate_name_binding_option(options: dict[str, Any]) -> bool:
    """Whether the overlay was opted into; the option must be a boolean."""
    enabled = options.get(NAME_BINDING_OPTION, False)
    if not isinstance(enabled, bool):
        raise LvsError(
            f"options.{NAME_BINDING_OPTION} must be true or false "
            f"(got {type(enabled).__name__}: {enabled!r})"
        )
    return enabled


def _ruby_hash(data: dict[str, list[str]]) -> str:
    """``data`` as a Ruby hash literal. JSON's ``"key": value`` spelling makes
    Symbol keys in Ruby, so the long ``=>`` form is required."""
    return (
        "{"
        + ", ".join(
            f"{json.dumps(key)} => {json.dumps(value)}"
            for key, value in sorted(data.items())
        )
        + "}"
    )


def _selected_ports(echo: dict[str, Any]) -> dict[str, list[str]]:
    """Selected cell types (upper-cased) -> their CDL ports (upper-cased),
    without the substrate port ``prepare_abstract_inputs`` appends: the
    substrate is a global on both sides, never a labelled parent net."""
    return {
        cell["cell"].upper(): [
            port.upper() for port in cell["ports"] if port.upper() != "SUB"
        ]
        for cell in echo["abstracted_cells"]
    }


def name_binding_script(
    work_dir: str, deck_file: str, echo: dict[str, Any], options: dict[str, Any]
) -> str:
    """The script the launcher runs: the wrapper when the opt-in is on and an
    instance was abstracted, else ``deck_file`` itself (#8560).

    The opt-in without ``layout.abstract_cells`` is an error. A glob matching
    no instance keeps the stock execution path."""
    if not validate_name_binding_option(options):
        return deck_file
    if "abstract_cells" not in echo:
        raise LvsError(f"options.{NAME_BINDING_OPTION} requires layout.abstract_cells")
    if not echo["abstracted_cells"]:
        return deck_file
    path = os.path.join(work_dir, NAME_BINDING_SCRIPT)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(
            _WRAPPER
            % {
                "selected": _ruby_hash(_selected_ports(echo)),
                "record": json.dumps(os.path.join(work_dir, NAME_BINDING_RECORD)),
                "deck": json.dumps(os.path.abspath(deck_file)),
            }
        )
    return path


def read_name_binding(script: str, deck_file: str) -> NameBinding | None:
    """The wrapper's record: ``bound`` and ``unbound`` rows, each sorted by
    ``(circuit, net)``; ``None`` when ``script`` is ``deck_file`` itself, so
    no overlay ran. Raises ``LvsError`` when the overlay ran but left no
    readable record -- a silent "nothing was bound" is not an answer."""
    if script == deck_file:
        return None
    path = os.path.join(os.path.dirname(script), NAME_BINDING_RECORD)

    def by_name(row: dict[str, str]) -> tuple[str, str]:
        return (row["circuit"], row["net"])

    try:
        with open(path, encoding="utf-8") as handle:
            record = json.load(handle)
        bound = [{"circuit": circuit, "net": net} for circuit, net in record["bound"]]
        unbound = [
            {"circuit": circuit, "net": net, "reason": reason}
            for circuit, net, reason in record["unbound"]
        ]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise LvsError(
            "the name-binding overlay left no usable record of its bindings "
            f"({path}: {exc})"
        ) from exc
    return {
        "bound": sorted(bound, key=by_name),
        "unbound": sorted(unbound, key=by_name),
    }


def name_binding_findings(record: NameBinding | None) -> list[dict[str, Any]]:
    """One error per labelled parent net the overlay could not bind. The
    runset silently ignores a ``same_nets!`` it cannot resolve, so without
    this the binding would just not apply."""
    if not record or not record["unbound"]:
        return []
    missing = {"net": "has no net of that name", "circuit": "is absent"}
    return [
        _mismatch(
            CATEGORY_PARENT_NET_UNBOUND,
            "error",
            f"{row['circuit']}.{row['net']}: the reference circuit "
            f"{row['circuit']!r} {missing[row['reason']]}, so the name-binding "
            "overlay could not bind this labelled parent net",
            "reference",
            details={"circuit": row["circuit"], "net": row["net"]},
        )
        for row in record["unbound"]
    ]


def record_name_binding(
    echo: dict[str, Any], runset_block: dict[str, Any], record: NameBinding | None
) -> None:
    """Record the overlay in the report (#8560): ``provenance.runset`` names
    the mode that produced the verdict and, for an overlay run, the bindings;
    ``abstract_cell_verification`` then says what that mode covered.

    ``equivalent_parent_net_swaps_detected`` stays ``false``: a swap that
    involves an unlabelled parent net -- two unlabelled nets, or one labelled
    and one unlabelled -- still matches, as ``unlabelled_equivalent_net_swaps_detected``
    discloses."""
    if record is None:
        runset_block["comparison_mode"] = COMPARISON_MODE_FOUNDRY
        return
    runset_block["comparison_mode"] = COMPARISON_MODE_OVERLAY
    runset_block[NAME_BINDING_OPTION] = {
        "bound_parent_nets": record["bound"],
        "unbound_parent_nets": record["unbound"],
    }
    verification = echo["abstract_cell_verification"]
    verification["labelled_parent_net_swaps_detected"] = bool(record["bound"])
    verification["unlabelled_equivalent_net_swaps_detected"] = False
