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

from ._report_verify import get_path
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
NAME_BINDING_INPUT = "abstract_name_binding_input.json"
NAME_BINDING_RECORD = "abstract_name_binding.json"

#: The wrapper's record, as :func:`read_name_binding` returns it.
NameBinding = dict[str, list[dict[str, str]]]

_WRAPPER = """require "json"

def compare(*args)
  selected = JSON.parse(File.read(%(input)s))
  bound = []
  unbound = []
  label_key = ->(name) { netlist.is_case_sensitive? ? name : name.upcase }
  netlist.each_circuit do |circuit|
    seen = {}
    label_counts = nil
    circuit.each_subcircuit do |inst|
      ports = selected[inst.circuit_ref.name.to_s.upcase]
      next unless ports
      inst.circuit_ref.each_pin do |pin|
        next unless ports.include?(pin.name.to_s.upcase)
        net = inst.net_for_pin(pin.id)
        next if net.nil? || net.name.to_s.empty?
        key = label_key.call(net.name)
        next if seen[key]
        seen[key] = true
        # Count physical nets once, only in circuits with a selected label.
        label_counts ||= circuit.each_net.each_with_object(Hash.new(0)) do |n, counts|
          name = n.name.to_s
          counts[label_key.call(name)] += 1 unless name.empty?
        end
        if label_counts[key] > 1
          unbound << [circuit.name, net.name, "ambiguous_layout_net"]
          next
        end
        reference = schematic.circuit_by_name(circuit.name)
        ref_net = reference && reference.net_by_name(net.name)
        if ref_net
          same_nets!(circuit.name, net.name, reference.name, ref_net.name)
          bound << [circuit.name, net.name]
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


def validate_name_binding_option(
    options: dict[str, Any], layout: dict[str, Any]
) -> bool:
    """Whether the overlay was opted into; the option must be a boolean."""
    enabled = options.get(NAME_BINDING_OPTION, False)
    if not isinstance(enabled, bool):
        raise LvsError(
            f"options.{NAME_BINDING_OPTION} must be true or false "
            f"(got {type(enabled).__name__}: {enabled!r})"
        )
    if enabled and not layout.get("abstract_cells"):
        raise LvsError(f"options.{NAME_BINDING_OPTION} requires layout.abstract_cells")
    return enabled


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
    if not validate_name_binding_option(options, echo):
        return deck_file
    if not echo["abstracted_cells"]:
        return deck_file
    # run_runset starts KLayout in work_dir. Keep caller data out of the script.
    with open(
        os.path.join(work_dir, NAME_BINDING_INPUT), "w", encoding="utf-8"
    ) as data:
        json.dump(_selected_ports(echo), data)
    path = os.path.join(work_dir, NAME_BINDING_SCRIPT)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(
            _WRAPPER
            % {
                "input": json.dumps(NAME_BINDING_INPUT),
                "record": json.dumps(NAME_BINDING_RECORD),
                "deck": json.dumps(os.path.abspath(deck_file), ensure_ascii=False),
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
    findings = []
    for row in record["unbound"]:
        circuit, net, reason = row["circuit"], row["net"], row["reason"]
        if reason == "ambiguous_layout_net":
            side = "layout"
            detail = "multiple disconnected layout nets carry this label"
        else:
            side = "reference"
            detail = f"the reference circuit {circuit!r} {missing[reason]}"
        findings.append(
            _mismatch(
                CATEGORY_PARENT_NET_UNBOUND,
                "error",
                f"{circuit}.{net}: {detail}, so the name-binding overlay could "
                "not bind this labelled parent net",
                side,
                details={"circuit": circuit, "net": net},
            )
        )
    return findings


def legacy_stock_mode_excludes(
    committed: dict[str, Any], fresh: dict[str, Any]
) -> set[tuple[str, ...]]:
    """A runset report written before name binding used the stock deck."""
    path = ("provenance", "runset", "comparison_mode")
    runset = get_path(committed, path[:-1])
    if (
        isinstance(runset, dict)
        and "comparison_mode" not in runset
        and get_path(fresh, path) == COMPARISON_MODE_FOUNDRY
    ):
        return {path}
    return set()


def record_name_binding(
    echo: dict[str, Any], runset_block: dict[str, Any], record: NameBinding | None
) -> None:
    """Record the overlay in the report (#8560): ``provenance.runset`` names
    the mode that produced the verdict and, for an overlay run, the bindings;
    ``abstract_cell_verification`` then says what that mode covered.

    A binding on either swapped net can expose the mismatch. Two unlabelled
    equivalent parent nets can still swap undetected."""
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
