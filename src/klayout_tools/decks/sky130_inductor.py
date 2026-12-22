"""sky130's spiral-inductor recognition entries (issue #10072).

Kept out of ``sky130.py`` (file-size ratchet); that module hands
:data:`INDUCTOR` and :data:`INDUCTOR3` to ``EXTRACTION_DECK.inductors``.

**A klt convention, not a sky130 device rule.** sky130 characterises three
fixed coils (``sky130_fd_pr__ind_03_90``, ``_05_125`` and ``_05_220``, each
``a b ct sub``); its magic tech file lists them under "devices that are not
extracted but are represented only by script-generated subcells in the
PDK", and ``sky130.lvs`` (``efabless/sky130_klayout_pdk``,
``tech/sky130/lvs/sky130.lvs``) tells them apart by geometry -- the turns
and inner diameter of ``met2.and(inductor)`` -- with every
``extract_devices(InductorExtractor...)`` line commented out. Nothing in the
PDK recognises an arbitrary spiral from a marker, so these entries define
how ``klt`` does: the marker/pin/label rule IHP's ``ind_derivations.lvs``
uses (:class:`~klayout_tools.decks.InductorDevice`; issues #6726, #10071),
drawn on the PDK's own ``inductor.*`` layer family. A generated winding is
therefore not one of the characterized ``sky130_fd_pr__ind_*`` devices.

Layers, read from the pinned install's ``libs.tech/klayout/tech/sky130A.lyp``
(open_pdks ``c6d73a35f524070e85faff4a6a9eef49553ebc2b``, the pin
``sky130.py`` cites; ``sky130_klayout_pdk``'s own ``tech/sky130/sky130.lyp``
carries the same five entries):

* ``inductor.drawing`` 82/24 -- the marker. ``sky130.lvs`` reads this layer
  as ``inductor = polygons(82, 24)`` and subtracts it from ``met2_con`` and
  ``met3_con``: the same winding cut ``klt extract`` performs. The native
  ``sky130.lydrc`` defines the layer and checks no rule on it.
* ``inductor.term1`` 82/26 -- every terminal's pin rectangle. The layer map
  also carries ``inductor.term2`` 82/27 and ``inductor.term3`` 82/28, which
  klt leaves to the PDK's own cells: an entry reads one pin layer, and the
  ``LA``/``LB``/``LC`` labels, not the layer, tell the terminals apart.
* ``inductor.label`` 82/25 -- the ``LA``/``LB``/``LC`` pin labels and the
  ``inductor2``/``inductor3`` device text at the marker's centre. sky130
  has no general text layer for the family (IHP's ``TEXT`` 63/0), so both
  kinds of label share the family's own label layer.

The winding is ``met5.drawing`` 72/20 over a ``met4.drawing`` 71/20
underpass: the top pair the ``spiral_inductor`` generator draws by default,
and sky130's thickest metal. ``sky130.lvs`` reads its coil geometry on
met2/met3, which is not transcribed. No ``klt drc`` rule reads 82/24-82/28
and no other entry of this deck does (the nearest, ``pnp.drawing`` 82/44 and
``capacitor.drawing`` 82/64, share only the layer number); none of the
GDS/OASIS fixtures under ``tests/`` draws one. These entries carry no
``provenance``: nothing here is transcribed from an upstream device rule.
"""

from __future__ import annotations

from .extraction_inductor import InductorDevice

INDUCTOR = InductorDevice(
    name="inductor",
    marker=(82, 24),  # inductor.drawing
    pin=(82, 26),  # inductor.term1
    pin_label=(82, 25),  # inductor.label (LA / LB / LC)
    device_text=(82, 25),  # inductor.label (`inductor2`)
    windings=((72, 20), (71, 20)),  # met5.drawing, met4.drawing
    port_metal=(72, 20),  # met5.drawing
)

INDUCTOR3 = InductorDevice(
    name="inductor3",
    marker=(82, 24),  # inductor.drawing
    pin=(82, 26),  # inductor.term1
    pin_label=(82, 25),  # inductor.label (LA / LB / LC)
    device_text=(82, 25),  # inductor.label (`inductor3`)
    windings=((72, 20), (71, 20)),  # met5.drawing, met4.drawing
    port_metal=(71, 20),  # met4.drawing -- the outer ends leave on the underpass
    device_text_glob="inductor3*",
    centre_tap=True,
    port_a_metal=(71, 20),  # met4.drawing
    port_b_metal=(71, 20),  # met4.drawing
    centre_tap_metal=(72, 20),  # met5.drawing -- the tap leaves on the winding
)
