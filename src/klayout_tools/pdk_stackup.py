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
- **Curated, checked in here** — ``z0_um``/``z1_um`` elevation and dielectric
  ``permittivity``, which no tech LEF states. Each curated entry cites the
  published, open, non-NDA'd source it was transcribed from (see
  :data:`_SKY130_STACKUP`). The tables live beside their provenance in
  :mod:`klayout_tools.pdk_stackup_sky130` and
  :mod:`klayout_tools.pdk_stackup_gf180mcu`.

Per-variant, not per-family (issue #10063)
------------------------------------------

A family prefix is not one stack. open_pdks builds ``sky130A`` and ``sky130B``
with different BEOLs (``sky130B`` adds the ReRAM module, thickening ``via1`` from
0.27 to 0.565 µm and lifting met2-met5 by 0.295 µm), and the four gf180mcu
variants ship 3, 4, 5 and 5 routing metals. So the curated geometry is keyed by
**resolved variant** first: :data:`_VARIANT_STACKUPS` maps each of the six curated
variants to the table transcribed from that variant's own
``libs.tech/magic/<variant>.tech``. A same-family name with no table of its own -- an
install literally named ``sky130`` or ``gf180mcu``, or a future ``sky130C`` -- falls
back to the family's default table (:data:`_STACKUPS`: ``sky130A``'s and
``gf180mcuD``'s geometry), exactly as every variant was resolved before, and the
report says so in ``warnings``. The family level is kept for
:func:`supported_families`, the uncurated-family error message and :func:`substrate`,
which is the same for every variant of a family.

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
from .pdk_stackup_gf180mcu import (
    _GF180MCU_STACKUP,
    _GF180MCUA_STACKUP,
    _GF180MCUB_STACKUP,
    _GF180MCUC_STACKUP,
)
from .pdk_stackup_sky130 import _SKY130_STACKUP, _SKY130B_STACKUP

__all__ = [
    "PdkStackupError",
    "PdkNotFoundError",
    "DEFAULT_CORNER",
    "DEFAULT_THICKNESS_SOURCE",
    "THICKNESS_SOURCES",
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

# --------------------------------------------------------------------------- #
# Curated data tables live beside their provenance, one module per family:
# :mod:`klayout_tools.pdk_stackup_sky130` and
# :mod:`klayout_tools.pdk_stackup_gf180mcu`. This module registers them and
# owns every resolution and live-derivation rule.
# --------------------------------------------------------------------------- #

#: Every curated family, keyed by family name, with the table that an
#: install named exactly after the family and any other same-family variant
#: without a table of its own resolve to. Adding a family is a pure data
#: change plus its own provenance block -- no logic below is family-specific.
_STACKUPS: dict[str, dict[str, Any]] = {
    "gf180mcu": _GF180MCU_STACKUP,
    "sky130": _SKY130_STACKUP,
}

#: Every table with a specific resolved variant's own geometry, keyed by
#: case-folded variant name (issue #10063). Built from each table's own
#: ``variant`` -- the one place a curated variant is declared -- so adding a
#: variant is its table plus its provenance block, and
#: :func:`_resolve_table` needs no list of its own.
_VARIANT_STACKUPS: dict[str, dict[str, Any]] = {
    table["variant"].lower(): table
    for table in (
        _SKY130_STACKUP,
        _SKY130B_STACKUP,
        _GF180MCUA_STACKUP,
        _GF180MCUB_STACKUP,
        _GF180MCUC_STACKUP,
        _GF180MCU_STACKUP,
    )
}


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
    """Map a resolved variant name (``sky130A``) to its curated **family**
    table -- the family's default geometry.

    Matching is by documented variant prefix rather than an exhaustive
    variant list so a same-family name without a table of its own (a future
    ``sky130C``, an install literally named ``gf180mcu``) is still covered
    by that family's default table without a code change, while a genuinely
    different process (``ihp-sg13g2``) still fails loudly. It is the
    *fallback* behind :func:`_resolve_table`: a variant with its own table
    (``sky130B``, ``gf180mcuA``) must never reach it, because a family
    prefix is not one stack (issue #10063).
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


def _resolve_table(variant: str) -> dict[str, Any]:
    """Map a resolved variant name to the curated table that covers it.

    A variant with a table transcribed from its own files (the six entries
    of :data:`_VARIANT_STACKUPS`, matched case-folded) gets that table;
    every other name falls back to its family's default table through
    :func:`_resolve_family`. The caller tells the two apart with
    :func:`_variant_table`, so the fallback is reported, never silent.
    """
    return _variant_table(variant) or _resolve_family(variant)


def _variant_table(variant: str) -> dict[str, Any] | None:
    """The curated table for exactly this resolved variant, else ``None``."""
    return _VARIANT_STACKUPS.get(variant.lower())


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
    name (``"sky130"``); both resolve through :func:`_resolve_table`, and
    since every variant table of a family carries that family's substrate
    block, the result depends only on the family. An uncurated family raises
    the same :class:`PdkStackupError`.
    """
    table = _resolve_table(variant)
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
    when nothing resolves), selects the curated table for **that variant**
    (:func:`_resolve_table`: an exact variant such as ``sky130B`` or
    ``gf180mcuA`` gets the table transcribed from its own magic tech file;
    any other same-family name falls back to the family's default and a
    warning says so -- issue #10063), and overlays the live-derived
    electrical fields read out of the same resolved install's own tech LEFs
    at the requested parasitic ``corner``. Curated geometry and live LEF
    overlay therefore always come from the one resolved variant.

    A bare ``sky130`` or ``gf180mcu`` ``variant`` is an install *name*, not
    an alias: it needs an install with exactly that resolved name and raises
    :class:`PdkNotFoundError` otherwise, including against a ``root`` that
    holds only suffixed variants. The variant selection itself (explicit
    ``variant``, then ``$PDK``, then the first variant in sorted order at
    the first matching root) is :func:`klayout_tools.pdk.find_pdk`'s and is
    not changed here.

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
            "conductors": [
                {
                    "name", "kind", "material", "lef_layer", "gds_layer",
                    "z0_um", "z1_um", "thickness_um", "thickness_source",
                    "curated_thickness_um", "lef_thickness_um",
                    "sheet_resistance_ohm_per_sq", "via_resistance_ohm",
                    "conductivity_S_per_m", "agrees"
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

    ``conductors``/``dielectrics`` are both emitted in ascending-z order, and
    ``dielectrics`` is a contiguous partition of z from the substrate surface
    (``z0_um == 0``) to the top of the stack -- the passivation for sky130,
    the variant's top metal for gf180mcu -- with conductors embedded inside
    those slabs (see :data:`_SKY130_STACKUP`).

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
    table = _resolve_table(info["variant"])

    libs_ref = info["assets"]["libs_ref"]
    all_sources = discover_tech_lefs(libs_ref) if libs_ref is not None else []
    available_corners = sorted({source["corner"] for source in all_sources})
    sources = [source for source in all_sources if source["corner"] == corner]

    warnings: list[str] = []
    if _variant_table(info["variant"]) is None:
        warnings.append(
            f"no curated table for variant '{info['variant']}': reporting the"
            f" {table['family']} family default geometry, transcribed from"
            f" {table.get('variant', table['family'])}; its metal inventory and"
            f" elevations may not match this variant"
        )
    if not all_sources:
        warnings.append(
            "no tech LEF found under this install's libs.ref: thickness and"
            " resistance fall back to the curated table and conductivity is"
            " unavailable"
        )
    elif not sources:
        warnings.append(
            f"no tech LEF for corner '{corner}' (available:"
            f" {', '.join(available_corners)}): thickness and resistance fall"
            f" back to the curated table and conductivity is unavailable"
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
        "conductors": conductors,
        "dielectrics": dielectrics,
        "warnings": warnings,
    }
