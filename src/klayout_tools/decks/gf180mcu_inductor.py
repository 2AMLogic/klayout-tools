"""gf180mcu's spiral-inductor recognition entries (issue #10072).

Kept out of ``gf180mcu.py`` (file-size ratchet); that module hands
:data:`INDUCTOR` and :data:`INDUCTOR3` to ``EXTRACTION_DECK.inductors``.

**A klt convention, not a gf180mcu device rule.** The PDK reserves an
inductor marker layer, ``IND_MK`` 151/5, and checks only that layer's
geometry: ``drc/rule_decks/geom.rb`` runs ``offgrid_angle_check(ind_mk,
'ind_mk')`` on it, and ``dummy_comp.rb``/``dummy_poly2.rb`` keep dummy
``COMP`` and ``Poly2`` 3 µm away (``DCF.12``/``DPF.14``). Its LVS deck reads
the layer -- ``lvs/rule_decks/layers_definitions.lvs`` ``ind_mk =
polygons(151, 5)`` -- and no derivation or extraction uses it; the DRM
characterises no spiral. These entries define how ``klt`` recognises one
instead: the marker/pin/label rule IHP's ``ind_derivations.lvs`` uses
(:class:`~klayout_tools.decks.InductorDevice`; issues #6726, #10071), on the
PDK's marker plus two datatypes of klt's own on the same layer number.

Layers, read from the pinned install ``f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7``
(open_pdks, the commit ``gf180mcu.py``'s ``_GF180MCU_KLAYOUT_DRC_DECK_COMMIT``
cites), ``libs.tech/klayout/tech/gf180mcu.lyp`` and ``drc/generic_layers.rb``:

* ``IND_MK`` 151/5 -- the marker, the PDK's own layer. The generated marker
  is an axis-aligned box on the 5 nm grid, so the native checks pass it.
* 151/6 -- every terminal's pin rectangle. klt-reserved: the layer map
  assigns no purpose to layer 151 at datatype 6.
* 151/10 -- the ``LA``/``LB``/``LC`` pin labels and the ``inductor2``/
  ``inductor3`` device text at the marker's centre. klt-reserved; datatype
  10 is the PDK's own label purpose (``COMP_Label`` 22/10, ``Metal1_Label``
  34/10, ...), which ``gf180mcu.lyp`` does not define for layer 151.

The winding is ``Metal5`` 81/0 (the DRM's ``MetalTop``) over a ``Metal4``
46/0 underpass: the top pair the ``spiral_inductor`` generator draws by
default. No ``klt drc`` rule reads layer 151, no other entry of this deck
does (``PMNDMY`` 152/5 and ``WELL_DIODE_MK`` 153/51 are different layers),
and none of the GDS/OASIS fixtures under ``tests/`` draws it. These entries
carry no ``provenance``: nothing here is transcribed from an upstream
device rule.
"""

from __future__ import annotations

from .extraction_inductor import InductorDevice

INDUCTOR = InductorDevice(
    name="inductor",
    marker=(151, 5),  # IND_MK
    pin=(151, 6),  # klt-reserved on the IND_MK layer number
    pin_label=(151, 10),  # klt-reserved, the PDK's *_Label datatype (LA / LB / LC)
    device_text=(151, 10),  # ditto (`inductor2`)
    windings=((81, 0), (46, 0)),  # Metal5, Metal4
    port_metal=(81, 0),  # Metal5
)

INDUCTOR3 = InductorDevice(
    name="inductor3",
    marker=(151, 5),  # IND_MK
    pin=(151, 6),  # klt-reserved
    pin_label=(151, 10),  # klt-reserved (LA / LB / LC)
    device_text=(151, 10),  # ditto (`inductor3`)
    windings=((81, 0), (46, 0)),  # Metal5, Metal4
    port_metal=(46, 0),  # Metal4 -- the outer ends leave on the underpass
    device_text_glob="inductor3*",
    centre_tap=True,
    port_a_metal=(46, 0),  # Metal4
    port_b_metal=(46, 0),  # Metal4
    centre_tap_metal=(81, 0),  # Metal5 -- the tap leaves on the winding
)
