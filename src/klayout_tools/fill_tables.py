"""The layer tables behind ``klt fill --pdk sky130`` / ``gf180mcu``: which
fill layer each drawing layer maps to, and the markers fill never enters.

The IHP presets (``--pdk ihp-sg13g2`` / ``ihp-sg13cmos5l``) carry per-layer
spacing, sizes and density limits and live in :mod:`fill_presets_ihp`.
"""

from __future__ import annotations

# drawing (layer, datatype) -> fill (layer, datatype).
#
# sky130: fill layers cited from the sky130 klayout DRC deck's density rules
# (li1fill 56/28, m1fill 36/28, m2fill 41/28, m3fill 34/28, m4fill 51/28,
# m5fill 59/28; see docs/cli/drc.md "density"). Drawing layers are the
# sky130 ``*.drawing`` purposes used throughout ``decks/sky130.py``.
_SKY130_FILL: dict[tuple[int, int], tuple[int, int]] = {
    (67, 20): (56, 28),  # li1
    (68, 20): (36, 28),  # met1
    (69, 20): (41, 28),  # met2
    (70, 20): (34, 28),  # met3
    (71, 20): (51, 28),  # met4
    (72, 20): (59, 28),  # met5
}

# gf180mcu: ``<Layer>_Dummy`` is datatype 4 on the drawing layer number, per
# the PDK's own ``gf180mcu.lyp`` (COMP_Dummy 22/4, Poly2_Dummy 30/4,
# Metal1_Dummy 34/4, Metal2_Dummy 36/4, Metal3_Dummy 42/4, Metal4_Dummy 46/4,
# Metal5_Dummy 81/4, MetalTop_Dummy 53/4); drawing is datatype 0.
_GF180_FILL: dict[tuple[int, int], tuple[int, int]] = {
    (22, 0): (22, 4),  # COMP
    (30, 0): (30, 4),  # Poly2
    (34, 0): (34, 4),  # Metal1
    (36, 0): (36, 4),  # Metal2
    (42, 0): (42, 4),  # Metal3
    (46, 0): (46, 4),  # Metal4
    (81, 0): (81, 4),  # Metal5
    (53, 0): (53, 4),  # MetalTop
}

FILL_LAYERS: dict[str, dict[tuple[int, int], tuple[int, int]]] = {
    "sky130": _SKY130_FILL,
    "gf180mcu": _GF180_FILL,
}

# Dummy-exclude markers (gf180mcu DRM section 10.8, NDMY 111/5, PMNDMY 152/5,
# per ``gf180mcu.lyp``): fill never enters them.
_EXCLUDE_MARKERS: dict[str, list[tuple[int, int]]] = {
    "sky130": [],
    "gf180mcu": [(111, 5), (152, 5)],
}
