"""Normalized PDK cross-section/stackup dump (``klt pdk stackup``, issue #1609).

A GDSII/OASIS file is 2D: it carries ``(layer, datatype)`` polygons and no z
axis at all. Every external E&M/field-solver handoff therefore needs a second
input — the process **stackup**: each conductor's elevation above the
substrate and thickness, each dielectric's z-range and relative permittivity,
and each metal's sheet resistance/conductivity. This module is that input,
keyed by resolved PDK variant, and it is what
``docs/design/em-field-sim-spike.md``'s open question ("where the sky130
stackup table itself lives as a ``klt``-owned asset ... or a new ``klt pdk
stackup`` subcommand") asked for.

Curated vs. derived: why this is not a pure live parse
------------------------------------------------------

``klt pdk em-limits`` (:func:`klayout_tools.pdk_em.em_limits`) is a pure live
parse of the install's tech LEFs, and deliberately owns no table — the
install's own files are the only place its data is stated. That is **not**
true here. Verified against a real ``volare``-fetched ``sky130A``
(``open_pdks f6eeac7``): the tech LEFs
(``libs.ref/*/techlef/*__{min,nom,max}.tlef``) carry ``THICKNESS``,
``RESISTANCE RPERSQ`` (routing layers), and ``RESISTANCE`` (per-cut, via
layers) — but carry **no elevation and no dielectric constant at all**. The
``CAPACITANCE CPERSQDIST``/``EDGECAPACITANCE`` values they do carry already
bake geometry and permittivity together into per-unit-area/edge coefficients,
which a field solver cannot consume as an ε_r.

So this module layers two sources, and says per field which is which:

- **Derived, live, per run** — ``thickness_um``, ``sheet_resistance_ohm_per_sq``
  (routing layers), ``via_resistance_ohm`` (cut layers), read out of the
  resolved install's own tech LEFs via
  :func:`klayout_tools.lef_header.parse_lef_header`, using the same family-wide tech-LEF
  enumeration (:func:`klayout_tools.pdk_em.discover_tech_lefs`) ``em_limits`` uses.
  These are **corner-dependent** in real installs (sky130's ``met1`` sheet resistance is
  0.105/0.125/0.145 Ω/□ at min/nom/max), hence the ``corner`` argument.
- **Curated, checked in** — ``z0_um``/``z1_um`` elevation and dielectric
  ``permittivity``, which no tech LEF states, plus the substrate. Each curated
  entry cites the published, open, non-NDA'd source it was transcribed from.
- **Curated, a fallback only** — resistance. Where the upstream PDK states a
  sheet or per-via resistance but its tech LEF does not (asap7's 1x tech LEF
  is pure geometry), the curated published value is reported instead and
  ``conductors[].resistance_source`` says so; a tech LEF that declares the
  field always wins.

The curated tables are data-only modules, one per upstream PDK source:
:mod:`klayout_tools.pdk_stackup_open_pdks` (sky130, gf180mcu),
:mod:`klayout_tools.pdk_stackup_ihp` (sg13g2, sg13cmos5l) and
:mod:`klayout_tools.pdk_stackup_asap7` (issue #10062). This module owns
every line of logic over them.

An install whose family has no curated table entry raises
:class:`PdkStackupError` rather than emitting a partial stack — a stackup with no z
axis is not a usable field-solver input, and emitting one silently would be worse.
"""

from __future__ import annotations

import math
from typing import Any

from ._text import read_text as _read_text
from .lef_header import parse_lef_header
from .pdk import PdkNotFoundError, find_pdk
from .pdk_em import discover_tech_lefs
from .pdk_stackup_asap7 import ASAP7_STACKUP
from .pdk_stackup_ihp import SG13CMOS5L_STACKUP, SG13G2_STACKUP
from .pdk_stackup_open_pdks import GF180MCU_STACKUP, SKY130_STACKUP

__all__ = [
    "PdkStackupError",
    "PdkNotFoundError",
    "DEFAULT_CORNER",
    "DEFAULT_THICKNESS_SOURCE",
    "THICKNESS_SOURCES",
    "RESISTANCE_SOURCES",
    "supported_families",
    "stackup",
]

