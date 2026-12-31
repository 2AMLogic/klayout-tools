"""``klt pex --engine klayout-runset`` (issues #6559/#6606): the runset-engine route.

``klt pex`` always extracted through a curated ``--deck``. For a block whose core device
family only the PDK's own KLayout LVS runset recognises (IHP's ``pnpMPA`` on
``sg13cmos5l``), every ``delta[]`` row of such a run compared two different circuits.
This route extracts the leg with ``klt extract --engine klayout-runset`` instead, so the
device set is the right one.

**What the route is, and is not.** A plain runset leg is a *device-level* netlist with
**no parasitics**: nothing in that leg joins the runset's devices with the curated
deck's parasitics (that needs a net correspondence between two independently-numbered
extractions). ``--deck <curated>`` is the **merged** route (issue #6606,
:mod:`klayout_tools.pex_net_correspondence`): it also runs that curated deck with
parasitics, joins the two extractions by measured geometric rules, and attaches the
curated parasitic network to the runset devices -- unmatched nets and split/merge
disagreements disclosed in ``extraction.net_correspondence``, never silently dropped or
merged. A plain runset leg still does **not** by itself satisfy
``docs/design-evidence-tiers.md`` T1 item 7's intent, and ``klt signoff`` now refuses it
for item 7 (``no_parasitics``); ``--digital-in-place`` is refused on it too, and the
merged route carries it (issue #11089); every ``extraction`` field this module adds says
which shape the leg is in machine-readable form, and is present **only** under this
engine, so a default-engine envelope is byte-identical to one produced before the route
existed.

What lives here rather than in :mod:`klayout_tools.pex` (size ratchet): the argument
bundle, the ``run_extract`` option mapping, the refusal of the two ``klt pex`` options
the extraction-side refusal table cannot see, and the ``extraction`` disclosure fields.
Every *other* parasitic-only option is refused by name inside ``run_extract`` itself
(and, on the merged route, by the correspondence module), from the same
``REFUSED_FLAG_BY_PARAM`` table ``klt extract`` uses -- ``klt pex`` passes them through
unchanged, so the two verbs cannot disagree about what the runset engine cannot honour.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from .extract import run_extract
from .extract_netselect import SelectorWarning
from .extract_resistance_graph_caps import ResistanceGraphCaps
from .extract_runset_flags import (
    RUNSET_ENGINE,
    parse_deck_vars,
    require_deck_file,
    require_runset_engine_for_deck_vars,
    validate_engine,
)
from .extract_runset_spice import DeviceParams
from .extract_spef import ExtractError
from .parasitics_file import layer_source_file
from .parasitics_temperature import ResistanceTemperature
from .pex_errors import PexError
from .pex_merged_flags import refuse_unmapped_net_resistance


@dataclass(frozen=True)
class PexRunset:
    """The runset-engine arguments of one ``klt pex`` run.

    Its presence on :func:`klayout_tools.pex.run_pex` *is* the engine
    selection; ``None`` (the default) is the curated-deck route, unchanged."""

    deck_file: str
    deck_vars: Mapping[str, str] | None = None
    device_params: DeviceParams | None = None
    runset_timeout: float | None = None


@dataclass(frozen=True)
class PexExtractOptions:
    """Extraction options shared by PEX dry runs and measured runs (issue #7818).

    The public entry points collect their keyword arguments here so each leg
    can forward the applicable options to ``run_extract``.
    """

    top: str | None = None
    pdk_variant: str | None = None
    pdk_root: str | None = None
    deck_options: Mapping[str, str] | None = None
    declared_pins: frozenset[str] | None = None
    rename_declared_pins: bool = False
    tie_declared_pins: bool = False
    top_cell_pins_only: bool = False
    def_pins: frozenset[str] | None = None
    pin_source_cells: frozenset[str] | None = None
    label_layers: Mapping[str, tuple[int, int] | None] | None = None
    device_models: Mapping[str, str] | None = None
    critical_nets: Sequence[str] | None = None
    critical_net_patterns: Sequence[str] | None = None
    critical_net_all: bool = False
    critical_net_excludes: Sequence[str] | None = None
    distributed_rc: bool = False
    resistance_graph: bool = False
    resistance_graph_r_cut_ohm: float | None = None
    resistance_network: bool = False
    resistance_graph_caps: ResistanceGraphCaps | None = None
    parasitic_variants: Sequence[str] | None = None
    substrate_tie_ohms: float | None = None
    mom_rlc_net: str | None = None
    mom_rlc_resistance_ohm: float | None = None
    mom_rlc_capacitance_ff: float | None = None
    mom_rlc_inductance_nh: float | None = None
    # Issue #11236: the `--parasitics-file` coefficient file, or `None`.
    parasitics_file: str | None = None
    # Issue #12122: evaluate the resistances at a temperature, or ``None``.
    resistance_temperature: ResistanceTemperature | None = None
    unmapped_net_resistance: str | None = None  # issue #12071, merged route only

    def run_extract_kwargs(self) -> dict[str, Any]:
        """The keyword arguments of the parasitics-path ``run_extract`` call
        ``klt pex`` always makes: the options plus the two derived emission
        switches, exactly as the pre-bundle call passed them -- ``None``/
        ``False`` whenever the flags were never given (issues #1558, #2854,
        #2686, #4037, #9556), ``emit_selected_resistance`` tracking
        ``--resistance-graph`` and ``emit_resistance_network`` tracking
        ``--resistance-network`` (issue #6899; the runset shapes are refused
        by name in :func:`refuse_unsupported` before a runset run reaches
        here).

        The three pin-promotion controls (issue #9556) ride along into a
        plain runset leg too, where ``run_extract``'s own refusal table
        names each one it cannot honour."""
        return {
            "top": self.top,
            "pdk_variant": self.pdk_variant,
            "pdk_root": self.pdk_root,
            "deck_options": self.deck_options,
            "declared_pins": self.declared_pins,
            "rename_declared_pins": self.rename_declared_pins,
            "tie_declared_pins": self.tie_declared_pins,
            "top_cell_pins_only": self.top_cell_pins_only,
            "def_pins": self.def_pins,
            "pin_source_cells": self.pin_source_cells,
            "label_layers": self.label_layers,
            "device_models": self.device_models,
            "critical_nets": self.critical_nets,
            "critical_net_patterns": self.critical_net_patterns,
            "critical_net_all": self.critical_net_all,
            "critical_net_excludes": self.critical_net_excludes,
            "distributed_rc": self.distributed_rc,
            "resistance_graph": self.resistance_graph,
            "resistance_graph_r_cut_ohm": self.resistance_graph_r_cut_ohm,
            "resistance_graph_caps": self.resistance_graph_caps,
            "emit_selected_resistance": self.resistance_graph,
            "emit_resistance_network": self.resistance_network,
            "parasitic_variants": self.parasitic_variants,
            "substrate_tie_ohms": self.substrate_tie_ohms,
            "mom_rlc_net": self.mom_rlc_net,
            "mom_rlc_resistance_ohm": self.mom_rlc_resistance_ohm,
            "mom_rlc_capacitance_ff": self.mom_rlc_capacitance_ff,
            "mom_rlc_inductance_nh": self.mom_rlc_inductance_nh,
            "parasitics_file": self.parasitics_file,
            "resistance_temperature": self.resistance_temperature,
        }

    def device_only_kwargs(self, deck_name: str | None = None) -> dict[str, Any]:
        """The 12-field subset the parasitic-free device-only leg
        (:func:`klayout_tools.pex._extract_device_only_leg`, issue #3298)
        can serve: the parasitics-only options (``critical_nets``,
        ``distributed_rc``, ``mom_rlc_*``) are not passed, as ``run_extract``
        rejects them without parasitics.

        The three pin-promotion controls (issue #9556) are among the fields
        served: that leg is the testbench's DUT on another run, so it has to
        declare the same interface as the parasitic one -- an over-promoted
        device-only ``.SUBCKT`` would fail to bind exactly as the parasitic
        one did before the controls were forwarded. So is a coefficient file
        that supplies layers (issues #11236, #11529)."""
        from .decks.parasitics import device_deck_options

        return {
            "top": self.top,
            "pdk_variant": self.pdk_variant,
            "pdk_root": self.pdk_root,
            "deck_options": device_deck_options(self.deck_options),
            "declared_pins": self.declared_pins,
            "rename_declared_pins": self.rename_declared_pins,
            "tie_declared_pins": self.tie_declared_pins,
            "top_cell_pins_only": self.top_cell_pins_only,
            "def_pins": self.def_pins,
            "pin_source_cells": self.pin_source_cells,
            "label_layers": self.label_layers,
            "device_models": self.device_models,
            # Only when the file supplies layers: the deck, or `sub_metals`.
            "parasitics_file": layer_source_file(deck_name, self.parasitics_file),
        }


def pin_control_fields(options: PexExtractOptions) -> dict[str, Any]:
    """The echo of the three pin-promotion controls (issue #9556):
    ``top_cell_pins`` (``true``), ``def_pins`` and ``pin_source_cells`` (the
    effective name sets, sorted) -- one key per control **given**, so a run
    with none of them reports ``{}`` and its envelope is byte-identical to
    one produced before the flags existed.

    A graded run merges this into its ``extraction`` object (the top-level
    one and each ``tops[]`` entry's) and a dry run into its report; every
    top of a multi-top run is given the same options, so one echo describes
    them all.
    """
    fields: dict[str, Any] = {}
    if options.top_cell_pins_only:
        fields["top_cell_pins"] = True
    if options.def_pins is not None:
        fields["def_pins"] = sorted(options.def_pins)
    if options.pin_source_cells is not None:
        fields["pin_source_cells"] = sorted(options.pin_source_cells)
    return fields


#: The key a merged leg's report carries the curated leg's warnings about its
#: ``--critical-net*`` selection under (issue #11075): the strings ``klt pex``
#: copies into its own ``warnings``, which carry no other extraction warning.
CRITICAL_NET_WARNINGS = "critical_net_warnings"


def critical_net_warnings(extract_report: Mapping[str, Any]) -> list[str]:
    """The ``--critical-net*`` selector warnings of a merged leg's report
    (issue #11075), ``[]`` for every other report.

    They are the curated leg's own, so a selector that matches no net is
    reported in the ``klt pex`` envelope exactly as ``klt extract`` reports
    it, under the same flag."""
    return list(extract_report.get(CRITICAL_NET_WARNINGS) or ())


def carry_critical_net_selectors(
    report: dict[str, Any],
    parasitics: Mapping[str, Any],
    curated_warnings: Sequence[str],
) -> None:
    """Put the curated leg's ``--critical-net*`` selection on the merged
    report (issue #11075), or nothing at all when no selector was given.

    The curated ``lateral_coupling`` is ``None`` exactly when no selector was
    requested, so it is the switch. With one, the merged ``parasitics`` block
    keeps the curated ``critical_nets`` echo (the request, or the resolved
    names for the pattern/all forms) and ``lateral_coupling`` -- the two
    fields ``klt pex``'s ``extraction`` block reads back -- and the curated
    leg's warnings about the selection, a zero-match selector above all, are
    appended to ``warnings`` and stashed under ``CRITICAL_NET_WARNINGS`` for
    the envelope. Without one the block stays ``{"model": ...}`` as before."""
    if parasitics.get("lateral_coupling") is None:
        return
    report["parasitics"]["critical_nets"] = parasitics.get("critical_nets") or []
    report["parasitics"]["lateral_coupling"] = parasitics["lateral_coupling"]
    selected = [str(w) for w in curated_warnings if isinstance(w, SelectorWarning)]
    report["warnings"].extend(selected)
    report[CRITICAL_NET_WARNINGS] = selected


#: The all-defaults bundle (B008: a module-level singleton, so it can serve
#: as :func:`run_extract_leg`'s argument default). Every field is
#: ``None``/``False``, the exact options a caller passed before issue #7818
#: bundled them.
DEFAULT_EXTRACT_OPTIONS = PexExtractOptions()


def runset_from_args(
    engine: str,
    deck_file: str | None,
    deck_vars: Mapping[str, str] | None,
    device_params: DeviceParams | None,
    runset_timeout: float | None,
) -> PexRunset | None:
    """The :class:`PexRunset` for ``klt pex``'s ``--engine``/``--deck-file``/
    ``--deck-var``/``--device-param``/``--runset-timeout``, or ``None`` for
    the default engine.

    Spelling, validation and error text are ``klt extract``'s own
    (:mod:`klayout_tools.extract_runset_flags`), so the two verbs cannot drift.
    Raises :class:`ExtractError` for every usage problem -- an unknown engine,
    ``--deck-file`` missing under the runset engine (or given under another),
    a runset-only flag under the default engine, a reserved ``--deck-var``
    name; the CLI turns it into a usage-error envelope.
    """
    validate_engine(engine)
    require_deck_file(engine, deck_file)
    require_runset_engine_for_deck_vars(engine, deck_vars)
    if engine != RUNSET_ENGINE:
        if device_params or runset_timeout is not None:
            raise ExtractError(
                "--device-param/--runset-timeout are only used by engine "
                f"'{RUNSET_ENGINE}' (this run uses '{engine}')"
            )
        return None
    return PexRunset(
        deck_file=deck_file or "",
        deck_vars=parse_deck_vars(dict(deck_vars)) if deck_vars else None,
        device_params=device_params,
        runset_timeout=runset_timeout,
    )


def extract_options(runset: PexRunset | None) -> dict[str, Any]:
    """The ``run_extract`` keyword arguments selecting the runset engine --
    empty for the default route, so that call is exactly the one ``klt pex``
    made before the route existed."""
    if runset is None:
        return {}
    return {
        "engine": RUNSET_ENGINE,
        "deck_file": runset.deck_file,
        "deck_vars": runset.deck_vars,
        "device_params": runset.device_params,
        "runset_timeout": runset.runset_timeout,
    }


def has_parasitic_source(deck_name: str | None, parasitics_file: str | None) -> bool:
    """A runset leg with either input also runs the parasitic extraction."""
    return deck_name is not None or parasitics_file is not None


def refuse_unsupported(
    runset: PexRunset | None,
    *,
    device_only_leg: bool,
    tie_nets: Sequence[tuple[str, str]] | None,
    resistance_network: bool = False,
    digital_in_place: bool = False,
    merged: bool = False,
    unmapped: str | None = None,
) -> None:
    """Refuse, by name, the ``klt pex`` options only a parasitic-annotated
    extraction can serve and ``run_extract``'s own refusal table never sees --
    they are not ``run_extract`` parameters: ``--device-only-leg`` (the
    runset leg *is* already the parasitic-free one) and ``--tie-net`` (its
    rewrite is specified against the curated deck's floating-body report;
    since issue #11088 a runset leg reports ``body_bias.unbiased_nets`` of
    its own, but tying them is deliberately left out of scope), plus
    ``--resistance-network`` (issue #6899): both runset shapes re-emit
    lumped per-net networks, so a reduced terminal network the curated
    extraction wrote would be silently dropped. And
    ``--digital-in-place`` (issue #10244) on a **plain** leg: its boundary-path
    disclosure describes the parasitic network the extracted leg carries, and
    a plain leg has none. Silence would be worse than refusal: a caller who
    believes any of these is in force would read the report as if it were.

    ``merged`` says the run gave a curated deck or a coefficient file, so
    the leg attaches the selected parasitic network:
    that route carries ``--digital-in-place`` (issue #11089), and the
    declaration is then checked against the cards it actually wrote. The
    other three options are refused on both shapes.
    """
    # Issue #12071: ``--unmapped-net-resistance`` is the merged route's alone.
    refuse_unmapped_net_resistance(unmapped, merged=merged and runset is not None)
    if runset is None:
        return
    refused = [
        flag
        for flag, given in (
            ("--device-only-leg", device_only_leg),
            ("--tie-net", tie_nets),
            ("--resistance-network", resistance_network),
            ("--digital-in-place", digital_in_place and not merged),
        )
        if given
    ]
    if not refused:
        return
    raise PexError(
        f"engine '{RUNSET_ENGINE}' cannot honour {', '.join(refused)} -- "
        f"{'these flags are' if len(refused) > 1 else 'this flag is'} specific "
        "to the curated-deck engine's parasitic-annotated extraction. The "
        "runset engine extracts devices and connectivity only, with no "
        "parasitics; see docs/cli/pex.md, 'Runset engine'"
        + (
            ". --digital-in-place needs a parasitic network to disclose: the "
            "merged route (--deck <curated> or --parasitics-file) attaches one and "
            "accepts the declaration"
            if "--digital-in-place" in refused
            else ""
        )
    )


def extraction_fields(extract_report: Mapping[str, Any]) -> dict[str, Any]:
    """Forward a curated hierarchy census or report the runset leg's fields.

    Curated FinFET extraction reports direct and instantiated counts separately.
    A runset leg carries the following fields:

    - ``engine`` -- ``"klayout-runset"``.
    - ``parasitics_carried`` -- whether the merged writer attached any R/C
      cards. A plain runset leg always reports false. This field feeds the
      ``klt signoff`` parasitic-free refusal.
    - ``params_not_carried`` -- per device class, the measured parameters the
      ``X`` cards do **not** carry, so those devices simulate at the PDK
      subcircuit's own defaults. ``{}`` once every parameter is declared with
      ``--device-param``; copied from ``klt extract``'s own report.
    - ``device_counts`` -- per device class, what the runset recognised, so a
      reader can see a family is present (or absent) without the extract JSON.
      Counted over the **instantiated hierarchy** (``klt extract``'s
      ``instantiated_device_counts``): a hierarchical runset's top often holds
      no device itself, and ``klt extract``'s own ``device_counts`` -- the
      selected circuit alone -- would then read ``{}`` for a design full of
      them. Identical to it for a flat runset.
    - ``device_count`` -- overrides the envelope's echo of ``klt extract``'s
      selected-circuit ``device_count``: the total of ``device_counts``, so the
      two never disagree.
    - ``extra_circuits`` -- the circuits written besides the selected one
      (``[]`` for a flat runset). ``net_count`` still describes the selected
      circuit alone; a non-empty list is how a reader knows that.
    - ``net_correspondence`` -- present only on a merged leg (issue #6606):
      ``matched`` / ``unmatched_runset_nets`` / ``unmatched_curated_nets`` /
      ``disagreements`` (``split`` / ``merge``) / ``probe_count`` /
      ``deck`` / ``attached_card_count``. A net that cannot be matched is
      listed here, never silently dropped or silently merged; a connectivity
      disagreement between the two engines is reported, not compared.
    - ``lateral_coupling`` -- present only on a merged leg given a
      ``--critical-net*`` selector (issue #11075): ``klt extract``'s own
      ``"computed"`` / ``"unmodelled"`` capability signal for the lateral
      pass, which the curated leg runs on the selectors' *curated* net names.
    """
    if extract_report.get("engine") != RUNSET_ENGINE:
        census_keys = (
            "device_count_scope",
            "instantiated_device_counts",
            "instantiated_device_count",
        )
        return {
            key: extract_report[key] for key in census_keys if key in extract_report
        }
    uncarried = extract_report.get("params_not_carried") or {}
    counts = extract_report.get("instantiated_device_counts")
    if counts is None:  # an extract report predating the hierarchy-aware count
        counts = extract_report.get("device_counts") or {}
    fields: dict[str, Any] = {
        "engine": RUNSET_ENGINE,
        "params_not_carried": {
            name: list(uncarried[name]) for name in sorted(uncarried)
        },
        "device_counts": dict(counts),
        "device_count": sum(counts.values()),
        "extra_circuits": list(extract_report.get("extra_circuits") or []),
    }
    correspondence = extract_report.get("net_correspondence")
    if correspondence is None:
        fields["parasitics_carried"] = False
    else:
        fields["parasitics_carried"] = bool(correspondence.get("attached_card_count"))
        fields["net_correspondence"] = dict(correspondence)
        lateral_coupling = (extract_report.get("parasitics") or {}).get(
            "lateral_coupling"
        )
        if lateral_coupling is not None:
            fields["lateral_coupling"] = lateral_coupling
    return fields


def run_extract_leg(
    layout_path: str,
    deck_name: str | None,
    *,
    runset: PexRunset | None,
    output: str | None = None,
    options: PexExtractOptions = DEFAULT_EXTRACT_OPTIONS,
) -> dict[str, Any]:
    """``klt pex``'s extracted leg, in whichever of its three shapes this
    run's engine selection asks for (issues #6559/#6606):

    - ``runset is None`` -- the curated-deck engine, ``run_extract`` with
      the parasitics path on: the only shape before the runset route
      existed, and the exact call this module's callers made then.
    - ``runset is not None`` and no parasitic source -- the runset engine's
      device-only leg (``extract_options(runset)``).
    - A runset with a deck or coefficient file runs the merged route
      (issue #6606). The parasitic extraction applies the critical-net
      selectors and supplies the R/C network attached to the runset nodes.

    Raises :class:`ExtractError` (the caller wraps it into a ``PexError``)
    for every extraction-side failure and usage refusal.
    """
    if runset is not None and has_parasitic_source(deck_name, options.parasitics_file):
        from .pex_merged_leg import merged_runset_extract

        return merged_runset_extract(
            layout_path=layout_path,
            output=output,
            runset=runset,
            deck_name=deck_name,
            options=options,
        )
    return run_extract(
        layout_path,
        deck_name,
        output=output,
        # Issue #6559: the runset engine has no parasitics; every other
        # option passes through and is refused by name by `run_extract`.
        parasitics=runset is None,
        **options.run_extract_kwargs(),
        **extract_options(runset),
    )
