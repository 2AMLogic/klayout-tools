"""The IHP-Open-PDK metal fill presets behind ``klt fill --pdk ihp-sg13g2`` and
``ihp-sg13cmos5l``: each routing metal's own fill rules, run through the
``--rules`` engine (:mod:`fill_rules`).

Every value is cited to IHP-Open-PDK (Apache-2.0) at commit ``e73adb40``. For
a variant ``<v>`` with process name ``<p>`` (``sg13g2`` / ``sg13cmos5l``):

- **JSON**: ``<v>/libs.tech/klayout/tech/drc/rule_decks/<p>_tech_default.json``,
  cited by key (``MFil_c``);
- **DRM**: ``<v>/libs.doc/doc/<P>_os_layout_rules.pdf``, cited by rule id
  (``MFil.c``) or section;
- **LAYERS** / **DENSITY**: ``rule_decks/layers_def.drc`` and
  ``rule_decks/density.drc`` beside the JSON;
- **FILLER**: ``ihp-sg13g2/libs.tech/klayout/tech/macros/sg13g2_filler_*.lym``,
  the PDK's own fill generator.

Only rule *values* are restated here; no PDK file is copied. The variants share
every value: ``sg13cmos5l`` differs in having no Metal5 and no TopMetal2. Its
DRM also lists no ``MFil.d`` / ``TM1Fil.d``; its JSON carries both, and the
``TRANS`` keep-out is applied to it too.
"""

from __future__ import annotations

from typing import Any, NamedTuple

from .fill import (
    DEFAULT_WINDOW_UM,
    FillError,
    _layer_region,
)
from .fill_rules import _run
from .fill_rules_file import parse_fill_rules
from .fill_rules_global import GlobalDensity

# GDS layer numbers (LAYERS; DRM layer table).
_METAL_LAYERS = {
    "Metal1": 8,
    "Metal2": 10,
    "Metal3": 30,
    "Metal4": 50,
    "Metal5": 67,
    "TopMetal1": 126,
    "TopMetal2": 134,
}

# DRC geometry/3_1_offgrid.drc, rule 3.1: all filler vertices on a 5 nm grid.
_MANUFACTURING_GRID_UM = 0.005

# Datatypes on those layers (LAYERS): drawing 0, filler 22, nofill 23, slit 24.
_DRAWING, _FILLER, _NOFILL, _SLIT = 0, 22, 23, 24

_VARIANT_METALS = {
    "ihp-sg13g2": tuple(_METAL_LAYERS),
    "ihp-sg13cmos5l": ("Metal1", "Metal2", "Metal3", "Metal4", "TopMetal1"),
}

#: The ``--pdk`` values served here.
IHP_PDKS = tuple(_VARIANT_METALS)


class _FillClass(NamedTuple):
    """The fill rules one class of metal shares, in um."""

    spacing: float  # fill to drawn metal
    gap: float  # fill to fill
    sizes: tuple[tuple[float, float], ...]  # [x, y], tried in this order
    trans_spacing: float  # fill to TRANS


_THIN = _FillClass(
    # JSON MFil_c; DRM 5.18 MFil.c; deck beol/5_18_metalnfiller.drc M<n>Fil.c.
    spacing=0.42,
    # JSON MFil_b. DRM 5.18 MFil.b allows down to 0.42; 0.6 meets both.
    gap=0.6,
    # First the PDK's tile: JSON MFil_size_x x MFil_size_y. Then, where it does
    # not fit, smaller tiles inside DRM 5.18 MFil.a1 (min width 1.0) and
    # MFil.a2 (max width 5.0): the tile turned, JSON MFil_a1 = 2.0 square and
    # the MFil.a1 minimum square.
    sizes=((5.0, 2.0), (2.0, 5.0), (2.0, 2.0), (1.0, 1.0)),
    # JSON MFil_d; DRM 5.18 MFil.d.
    trans_spacing=1.0,
)

_TOP = _FillClass(
    # JSON TM1Fil_c / TM2Fil_c; DRM 5.23 TM1Fil.c, 5.26 TM2Fil.c.
    spacing=3.0,
    # JSON TM1Fil_b / TM2Fil_b; DRM 5.23 TM1Fil.b, 5.26 TM2Fil.b.
    gap=3.0,
    # First the PDK's tile: JSON TM<n>Fil_size_x x TM<n>Fil_size_y. Then the
    # tile turned and a square, inside DRM TM<n>Fil.a (min width 5.0) and
    # TM<n>Fil.a1 (max width 10.0).
    sizes=((5.0, 10.0), (10.0, 5.0), (5.0, 5.0)),
    # JSON TM1Fil_d / TM2Fil_d; DRM 5.23 TM1Fil.d, 5.26 TM2Fil.d.
    trans_spacing=4.9,
)

# Global density (min, max), judged by DENSITY over the whole chip:
# JSON M1_j/M1_k (Metal1), Mn_j/Mn_k (Metal2-5); TM1_c/TM1_d; TM2_c/TM2_d.
# The same numbers are the per-window goal and cap here, which also holds fill
# inside DRM 5.18 MFil.h / MFil.k (25% - 75% over any 800 um window).
_THIN_DENSITY = (0.35, 0.60)
_TOP_DENSITY = (0.25, 0.70)

# Keep-outs. NoMetFiller (DRM 3.1 layer table, "exclude all metal filler";
# 5.18 note 2) and each layer's nofill (5.18 note 2) and slit shapes are cut
# out with no added distance: neither the DRM nor the decks give one, and
# FILLER subtracts them as drawn.
_NO_MET_FILLER = (160, 0)
# IND: DRM 6.12, "within this layer there is by default no filler generation".
_IND = (27, 0)
# TRANS (bipolar areas), at MFil.d / TM<n>Fil.d above.
_TRANS = (26, 0)