#: Default parasitic corner. Mirrors :data:`klayout_tools.pdk._NOMINAL_TECH_LEF_CORNER`
#: -- an open_pdks tech LEF's ``min``/``nom``/``max`` suffix names a *parasitic*
#: corner (routing-layer resistance/capacitance), so the nominal one is the
#: right default for a geometry+RC dump.
DEFAULT_CORNER = "nom"

#: Accepted ``thickness`` arguments, and the default.
#:
#: ``"curated"`` (default) reports the curated stack's own film thicknesses,
#: which are contiguous by construction (``z1_um`` of each level is exactly
#: the ``z0_um`` of the next). ``"tech-lef"`` reports the install's own
#: declared ``THICKNESS`` instead. They are two different published numbers
#: for the same physical film -- open_pdks states sky130's ``met1`` as 0.36 um
#: in its magic elevation table (the 3D-extraction geometry) and 0.35 um in
#: its tech LEFs (the P&R RC-estimation value) -- and mixing the tech LEF's
#: thickness into the curated elevation grid opens ~10 nm gaps between each
#: metal and the via above it, which a field solver would mesh as an open
#: circuit. Hence the default: a gap-free stack is the safer thing to hand a
#: solver, and the tech-LEF reading is never hidden (it is always reported as
#: ``lef_thickness_um``, whichever mode is selected) or unavailable (this
#: flag selects it).
THICKNESS_SOURCES = ("curated", "tech-lef")
DEFAULT_THICKNESS_SOURCE = "curated"

#: Vacuum permittivity in attofarads per micrometre (8.854e-12 F/m = 8.854
#: aF/um). Used only by the ε_r corroboration arithmetic quoted in
#: :data:`_SKY130_STACKUP`'s source notes, kept here so the check in
#: ``tests/test_pdk_stackup.py`` can re-derive it rather than trusting prose.
VACUUM_PERMITTIVITY_AF_PER_UM = 8.8541878128

#: Tolerance for calling two tech LEFs' values for the same field "equal".
#: Same rationale as :data:`klayout_tools.pdk_em._EM_VALUE_ABS_TOL`.
_VALUE_ABS_TOL = 1e-9

#: Tolerance for "the curated stack thickness and the tech LEF's declared
#: ``THICKNESS`` agree". Deliberately loose (1 nm) -- these are two different
#: published numbers for the same physical film (sky130's ``met1`` is 0.36 um
#: in open_pdks' magic tech file vs. 0.35 um in its tech LEFs), and the point
#: of the check is to *surface* that spread as a warning, not to hide it.
_THICKNESS_ABS_TOL = 1e-9

#: Accepted ``conductors[].resistance_source`` values (issue #10062).
#: ``"tech-lef"``: the install's own tech LEF declared the field.
#: ``"curated"``: no tech LEF at the requested corner did, and the curated
#: table states the upstream PDK's own published figure instead -- asap7's
#: 1x tech LEF is pure geometry, so every asap7 resistance is reported this
#: way. ``None`` when neither source states one (sky130/gf180mcu without a
#: tech LEF: their open sources publish no resistance outside the LEF).
RESISTANCE_SOURCES = ("tech-lef", "curated")

#: The two tables this module defined itself before the file-size-ratchet
#: split (issue #10062), under the private names they had then -- kept so an
#: existing ``pdk_stackup._SKY130_STACKUP``-style reader keeps working.
_SKY130_STACKUP = SKY130_STACKUP
_GF180MCU_STACKUP = GF180MCU_STACKUP

#: Every curated family, keyed by family name. Adding a family is a pure data
#: change -- a new table in its own provenance-annotated module (see the
#: module docstring) plus its entry here; no logic below is family-specific.
_STACKUPS: dict[str, dict[str, Any]] = {
    "asap7": ASAP7_STACKUP,
    "gf180mcu": GF180MCU_STACKUP,
    "sg13cmos5l": SG13CMOS5L_STACKUP,
    "sg13g2": SG13G2_STACKUP,
    "sky130": SKY130_STACKUP,
}


def _substrate_layers(table: dict[str, Any]) -> list[dict[str, Any]]:
    """The substrate bottom-to-top, one element per physical layer: the
    table's own ``substrate_layers`` where the wafer is layered (IHP's 3.75
    um epi on its bulk), else the legacy uniform ``substrate`` entry itself
    (issue #10062). The legacy ``substrate`` block is left untouched; this
    array is the additive view a layered solver consumes."""
    return [
        dict(layer) for layer in table.get("substrate_layers", (table["substrate"],))
    ]


