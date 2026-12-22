"""Curated device-model binding table for `klt extract --pdk ...`.

User-facing behaviour (per-family binding table, card shapes, geometry
styles, scope limits) is documented in ``docs/cli/extract.md`` -> "SPICE model
binding"; LVS-side ingestion is in ``docs/cli/lvs.md`` -> "Per-deck coverage".

Without ``--pdk``, `klt extract` writes bare ``M`` cards named after the
deck's device-class labels (``nfet``/``pfet``), which no real PDK defines.
With ``--pdk``, this module rewrites each recognised device onto the resolved
PDK's real ``.subckt`` as an ``X`` card.

Public entry points:

- :func:`resolve_mos_model_table` / :func:`resolve_mos_model_table_for_deck`:
  the curated ``(deck_name, pdk_variant_family) -> {"nfet": ..., "pfet": ...}``
  MOS lookup.
- :func:`resolve_device_bindings`: the writing-direction bindings for every
  MOS/resistor/capacitor/bipolar/diode class a deck declares. The diode
  family's curated tables and both of its binding builders live in
  :mod:`klayout_tools.pdk_diode_models` (issue #5491); this module only calls
  them.
- :func:`build_device_binding_map`: the ingestion-direction map used by
  `klt lvs`'s ``reference.form: "subckt-call"`` converter.
- :func:`create_model_binding_delegate`: thin public wrapper over
  :mod:`klayout_tools.pdk_spice_writer`, whose
  ``kdb.NetlistSpiceWriterDelegate`` subclass emits the ``X`` cards (issue
  #8231 -- the delegate plumbing no longer lives in this table module).
- :func:`equivalent_rectangle_um`: recovers ``L``/``W`` from plate area and
  perimeter for capacitors, and the junction ``l``/``w`` of a geometry-
  parameterized diode subcircuit from its measured area and perimeter.

Invariants that live only here:

- The writing direction never guesses: a device class with no curated entry
  is written as its bare primitive card (gf180mcu's bipolar and
  ``ppolyf_u_3k_6p0``, sky130's ``res_generic_m*`` and sg13g2's ``res_metal*``
  are verified carve-outs -- no real subcircuit exists to bind). The ingestion
  direction may fall back to an assumed-identity subcircuit name, because a
  wrong guess there only fails a conversion rather than shipping a netlist
  that binds a missing subcircuit.
- Subcircuit names and parameter spellings were read off real fetched PDK
  installs, not guessed. Parameter names differ per family
  (``l``/``w`` vs gf180mcu's ``r_length``/``r_width``/``c_length``/
  ``c_width``), so each binding carries its own; geometry literal style is
  per family (:data:`_GEOMETRY_STYLE_BY_FAMILY`).
- MOS ``X`` cards emit only ``L``/``W`` plus ``AS``/``AD``/``PS``/``PD``;
  ``nf``/``mult``/``par`` are left at the subcircuit default because the
  extractor models one flat device per gate.
- sky130 bipolar is a geometry-named family: the writer picks the variant
  whose nominal emitter area is nearest the measured ``AE``; the collector
  is the substrate, so no separate substrate pin is emitted.
- The table stays a single small module so a future ``klt pdk device``
  resolver can replace it without touching the delegate plumbing, which
  lives in :mod:`klayout_tools.pdk_spice_writer` and
  :mod:`klayout_tools.pdk_spice_cards` (issue #8231).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, TypeVar

from .pdk_diode_models import (
    DIODE_MODEL_TABLE,
    diode_lookup_bindings,
    diode_write_bindings,
)
from .pdk_families import pdk_variant_family
from .pdk_model_aliases import MOS_SUBCKT_ALIASES, capacitor_lookup_bindings

if TYPE_CHECKING:
    import klayout.db as kdb

#: Decimal places L/W (in micrometres) are rounded to before formatting onto
#: an emitted `X` card -- mirrors `extract.py`'s `_PARAM_PRECISION_UM` (same
#: value, kept as a separate constant to avoid a cross-module import cycle:
#: `extract.py` imports this module, not the reverse).
_PARAM_PRECISION_UM = 6

#: (deck_name, pdk_variant_family) -> {"nfet": <subckt-name>, "pfet": <subckt-name>}
#: See the module docstring for how each entry's subcircuit name and
#: parameter convention were verified against a real fetched PDK install.
_MOS_MODEL_TABLE: dict[tuple[str, str], dict[str, str]] = {
    ("sky130", "sky130"): {
        "nfet": "sky130_fd_pr__nfet_01v8",
        "pfet": "sky130_fd_pr__pfet_01v8",
    },
    ("gf180mcu", "gf180mcu"): {
        "nfet": "nfet_03v3",
        "pfet": "pfet_03v3",
    },
    # sg13g2's thin-oxide ("-LV") core devices (issue #1231). Confirmed
    # against a real fetched IHP-Open-PDK v0.3.0 install
    # (`scripts/fetch-ihp-sg13g2.sh`): `.subckt sg13_lv_nmos d g s b` /
    # `.subckt sg13_lv_pmos d g s b` in
    # `ihp-sg13g2/libs.tech/ngspice/models/sg13g2_moslv_mod.lib`, each taking
    # `w`/`l` plus `as`/`ad`/`ps`/`pd` (all defaulting to 0) -- the same
    # `d g s b <model> W=... L=...` call shape, and the same
    # area/perimeter-parameter set, as gf180mcu's pair above. The PDK's own
    # LVS deck extracts the matching layout devices under exactly these
    # names (`mos_extraction.lvs`'s `extract_devices(mos4('sg13_lv_nmos'),
    # ...)`), which is what `decks/sg13g2.py`'s
    # `nfet_provenance`/`pfet_provenance` cite.
    ("sg13g2", "sg13g2"): {
        "nfet": "sg13_lv_nmos",
        "pfet": "sg13_lv_pmos",
    },
    # sg13cmos5l's thin-oxide ("-LV") core devices (issue #1400). cmos5l's
    # own `libs.tech/ngspice/models/sg13g2_moslv_mod.lib` is a literal
    # symlink into a sibling `ihp-sg13g2` checkout (see
    # `decks/sg13cmos5l.py`'s module docstring for the full symlink-chain
    # provenance) -- independently fetched at the exact commit
    # `ihp-sg13cmos5l/.github/ihp-sg13g2.ref` pins
    # (`d2cc0355f26235c777dfcc6867b390fa1e78083f`) and confirmed to declare
    # `.subckt sg13_lv_nmos d g s b` / `.subckt sg13_lv_pmos d g s b`,
    # byte-identical names/terminal order/parameter set to sg13g2's own pair
    # above. cmos5l's own `mos_extraction.lvs` (also a resolved symlink to
    # the same sibling) extracts the matching layout devices under exactly
    # these names, which is what `decks/sg13cmos5l.py`'s
    # `nfet_provenance`/`pfet_provenance` cite.
    ("sg13cmos5l", "sg13cmos5l"): {
        "nfet": "sg13_lv_nmos",
        "pfet": "sg13_lv_pmos",
    },
}

#: (deck_name, pdk_variant_family) -> {"nfet": (min_width_um, fallback_subckt)}
#: (issue #4575). The scalable `sky130_fd_pr__nfet_01v8` is a binned model
#: whose narrowest W bin starts at `wmin = 4.2e-07` (0.42 um) in
#: `libs.ref/sky130_fd_pr/spice/sky130_fd_pr__nfet_01v8__tt.pm3.spice`
#: (verified against a fetched sky130A install); ngspice rejects any `W`
#: below it at parse time. The same file also declares the fixed-geometry
#: `sky130_fd_pr__special_nfet_01v8` (same `d g s b` ports and `l`/`w`/`as`/
#: `ad`/`ps`/`pd` params, single bin `wmin = 3.59e-07`, `wmax = 3.61e-07`),
#: so an nFET narrower than the threshold is bound to it instead. Only
#: sky130's nfet is curated: its pfet has no analogous gap in the same file.
_MOS_NARROW_FALLBACK_TABLE: dict[tuple[str, str], dict[str, tuple[float, str]]] = {
    ("sky130", "sky130"): {
        "nfet": (0.42, "sky130_fd_pr__special_nfet_01v8"),
    },
}

#: The KLayout device-property key `extract.py` sets (`kdb.Device.set_property`)
#: on a MOS device it extracted from inside a
#: `~klayout_tools.decks.ExtractionDeck.mos_flavours` marker (issue #1111),
#: keyed by that entry's own `MOSFlavour.flavour` string (e.g. `"06v0"`).
#: `create_model_binding_delegate`'s writer reads it back via
#: `kdb.Device.property` to select the matching `_MOS_MODEL_FLAVOURS` entry
#: below instead of the device class's base subcircuit -- the *only* consumer
#: of this property. It is deliberately not a new `devices[].class` label (see
#: `MOSFlavour`'s own docstring for why): every flavoured transistor still
#: extracts under the deck's ordinary `nfet_class`/`pfet_class`, so this
#: property is invisible to `device_counts`, `klt lvs` device-class matching,
#: and the unbound `M`-card writer (which never reads device properties).
MOS_FLAVOUR_PROPERTY = "mos_flavour"

#: (deck_name, pdk_variant_family) -> {flavour -> {"nfet": <subckt-name>,
#: "pfet": <subckt-name>}}. The additive, per-flavour sibling of
#: `_MOS_MODEL_TABLE` above (issue #1111, option 2 of #552): `flavour` is the
#: same string an `ExtractionDeck.mos_flavours[].flavour` entry declares
#: (e.g. gf180mcu's `"06v0"`, `decks/gf180mcu.py`'s `Dualgate`-scoped entry).
#: `resolve_device_bindings` folds this into each MOS `DeviceBinding`'s
#: `flavour_subckts` map; `known_mos_subckt_names`/`build_subckt_to_class_map`
#: fold it into the *base* `"nfet"`/`"pfet"` role instead (deliberately -- see
#: those functions' own docstrings) so a flavour subcircuit name resolves back
#: to the same structural device class its base sibling does.
#:
#: `nfet_06v0`/`pfet_06v0` confirmed in the same real fetched gf180mcuA
#: install the module docstring's MOS section cites for `nfet_03v3`
#: (`~/.volare/gf180mcuA/libs.tech/ngspice/sm141064.ngspice`'s `.subckt
#: nfet_06v0 d g s b w=... l=... + as=0 ad=0 ps=0 pd=0 ...`, same `d g s b`
#: terminal order and `as`/`ad`/`ps`/`pd` call-site parameters as the 3.3V
#: pair) and a real in-the-wild instantiation
#: (`~/.volare/gf180mcuA/libs.ref/gf180mcu_fd_io/spice/gf180mcu_fd_io.spice`'s
#: `X5 n56 IE VSS VSS nfet_06v0 m=1.0 w=1.5e-6 l=700e-9 ...`, already cited by
#: the module docstring's MOS section). `pfet_06v0` follows the identical
#: no-prefix, `d g s b`-terminal, raw-metre-`w`/`l` convention (not
#: independently re-verified in a second in-the-wild instantiation, but from
#: the same `.subckt`-table source as `nfet_06v0`).
#:
#: sg13g2's thick-oxide ("-HV") pair (issue #1231) is confirmed in the same
#: real fetched IHP-Open-PDK v0.3.0 install as its thin-oxide siblings above:
#: `.subckt sg13_hv_nmos d g s b` / `.subckt sg13_hv_pmos d g s b` in
#: `ihp-sg13g2/libs.tech/ngspice/models/sg13g2_moshv_mod.lib` (same terminal
#: order and `w`/`l`/`as`/`ad`/`ps`/`pd` parameter set as the `_lv_` pair),
#: extracted under exactly those names by the PDK's own
#: `mos_extraction.lvs` (`extract_devices(mos4('sg13_hv_nmos'), ...)` keyed
#: off `general_derivations.lvs`'s `ngate_hv_base = ngate.and(thickgateox_drw)`)
#: -- the derivation `decks/sg13g2.py`'s `mos_flavours` entry transcribes.
#:
#: sky130's 5V-gate/10.5V-drain thick-oxide pair (issue #1369) is confirmed in
#: the same real fetched sky130A install (ciel,
#: `f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7`) the module docstring's `01v8`
#: entry above cites --
#: `libs.tech/combined/continuous/models_fet/sky130_fd_pr__nfet_g5v0d10v5.spice:29`
#: (`.subckt  sky130_fd_pr__nfet_g5v0d10v5  d g s b  mult=1`) and
#: `.../sky130_fd_pr__pfet_g5v0d10v5.spice:30` (the `pfet` analogue), each
#: followed by the identical
#: `.param  l = 1 w = 1 nf = 1 ad = 0 as = 0 pd = 0 ps = 0 ...` line the
#: `01v8` pair carries at `.../sky130_fd_pr__nfet_01v8.spice:34`, i.e. the
#: same `d g s b` terminal order
#: and `l`/`w`/`as`/`ad`/`ps`/`pd` call-site convention
#: :func:`create_model_binding_delegate` already writes for the default pair.
#: Extracted under exactly those names by the PDK's own
#: `libs.tech/klayout/lvs/sky130.lvs:2085`
#: (`extract_devices(mos4("sky130_fd_pr__nfet_g5v0d10v5"), { "SD" => nsd,
#: "G" => ngate_5p0v_hv, ... })`; the PMOS analogue at `:2059`, on
#: `pgate_5p0v_hv`), whose gate regions are keyed off `hvi` at `:941`
#: (`hvi         = polygons(75 , 20 )`) via `:1213`
#: (`ngate_high_voltage = ngate.and(hvi)...`, feeding `ngate_5p0v_hv` at
#: `:1229`) and `:1190`/`:1202` for the PMOS side -- the derivation
#: `decks/sky130.py`'s `mos_flavours` entry transcribes (as the same
#: any-overlap-counts approximation every other `mos_flavours` entry in this
#: table uses, see `MOSFlavour`'s own docstring in `decks/__init__.py`). The
#: `hvi` layer/datatype pair itself is cross-checked against two further
#: independent sources in the same install: the KLayout layer-properties
#: file `libs.tech/klayout/tech/sky130A.lyp:3127`
#: (`<name>hvi.drawing - 75/20</name>`) and the magic technology file
#: `libs.tech/magic/sky130A.tech:3975` (`calma HVI 75 20`).
_MOS_MODEL_FLAVOURS: dict[tuple[str, str], dict[str, dict[str, str]]] = {
    ("gf180mcu", "gf180mcu"): {
        "06v0": {"nfet": "nfet_06v0", "pfet": "pfet_06v0"},
        # Native-Vt NMOS (#8334, `mos4('nfet_06v0_nvt')`); no native PMOS.
        "06v0_nvt": {"nfet": "nfet_06v0_nvt"},
        # Drain-extended LDMOS (issue #4570); the PDK's own `mos_extraction.lvs`
        # extracts them as `mos4('nfet_10v0_asym')` / `mos4('pfet_10v0_asym')`.
        # One class per row (issue #9394): `mos_flavour_for_subckt` keeps the
        # first flavour holding a name, and each row's deck flavour is
        # `nfet_only`/`pfet_only`, so nothing ever bound a crossed entry.
        "10v0_asym_n": {"nfet": "nfet_10v0_asym"},
        "10v0_asym_p": {"pfet": "pfet_10v0_asym"},
    },
    ("sg13g2", "sg13g2"): {
        "hv": {
            "nfet": "sg13_hv_nmos",
            "pfet": "sg13_hv_pmos",
        },
    },
    # sg13cmos5l's thick-oxide ("-HV") pair (issue #1416, the sg13cmos5l
    # sibling of sg13g2's own #1231 entry above). cmos5l's own
    # `libs.tech/ngspice/models/sg13g2_moshv_mod.lib` is a literal symlink
    # into a sibling `ihp-sg13g2` checkout (see `decks/sg13cmos5l.py`'s
    # module docstring for the full symlink-chain provenance) --
    # independently fetched at the exact commit
    # `ihp-sg13cmos5l/.github/ihp-sg13g2.ref` pins
    # (`d2cc0355f26235c777dfcc6867b390fa1e78083f`) and confirmed to declare
    # `.subckt sg13_hv_nmos d g s b` / `.subckt sg13_hv_pmos d g s b`,
    # byte-identical names/terminal order/parameter set to sg13g2's own HV
    # pair above -- not assumed identical by analogy (per
    # `docs/guides/pdk-family-port-checklist.md` step 2). cmos5l's own
    # `mos_extraction.lvs` (also a resolved symlink to the same sibling)
    # extracts the matching layout devices under exactly these names, which
    # is what `decks/sg13cmos5l.py`'s `mos_flavours[0].nfet_provenance`/
    # `.pfet_provenance` cite.
    ("sg13cmos5l", "sg13cmos5l"): {
        "hv": {
            "nfet": "sg13_hv_nmos",
            "pfet": "sg13_hv_pmos",
        },
    },
    ("sky130", "sky130"): {
        # nvt: no "pfet" (no native PMOS; #3599). hvt: PMOS only, read-side (#8306).
        "nvt": {"nfet": "sky130_fd_pr__nfet_05v0_nvt"},
        "hvi": {
            "nfet": "sky130_fd_pr__nfet_g5v0d10v5",
            "pfet": "sky130_fd_pr__pfet_g5v0d10v5",
        },
        "lvt": {p: f"sky130_fd_pr__{p}_01v8_lvt" for p in ("nfet", "pfet")},
        "hvt": {"pfet": "sky130_fd_pr__pfet_01v8_hvt"},
    },
}

#: Geometry-literal style: write an explicit SPICE unit suffix (``L=0.5U``,
#: ``AS=0.84P``), i.e. an absolute SI value that does not depend on the
#: caller's ``.option scale``.
GEOMETRY_STYLE_UNIT_SUFFIX = "unit_suffix"

#: Geometry-literal style: write a bare, suffix-free number already expressed
#: in micrometres (``L=0.5``) or square micrometres (``AS=0.84``), which the
#: deck's own ambient ``.option scale=1.0u`` converts to SI.
GEOMETRY_STYLE_BARE_UM = "bare_um"

#: PDK family -> the geometry-literal style :func:`create_model_binding_delegate`
#: writes ``L``/``W``/``AS``/``AD``/``PS``/``PD`` in for that family's bound
#: ``X`` cards (issue #1396). Families absent here keep
#: :data:`GEOMETRY_STYLE_UNIT_SUFFIX`, the module's original behaviour.
#:
#: This table exists because the module's original premise -- "an explicit SI
#: unit suffix is parsed identically regardless of any ``.option scale``, so
#: it is correct under every PDK without special-casing" -- is **false** for a
#: vendor deck that sets ``.option scale`` itself. ngspice's ``scale`` option
#: multiplies a MOS card's ``l``/``w``/``ps``/``pd`` by ``scale`` and its
#: ``as``/``ad`` by ``scale^2`` *after* parsing the literal, so under a
#: ``scale=1.0u`` deck a unit-suffixed ``W=2U`` becomes ``2e-12`` m, not
#: ``2e-6`` m.
#:
#: - ``sky130`` -> :data:`GEOMETRY_STYLE_BARE_UM`. Verified against a real
#:   fetched sky130A install (open_pdks): ``libs.tech/combined/corners/all.spice``
#:   line 29 is ``.option scale=1.0u``, and the vendor's own comment there
#:   states the convention outright -- *"The scale option forces all netlists
#:   to provide distance units in microns (e.g., 1 micron width is W=1, not
#:   W=1u)."* Every sky130 primitive subcircuit forwards its call-site
#:   geometry straight onto an internal scaled card (e.g.
#:   ``.subckt sky130_fd_pr__nfet_01v8 d g s b`` -> ``msky130_fd_pr__nfet_01v8
#:   ... l={l} w={w} ...``), so a unit-suffixed literal is off by ``1e6``
#:   there: reproduced with ngspice 46, where ``L=0.5U W=2U AS=0.84P AD=0.84P
#:   PS=4.84U PD=4.84U`` misses every model bin (``could not find a valid
#:   modelname``, with the model's internally defaulted ``nrd``/``nrs``
#:   reported as ``7e+04``) while the identical geometry as ``L=0.5 W=2
#:   AS=0.84 AD=0.84 PS=4.84 PD=4.84`` solves to a sane operating point. The
#:   same 1e6 error hits this family's resistor and capacitor bindings, whose
#:   subcircuits are geometry-parameterized under the same ambient scale
#:   (``sky130_fd_pr__res_xhigh_po l=5U w=2U`` fails the deck's own parse-tree
#:   check; ``sky130_fd_pr__cap_mim_m3_1 w=10U l=10U`` silently models a
#:   ~4600x-too-small capacitor), which is why the style is keyed by family
#:   rather than by device kind.
#: - ``gf180mcu`` -> :data:`GEOMETRY_STYLE_UNIT_SUFFIX` (unchanged). Its model
#:   library sets no ``.option scale`` at all (verified: no ``.option`` line in
#:   ``libs.tech/ngspice/sm141064.ngspice``) and its subcircuits declare
#:   raw-metre defaults (``.subckt nfet_03v3 d g s b w=1e-5 l=2.8e-7 ...``), so
#:   the absolute, suffix-carrying literal is the correct form for this family
#:   and switching it to bare micrometres would break it by the same 1e6.
#: - ``sg13g2`` -> absent, so unchanged at the unit-suffix default. Confirmed
#:   correct (not merely left unverified) as of issue #1457: no ``.option
#:   scale`` line anywhere under a real fetched IHP-Open-PDK v0.3.0 install's
#:   ``libs.tech/ngspice/``, and every subcircuit this module binds --
#:   ``sg13_lv_nmos``/``sg13_lv_pmos`` (``.subckt sg13_lv_nmos d g s b w=0.35u
#:   l=0.34u ...``) and ``rsil``/``rppd``/``rhigh`` (``.subckt rsil 1 2 bn``,
#:   ``.param w=0.5e-6 l=0.5e-6 ...``) -- declares raw-metre defaults, the same
#:   convention gf180mcu uses.
_GEOMETRY_STYLE_BY_FAMILY: dict[str, str] = {
    "sky130": GEOMETRY_STYLE_BARE_UM,
    "gf180mcu": GEOMETRY_STYLE_UNIT_SUFFIX,
}


def geometry_style_for_family(family: str) -> str:
    """The geometry-literal style bound ``X`` cards use for PDK ``family``
    (issue #1396) -- :data:`GEOMETRY_STYLE_UNIT_SUFFIX` for any family with no
    curated entry in :data:`_GEOMETRY_STYLE_BY_FAMILY`, i.e. this module's
    original behaviour."""
    return _GEOMETRY_STYLE_BY_FAMILY.get(family, GEOMETRY_STYLE_UNIT_SUFFIX)


class ModelBindingError(Exception):
    """Raised when a resolved PDK variant has no curated MOS device-model
    table entry for the extraction deck in use.

    Covers both an unrecognised PDK family (a variant name not matching any
    known family prefix) and a recognised family with no curated entry for
    the requesting deck (e.g. running the ``sky130`` deck against a resolved
    ``gf180mcuA`` install) -- both are a deck/PDK mismatch the caller should
    see as a named, actionable error, never a silent fallback to the bare
    ``M``-card form (see ``docs/cli/extract.md``).
    """


def resolve_mos_model_table(deck_name: str, pdk_variant: str) -> dict[str, str]:
    """Resolve the curated ``{"nfet": ..., "pfet": ...}`` subcircuit-name
    table for ``deck_name`` against ``pdk_variant``'s PDK family.

    Raises :class:`ModelBindingError` (which ``extract.py`` turns into an
    :class:`~klayout_tools.extract.ExtractError`) when ``pdk_variant``'s
    family is unrecognised, or is recognised but has no curated entry for
    ``deck_name`` -- never returns a partial/guessed table.
    """
    family = pdk_variant_family(pdk_variant)
    table = _MOS_MODEL_TABLE.get((deck_name, family))
    if table is None:
        available = ", ".join(
            f"deck '{d}' + PDK family '{f}'" for d, f in sorted(_MOS_MODEL_TABLE)
        )
        raise ModelBindingError(
            f"no curated PDK device-model binding for deck '{deck_name}' + "
            f"PDK variant '{pdk_variant}' (resolved family '{family}'); "
            f"available bindings: {available}"
        )
    return table


def resolve_mos_model_table_for_deck(deck_name: str) -> dict[str, str]:
    """Resolve the curated ``{"nfet": ..., "pfet": ...}`` subcircuit-name
    table for ``deck_name`` when only the deck name is known (no resolved
    ``--pdk`` variant), as in a ``klt lvs`` request that names a curated deck
    but resolves no PDK install.

    The curated table's deck names coincide with its PDK-family keys
    (``sky130``/``gf180mcu`` are both), so this is
    :func:`resolve_mos_model_table` with the deck name standing in for the
    variant -- it raises the same :class:`ModelBindingError` for an unknown
    deck rather than returning a partial/guessed table.
    """
    return resolve_mos_model_table(deck_name, deck_name)


def build_subckt_to_class_map(deck_name: str) -> dict[str, str]:
    """Map reference subcircuit names to the deck's base MOS device classes.

    For example, ``nfet_05v0`` and ``nfet_06v0`` both map to ``nfet`` in
    gf180mcu. This matches the layout classes used for structural comparison.
    Flavour-sensitive comparisons use :func:`mos_flavour_for_subckt` as well.

    Raises :class:`ModelBindingError` for an unknown deck.
    """
    result = {
        subckt: device_class
        for device_class, subckt in resolve_mos_model_table_for_deck(deck_name).items()
    }
    for flavour_table in _MOS_MODEL_FLAVOURS.get((deck_name, deck_name), {}).values():
        for device_class, subckt in flavour_table.items():
            result.setdefault(subckt, device_class)
    for alias, canonical in MOS_SUBCKT_ALIASES.items():
        if canonical in result:
            result[alias] = result[canonical]
    return result


def mos_flavour_for_subckt(subckt_name: str) -> str | None:
    """The ``_MOS_MODEL_FLAVOURS`` flavour key (e.g. ``"nvt"``, ``"hvi"``,
    ``"06v0"``) a MOS subcircuit name belongs to, or ``None`` for a
    default-flavour model or an unknown name (issue #3650).

    The inverse of the flavour tables :func:`build_subckt_to_class_map`
    deliberately collapses: it is what ``options.compare_mos_flavour`` uses to
    tell a reference ``X`` call of a flavoured model apart from a default one.
    A name shared by several decks (``sg13_hv_nmos`` in sg13g2 and
    sg13cmos5l) resolves to the same key in each.

    Within a deck a name must belong to one flavour only: the first table
    holding it wins (issue #9394).
    """
    subckt_name = MOS_SUBCKT_ALIASES.get(subckt_name, subckt_name)
    for flavours in _MOS_MODEL_FLAVOURS.values():
        for flavour, table in flavours.items():
            if subckt_name in table.values():
                return flavour
    return None


def flavoured_mos_class_name(device_class: str, flavour: str) -> str:
    """The device-class name a flavoured MOS device is compared under when
    ``options.compare_mos_flavour`` is on (issue #3650), e.g. ``nfet`` +
    ``nvt`` -> ``nfet__nvt``. Both the reference conversion and the layout-side
    split derive the name here, so the two sides cannot disagree."""
    return f"{device_class}__{flavour}"


def known_mos_subckt_names() -> dict[str, tuple[str, str]]:
    """Every curated MOS device subcircuit name across *all* decks, mapped to
    the ``(deck_name, device_class)`` it resolves to (e.g.
    ``"nfet_03v3" -> ("gf180mcu", "nfet")``).

    Used for *detection* without a caller-supplied deck: a ``klt lvs``
    reference netlist that instantiates one of these names via an ``X``
    subcircuit call is in the simulation (subckt-call) form, not the
    schematic-equivalent plain-element form ``klt lvs`` requires (issue #280).
    Subcircuit names are unique across the curated decks, so the mapping is
    unambiguous.

    Includes every ``_MOS_MODEL_FLAVOURS`` entry (issue #1111, e.g.
    gf180mcu's ``nfet_06v0``/``pfet_06v0``), resolved to the same
    ``(deck_name, "nfet"|"pfet")`` base device class its default-flavour
    sibling is -- see :func:`build_subckt_to_class_map`'s docstring for why.
    """
    result: dict[str, tuple[str, str]] = {}
    for (deck_name, _family), table in _MOS_MODEL_TABLE.items():
        for device_class, subckt in table.items():
            result[subckt] = (deck_name, device_class)
    for (deck_name, _family), flavours in _MOS_MODEL_FLAVOURS.items():
        for flavour_table in flavours.values():
            for device_class, subckt in flavour_table.items():
                result.setdefault(subckt, (deck_name, device_class))
    for alias, canonical in MOS_SUBCKT_ALIASES.items():
        result[alias] = result[canonical]
    return result


@dataclass(frozen=True)
class DeviceLookup:
    """One entry of the netlist-*ingestion*-direction reverse lookup table
    (issue #1130): the sibling of :class:`DeviceBinding` for turning a
    subcircuit-call ``X`` card *back* into a plain-element card
    (:mod:`klayout_tools.netlist_normalize`'s job), built entirely from this
    module's static curated subcircuit-name tables -- unlike
    :func:`resolve_device_bindings`, this direction never needs a live
    ``ExtractionDeck`` object (a deck's own ``resistors``/``capacitors``/
    ``bipolars`` lists), only the fixed ``<device-class> -> <subckt-name>``
    tables that are already deck-name-keyed.

    ``kind`` mirrors :attr:`DeviceBinding.kind`
    (``"mos"``/``"resistor"``/``"capacitor"``/``"bipolar"``/``"diode"``).
    ``device_class`` is the plain-element card's model-field label (``nfet``,
    ``res_generic_po``, ...). ``length_param``/``width_param`` are the *real*
    subcircuit's own call-site parameter spellings (``l``/``w`` for sky130,
    ``r_length``/``r_width`` or ``c_length``/``c_width`` for gf180mcu) --
    ``None`` for a kind with no geometry call-site parameter (bipolar's
    fixed-geometry cells, see :func:`known_device_subckt_names`'s docstring).

    ``emitter_area_um2`` (issue #2335) is the *bipolar* counterpart of those
    call-site parameters: a fixed-geometry cell states no geometry at its
    call site, but its curated name encodes one, and
    :data:`_BIPOLAR_MODEL_TABLE` already records the nominal emitter area
    (in um^2) that name denotes -- the same number
    :func:`_select_bipolar_variant` uses in the *forward* direction to pick
    which variant to call. Carrying it here lets the ingestion direction
    state ``AE``/``PE`` on the converted ``Q`` card instead of emitting a
    geometry-free card that can never match a layout-extracted one under
    ``DeviceClassBJT3Transistor``'s default full-parameter compare. ``None``
    for every non-bipolar kind and for a bipolar that states none (a
    ``device_map`` entry omitting ``emitter_area_um2``, issue #8242; the entry's
    ``emitter_perimeter_um`` states a ``PE`` for a non-square emitter).

    ``fixed_length_um``/``fixed_width_um`` (issue #2459) are the
    resistor/capacitor counterpart of ``emitter_area_um2`` for a *partially*
    fixed-geometry wrapper: a subcircuit whose name bakes in one dimension
    (typically width) while the other (typically length) is still a genuine
    call-site parameter -- sky130's ``sky130_fd_pr__res_high_po_2p85``
    (``w=2.85`` fixed by the wrapper, ``l`` still passed through from the
    call, confirmed against a real fetched sky130A install:
    ``libs.tech/combined/rescap/sky130_fd_pr__model__res.model.spice``'s
    ``.subckt sky130_fd_pr__res_high_po_2p85 r0 r1 sub mult=1 l=1`` / ``x0 r0
    r1 sub sky130_fd_pr__res_high_po l=l w=2.85 mult=mult``) is the verified
    case; the symmetric fixed-length shape is supported for the same
    reason even though no curated table below currently needs it. When set,
    :mod:`klayout_tools.netlist_normalize` uses the fixed value only for the
    dimension the call omits -- a call-site value always wins, as a real
    override's does over a subcircuit default.
    ``None`` (the default) for a binding with no fixed dimension: both
    ``length_param`` and ``width_param`` then come from the call site.
    """

    kind: str
    device_class: str
    length_param: str | None = None
    width_param: str | None = None
    emitter_area_um2: float | None = None
    fixed_length_um: float | None = None
    fixed_width_um: float | None = None
    emitter_perimeter_um: float | None = None


_BindingValue = TypeVar("_BindingValue")


def _setdefault_bindings(
    target: dict[str, _BindingValue],
    bindings: Mapping[str, _BindingValue],
) -> None:
    """:meth:`dict.setdefault` every ``bindings`` entry into ``target``.

    The whole-mapping form of the precedence rule both ingestion entry points
    (:func:`known_device_subckt_names`, :func:`build_device_binding_map`)
    follow: an entry ``target`` already holds always wins, so an earlier
    curated binding is never overwritten by a later -- or derived -- one.
    """
    for subckt, value in bindings.items():
        target.setdefault(subckt, value)


def _tagged_bindings(
    deck_name: str, bindings: Mapping[str, DeviceLookup]
) -> dict[str, tuple[str, DeviceLookup]]:
    """``bindings`` with every value paired with the deck it came from -- the
    ``(deck_name, DeviceLookup)`` value shape
    :func:`known_device_subckt_names` returns, built from the deck-scoped
    ``<subckt-name> -> DeviceLookup`` maps the per-family helpers produce."""
    return {subckt: (deck_name, lookup) for subckt, lookup in bindings.items()}


def _fixed_width_resistor_bindings(
    deck_name: str, family: str
) -> dict[str, DeviceLookup]:
    """``<subckt-name> -> DeviceLookup`` for every fixed-width resistor wrapper
    :data:`_RESISTOR_FIXED_WIDTH_TABLE` curates for one ``(deck_name, family)``
    pair (issue #2459); empty for a pair the table does not cover.

    Such a wrapper encodes its width in the cell name and takes only a length
    at the call site, so each lookup keeps the family's normal length/width
    parameter names *and* pins ``fixed_width_um`` -- no caller re-derives that
    width from the subcircuit name. Extracted so this two-level
    class-then-variant walk exists once, shared by the whole-table
    (:func:`known_device_subckt_names`) and single-deck
    (:func:`build_device_binding_map`) ingestion entry points.
    """
    length_param, width_param = _RESISTOR_PARAM_STYLE.get(family, ("l", "w"))
    return {
        subckt: DeviceLookup(
            "resistor",
            device_class,
            length_param,
            width_param,
            fixed_width_um=fixed_width_um,
        )
        for device_class, variants in _RESISTOR_FIXED_WIDTH_TABLE.get(
            (deck_name, family), {}
        ).items()
        for fixed_width_um, subckt in variants
    }


def _bipolar_bindings(deck_name: str, family: str) -> dict[str, DeviceLookup]:
    """``<subckt-name> -> DeviceLookup`` for every fixed-geometry bipolar
    :data:`_BIPOLAR_MODEL_TABLE` curates for one ``(deck_name, family)`` pair;
    empty for a pair the table does not cover.

    The same class-then-variant walk as :func:`_fixed_width_resistor_bindings`,
    keyed by nominal emitter area rather than width, and carrying no
    length/width parameter at all -- such a cell takes none, which is why it is
    resolved purely by name (see :func:`known_device_subckt_names`).
    """
    return {
        subckt: DeviceLookup("bipolar", device_class, emitter_area_um2=nominal_ae)
        for device_class, variants in _BIPOLAR_MODEL_TABLE.get(
            (deck_name, family), {}
        ).items()
        for nominal_ae, subckt in variants
    }


def known_device_subckt_names() -> dict[str, tuple[str, DeviceLookup]]:
    """Every curated device subcircuit name across *all* decks and *all*
    device families (MOS, resistor, capacitor, bipolar), mapped to the
    ``(deck_name, DeviceLookup)`` it resolves to (issue #1130's
    device-family extension of :func:`known_mos_subckt_names`, used the same
    way: auto-resolution when a caller gives no explicit ``deck``).

    A curated bipolar subcircuit (e.g. sky130's fixed-geometry
    ``sky130_fd_pr__pnp_05v5_W0p68L0p68``) carries no call-site
    length/width-style parameter at all -- unlike MOS/resistor/capacitor, an
    ``X`` card instantiating one cannot be recognised by a carried-parameter
    heuristic, only by this table's subcircuit name itself
    (:mod:`klayout_tools.netlist_normalize` resolves bipolar purely by name
    for exactly this reason).
    """
    result: dict[str, tuple[str, DeviceLookup]] = {}
    for subckt, (deck_name, device_class) in known_mos_subckt_names().items():
        result[subckt] = (deck_name, DeviceLookup("mos", device_class, "l", "w"))
    for (deck_name, family), table in _RESISTOR_MODEL_TABLE.items():
        length_param, width_param = _RESISTOR_PARAM_STYLE.get(family, ("l", "w"))
        for device_class, subckt in table.items():
            result.setdefault(
                subckt,
                (
                    deck_name,
                    DeviceLookup("resistor", device_class, length_param, width_param),
                ),
            )
    for deck_name, family in _RESISTOR_FIXED_WIDTH_TABLE:
        _setdefault_bindings(
            result,
            _tagged_bindings(
                deck_name, _fixed_width_resistor_bindings(deck_name, family)
            ),
        )
    for deck_name, family in _RESISTOR_READ_ONLY_TABLE:
        _setdefault_bindings(
            result,
            _tagged_bindings(
                deck_name, _read_only_resistor_bindings(deck_name, family)
            ),
        )
    for (deck_name, family), table in _CAPACITOR_MODEL_TABLE.items():
        _setdefault_bindings(
            result,
            _tagged_bindings(
                deck_name, capacitor_lookup_bindings(table, deck_name, family)
            ),
        )
    for deck_name, family in _BIPOLAR_MODEL_TABLE:
        _setdefault_bindings(
            result, _tagged_bindings(deck_name, _bipolar_bindings(deck_name, family))
        )
    for deck_name, family in DIODE_MODEL_TABLE:
        _setdefault_bindings(
            result,
            _tagged_bindings(deck_name, diode_lookup_bindings(deck_name, family)),
        )
    return result


def _declared_non_mos_classes(
    deck_name: str,
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """``(resistor class names, capacitor class names)`` the registered
    :class:`~klayout_tools.decks.ExtractionDeck` for ``deck_name`` declares --
    the deck-derived input to :func:`build_device_binding_map`'s
    assumed-identity fallback (issue #1464).

    Imported lazily, inside the function, on purpose: this module's whole
    point is that the *ingestion* direction needs only deck-name-keyed static
    tables (see :class:`DeviceLookup`), so a module-level ``decks`` import
    would make every ``pdk_models`` consumer pay for the deck registry. An
    unknown/unregistered deck yields ``((), ())`` rather than raising, so the
    fallback can only ever *add* bindings -- it never turns a deck that
    resolved before into one that fails.

    **Deliberately does not read ``ExtractionDeck.mom_capacitors``** (issue
    #1466): a ``MomCapacitorDevice`` (e.g. sg13g2's ``cap_cmomi``/
    ``cap_cmomf``) reports only ``w_um``/``l_um`` -- it has no computed
    value analogous to a resistor's ``r_ohm`` or a MiM capacitor's ``c_f``
    for a bound ``X`` card to carry, and this repo has no curated real
    subcircuit to bind either device to yet -- so an assumed-identity
    binding here would be a guess with no verified target, the same guard
    rail the module docstring's "three deliberate limits" section applies
    to the bipolar carve-out. Documented as a known gap in
    ``docs/cli/extract.md``'s "SPICE model binding" coverage table rather
    than silently unaddressed.
    """
    from .decks import UnknownExtractionDeckError, get_extraction_deck

    try:
        deck = get_extraction_deck(deck_name)
    except UnknownExtractionDeckError:
        return (), ()
    return (
        tuple(resistor.name for resistor in deck.resistors),
        tuple(capacitor.name for capacitor in deck.capacitors),
    )


def build_device_binding_map(deck_name: str) -> dict[str, DeviceLookup]:
    """Reverse of :func:`resolve_device_bindings`'s static (deck-object-free)
    portion: ``<subckt-name> -> DeviceLookup`` for every curated MOS,
    resistor, capacitor, and bipolar device this table knows for
    ``deck_name`` (issue #1130's device-family extension of
    :func:`build_subckt_to_class_map`).

    **Assumed-identity fallback (issue #1464)**: a deck whose resistor (or
    capacitor) family has *no* curated ``(deck_name, family)`` entry in
    :data:`_RESISTOR_MODEL_TABLE` (:data:`_CAPACITOR_MODEL_TABLE`) at all
    additionally gets one binding per class its own
    ``ExtractionDeck.resistors``/``.capacitors`` declares, taking the declared
    class name as its subcircuit name. Without it a deck that recognises a
    device for *extraction* could not read it back on ``klt lvs``'s reference
    side (the round-trip asymmetry #1464 reported for ``sg13cmos5l``'s
    ``rsil``/``rppd``/``rhigh`` and ``sg13g2``'s ``cap_cmim``). A future class
    is covered with no edit here, as long as its class name *is* its
    subcircuit name. ``sg13g2``'s ``rfcmim`` is the counter-example (IHP ships
    ``.subckt cap_rfcmim``); deriving a ``cap_<class>`` alias would be a guess
    with no verified name, so issue #1470 closed it with a curated
    ``_CAPACITOR_MODEL_TABLE`` entry (``rfcmim -> cap_rfcmim``) instead.

    Three limits protect verified curated facts from a guess:

    - It is gated on the whole ``(deck_name, family)`` pair being absent, not
      the individual class. A curated pair was hand-verified against a real
      PDK install, including which classes have **no** subcircuit to bind to
      (``sg13g2``'s ``res_metal1``/``res_metal2``; ``sky130``'s
      ``res_generic_m1``..``m5``, #1621); deriving identity would fabricate
      exactly the bindings that verification ruled out.
    - Every insertion is a :meth:`dict.setdefault`, so a curated entry always
      wins (e.g. sky130's non-identity ``sky130_fd_pr__model__cap_mim ->
      sky130_fd_pr__cap_mim_m3_1``).
    - **Bipolar is excluded.** gf180mcu's absence from
      :data:`_BIPOLAR_MODEL_TABLE` is a *verified* "no device cell" carve-out,
      and a bipolar ``X`` card carries no geometry to cross-check the name
      against (see :func:`known_device_subckt_names`), so a fabricated ``bjt``
      binding would rewrite a genuine hierarchical ``X ... bjt`` into a ``Q``.

    The fallback is confined to this ingestion-direction function: it does
    **not** feed :func:`resolve_device_bindings`. So is
    :data:`_RESISTOR_READ_ONLY_TABLE`, which adds subcircuits a reference may
    call but the writer must not emit.

    Raises :class:`ModelBindingError` (via :func:`build_subckt_to_class_map`)
    for an unknown deck -- never returns a partial/guessed table.
    """
    result: dict[str, DeviceLookup] = {
        subckt: DeviceLookup("mos", device_class, "l", "w")
        for subckt, device_class in build_subckt_to_class_map(deck_name).items()
    }
    family = deck_name
    res_len, res_wid = _RESISTOR_PARAM_STYLE.get(family, ("l", "w"))
    res_table = _RESISTOR_MODEL_TABLE.get((deck_name, family))
    for device_class, subckt in (res_table or {}).items():
        result.setdefault(
            subckt, DeviceLookup("resistor", device_class, res_len, res_wid)
        )
    _setdefault_bindings(result, _fixed_width_resistor_bindings(deck_name, family))
    _setdefault_bindings(result, _read_only_resistor_bindings(deck_name, family))
    cap_table = _CAPACITOR_MODEL_TABLE.get((deck_name, family))
    _setdefault_bindings(
        result, capacitor_lookup_bindings(cap_table, deck_name, family)
    )
    _setdefault_bindings(result, _bipolar_bindings(deck_name, family))
    _setdefault_bindings(result, diode_lookup_bindings(deck_name, family))
    if res_table is None or cap_table is None:
        declared_resistors, declared_capacitors = _declared_non_mos_classes(deck_name)
        if res_table is None:
            for device_class in declared_resistors:
                result.setdefault(
                    device_class,
                    DeviceLookup("resistor", device_class, res_len, res_wid),
                )
        if cap_table is None:
            cap_len, cap_wid = _CAPACITOR_PARAM_STYLE.get(family, ("l", "w"))
            for device_class in declared_capacitors:
                result.setdefault(
                    device_class,
                    DeviceLookup("capacitor", device_class, cap_len, cap_wid),
                )
    return result


def _round_um_text(value: float) -> str:
    """``value`` rounded to :data:`_PARAM_PRECISION_UM` decimal places and
    rendered without unnecessary trailing zeros (``8.0`` -> ``"8"``, ``0.5``
    -> ``"0.5"``, ``0.0`` -> ``"0"``) -- the shared numeric half of
    :func:`format_um`/:func:`format_um2`, before either applies (or omits) a
    unit suffix."""
    rounded = round(value, _PARAM_PRECISION_UM)
    text = f"{rounded:.{_PARAM_PRECISION_UM}f}".rstrip("0").rstrip(".")
    return text or "0"


def format_um(value: float, style: str = GEOMETRY_STYLE_UNIT_SUFFIX) -> str:
    """Format a micrometre value for a device card's length-dimensioned
    parameter (``L``/``W``/``PS``/``PD``).

    Under the default :data:`GEOMETRY_STYLE_UNIT_SUFFIX` this matches KLayout's
    own default ``M``-card writer exactly (``8.0`` -> ``"8U"``, ``0.5`` ->
    ``"0.5U"``) -- an explicit unit suffix, no unnecessary trailing zeros.
    Under :data:`GEOMETRY_STYLE_BARE_UM` the same number is written with no
    suffix (``"8"``, ``"0.5"``), because the target deck's own ambient
    ``.option scale=1.0u`` supplies the micrometre unit and would otherwise
    scale a suffixed literal a second time (issue #1396 -- see
    :data:`_GEOMETRY_STYLE_BY_FAMILY`).
    """
    text = _round_um_text(value)
    return text if style == GEOMETRY_STYLE_BARE_UM else f"{text}U"


def format_um2(value: float, style: str = GEOMETRY_STYLE_UNIT_SUFFIX) -> str:
    """Format a square-micrometre value for a device card's area-dimensioned
    parameter (``AS``/``AD``, and ``A`` on a normalized ``C`` card).

    Under the default :data:`GEOMETRY_STYLE_UNIT_SUFFIX` this matches KLayout's
    own default ``M``-card writer (``0.8`` -> ``"0.8P"``) -- ``1 um^2 ==
    1e-12 m^2``, the same order of magnitude the SPICE ``P`` (pico, ``1e-12``)
    unit suffix denotes, so a value already expressed in square micrometres
    needs no numeric conversion at all, only swapping :func:`format_um`'s
    ``"U"`` (micro) suffix for ``"P"`` (issue #695). Under
    :data:`GEOMETRY_STYLE_BARE_UM` the same number is written with no suffix
    (``"0.8"``): ngspice scales a MOS card's ``as``/``ad`` by ``scale^2``, so a
    bare square-micrometre number is exactly what a ``scale=1.0u`` deck wants
    (issue #1396).
    """
    text = _round_um_text(value)
    return text if style == GEOMETRY_STYLE_BARE_UM else f"{text}P"


#: Relative tolerance under which a plate's discriminant ``(P/2)**2 - 4*A``,
#: of either sign, is the zero of an exact square. ``A`` and ``P`` reach
#: :func:`equivalent_rectangle_um` as rounded doubles -- the extractor scales
#: exact integer counts by the database unit -- so a square's discriminant
#: lands within ``2 * sys.float_info.epsilon`` of ``(P/2)**2`` from zero (190
#: extracted gf180mcu MiM squares, and every 1 nm square from 1 to 2000 um
#: under that scaling; 2026-12-22), and its square root then splits the
#: recovered sides by ~1e-6 um, right at the card's print precision (issue
#: #10526). The value keeps about two orders of magnitude from both
#: neighbours: 90x the rounding noise's worst-case bound of 5 epsilon, and a
#: tenth of the smallest legitimate discriminant worth keeping -- a 500 um
#: plate 1 nm off square, whose ``(a - b)**2 / (a + b)**2`` is ``1e-12``.
_SQUARE_DISCRIMINANT_REL_TOL = 1e-13


def equivalent_rectangle_um(
    area_um2: float, perimeter_um: float
) -> tuple[float, float] | None:
    """The ``(length, width)`` of the single rectangle with the given ``area``
    and ``perimeter`` (``length >= width``), or ``None`` when no real rectangle
    has both (the shapes are "rounder" than any rectangle -- a negative
    discriminant, e.g. a single square-ish pad seen through a fragmented
    outline, or non-positive inputs).

    The side lengths are the roots of ``t^2 - (P/2) t + A = 0``; this is the
    same first-order equivalent-rectangle model
    ``extract_parasitics.py``'s
    :func:`~klayout_tools.extract_parasitics._n_squares` uses to estimate one
    conductor *fragment*'s square count (that helper delegates here, then
    takes ``length / width``; a net's total sums over its fragments -- see
    :func:`~klayout_tools.extract_parasitics._region_n_squares`), factored
    out so the ``--pdk`` capacitor-binding path can recover a geometry-
    parameterized MiM subcircuit's ``l``/``w`` from the extracted plate
    area+perimeter without duplicating the quadratic (issue #339).

    A square's two roots coincide, so its discriminant is zero in exact
    arithmetic and whatever is computed here is the rounding ``A`` and ``P``
    already carry: a discriminant within :data:`_SQUARE_DISCRIMINANT_REL_TOL`
    of zero, of either sign, is that square and comes back as ``(P/4, P/4)``
    (issue #10526). Solved literally it split a 63.3 um plate into
    63.300001 x 63.299999 um on the bound card. A plate even one database
    unit off square lies orders of magnitude beyond the tolerance and keeps
    its two distinct sides.
    """
    if area_um2 <= 0.0 or perimeter_um <= 0.0:
        return None
    half_p = perimeter_um / 2.0
    noise = _SQUARE_DISCRIMINANT_REL_TOL * half_p * half_p
    disc = half_p * half_p - 4.0 * area_um2
    if abs(disc) <= noise:
        side = half_p / 2.0
        return (side, side)
    if disc < 0.0:
        return None
    length = (half_p + math.sqrt(disc)) / 2.0
    width = area_um2 / length
    if width <= 0.0:
        return None
    return (length, width)


@dataclass(frozen=True)
class DeviceBinding:
    """How :func:`create_model_binding_delegate` rewrites one extracted device
    class onto a real PDK subcircuit call (issue #339).

    ``kind`` selects the writer strategy:

    - ``"mos"`` -- four terminals ``D G S B``, ``L``/``W`` read straight off
      the device (the original #209 behavior, now expressed through this
      shared structure so its output stays byte-identical).
    - ``"resistor"`` -- terminals ``A B`` (plus ``W`` bulk tie for a
      ``DeviceExtractorResistorWithBulk`` device), ``L``/``W`` read off the
      device (KLayout's resistor extractor natively carries them).
    - ``"capacitor"`` -- terminals ``A B``, plate ``L``/``W`` derived from the
      device's ``A``/``P`` via :func:`equivalent_rectangle_um` (the extractor
      exposes area/perimeter, not ``L``/``W``).
    - ``"diode"`` -- terminals ``A C`` (anode, cathode -- ``DeviceClassDiode``'s
      own two terminals, in the order every PDK diode subcircuit declares
      them), junction ``l``/``w`` derived from the device's measured ``A``/``P``
      exactly as for a capacitor plate, and for the same reason: KLayout's
      diode extractor reports the junction's area and perimeter, not a
      rectangle. Needs a curated call shape in :mod:`~klayout_tools.pdk_diode_models`
      (``l``/``w``, issue #5491; or :attr:`states_area_perim`, issue #9882).
    - ``"bipolar"`` -- terminals ``C B E`` (matching the vendor subcircuit's
      real three-terminal ``c b e`` declaration); no ``L``/``W`` params (the
      geometry is encoded by :attr:`variants`, selected by measured ``AE``).

    ``length_param``/``width_param`` are the subcircuit's own spellings of its
    length/width parameters (``l``/``w`` for sky130, ``r_length``/``r_width``
    or ``c_length``/``c_width`` for gf180mcu, ``l``/``w`` for sg13g2's antenna
    diodes -- see the module docstring's verified-provenance section).
    ``variants`` is the ``(nominal AE in um^2, subcircuit name)`` selection
    table for a geometry-named bipolar family.

    ``dropped_params`` names every parameter the extractor measures on this
    device class that this binding deliberately does **not** carry onto the
    emitted ``X`` card, because the resolved target subcircuit has no
    parameter for it (issue #695's acceptance criterion: dropping a measured
    value silently is not acceptable -- naming it in ``warnings[]`` is). Empty
    for ``"mos"`` (its target subcircuits all declare ``as``/``ad``/``ps``/
    ``pd``, so nothing is dropped) and ``"resistor"``/``"capacitor"`` (their
    only extractor-measured geometry, ``L``/``W`` or the ``A``/``P`` it is
    derived from, is fully carried). Non-empty for ``"bipolar"``: sky130's
    ``pnp_05v5`` cells are fixed-geometry (selected by name, not
    parameterized -- see :attr:`variants`), so the extractor's measured base/
    collector area+perimeter and emitter count have no call-site parameter to
    land on at all.

    ``flavour_subckts`` (issue #1111, ``"mos"`` only) is an optional
    ``{MOSFlavour.flavour -> subcircuit name}`` override map. The writer
    checks it *before* falling back to :attr:`subckt`: when the device
    carries the ``pdk_models.MOS_FLAVOUR_PROPERTY`` KLayout property (set by
    ``extract.py`` for a transistor recognised inside one of the deck's
    ``mos_flavours`` markers) and the property's value is a key of this map,
    the mapped subcircuit is used instead of the class's default one -- e.g.
    gf180mcu's ``"nfet"`` binding's default ``subckt`` stays ``nfet_03v3``,
    but ``flavour_subckts={"06v0": "nfet_06v0"}`` rebinds a Dualgate-scoped
    device to ``nfet_06v0`` without needing a distinct KLayout device class
    (see ``MOSFlavour``'s own docstring in ``decks/__init__.py`` for why a
    distinct class was deliberately avoided). Empty for every device class
    with no declared flavour -- every class before this field existed, and
    every non-``"mos"`` kind today.

    ``geometry_style`` (issue #1396) is the resolved PDK family's
    geometry-literal convention -- :data:`GEOMETRY_STYLE_UNIT_SUFFIX` (write
    ``L=0.5U``/``AS=0.84P``) or :data:`GEOMETRY_STYLE_BARE_UM` (write
    ``L=0.5``/``AS=0.84``, letting the vendor deck's own ``.option
    scale=1.0u`` supply the unit). It is a property of the *target deck*, not
    of the device kind, so :func:`resolve_device_bindings` stamps the same
    value onto every binding it builds for one family; see
    :data:`_GEOMETRY_STYLE_BY_FAMILY` for the per-family evidence. Defaults to
    the unit-suffix form, which is what every caller got before this field
    existed.

    ``narrow_fallback`` (issue #4575, ``"mos"`` only) is an optional
    ``(min_width_um, subckt)`` pair: a device whose extracted ``W`` is below
    ``min_width_um`` (and that carries no flavour override) is written against
    ``subckt`` instead of :attr:`subckt`, and the delegate records the
    substitution in its ``substitution_notes``. See
    :data:`_MOS_NARROW_FALLBACK_TABLE`.
    """

    kind: str
    subckt: str
    terminals: tuple[str, ...]
    length_param: str = "L"
    width_param: str = "W"
    variants: tuple[tuple[float, str], ...] = field(default_factory=tuple)
    dropped_params: tuple[str, ...] = field(default_factory=tuple)
    flavour_subckts: dict[str, str] = field(default_factory=dict)
    geometry_style: str = GEOMETRY_STYLE_UNIT_SUFFIX
    narrow_fallback: tuple[float, str] | None = None
    states_area_perim: bool = False


#: (deck_name, pdk_variant_family) -> {deck ResistorDevice.name -> subckt name}.
#: See the module docstring's verified-provenance section for the real fetched
#: install each subcircuit name and parameter convention was read from.
_RESISTOR_MODEL_TABLE: dict[tuple[str, str], dict[str, str]] = {
    # `res_generic_m1`..`res_generic_m5` (the drawn metal-resistor family,
    # issue #1621) are deliberately **not** in this table: unlike
    # `res_generic_po` below, sky130's own
    # `sky130_fd_pr__model__r+c.model.spice` wraps no `.subckt` around the
    # metal flavours' `.model sky130_fd_pr__res_generic_mN r ...` cards, so
    # there is no real subcircuit name to bind to -- a real netlist
    # instantiates one as a bare primitive `R` element carrying that
    # model-name token instead. This mirrors sg13g2's `res_metal1`/
    # `res_metal2` carve-out below (also `.model`-only, no `.subckt`) --
    # see `decks/sky130.py`'s own provenance comment on these five entries
    # for the full verification.
    ("sky130", "sky130"): {
        "res_generic_po": "sky130_fd_pr__res_generic_po",
        "res_high_po": "sky130_fd_pr__res_high_po",
        "res_xhigh_po": "sky130_fd_pr__res_xhigh_po",
    },
    ("gf180mcu", "gf180mcu"): {
        **{n: n for n in ("ppolyf_u", "npolyf_u", "nplus_u", "pplus_u")},  # 3-pin #9403
        # Every `poly_res={1k,2k,3k}` flavour (#595) of both voltage areas
        # (`_6p0` = Dualgate, #8351); `ppolyf_u_3k_6p0` is read-only (#8554).
        **{
            f"ppolyf_u_{v}{s}": f"ppolyf_u_{v}{s}"
            for flavours, s in ((("1k", "2k", "3k"), ""), (("1k", "2k"), "_6p0"))
            for v in flavours
        },
        # Drawn metal resistors (#1640, #8354): unlike sky130's res_generic_mN
        # (#1621), each has a real `sm141064.ngspice` `.subckt` (citation in
        # `decks/gf180mcu.py`'s module-level derivation comment), so bound.
        "rm1": "rm1",
        "rm2": "rm2",
        "rm3": "rm3",
        "rm4": "rm4",
        # All four top-metal-thickness flavours (issue #1640, mirroring
        # poly_res's own all-flavours-bound discipline above): selected by
        # `--deck-option metal_top={6K,9K,11K,30K}`.
        "tm6k": "tm6k",
        "tm9k": "tm9k",
        "tm11k": "tm11k",
        "tm30k": "tm30k",
    },
    # sg13g2's three drawn poly resistors (issue #1457; classes recognised by
    # issues #1231/#1235). Confirmed against a real fetched IHP-Open-PDK v0.3.0
    # install (`scripts/fetch-ihp-sg13g2.sh`): `libs.tech/ngspice/models/
    # resistors_mod.lib` declares `.subckt rsil 1 2 bn` / `rhigh 1 2 bn` /
    # `rppd 1 2 bn` -- each 3-terminal (two heads plus `bn`, the bulk tie),
    # taking `w`/`l` in raw metres (`.param w=0.5e-6 l=0.5e-6`), matching
    # `decks/sg13g2.py`'s `bulk_to_substrate=True` on all three (so
    # `resolve_device_bindings` emits the `("A", "B", "W")` triple) and the
    # no-`.option scale` raw-metre convention of the family's MOS binding
    # (issue #1231) -- see `_RESISTOR_PARAM_STYLE`/`_GEOMETRY_STYLE_BY_FAMILY`.
    #
    # `res_metal1`/`res_metal2` (issue #1235) are deliberately **not** in this
    # table: the same install's `libs.tech/ngspice/` and `libs.tech/xyce/` trees
    # define no `.subckt`/`.model` for either (grepped, zero hits). IHP's own
    # reference CDL (`libs.tech/klayout/tech/lvs/testing/testcases/unit/
    # res_devices/netlist/res_metal1.cdl`) instantiates them as a bare
    # model-reference card (`Rm2 net3 net4 res_metal1 l=1.5u w=5u`) whose
    # `.model` a consumer's own deck supplies -- no subcircuit name exists to
    # bind to. Like gf180mcu's `bjt`, a *documented* bare-primitive carve-out
    # (`docs/cli/extract.md` -> "Coverage" / "Scope limits"); this deck's bare
    # `R` card already names the right class token for that `.model`.
    ("sg13g2", "sg13g2"): {
        "rsil": "rsil",
        "rppd": "rppd",
        "rhigh": "rhigh",
    },
}

#: Ingestion-only resistor subcircuits, ``(deck, family) -> {class -> flag}``:
#: references may call them, writer never emits them; flag marks geometry params.
#: ``efuse`` (#4312) takes none; ``ppolyf_u_3k_6p0`` (#8554) & ``*_dw`` (#8355)
#: take ``r_length``/``r_width`` (no ngspice model).
_GF180_DW = [f"ppolyf_u_{v}{s}_dw" for v in ("1k", "2k", "3k") for s in ("", "_6p0")]
_RESISTOR_READ_ONLY_TABLE: dict[tuple[str, str], dict[str, bool]] = {
    ("gf180mcu", "gf180mcu"): {
        "efuse": False,
        **{n: True for n in ("ppolyf_u_3k_6p0", *_GF180_DW)},
    },
}


def _read_only_resistor_bindings(
    deck_name: str, family: str
) -> dict[str, DeviceLookup]:
    """``<subckt-name> -> DeviceLookup`` for :data:`_RESISTOR_READ_ONLY_TABLE`."""
    style = _RESISTOR_PARAM_STYLE.get(family, ("l", "w"))
    table = _RESISTOR_READ_ONLY_TABLE.get((deck_name, family), {})
    return {
        subckt: DeviceLookup("resistor", subckt, *(style if with_geometry else ()))
        for subckt, with_geometry in table.items()
    }


#: (deck_name, pdk_variant_family) -> {deck ResistorDevice.name -> ((fixed
#: width in um, subckt name), ...)}. The **fixed-width wrapper** family
#: sitting on top of ``_RESISTOR_MODEL_TABLE``'s generic ``res_high_po``/
#: ``res_xhigh_po`` entries above (issue #2459): each of these is its own
#: separately-named ``.subckt`` that bakes one fixed width into the *name*
#: rather than accepting it as a call-site parameter -- a real xschem/
#: ngspice schematic-flow reference netlist instantiates the wrapper name
#: directly (``XR_LP ... sky130_fd_pr__res_high_po_0p35 L=22 mult=1``, an
#: ``X`` card carrying only ``l``), not the generic parent, so
#: :func:`known_device_subckt_names`/:func:`build_device_binding_map` must
#: resolve the wrapper name itself, not just the parent.
#:
#: Confirmed against a real fetched sky130A install, both the coarse
#: subcircuit-of-a-subcircuit form (``libs.tech/combined/rescap/
#: sky130_fd_pr__model__res.model.spice``: ``.subckt
#: sky130_fd_pr__res_high_po_2p85 r0 r1 sub mult=1 l=1`` / ``x0 r0 r1 sub
#: sky130_fd_pr__res_high_po l=l w=2.85 mult=mult``) and the monolithic
#: transistor-level form (``libs.ref/sky130_fd_pr/spice/
#: sky130_fd_pr__res_high_po_2p85.model.spice``: ``.subckt
#: sky130_fd_pr__res_high_po_2p85 r0 r1 b`` / ``.param w = 2.850 l = 5 mult
#: = 1.0``) -- both bake in the identical ``w`` per wrapper name. All five
#: widths (``0p35``/``0p69``/``1p41``/``2p85``/``5p73`` -> ``0.35``/``0.69``/
#: ``1.41``/``2.85``/``5.73`` um) exist for *both* ``res_high_po`` and
#: ``res_xhigh_po``, same naming convention, same fetched install.
#:
#: The ``device_class`` each wrapper resolves to is the *generic* class
#: name (``res_high_po``/``res_xhigh_po``), matching
#: ``decks/sky130.py``'s own "five-length-variant merge" -- extraction
#: reports one LVS device class per family regardless of which fixed-width
#: cell was drawn, so the reference side must land on that same class name
#: for the compare to pair them, exactly like the generic-parent entries in
#: ``_RESISTOR_MODEL_TABLE`` above.
_RESISTOR_FIXED_WIDTH_TABLE: dict[
    tuple[str, str], dict[str, tuple[tuple[float, str], ...]]
] = {
    ("sky130", "sky130"): {
        "res_high_po": (
            (0.35, "sky130_fd_pr__res_high_po_0p35"),
            (0.69, "sky130_fd_pr__res_high_po_0p69"),
            (1.41, "sky130_fd_pr__res_high_po_1p41"),
            (2.85, "sky130_fd_pr__res_high_po_2p85"),
            (5.73, "sky130_fd_pr__res_high_po_5p73"),
        ),
        "res_xhigh_po": (
            (0.35, "sky130_fd_pr__res_xhigh_po_0p35"),
            (0.69, "sky130_fd_pr__res_xhigh_po_0p69"),
            (1.41, "sky130_fd_pr__res_xhigh_po_1p41"),
            (2.85, "sky130_fd_pr__res_xhigh_po_2p85"),
            (5.73, "sky130_fd_pr__res_xhigh_po_5p73"),
        ),
    },
}

#: (deck_name, pdk_variant_family) -> {deck CapacitorDevice.name -> subckt name}.
_CAPACITOR_MODEL_TABLE: dict[tuple[str, str], dict[str, str]] = {
    ("sky130", "sky130"): {
        "sky130_fd_pr__model__cap_mim": "sky130_fd_pr__cap_mim_m3_1",
        "sky130_fd_pr__model__cap_mim_m4": "sky130_fd_pr__cap_mim_m3_2",
    },
    # The `1f0`/`1f5` densities (selectable via `--deck-option mim_cap=`,
    # issue #1151) are bound too (issue #3090): the PDK ships
    # `.subckt cap_mim_1f0_m4m5_noshield` / `cap_mim_1f5_m4m5_noshield`
    # (`libs.tech/ngspice/sm141064_mim.ngspice`, same `c_length`/`c_width`
    # parameters as `2f0`), whose `mim_corner_*` params the process-corner
    # sections scale -- a bare `C` card cannot follow those corners.
    ("gf180mcu", "gf180mcu"): {
        "cap_mim_1f0_m4m5_noshield": "cap_mim_1f0_m4m5_noshield",
        "cap_mim_1f5_m4m5_noshield": "cap_mim_1f5_m4m5_noshield",
        "cap_mim_2f0_m4m5_noshield": "cap_mim_2f0_m4m5_noshield",
        # MOS capacitors (issue #2919): the PDK ships `.subckt cap_nmos_03v3
        # 1 2 c_length=l c_width=w dtemp=0` (and the pmos/06v0/`_b` forms) in
        # `libs.tech/ngspice/sm141064.ngspice`, same `c_` spellings as the
        # MiM. The `_dn` classes have no subcircuit of their own (the runset
        # folds them onto the plain name unless CONSIDER_DN_DW_FEATURES), so
        # they stay unbound.
        "cap_nmos_03v3": "cap_nmos_03v3",
        "cap_pmos_03v3": "cap_pmos_03v3",
        "cap_nmos_06v0": "cap_nmos_06v0",
        "cap_pmos_06v0": "cap_pmos_06v0",
        "cap_nmos_03v3_b": "cap_nmos_03v3_b",
        "cap_pmos_03v3_b": "cap_pmos_03v3_b",
        "cap_nmos_06v0_b": "cap_nmos_06v0_b",
        "cap_pmos_06v0_b": "cap_pmos_06v0_b",
    },
    # sg13g2's two declared MIM capacitor classes (issue #1470; classes
    # recognised by issue #1456). Confirmed against a real fetched
    # IHP-Open-PDK v0.3.0 install (`scripts/fetch-ihp-sg13g2.sh`):
    # `libs.tech/ngspice/models/capacitors_mod.lib` declares `.subckt
    # cap_cmim PLUS MINUS` and `.subckt cap_rfcmim PLUS MINUS bn` -- the
    # latter is IHP's real upstream name for `rfcmim`, not `rfcmim` itself,
    # so the assumed-identity fallback in `build_device_binding_map` never
    # reached it (that derived `rfcmim` key was inert -- present but never
    # matched by a genuine IHP-fetched reference netlist). Both subcircuits
    # take plain `l`/`w` in raw metres (e.g. `.param l=7u w=7u`), the same
    # convention already established for this family's MOS/resistor
    # bindings -- see `_CAPACITOR_PARAM_STYLE` below. `cap_cmim` is listed
    # here too, even though it is its own subcircuit name and was
    # previously covered by the derived fallback: the fallback is gated on
    # the whole `(deck_name, family)` pair being absent from this table, so
    # adding a curated `sg13g2` entry at all disables derivation for the
    # rest of the family and `cap_cmim` must be listed explicitly or it
    # would silently regress to unbound.
    ("sg13g2", "sg13g2"): {
        "cap_cmim": "cap_cmim",
        "rfcmim": "cap_rfcmim",
    },
}

#: (deck_name, pdk_variant_family) -> {deck BipolarDevice.class_name ->
#: ((nominal AE in um^2, subckt name), ...)}. gf180mcu is intentionally absent
#: -- its recognised ``bjt`` stays a bare ``Q`` card (documented carve-out,
#: see ``decks/gf180mcu.py:557-559`` and ``docs/cli/extract.md``).
#:
#: The nominal-AE half of each entry is used in *both* directions: forward
#: (``klt extract --pdk``) to pick which fixed-geometry variant a measured
#: emitter area should call (:func:`_select_bipolar_variant`), and ingestion
#: (``klt lvs``'s ``form: "subckt-call"``) as
#: :attr:`DeviceLookup.emitter_area_um2`, so the converted ``Q`` card can
#: state the geometry the call site itself omits (issue #2335).
_BIPOLAR_MODEL_TABLE: dict[
    tuple[str, str], dict[str, tuple[tuple[float, str], ...]]
] = {
    ("sky130", "sky130"): {
        "pnp": (
            (0.4624, "sky130_fd_pr__pnp_05v5_W0p68L0p68"),
            (11.56, "sky130_fd_pr__pnp_05v5_W3p40L3p40"),
        ),
    },
}

#: `DeviceClassBJT3Transistor`/`...BJT4Transistor` parameters a bound bipolar
#: binding has no call-site parameter to carry (issue #695): sky130's
#: `pnp_05v5_W0p68L0p68`/`_W3p40L3p40` subcircuits take only an optional
#: `mult` (confirmed against the real fetched install -- see the module
#: docstring's verified-provenance section), so every one of these -- all
#: independently measured by KLayout's own device extractor, verified
#: non-zero on a real synthetic BJT fixture -- is dropped when the device is
#: written as an `X` card. `AE` itself is excluded: it *is* used, to select
#: which fixed-geometry variant to call (see `_select_bipolar_variant`), so
#: it is consumed rather than silently dropped.
#:
#: This lists what the *forward* (`X`-card-writing) direction cannot express
#: and is unchanged by issue #2335 -- but note the ingestion direction is no
#: longer symmetric with it: converting such an `X` card back to a `Q` card
#: reconstructs `AE` (and, for these square-emitter cells, `PE`) from the
#: curated nominal area in :data:`_BIPOLAR_MODEL_TABLE`, on top of the `NE`
#: the call's own optional `mult` supplies. `AB`/`PB`/`AC`/`PC` stay
#: genuinely lost in both directions: they measure drawn base/collector
#: geometry that the fixed-geometry cell name does not encode.
_BIPOLAR_DROPPED_PARAMS: tuple[str, ...] = ("PE", "AB", "PB", "AC", "PC", "NE")

#: Per-PDK-family subcircuit length/width parameter spellings (see the module
#: docstring): sky130 uses ``l``/``w``; gf180mcu's resistor/capacitor cells use
#: distinct ``r_``/``c_`` prefixes; sg13g2's `rsil`/`rppd`/`rhigh` subcircuits
#: also use plain ``l``/``w`` (confirmed in the same fetched
#: `resistors_mod.lib` cited by `_RESISTOR_MODEL_TABLE` above).
_RESISTOR_PARAM_STYLE: dict[str, tuple[str, str]] = {
    "sky130": ("l", "w"),
    "gf180mcu": ("r_length", "r_width"),
    "sg13g2": ("l", "w"),
}
#: Same convention for capacitors: sky130's MiM cells take ``l``/``w``;
#: gf180mcu's take the ``c_``-prefixed spellings; sg13g2's `cap_cmim`/
#: `cap_rfcmim` subcircuits take plain ``l``/``w`` (``.param l=7u w=7u`` in
#: the same fetched `cap_mod.lib`/`rfcmim` model tree cited by
#: `_CAPACITOR_MODEL_TABLE` above), matching `_RESISTOR_PARAM_STYLE`'s
#: `sg13g2` row. Missing entries fall back to lowercase ``l``/``w`` at every
#: call site -- but sg13g2 is listed explicitly because
#: :func:`resolve_device_bindings` defaults to uppercase ``L``/``W`` instead
#: (issue #1470 review): an omitted row there silently writes the wrong
#: parameter spelling rather than the family's documented one.
_CAPACITOR_PARAM_STYLE: dict[str, tuple[str, str]] = {
    "sky130": ("l", "w"),
    "gf180mcu": ("c_length", "c_width"),
    "sg13g2": ("l", "w"),
}


def resolve_device_bindings(
    deck_name: str,
    pdk_variant: str,
    deck: Any,
    device_models: Mapping[str, str] | None = None,
) -> dict[str, DeviceBinding]:
    """Resolve the full ``{device-class-name -> DeviceBinding}`` map for
    ``deck`` against ``pdk_variant`` (issue #339): MOS, plus every resistor and
    capacitor class the deck declares, plus a bindable bipolar class, plus a
    bindable junction-diode class (issue #5491).

    The caller supplies the deck's device declarations, including its MiM and
    MOS capacitor classes. The capacitor table names the available subcircuits.

    A deck/PDK family mismatch raises :class:`ModelBindingError`. A class
    without a curated binding keeps its primitive card, including GF180's
    bipolar class and the four deep-n-well MOS capacitor classes.

    Each MOS ``DeviceBinding``'s ``flavour_subckts`` (issue #1111) is
    populated from ``_MOS_MODEL_FLAVOURS`` for every ``deck.mos_flavours``
    entry with a matching table row -- a flavour the deck declares
    geometrically but this table has no curated subcircuit name for (should
    never happen for a shipped deck, but not fatal here either) simply
    contributes no override, leaving that flavour's devices bound to the
    base subcircuit, same as an unbound device class elsewhere in this
    function.
    """
    family = pdk_variant_family(pdk_variant)
    # The target family's geometry-literal convention (issue #1396). Stamped
    # onto every binding below -- it is a property of the deck the cards are
    # written against, not of the device kind.
    geometry_style = geometry_style_for_family(family)
    mos = resolve_mos_model_table(deck_name, pdk_variant)
    mos_flavours = _MOS_MODEL_FLAVOURS.get((deck_name, family), {})
    nfet_flavour_subckts = {
        flavour: table["nfet"]
        for flavour, table in mos_flavours.items()
        if "nfet" in table
    }
    pfet_flavour_subckts = {
        flavour: table["pfet"]
        for flavour, table in mos_flavours.items()
        if "pfet" in table
    }
    narrow = _MOS_NARROW_FALLBACK_TABLE.get((deck_name, family), {})
    bindings: dict[str, DeviceBinding] = {
        deck.nfet_class: DeviceBinding(
            "mos",
            mos["nfet"],
            ("D", "G", "S", "B"),
            flavour_subckts=nfet_flavour_subckts,
            geometry_style=geometry_style,
            narrow_fallback=narrow.get("nfet"),
        ),
        deck.pfet_class: DeviceBinding(
            "mos",
            mos["pfet"],
            ("D", "G", "S", "B"),
            flavour_subckts=pfet_flavour_subckts,
            geometry_style=geometry_style,
        ),
    }

    res_table = _RESISTOR_MODEL_TABLE.get((deck_name, family), {})
    res_len, res_wid = _RESISTOR_PARAM_STYLE.get(family, ("L", "W"))
    for resistor in getattr(deck, "resistors", ()):
        subckt = res_table.get(resistor.name)
        if subckt is None:
            continue
        has_w = resistor.bulk_to_substrate or getattr(resistor.well, "inside", False)
        bindings[resistor.name] = DeviceBinding(
            "resistor",
            subckt,
            ("A", "B", "W") if has_w else ("A", "B"),
            res_len,
            res_wid,
            geometry_style=geometry_style,
        )

    cap_table = _CAPACITOR_MODEL_TABLE.get((deck_name, family), {})
    cap_len, cap_wid = _CAPACITOR_PARAM_STYLE.get(family, ("L", "W"))
    for capacitor in (
        *getattr(deck, "capacitors", ()),
        *getattr(deck, "mos_capacitors", ()),
    ):
        subckt = cap_table.get(capacitor.name)
        if subckt is None:
            continue
        bindings[capacitor.name] = DeviceBinding(
            "capacitor",
            subckt,
            ("A", "B"),
            cap_len,
            cap_wid,
            geometry_style=geometry_style,
        )

    bindings.update(diode_write_bindings(deck_name, family, deck, geometry_style))

    bjt_table = _BIPOLAR_MODEL_TABLE.get((deck_name, family), {})
    for bipolar in getattr(deck, "bipolars", ()):
        variants = bjt_table.get(bipolar.class_name)
        if variants is None:
            # gf180mcu carve-out: no curated variant table -> stays a bare Q
            # card (see `decks/gf180mcu.py:557-559` and `docs/cli/extract.md`).
            continue
        bindings[bipolar.class_name] = DeviceBinding(
            "bipolar",
            "",
            ("C", "B", "E"),
            variants=variants,
            dropped_params=_BIPOLAR_DROPPED_PARAMS,
            geometry_style=geometry_style,
        )

    # Caller-supplied bipolar model (`klt extract --device-model CLASS=SUBCKT`):
    # fills in only a class with *no* curated binding above -- never overrides
    # curated data (the gf180mcu carve-out exists because the tool cannot guess
    # the cell name; the caller can state it).
    if device_models:
        _bind_caller_bipolar_models(
            bindings, deck_name, deck, device_models, geometry_style
        )

    return bindings


def _bind_caller_bipolar_models(
    bindings: dict[str, DeviceBinding],
    deck_name: str,
    deck: Any,
    device_models: Mapping[str, str],
    geometry_style: str,
) -> None:
    """Add the caller's ``--device-model CLASS=SUBCKT`` bipolar bindings to
    ``bindings`` in place (issue #4234)."""
    bipolar_classes = sorted(b.class_name for b in getattr(deck, "bipolars", ()))
    for class_name, subckt in device_models.items():
        if class_name not in bipolar_classes:
            available = ", ".join(bipolar_classes) or "none"
            raise ModelBindingError(
                f"--device-model class {class_name!r} is not a bipolar "
                f"class of deck {deck_name!r} (bindable classes: {available})"
            )
        if class_name in bindings:
            raise ModelBindingError(
                f"--device-model class {class_name!r} already has a curated "
                f"PDK binding for deck {deck_name!r}; it cannot be overridden"
            )
        bindings[class_name] = DeviceBinding(
            "bipolar",
            "",
            ("C", "B", "E"),
            variants=((0.0, subckt),),
            dropped_params=_BIPOLAR_DROPPED_PARAMS,
            geometry_style=geometry_style,
        )


def _select_bipolar_variant(
    emitter_area_um2: float, variants: tuple[tuple[float, str], ...]
) -> str:
    """The subcircuit whose nominal emitter area is nearest ``emitter_area_um2``
    (sky130's ``pnp_05v5`` ships as discrete geometry-named cells, not a
    continuously-parameterized one -- see the module docstring)."""
    return min(variants, key=lambda entry: abs(entry[0] - emitter_area_um2))[1]


def create_model_binding_delegate(
    bindings: Mapping[str, DeviceBinding],
    global_nets: Sequence[str] = (),
) -> kdb.NetlistSpiceWriterDelegate:
    """The ``kdb.NetlistSpiceWriterDelegate`` that writes each bound device
    class as an ``X`` card -- the public entry point ``extract.py`` and
    ``extract_netlist_write.py`` call, kept here so those imports stay
    unchanged (issue #8231). The delegate lives in
    :mod:`klayout_tools.pdk_spice_writer`, which imports this module's tables
    at module level, so the import is deferred to call time to keep the pair
    acyclic -- the idiom :func:`~klayout_tools.pdk_diode_models
    .diode_write_bindings` uses the other way round. ``klayout.db`` stays
    lazily loaded: importing this module never loads KLayout's database
    extension. See
    :func:`klayout_tools.pdk_spice_writer.create_model_binding_delegate` for
    the full contract.
    """
    from .pdk_spice_writer import create_model_binding_delegate as _create_delegate

    return _create_delegate(bindings, global_nets)