# prBoundary drawing is what DENSITY measures the chip by. ``klt
# place-and-route`` (the PDK's ``<p>.map``, DIEAREA) streams the die area out on
# the prBoundary *boundary* purpose, which standard cells also carry, so only
# the top cell's own shapes of that one count.
_PR_BOUNDARY_DRAWING = (189, 0)
_PR_BOUNDARY_BOUNDARY = (189, 4)


def _outline(kdb: Any, layout: Any, top_cell: Any) -> Any:
    """The IHP ``--boundary prBoundary`` region."""
    region = _layer_region(kdb, layout, top_cell, _PR_BOUNDARY_DRAWING)
    index = layout.find_layer(*_PR_BOUNDARY_BOUNDARY)
    if region.is_empty() and index is not None:
        region = kdb.Region(top_cell.shapes(index))
        region.merge()
    if region.is_empty():
        raise FillError(
            "no prBoundary shapes (189/0, or 189/4 drawn in the top cell "
            f"itself) in cell '{top_cell.name}'; draw one or pass --extent"
        )
    return region


def _density(name: str) -> tuple[float, float]:
    return _TOP_DENSITY if name.startswith("Top") else _THIN_DENSITY


def _rule(name: str) -> dict[str, Any]:
    """``name``'s entry, in the ``--rules`` file format."""
    layer = _METAL_LAYERS[name]
    fill = _TOP if name.startswith("Top") else _THIN
    low, high = _density(name)
    return {
        "layer": [layer, _DRAWING],
        "fill_layer": [layer, _FILLER],
        "spacing_um": fill.spacing,
        "fill_size_um": [list(size) for size in fill.sizes],
        "fill_gap_um": fill.gap,
        "exclude_layers": [
            {"layer": [layer, _FILLER], "spacing_um": fill.gap},
            list(_NO_MET_FILLER),
            [layer, _NOFILL],
            [layer, _SLIT],
            list(_IND),
            {"layer": list(_TRANS), "spacing_um": fill.trans_spacing},
        ],
        "min_density": low,
        "max_density": high,
    }


def ihp_rules(pdk: str) -> dict[str, Any]:
    """The preset of ``pdk`` as the content of a ``--rules`` file. The
    global limits and manufacturing grid are applied by :func:`run_fill_ihp`."""
    metals = _VARIANT_METALS.get(pdk)
    if metals is None:
        raise FillError(
            f"unsupported --pdk {pdk!r}; IHP presets: " + ", ".join(IHP_PDKS)
        )
    return {"layers": [_rule(name) for name in metals]}


def _check_layers(pdk: str, layers: list[tuple[int, int]]) -> None:
    """Name any requested layer the preset does not fill."""
    filled = {(_METAL_LAYERS[name], _DRAWING): name for name in _VARIANT_METALS[pdk]}
    every = {(number, _DRAWING): name for name, number in _METAL_LAYERS.items()}
    unknown = [
        f"{every[lay]} ({lay[0]}/{lay[1]})" if lay in every else f"{lay[0]}/{lay[1]}"
        for lay in map(tuple, layers)
        if lay not in filled
    ]
    if unknown:
        raise FillError(
            f"no {pdk} fill layer for drawing layer(s): {', '.join(unknown)}; "
            "it fills "
            + ", ".join(f"{name} ({a}/{b})" for (a, b), name in filled.items())
        )


def run_fill_ihp(
    layout_path: str,
    pdk: str,
    output_path: str,
    layers: list[tuple[int, int]] | None = None,
    boundary: str | None = None,
    extent_um: tuple[float, float, float, float] | None = None,
    exclude_um: list[tuple[float, float, float, float]] | None = None,
    window_um: float = DEFAULT_WINDOW_UM,
    top: str | None = None,
) -> dict[str, Any]:
    """Fill the routing metals of an IHP variant (all of them, or ``layers``)
    and write the result to ``output_path``.

    The report is that of :func:`~klayout_tools.fill_rules.run_fill_rules`
    with ``"pdk": pdk``, no ``rules`` or ``patterns`` key, and on each layer::

        "global_density": {"before": f, "after": f, "min": f, "max": f,
                           "min_reached": bool, "max_exceeded": bool}

    Every density is of drawing and filler in the selected top cell, minus
    slits. The global one divides it by the chip boundary area, and an
    explicit extent clips the numerator too. ``misses`` lists windows outside
    the per-window limits.

    Raises :class:`~klayout_tools.fill.FillError` as ``run_fill_rules`` does,
    and for a layer the variant has no metal for.
    """
    rules = parse_fill_rules(ihp_rules(pdk))
    if layers is not None:
        _check_layers(pdk, layers)
    goals = {
        (_METAL_LAYERS[metal], _DRAWING): GlobalDensity(
            *_density(metal), (_METAL_LAYERS[metal], _SLIT)
        )
        for metal in _VARIANT_METALS[pdk]
    }
    report = _run(
        rules,
        {"pdk": pdk},
        layout_path,
        output_path,
        layers,
        boundary=boundary,
        extent_um=extent_um,
        exclude_um=exclude_um,
        window_um=window_um,
        top=top,
        find_outline=_outline,
        global_goals=goals,
        manufacturing_grid_um=_MANUFACTURING_GRID_UM,
    )
    del report["patterns"]
    return report