def _fallback_warning(table: dict[str, Any], head: str) -> str:
    """``head`` plus the tail stating what falling back to the curated table
    does for this family. Conductivity is derived from a sheet resistance, so
    it survives the fallback only where the table carries a curated one."""
    tail = "thickness and resistance fall back to the curated table"
    if not table.get("curated_resistance"):
        tail += " and conductivity is unavailable"
    return f"{head}: {tail}"


def _resolve_resistance(
    table: dict[str, Any],
    lef_layer: str,
    sheet_resistance: float | None,
    via_resistance: float | None,
    *,
    name: str,
    corner: str,
    warnings: list[str],
) -> tuple[float | None, float | None, str | None]:
    """``(sheet_resistance, via_resistance, resistance_source)`` for one
    conductor: the tech-LEF readings whenever the LEF declared them, else the
    curated published figure the table states for ``lef_layer``.

    A tech LEF always wins (it is the install's own file, and it is the
    more pessimistic reading in practice: IHP's states the process
    specification's *max* sheet-resistance column where the ITF states the
    target). The curated fallback is never silent -- it appends a warning
    naming the LEF statement that was missing and the value reported.
    """
    if sheet_resistance is not None or via_resistance is not None:
        return sheet_resistance, via_resistance, "tech-lef"
    published = table.get("curated_resistance", {}).get(lef_layer)
    if published is None:
        return None, None, None
    if "sheet_resistance_ohm_per_sq" in published:
        sheet_resistance = published["sheet_resistance_ohm_per_sq"]
        value, statement, unit = sheet_resistance, "RESISTANCE RPERSQ", "ohm/sq"
    else:
        via_resistance = published["via_resistance_ohm"]
        value, statement, unit = via_resistance, "RESISTANCE", "ohm per cut"
    warnings.append(
        f"{name}: no tech LEF at corner '{corner}' declares {statement};"
        f" reporting the curated published value {value:g} {unit}"
    )
    return sheet_resistance, via_resistance, "curated"


class PdkStackupError(Exception):
    """Raised when a PDK install resolves but no curated stackup covers it.

    Deliberately distinct from :class:`klayout_tools.pdk.PdkNotFoundError`:
    "there is no PDK here" and "there is a PDK here, but this repo has not
    curated its cross-section" are different problems with different fixes,
    even though both surface as the same exit code 1 error envelope.
    """


def supported_families() -> list[str]:
    """Every PDK family a curated stackup table exists for, sorted."""
    return sorted(_STACKUPS)


def _resolve_family(variant: str) -> dict[str, Any]:
    """Map a resolved variant name (``sky130A``) to its curated family table.

    Matching is by documented variant prefix rather than an exhaustive
    variant list so a new same-family variant (a future ``sky130C``) is
    covered without a code change, while a genuinely different process
    (``gf180mcuD``, lambdapdk's ``ihp130``) still fails loudly. IHP's tables
    list both their install-directory spelling (``ihp-sg13g2``) and the bare
    family name the decks use (``sg13g2``), since one is not a prefix of the
    other.
    """
    lowered = variant.lower()
    for table in _STACKUPS.values():
        if any(lowered.startswith(prefix) for prefix in table["variant_prefixes"]):
            return table
    raise PdkStackupError(
        f"no curated stackup for PDK variant '{variant}': this repo curates"
        f" cross-section data (elevation, dielectric permittivity) per PDK"
        f" family, and tech LEFs do not carry those fields, so an uncurated"
        f" variant cannot be reported at all. Curated families:"
        f" {', '.join(supported_families())}"
    )


def substrate(variant: str) -> dict[str, Any]:
    """The curated substrate entry for ``variant``'s PDK family, plus the
    ``family`` name it was resolved from (issue #2561).

    Exactly the ``substrate`` block :func:`stackup` reports, reachable
    **without a PDK install**: every field in it (resistivity, elevation,
    permittivity, and the ``source`` prose that qualifies each) is curated
    in this module, none is measured from tech LEFs, so a caller that needs
    only the substrate -- e.g.
    :mod:`klayout_tools.substrate_resistance`'s closed-form spreading
    estimate, which needs ``resistivity_ohm_cm`` and the wafer thickness but
    no BEOL geometry at all -- must not be forced to resolve a ``PDK_ROOT``
    and re-measure the whole stack to get it.

    ``variant`` may be a full variant name (``"sky130A"``) or a bare family
    name (``"sky130"``); both resolve through the same documented
    variant-prefix matching :func:`_resolve_family` applies, and an
    uncurated family raises the same :class:`PdkStackupError`.
    """
    table = _resolve_family(variant)
    return {"family": table["family"], **table["substrate"]}


