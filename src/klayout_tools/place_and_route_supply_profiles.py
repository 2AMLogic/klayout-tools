"""Per-library supply and tie conventions behind ``klt erc --pnr-response``.

Kept beside the cell-library tables ``klt place-and-route`` routes from, so a
new library or preset and its tie convention change together.

One :class:`SupplyProfile` per standard-cell library whose tap convention has
been read from the library's own cell geometry (issues #11661, #11813). A
library with no entry is refused: a tie table is never guessed. Layer numbers
come from the library's bundled extraction deck, rail names from
:data:`~klayout_tools.place_and_route_power_pins._LIBRARY_RAILS`, and tap
masters repeat what ``klt place-and-route`` itself places
(:data:`~klayout_tools.place_and_route_cell_libraries._TAPCELL_CELLS`,
:data:`~klayout_tools.place_and_route_cell_libraries._NO_TAPCELL_LIBRARIES`,
ASAP7's :data:`~klayout_tools.place_and_route_asap7.RVT_LIBRARY_DEFAULTS`).

**Tap conventions, as drawn.** Every rule below was checked against every
cell of the named GDS: each tap it selects reaches the matching rail
(``VDD`` for the n-well tie, ``VSS`` for the substrate tie) through the cut.

- ``sky130_fd_sc_hd``: a dedicated tap layer (65/44) through ``licon1`` to
  ``li1`` (the platform's ``tapvpwrvgnd_1``).
- gf180mcu 7t and 9t (``gf180mcuD`` at open_pdks ``f6eeac7d``): no tap layer.
  Only ``filltie`` and ``endcap`` draw ties, each both: ``Comp`` (22/0) under
  ``Nplus`` (32/0) inside ``Nwell`` (21/0), and ``Comp`` under ``Pplus``
  (31/0) outside it, through ``Contact`` (33/0) to ``Metal1``.
- ``sg13g2_stdcell`` (IHP-Open-PDK v0.3.0) and ``sg13cmos5l_stdcell``
  (v.0.4.0): tapless, and **no cell draws nSD** (7/0). All 84 cells draw
  both ties under their rails: ``Activ`` (1/0) without ``pSD`` (14/0) inside
  ``NWell`` (31/0), and ``Activ`` with ``pSD`` outside it, through ``Cont``
  (6/0) to ``Metal1``. So the n-well tie *excludes* ``pSD``.
- ASAP7 RVT (lambdapdk v0.2.17 ``asap7sc7p5t_28_R``): only the two
  ``TAPCELL`` masters draw ties, each both: ``Active`` (11/0) under
  ``Nselect`` (12/0) inside the well (1/0), and under ``Pselect`` (13/0)
  outside it, through ``SDT`` (88/0) to ``LISD`` (17/0), then ``V0`` to M1.

**Label layers** are where the merged GDS carries net names: the cells' rail
text and the LEF/DEF map's ``NAME`` purpose. These are the deck's
``metal_labels`` except on SG13CMOS5L, whose cells and ``sg13cmos5l.map``
use the ``.text`` purpose (datatype 25), not the deck's ``.pin``.

**Decks load on demand**, inside each platform's builder. The CLI parser
imports this module, so a module-scope deck import would let one broken deck
crash every ``klt`` command before it could emit a JSON error.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from types import ModuleType
from typing import Any, cast

from .place_and_route_asap7 import RVT_LIBRARIES, RVT_LIBRARY_DEFAULTS
from .place_and_route_cell_libraries import _TAPCELL_CELLS
from .place_and_route_power_pins import _LIBRARY_RAILS

Layer = tuple[int, int]
_ASAP7_TAPCELL = str(cast(dict[str, Any], RVT_LIBRARY_DEFAULTS["tapcell"])["master"])


@dataclass(frozen=True)
class SupplyProfile:
    """What the generator needs to know about one standard-cell library."""

    platform: str
    #: Regular expression ``provenance.pdk.name`` must fully match, and how
    #: the diagnostic spells it.
    variants: str
    expected_variants: str
    #: The family-level KLayout LEF/DEF map beside ``<variant>.map``.
    family_map: str
    rails: tuple[str, str]
    #: ``None`` for a library whose cells draw their own ties.
    tapcell_master: str | None
    #: ``(name, layer, label_layer)`` in fabrication order, gate first.
    levels: tuple[tuple[str, Layer, Layer | None], ...]
    #: ``(name, layer)``; cut ``i`` joins level ``i`` to level ``i + 1``.
    cuts: tuple[tuple[str, Layer], ...]
    strap_layers: tuple[str, ...]
    active: Layer
    nwell: Layer
    tap_layer: Layer
    #: ``(ties[] key, layer)`` telling a tap from the other diffusion of its
    #: region; ``None`` when ``tap_layer`` is a dedicated tap layer.
    well_tap: tuple[str, Layer] | None
    substrate_tap: tuple[str, Layer] | None


def _drawn(layer: Layer | None) -> Layer:
    """A deck layer a tie convention rests on: the deck must declare it."""
    assert layer is not None
    return layer


def _name(deck_module: ModuleType, layer: Layer) -> str:
    return str(deck_module.LAYER_NAMES[layer]).removesuffix(".drawing")


def _profile(
    deck_module: ModuleType,
    library: str,
    *,
    platform: str,
    variants: str,
    expected_variants: str,
    family_map: str,
    tapcell_master: str | None,
    tap_layer: Layer,
    well_tap: tuple[str, Layer] | None,
    substrate_tap: tuple[str, Layer] | None,
    cut_names: tuple[str, ...] | None = None,
    label_datatype: int | None = None,
    local: tuple[tuple[str, Layer, str, Layer], ...] = (),
) -> SupplyProfile:
    """``local`` lists the conductors between the gate and the first metal as
    ``(level, layer, cut below it, cut layer)``."""
    deck = deck_module.EXTRACTION_DECK
    labels = deck.metal_labels
    if label_datatype is not None:
        labels = tuple((layer, label_datatype) for layer, _ in deck.metals)
    metals = [
        (_name(deck_module, metal), metal, label)
        for metal, label in zip(deck.metals, labels, strict=True)
    ]
    cut_layers = (deck.contact, *deck.vias)
    names = cut_names or tuple(_name(deck_module, cut) for cut in cut_layers)
    return SupplyProfile(
        platform=platform,
        variants=variants,
        expected_variants=expected_variants,
        family_map=family_map,
        rails=_LIBRARY_RAILS[library],
        tapcell_master=tapcell_master,
        levels=(
            ("poly", deck.poly, deck.poly_label),
            *((name, layer, None) for name, layer, _, _ in local),
            *metals,
        ),
        cuts=(
            *((cut_name, cut) for _, _, cut_name, cut in local),
            *zip(names, cut_layers, strict=True),
        ),
        strap_layers=tuple(name for name, _, _ in metals),
        active=deck.active,
        nwell=deck.nwell,
        tap_layer=tap_layer,
        well_tap=well_tap,
        substrate_tap=substrate_tap,
    )


def _sky130(library: str) -> SupplyProfile:
    from .decks import sky130

    return _profile(
        sky130,
        library,
        platform="Sky130",
        variants="sky130[AB]",
        expected_variants="sky130A or sky130B",
        family_map="sky130.map",
        tapcell_master=_TAPCELL_CELLS[library][0],
        tap_layer=_drawn(sky130.EXTRACTION_DECK.tap),
        well_tap=None,
        substrate_tap=None,
        cut_names=("licon1", "mcon", "via1", "via2", "via3", "via4"),
    )


def _gf180mcu(library: str) -> SupplyProfile:
    from .decks import gf180mcu

    deck = gf180mcu.EXTRACTION_DECK
    return _profile(
        gf180mcu,
        library,
        platform="gf180mcu",
        variants="gf180mcu[A-D]",
        expected_variants="gf180mcuA, B, C or D",
        family_map="gf180mcu.map",
        tapcell_master=_TAPCELL_CELLS[library][0],
        tap_layer=deck.active,
        well_tap=("tap_requires", _drawn(deck.tap_nplus)),
        substrate_tap=("tap_requires", _drawn(deck.tap_pplus)),
    )


def _ihp(
    deck_module: ModuleType,
    library: str,
    process: str,
    label_datatype: int | None = None,
) -> SupplyProfile:
    deck = deck_module.EXTRACTION_DECK
    return _profile(
        deck_module,
        library,
        platform=process.upper(),
        variants=f"ihp-{process}",
        expected_variants=f"ihp-{process}",
        family_map=f"{process}.map",
        tapcell_master=None,
        tap_layer=deck.active,
        well_tap=("tap_excludes", _drawn(deck.tap_pplus)),
        substrate_tap=("tap_requires", _drawn(deck.tap_pplus)),
        label_datatype=label_datatype,
    )


def _sg13g2(library: str) -> SupplyProfile:
    from .decks import sg13g2

    return _ihp(sg13g2, library, "sg13g2")


def _sg13cmos5l(library: str) -> SupplyProfile:
    from .decks import sg13cmos5l

    return _ihp(sg13cmos5l, library, "sg13cmos5l", label_datatype=25)


def _asap7(library: str) -> SupplyProfile:
    from .decks import asap7

    deck = asap7.EXTRACTION_DECK
    return _profile(
        asap7,
        library,
        platform="ASAP7",
        variants="asap7[A-Za-z0-9_]*",
        expected_variants="an asap7 variant",
        family_map="asap7.map",
        tapcell_master=_ASAP7_TAPCELL,
        tap_layer=deck.active,
        well_tap=("tap_requires", _drawn(deck.nselect)),
        substrate_tap=("tap_requires", _drawn(deck.pselect)),
        local=(("LISD", _drawn(deck.lisd), "SDT", _drawn(deck.sd_contact)),),
    )


_BUILDERS: dict[str, Callable[[str], SupplyProfile]] = {
    "sky130_fd_sc_hd": _sky130,
    "gf180mcu_fd_sc_mcu7t5v0": _gf180mcu,
    "gf180mcu_fd_sc_mcu9t5v0": _gf180mcu,
    "sg13g2_stdcell": _sg13g2,
    "sg13cmos5l_stdcell": _sg13cmos5l,
    **dict.fromkeys(("asap7sc7p5t_28", *RVT_LIBRARIES), _asap7),
}
#: The libraries with a verified tap convention, listed without loading a deck.
SUPPLY_LIBRARIES: tuple[str, ...] = tuple(_BUILDERS)


def supply_profile(library: str) -> SupplyProfile | None:
    """``library``'s profile, or ``None`` when no tap convention is verified."""
    builder = _BUILDERS.get(library)
    return None if builder is None else builder(library)
