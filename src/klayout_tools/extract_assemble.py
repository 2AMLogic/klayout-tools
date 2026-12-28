"""Final ``klt extract`` report assembly (issue #5196).

Moved verbatim out of the tail of ``run_extract``: given every already-computed
stage output, build the response dict (schema version, provenance, additive
optional fields, ``metrics``). It does no geometry work.

The netlist digest is resolved at report time through the extraction orchestrator.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from . import env_provenance, env_provenance_repo
from ._digest import content_hash
from ._provenance import build_provenance, sha256_file
from .decks import FinFETExtractionDeck
from .decks.user_deck import (
    deck_provenance_fixup,
    deck_provenance_overrides,
    registered_deck,
    resolved_deck_source,
)
from .extract_base import SCHEMA_VERSION, _build_metrics, instantiated_device_counts
from .extract_graph_terminals import has_contacted_end, resistor_terminal_note
from .extract_progress import _staged
from .extract_report_canonicalize import normalized_netlist_sha256
from .extract_resistance_network import RESISTANCE_NETWORK_MODEL_NOTE
from .parasitics_file import bound_device_classes, record_file_corner


def finfet_device_census(deck: object, circuit: Any) -> dict[str, Any]:
    """Disclose both count scopes when a FinFET layout retains subcircuits."""
    if not isinstance(deck, FinFETExtractionDeck) or circuit is None:
        return {}
    if next(iter(circuit.each_subcircuit()), None) is None:
        return {}
    counts = instantiated_device_counts(circuit)
    return {
        "device_count_scope": "selected_circuit",
        "instantiated_device_counts": counts,
        "instantiated_device_count": sum(counts.values()),
    }


def assemble_extract_report(
    *,
    abstracted_cells: Any,
    black_box_regions: Any,
    dbu_um: Any,
    dead_metal: Any,
    dead_metal_omitted: Any,
    dead_metal_summary: Any,
    deck: Any,
    emit_resistance_network: Any = False,
    apply_resistor_fixed_offset: bool,
    safe_spice_renames: Any = None,
    deck_name: Any,
    deck_options: Any,
    declared_pins: Any,
    def_pin_promotion: Any,
    def_pins: Any,
    device_counts: Any,
    device_models: Any,
    device_recognition_only_layers: Any,
    devices: Any,
    dummy_devices_dropped: Any,
    hierarchy_report: Any,
    ignored_layers: Any,
    label_layers: Any,
    matched_device_groups_report: Any,
    merged_net_labels: Any,
    missing_flavour_markers: Any,
    netlist_sha256: Any,
    nets: list[dict[str, Any]],
    parasitics_report: Any,
    path: Any,
    pdk_info: Any,
    report_parasitics_shape: Any,
    pin_renames: Any,
    pin_ties: Any,
    probe_results: Any,
    rename_declared_pins: Any,
    reported_netlist_path: Any,
    resistor_bend_approximations: Any,
    single_terminal_nets: Any,
    spef_path: Any,
    split_net_labels: Any,
    subcircuit_report: Any,
    tie_declared_pins: Any,
    top_cell_name: Any,
    unbiased_pmos_body_nets: Any,
    unmodelled_poly: Any,
    unsupported_devices: Any,
    voltage_domain_warnings: Any,
    warnings: Any,
    lvs_net_names: Mapping[str, Any] | None = None,
    coefficient_file: Any = None,
) -> dict[str, Any]:
    """Build the ``run_extract`` result dict (byte-identical to the inline
    code). ``coefficient_file`` (issue #11236) is the loaded
    ``--parasitics-file``, or ``None``."""
    # Issue #2659: `file` -- the input layout `provenance.input.content_hash`
    # below covers -- is normalised against the repo root resolved from the
    # layout's own location, the same "walk up from the input" anchor
    # `klt pex` picks for its own `layout`. `netlist_path` below is an
    # *output* path and stays the real path here: `klt pex` opens it. It is
    # scoped to `{path, scope}` where the report is emitted (issue #9595; see
    # `extract_output_paths.scope_output_paths` and `SCHEMA_VERSION`).
    repo_root = env_provenance_repo.checkout_root_for(path)

    result: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "file": env_provenance.repo_relative_path(path, repo_root=repo_root),
        "deck": deck_name,
        "top": top_cell_name,
        "dbu_um": dbu_um,
        "netlist_path": reported_netlist_path,
        "netlist_sha256": netlist_sha256,
        # Additive field (issue #3407): `null` exactly when `netlist_sha256`
        # is (`--no-netlist`); otherwise a numbering-independent digest of
        # the flat `devices[]`/`nets[]` connectivity -- see
        # `normalized_netlist_sha256`.
        "netlist_normalized_sha256": (
            None
            if netlist_sha256 is None
            else _staged(
                "netlist_normalized_hash", normalized_netlist_sha256, devices, nets
            )
        ),
        "status": "extracted",
        "device_count": len(devices),
        "net_count": len(nets),
        "pin_count": sum(1 for net in nets if net["pin"]),
        "device_counts": dict(sorted(device_counts.items())),
        "dummy_devices_dropped": dummy_devices_dropped,
        "ignored_layers": ignored_layers,
        # Additive field (issue #619): always a list, empty when no layer is
        # read for device recognition only -- see run_extract's docstring and
        # `ExtractionDeck.device_recognition_only_layers` for the field's
        # full meaning.
        "device_recognition_only_layers": device_recognition_only_layers,
        "device_classes": bound_device_classes(deck),
        "devices": devices,
        "nets": nets,
        "warnings": warnings,
        # Additive field (issue #293): always a list, empty when the layout
        # draws no reserved-annotation-layer geometry -- see run_extract's
        # docstring for the field's full meaning.
        "black_box_regions": black_box_regions,
        # Additive field (issue #620): always a list, empty unless
        # `abstract_cell_patterns` (--abstract-cells) matched at least one
        # instantiated cell -- see run_extract's docstring for the field's
        # full meaning.
        "abstracted_cells": abstracted_cells,
        # Additive field (issue #324): always a list, empty when `warnings`
        # carries no unmodelled-device entry -- see run_extract's docstring
        # and `_detect_unmodelled_poly_bodies` for the field's full meaning.
        "unmodelled_poly": unmodelled_poly,
        # Additive field (issue #470): always a list, empty when no net
        # carries more than one KLayout-assigned label -- see
        # `_detect_merged_net_labels` and the comment above where it is
        # computed for the field's full meaning.
        "merged_net_labels": merged_net_labels,
        # Additive field (issue #3920): always a list, empty when no drawn
        # label text names more than one net -- see
        # `_detect_split_net_labels`.
        "split_net_labels": split_net_labels,
        # Additive field (issue #552): always a list, empty when this deck
        # registers no voltage-domain marker or none of it overlaps
        # extracted MOS geometry -- see run_extract's docstring and
        # `_detect_voltage_domain_overlap` for the field's full meaning.
        "voltage_domain_warnings": voltage_domain_warnings,
        # Additive field (issue #2417): always a list, empty unless a deck
        # declares `mos_flavours` whose marker layer has zero shapes in the
        # whole layout -- see `_detect_missing_flavour_markers`.
        "missing_flavour_markers": missing_flavour_markers,
        # Additive field (issue #2919): always a list, empty unless the
        # layout draws shapes on a deck `unsupported_device_markers` layer
        # (a device class the deck cannot extract yet, e.g. gf180mcu MOS
        # capacitors) -- see `_detect_unsupported_devices`.
        "unsupported_devices": unsupported_devices,
        # Additive field (issue #9428): always a list, empty when no
        # recognised resistor body with corners belongs to a class that
        # carries no bend model -- each entry is a device whose `L` is the
        # straight-bar `area / W`. See `extract_resistor_bends`.
        "resistor_bend_approximations": resistor_bend_approximations,
        # Additive field (issue #555): always a list, empty when no PMOS
        # device's body net is the anonymous, KLayout-synthesized kind -- see
        # run_extract's docstring and `_detect_unbiased_pmos_body_nets` for
        # the field's full meaning.
        "unbiased_pmos_body_nets": unbiased_pmos_body_nets,
        # Additive field (issue #596): always a list, empty when every net
        # either has zero or 2+ device terminals, or is a declared pin -- see
        # run_extract's docstring and `_detect_single_terminal_nets` for the
        # field's full meaning.
        "single_terminal_nets": single_terminal_nets,
        # Additive field (issue #676): always a list, empty when every
        # routing-stack (metals/vias) shape joins an extracted net -- see
        # run_extract's docstring and `_detect_dead_metal` for the field's
        # full meaning. Computed inside `_extract_netlist` (it needs the live
        # `LayoutToNetlist` shape database), which also appends its aggregate
        # `warnings[]` entry.
        "dead_metal": dead_metal,
        # Additive fields (issue #5545): `dead_metal_omitted` echoes
        # `--omit-dead-metal` -- `False` on every run that did not pass it,
        # where `dead_metal[]` above is unchanged -- and
        # `dead_metal_summary` is the per-layer roll-up of the *same*
        # detection, byte-identical with and without the flag (a zeroed
        # summary with an empty `by_layer` when there is no dead metal). The
        # summary is what makes the flag safe: the counts a reader acts on
        # survive the dropped rows. See run_extract's docstring and
        # `summarize_dead_metal`.
        "dead_metal_omitted": dead_metal_omitted,
        "dead_metal_summary": dead_metal_summary,
        # Additive field (issue #1018): always a list, empty unless
        # `matched_device_groups` (--matched-group) was given -- see
        # run_extract's docstring and `_describe_matched_device_groups` for
        # the field's full meaning.
        "matched_device_groups": matched_device_groups_report,
        # Additive field (issue #2473): `null` unless `def_pins`
        # (--def-pins) was given, the declared-vs-promoted DEF `PINS`
        # reconciliation summary otherwise -- see run_extract's docstring and
        # `_unpromoted_def_pin_geometry` for the field's full meaning.
        "def_pin_promotion": def_pin_promotion,
        # Additive field (issue #2854): `null` unless `rename_declared_pins`
        # (--rename-declared-pins) was given, the declared-name rename report
        # otherwise -- every rename performed (joined name -> declared name),
        # plus the `declared_pin_short` / `declared_pin_rename_collision`
        # findings for the nets the pass deliberately did *not* touch. See
        # run_extract's docstring and `_rename_declared_pin_nets` for the
        # field's full meaning.
        "pin_renames": pin_renames,
        # Additive field (issue #2854): the effective `--rename-declared-pins`
        # value, always present (`false` when the flag was not given) so
        # `--check --rerun` can replay the rename alongside the declared
        # sets `pin_renames.declared_pins`/`pin_renames.def_pins` echo --
        # see `rerun_extract_report`.
        "rename_declared_pins": rename_declared_pins,
        # Additive fields (issue #3061): the `--pins` / `--def-pins` sets as
        # given -- a sorted list, or `null` when the flag was not given (`[]`
        # stays distinct from `null`: the demotion passes treat an empty set
        # differently from an absent one). Always present, independent of
        # `--rename-declared-pins`, so `--check --rerun` can replay them; see
        # `rerun_extract_report`.
        "declared_pins": None if declared_pins is None else sorted(declared_pins),
        "def_pins": None if def_pins is None else sorted(def_pins),
        # Additive field (issue #2656): `null` unless `label_layers`
        # (--label-layer) was given, otherwise the caller's own role ->
        # [layer, datatype] (or `null`) mapping echoed verbatim -- the record
        # of *which GDS purpose this run read net/pin names from*, which the
        # deck name alone no longer answers once it can be overridden. Read
        # back by `rerun_extract_report` so a `--check --rerun` of such a
        # report replays the same purposes instead of drifting on every net
        # name at once. See run_extract's `label_layers` docstring paragraph.
        "label_layers": _describe_label_layers(label_layers),
        # Additive field (issue #4234): `null` unless `device_models`
        # (--device-model) was given, otherwise the caller's own
        # `{class: subckt}` binding for a device class with no curated PDK
        # model (e.g. gf180mcu's `bjt`), echoed so a committed report records
        # which model the bipolar card was written against.
        "device_models": _describe_device_models(device_models),
        # Additive field (issue #2986): one entry per `--probe`, in request
        # order; always present, `[]` when none was given. `net`/`cluster_id`
        # are the final `nets[].name`/`nets[].net_id` of the net under the
        # point, both `null` when `found` is false. See `_evaluate_probes`.
        "probes": probe_results,
    }
    # Additive field (issue #4383): only present under `--tie-declared-pins`;
    # each net's canonical port plus the declared names tied to it by a
    # `Rtie_*` resistor in the written `.SUBCKT`.
    result.update(_pin_ties_field(tie_declared_pins, pin_ties))

    # Additive field (issue #9334): present only under
    # `--net-names-from-lvs`, so an unflagged report is byte-identical.
    result.update(_lvs_net_names_fields(lvs_net_names))

    # Additive fields (issue #9207), present only under `--safe-spice-names`
    # so an unflagged report is byte-identical: each `nets[]`/`devices[]`
    # entry gains `spice_name` beside its unchanged `name`, and the
    # `safe_spice_names` block lists every rename. Attached here, after
    # `netlist_normalized_sha256` above was taken over the plain entries, so
    # that numbering-independent digest is the same with and without the flag.
    if safe_spice_renames is not None:
        result["nets"] = _with_spice_names(
            nets, safe_spice_renames.nets, safe_spice_renames.top_net_aliases
        )
        result["devices"] = _with_spice_names(devices, safe_spice_renames.devices)
        result["safe_spice_names"] = safe_spice_renames.report_block()

    if pdk_info is not None:
        result["pdk"] = {
            "variant": pdk_info["variant"],
            # {path, scope} (issue #1376), not the raw `--pdk-root` argument
            # -- a PDK install is external to the invoking repo by
            # definition, so the old raw-path shape baked a host-specific
            # absolute path (possibly a username) into any committed
            # `--format json` evidence report. `provenance.pdk` below
            # already carries this PDK's reproducible identity
            # (name/source/version) without a path.
            "root": env_provenance.repo_relative_path(pdk_info["root"]),
            "version": pdk_info["version"],
        }
    else:
        result["pdk"] = None

    provenance = build_provenance(
        deck_name=deck_name,
        deck_path=resolved_deck_source(deck_name),
        pdk=pdk_info,
        input_path=path,
        deck_options=deck_options,
        # Issue #2394: record the *resolved* option set (every key this deck
        # declares, defaults filled in) plus which of those the caller
        # pinned, not only the caller's own overrides -- a run that silently
        # took gf180mcu's `poly_res='1k'` default was otherwise
        # indistinguishable, in its own record, from a deck with no
        # selectable options at all.
        resolve_deck_options=True,
        parasitics=parasitics_report is not None,
        # Issue #7824: the default in-process engine opts into the same
        # engine-drift comparison `klt drc`/`klt lvs` carry (issue #1490) --
        # an extracted netlist's measured device parameters and parasitic
        # R/C are first-class engine outputs, so a caller regenerating
        # committed evidence under a drifted engine sees it at run time,
        # not by byte-diffing reports later. `--engine klayout-runset`
        # builds its provenance separately (external standalone
        # application; pinning that engine is out of scope).
        include_klayout_version_mismatch=True,
        **deck_provenance_overrides(deck_name),
    )
    result["provenance"] = deck_provenance_fixup(provenance, deck_name)
    result.update(_user_deck_fields(registered_deck(deck_name), repo_root))

    # Issue #11236: a `--parasitics-file` run identifies its coefficients.
    # Without `--deck` the file *is* the deck, so `provenance.deck` pins it
    # (the runset engine's shape for its own runset) in place of the `null`
    # `build_provenance` gives an unnamed deck; the additive
    # `parasitics.coefficient_file` names the file either way.
    if coefficient_file is not None:
        if deck_name is None:
            result["provenance"]["deck"] = coefficient_file.provenance_deck_block(
                deck_options
            )
        else:
            record_file_corner(result["provenance"]["deck"], deck_name, deck_options)
        if parasitics_report is not None:
            parasitics_report["coefficient_file"] = coefficient_file.report_block(
                repo_root=repo_root
            )
        elif deck_name is not None:
            # Its `sub_metals` changed the connectivity, so pin it regardless.
            result["provenance"]["deck"]["coefficient_file"] = (
                coefficient_file.report_block(repo_root=repo_root)
            )

    # Additive, independently-optional field (issue #216 addendum): `null`
    # unless `--parasitics` was given, a `parasitics` summary block otherwise.
    result["parasitics"] = parasitics_report
    # Additive disclosure (issue #6899): with the reduced-network emission
    # on, `parasitics.model` gains a key stating it -- absent otherwise.
    if parasitics_report is not None and emit_resistance_network:
        parasitics_report["model"]["resistance_network"] = RESISTANCE_NETWORK_MODEL_NOTE
    if parasitics_report is not None and has_contacted_end(parasitics_report):  # #11573
        parasitics_report["model"]["resistor_terminal"] = resistor_terminal_note(
            apply_resistor_fixed_offset
        )

    # Additive field (issue #948): `null` unless `--spef` was given, the
    # written SPEF otherwise -- see `run_extract`'s `spef_output` docstring
    # paragraph and `docs/cli/extract.md`'s "SPEF export" section. Since
    # `schema_version` 5 (issue #9586) it is the `{path, scope}` envelope
    # against the same `repo_root` as `file` above, so a committed `--spef`
    # report no longer carries its producing checkout's absolute path;
    # `spef_content_hash` binds the report to the SPEF bytes instead of a
    # location. The file was written moments ago by `write_spef_block`, so
    # `content_hash` is `None` only when `--spef` was omitted.
    result["spef_path"] = (
        None
        if spef_path is None
        else env_provenance.repo_relative_path(spef_path, repo_root=repo_root)
    )
    result["spef_content_hash"] = None if spef_path is None else content_hash(spef_path)
    # Additive field (issue #9587): the same SPEF bytes as bare SHA-256 hex,
    # `null` exactly when `spef_path` is. `--backend batch` verifies the SPEF it
    # collects from the runner against it (the `netlist_sha256` counterpart);
    # `spef_content_hash` above is the `sha256:`-prefixed form `klt sta` records.
    # The two are one digest in two encodings, kept on purpose for different
    # consumers (issue #9611): see the `spef_content_hash` / `spef_sha256` rows
    # of `docs/cli/extract.md`'s report-field table.
    # The `*DATE` header is a fixed placeholder, so repeated runs on one build agree.
    result["spef_sha256"] = None if spef_path is None else sha256_file(spef_path)

    # Additive, independently-optional field (issue #2245): `null` unless
    # `--subcircuit` was given, the sliced sub-circuit's own report otherwise
    # -- see `run_extract`'s `subcircuit_cell` docstring paragraph and
    # `docs/cli/extract.md`'s "Sub-circuit isolation" section.
    result["subcircuit"] = subcircuit_report

    # Additive field (issue #2722): present *only* when
    # `--hierarchical-cells` was given, so a flat run's JSON is unchanged.
    result.update(_hierarchy_fields(hierarchy_report))

    # Additive `metrics` block (issue #1848, adopting the declared metric
    # namespace registry from #247 beyond its `layout-metrics`/`klt drc`
    # (#1847) adopters) -- see `run_extract`'s docstring "metrics" paragraph
    # for the full contract. Never replaces `device_count`/`net_count`/
    # `pin_count`/`parasitics.*` above, which stay exactly as documented.
    result["metrics"] = _build_metrics(result, parasitics_report)

    # `--report-parasitics slim` (issue #5816): swap in the slim shape of
    # the `parasitics` block -- strictly last, so the SPEF writer (which
    # consumed the full block back in `run_extract`) and `_build_metrics`
    # above both read the un-slimmed data and slimming corrupts neither.
    # Applied in place of the full block, never on it: `slim_parasitics_
    # report` is a pure function and the full object stays untouched for
    # any still-live reference. `full` (the default, and every run before
    # this flag existed) never reaches this branch.
    if report_parasitics_shape == "slim":
        from .extract_parasitics_slim import slim_parasitics_report

        result["parasitics"] = slim_parasitics_report(result["parasitics"])

    return result


def _user_deck_fields(user_deck: Any, repo_root: str | None) -> dict[str, Any]:
    """The report echo of a deck module (issue #11060): ``deck_file`` as the
    committable ``{path, scope}`` input, the shape the runset engine records
    its own deck under, so ``--check`` can find the file. ``{}`` for a
    built-in deck, leaving its report byte-identical."""
    if user_deck is None:
        return {}
    return {
        "deck_file": env_provenance.repo_relative_path(
            user_deck.path, repo_root=repo_root
        )
    }


def _describe_device_models(
    device_models: Mapping[str, str] | None,
) -> dict[str, str] | None:
    """Report echo of ``--device-model`` (issue #4234): sorted, ``None`` if unset."""
    return dict(sorted(device_models.items())) if device_models else None


def _describe_label_layers(
    label_layers: Mapping[str, tuple[int, int] | None] | None,
) -> dict[str, list[int] | None] | None:
    """The response's own ``label_layers`` echo (issue #2656) -- the caller's
    role -> ``(layer, datatype)`` override mapping as JSON (``[layer,
    datatype]`` arrays, ``null`` for a cleared role), sorted by role, or
    ``None`` when no override was given.

    The inverse of :func:`klayout_tools.extract_rerun_replay.
    _label_layers_from_report`, which reads the same shape back out of a
    committed report for ``--check --rerun``.
    """
    if not label_layers:
        return None
    return {
        role: (None if layer is None else [layer[0], layer[1]])
        for role, layer in sorted(label_layers.items())
    }


def _hierarchy_fields(report: dict[str, Any] | None) -> dict[str, Any]:
    """The additive ``hierarchy`` response field: present only when
    ``--hierarchical-cells`` was given, so a flat run's JSON is unchanged."""
    return {} if report is None else {"hierarchy": report}


def _pin_ties_field(tie_declared_pins: bool, pin_ties: list[Any]) -> dict[str, Any]:
    """The ``pin_ties`` key of the extract report (issue #4383), present only
    under ``--tie-declared-pins``."""
    return {"pin_ties": pin_ties} if tie_declared_pins else {}


def _lvs_net_names_fields(block: Mapping[str, Any] | None) -> dict[str, Any]:
    """The ``net_names_from_lvs`` key of the extract report (issue #9334),
    present only under ``--net-names-from-lvs``."""
    return {"net_names_from_lvs": dict(block)} if block else {}


def _with_spice_names(
    entries: list[dict[str, Any]],
    renames: Mapping[str, str],
    net_aliases: Mapping[tuple[int, str], str] | None = None,
) -> list[Any]:
    """``entries`` with ``spice_name`` inserted after ``name`` (issue #9207):
    the deck's spelling of that name under ``--safe-spice-names`` -- the
    physical net alias when labels repeat, or the original entry name,
    with any unsafe characters renamed."""
    result = []
    for entry in entries:
        name = entry["name"]
        deck_name = (
            net_aliases.get((entry["net_id"], name), name) if net_aliases else name
        )
        result.append(
            {"name": name, "spice_name": renames.get(deck_name, deck_name), **entry}
        )
    return result