def _measure_tech_lefs(
    sources: list[dict[str, str]],
) -> dict[str, list[dict[str, Any]]]:
    """Parse every tech LEF in ``sources``, keyed by LEF layer name.

    Each value is one entry per source that declared the layer, carrying the
    live-derived fields this module reports: ``thickness_um``,
    ``resistance_rpersq`` (routing layers) and ``resistance_ohms`` (per cut,
    via layers).
    """
    measured: dict[str, list[dict[str, Any]]] = {}
    for source in sources:
        text = _read_text(source["tech_lef"])
        if text is None:
            continue
        for layer in parse_lef_header(text)["layers"]:
            measured.setdefault(layer["name"], []).append(
                {
                    "cell_library": source["cell_library"],
                    "corner": source["corner"],
                    "tech_lef": source["tech_lef"],
                    "thickness_um": layer["thickness_um"],
                    "resistance_rpersq": layer["resistance_rpersq"],
                    "resistance_ohms": layer["resistance_ohms"],
                }
            )
    return measured


def _reduce(
    entries: list[dict[str, Any]], field: str, *, pick: str
) -> tuple[float | None, bool | None]:
    """Reduce one live-derived field across every tech LEF that declared it.

    Returns ``(value, agrees)``. ``agrees`` is ``None`` when no source
    declared the field at all, ``True`` when every source that did agrees
    within :data:`_VALUE_ABS_TOL`, else ``False``.

    When sources within one corner disagree, ``pick`` selects the **more
    resistive** (pessimistic) reading, so a disagreement never silently
    flatters the resulting electrical model: ``"min"`` for a thickness (a
    thinner film is more resistive), ``"max"`` for a resistance. This mirrors
    :func:`klayout_tools.pdk_em._summarize_em_field`'s ``conservative`` pick,
    which likewise resolves cross-library disagreement in the safe direction
    rather than by file ordering. The disagreement itself is always reported
    (``agrees``, plus a top-level warning), never only papered over.
    """
    present = [entry[field] for entry in entries if entry[field] is not None]
    if not present:
        return None, None
    agrees = all(
        math.isclose(value, present[0], abs_tol=_VALUE_ABS_TOL) for value in present
    )
    return (min(present) if pick == "min" else max(present)), agrees


def _conductivity(
    sheet_resistance_ohm_per_sq: float | None, thickness_um: float | None
) -> float | None:
    """Bulk conductivity in S/m from a sheet resistance and the **emitted**
    thickness: ``sigma = 1 / (R_s * t)``.

    Deliberately paired with the ``thickness_um`` this command emits (not with
    the tech LEF's own declared thickness, when the two differ): a field
    solver meshes the emitted geometry, so pairing sigma with the emitted
    thickness is what makes the solved sheet resistance reproduce the PDK's
    own ``RESISTANCE RPERSQ``. ``None`` when either input is missing or zero.
    """
    if not sheet_resistance_ohm_per_sq or not thickness_um:
        return None
    return 1.0 / (sheet_resistance_ohm_per_sq * thickness_um * 1e-6)


def stackup(
    variant: str | None = None,
    root: str | None = None,
    corner: str = DEFAULT_CORNER,
    thickness: str = DEFAULT_THICKNESS_SOURCE,
) -> dict[str, Any]:
    """Report a resolved PDK variant's cross-section/stackup (issue #1609).

    Resolves one PDK install/variant exactly as :func:`klayout_tools.pdk.find_pdk`
    does (same ``variant``/``root`` arguments, same :class:`PdkNotFoundError`
    when nothing resolves), maps it to its curated family table (see the
    module docstring for the curated-vs-derived split), and overlays the
    live-derived electrical fields read out of the install's own tech LEFs at
    the requested parasitic ``corner``.

    Returns a dict matching the documented JSON schema (``docs/cli/pdk.md``)::

        {
            "schema_version": 1,
            "pdk": <variant name>,
            "root": <absolute install root>,
            "family": <curated family name>,
            "corner": <requested parasitic corner>,
            "thickness_source": "curated" | "tech-lef",  # requested
            "available_corners": [<corner>, ...],
            "curated_source": {"description": str, "references": [str, ...]},
            "sources": [{"cell_library", "corner", "tech_lef"}, ...],
            "substrate": {
                "name", "material", "z0_um", "z1_um", "resistivity_ohm_cm",
                "permittivity", "loss_tangent", "source"
            },
            "substrate_layers": [
                {
                    "name", "material", "z0_um", "z1_um", "resistivity_ohm_cm",
                    "permittivity", "loss_tangent", "source"
                },
                ...  # bottom-to-top; one element per physical layer
            ],
            "conductors": [
                {
                    "name", "kind", "material", "lef_layer", "gds_layer",
                    "z0_um", "z1_um", "thickness_um", "thickness_source",
                    "curated_thickness_um", "lef_thickness_um",
                    "sheet_resistance_ohm_per_sq", "via_resistance_ohm",
                    "resistance_source", "conductivity_S_per_m", "agrees"
                },
                ...
            ],
            "dielectrics": [
                {"name", "material", "z0_um", "z1_um", "thickness_um",
                 "permittivity", "loss_tangent", "note"},
                ...
            ],
            "warnings": [str, ...],
        }

    ``conductors``/``dielectrics``/``substrate_layers`` are all emitted in
    ascending-z order, and ``dielectrics`` is a contiguous partition of z
    from the table's elevation origin (``z0_um == 0``) to the top of the
    stack, with conductors embedded inside those slabs (see
    :data:`_SKY130_STACKUP`).

    ``substrate`` is the legacy single homogeneous block, unchanged (issue
    #10062: its fields are a JSON contract). ``substrate_layers`` is the
    additive bottom-to-top view of the same wafer -- the one element
    ``substrate`` itself for a uniform bulk (sky130, gf180mcu, asap7), two
    contiguous elements sharing a boundary at the bulk-epi interface for
    IHP's 3.75 um epi on a 50 ohm-cm bulk -- so a layered solver can consume
    the epi-over-bulk structure without every existing ``substrate`` reader
    changing.

    ``thickness`` selects which of the two published film thicknesses drives
    the emitted geometry (``thickness_um`` and therefore ``z1_um``) --
    ``"curated"`` (default, gap-free) or ``"tech-lef"`` (the install's own
    declared ``THICKNESS``); see :data:`THICKNESS_SOURCES` for why the
    default is the curated one. Both readings are always reported
    (``curated_thickness_um``/``lef_thickness_um``) whichever is selected,
    and a disagreement between them is always warned about, so neither is
    ever hidden. ``thickness_source`` reports which one the emitted geometry
    actually used -- requesting ``"tech-lef"`` for a layer no tech LEF
    declares a ``THICKNESS`` for falls back to ``"curated"`` rather than
    emitting a null-thickness layer.

    ``sheet_resistance_ohm_per_sq``/``via_resistance_ohm``/``conductivity_S_per_m``
    come from the tech LEF whenever it declares them (``resistance_source``
    ``"tech-lef"``); where it declares nothing and the curated table states
    the upstream PDK's own published figure, that is reported instead
    (``"curated"``, with a warning) and the conductivity is derived from it;
    where neither states one the fields are ``null`` (``resistance_source``
    ``null``) -- see :data:`RESISTANCE_SOURCES`.

    Raises :class:`PdkNotFoundError` when no install resolves,
    :class:`PdkStackupError` when one resolves but its family has no curated
    table, and :class:`ValueError` for an unknown ``thickness`` argument.
    """
    if thickness not in THICKNESS_SOURCES:
        raise ValueError(
            f"unknown thickness source '{thickness}':"
            f" expected one of {', '.join(THICKNESS_SOURCES)}"
        )
    info = find_pdk(variant=variant, root=root)
    table = _resolve_family(info["variant"])

    libs_ref = info["assets"]["libs_ref"]
    # IHP stages one corner-invariant tech LEF under `<lib>/lef/` with no
    # `techlef/` directory at all; `em_limits` deliberately still skips it.
    all_sources = (
        discover_tech_lefs(libs_ref, include_lef_dir=True)
        if libs_ref is not None
        else []
    )
    available_corners = sorted({source["corner"] for source in all_sources})
    sources = [source for source in all_sources if source["corner"] == corner]

    warnings: list[str] = []
    if not all_sources:
        warnings.append(
            _fallback_warning(table, "no tech LEF found under this install's libs.ref")
        )
    elif not sources:
        warnings.append(
            _fallback_warning(
                table,
                f"no tech LEF for corner '{corner}' (available:"
                f" {', '.join(available_corners)})",
            )
        )

    measured = _measure_tech_lefs(sources)

    conductors: list[dict[str, Any]] = []
    for name, kind, lef_layer, gds_layer, material, z0, curated_t in table[
        "conductors"
    ]:
        entries = measured.get(lef_layer, []) if lef_layer else []
        lef_thickness, thickness_agrees = _reduce(entries, "thickness_um", pick="min")
        sheet_resistance, resistance_agrees = _reduce(
            entries, "resistance_rpersq", pick="max"
        )
        via_resistance, via_agrees = _reduce(entries, "resistance_ohms", pick="max")
        sheet_resistance, via_resistance, resistance_source = _resolve_resistance(
            table,
            lef_layer,
            sheet_resistance,
            via_resistance,
            name=name,
            corner=corner,
            warnings=warnings,
        )

        if thickness == "tech-lef" and lef_thickness is not None:
            effective_t, thickness_source = lef_thickness, "tech-lef"
        else:
            effective_t, thickness_source = curated_t, "curated"

        if lef_thickness is not None and not math.isclose(
            lef_thickness, curated_t, abs_tol=_THICKNESS_ABS_TOL
        ):
            warnings.append(
                f"{name}: tech LEF THICKNESS {lef_thickness:g} um differs from"
                f" the curated stack thickness {curated_t:g} um"
                + (
                    "; z1_um follows the tech LEF, so this level is not flush"
                    " with the next curated z0_um"
                    if thickness_source == "tech-lef"
                    else "; z1_um follows the curated (gap-free) value"
                )
            )
        for field, agrees in (
            ("THICKNESS", thickness_agrees),
            ("RESISTANCE RPERSQ", resistance_agrees),
            ("RESISTANCE", via_agrees),
        ):
            if agrees is False:
                warnings.append(
                    f"{name}: tech LEFs at corner '{corner}' disagree on"
                    f" {field}; the more resistive value is reported"
                )

        conductors.append(
            {
                "name": name,
                "kind": kind,
                "material": material,
                "lef_layer": lef_layer,
                "gds_layer": gds_layer,
                "z0_um": z0,
                "z1_um": z0 + effective_t,
                "thickness_um": effective_t,
                "thickness_source": thickness_source,
                "curated_thickness_um": curated_t,
                "lef_thickness_um": lef_thickness,
                "sheet_resistance_ohm_per_sq": sheet_resistance,
                "via_resistance_ohm": via_resistance,
                "resistance_source": resistance_source,
                "conductivity_S_per_m": _conductivity(sheet_resistance, effective_t),
                "agrees": {
                    "thickness_um": thickness_agrees,
                    "sheet_resistance_ohm_per_sq": resistance_agrees,
                    "via_resistance_ohm": via_agrees,
                },
            }
        )

    dielectrics = [
        {
            "name": name,
            "material": material,
            "z0_um": z0,
            "z1_um": z1,
            "thickness_um": z1 - z0,
            "permittivity": permittivity,
            "loss_tangent": None,
            "note": note,
        }
        for name, material, z0, z1, permittivity, note in table["dielectrics"]
    ]

    return {
        "schema_version": 1,
        "pdk": info["variant"],
        "root": info["root"],
        "family": table["family"],
        "corner": corner,
        "thickness_source": thickness,
        "available_corners": available_corners,
        "curated_source": {
            "description": table["description"],
            "references": list(table["references"]),
        },
        "sources": sources,
        "substrate": dict(table["substrate"]),
        "substrate_layers": _substrate_layers(table),
        "conductors": conductors,
        "dielectrics": dielectrics,
        "warnings": warnings,
    }
