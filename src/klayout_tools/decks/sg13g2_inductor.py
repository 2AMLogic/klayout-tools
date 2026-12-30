"""sg13g2's spiral-inductor recognition entries (issues #6726, #10071).

Kept out of ``sg13g2.py`` (file-size ratchet); that module hands
:data:`INDUCTOR` and :data:`INDUCTOR3` to ``EXTRACTION_DECK.inductors``.

Transcribed from IHP-Open-PDK ``5cccb161f7492697cfa52eb14dc03beb00bdca9e``
(the ``v0.3.0`` tag, the pin every other sg13g2 extraction rule uses),
``ihp-sg13g2/libs.tech/klayout/tech/lvs/rule_decks/``:

* ``layers_definitions.lvs`` -- ``ind_drw`` ``get_polygons(27, 0)``,
  ``ind_pin`` ``get_polygons(27, 2)``, ``ind_text`` ``labels(27, 25)``,
  ``text_drw`` ``labels(63, 0)``, ``topmetal1`` 126/0, ``topmetal2`` 134/0.
* ``ind_derivations.lvs`` -- the shared recognition: ``ind_core_`` is the
  top metal under ``ind_drw``; ``ind_ports_`` the ``ind_pin`` shapes on it
  that touch the marker's edge; ``LA``/``LB``/``LC`` (case-insensitive) pick
  the port pins. Then per family, by ``TEXT_0`` device text:
  ``inductor2*`` is a marker whose winding touches an ``LA`` and an ``LB``
  pin and has no ``LC`` pin (``ind2_mk ... .not_interacting(ind_port_lc)``);
  ``inductor3*`` is one whose winding touches an ``LA`` and an ``LB`` pin
  that lie on TopMetal1 (``ind_la_tm1``, ``ind_lb_tm1``) and an ``LC`` pin
  that lies on TopMetal2 (``ind_lc_tm2``) -- the symmetric winding's outer
  ends are TopMetal1 legs and its centre tap is brought out on TopMetal2.
  (Upstream's ``ind3_core`` line tests ``ind_lb_tm1`` twice; the evident
  intent -- the core touching all three restricted pins -- is what is
  transcribed.)
* ``ind_connections.lvs`` -- ``connect(ind_pin, topmetal2_con)`` in its
  ``inductor2`` section and ``connect(ind_pin, topmetal1_con)`` in its
  ``inductor3`` one. KLayout's ``connect`` is global and both families read
  the one ``ind_pin`` layer, so the two statements are not per family: every
  inductor pin joins routing on **both** top metals
  (``pins_join_every_winding``). The ``inductor2`` PCell draws its leads and
  pins on TopMetal1, except the one-turn ``type2`` on TopMetal2, and the
  ``inductor3`` tap pin is on TopMetal2.
* ``general_derivations.lvs`` -- ``topmetal{1,2}_con`` exclude ``ind_drw``:
  the winding is not conductor, which is what the extraction's winding cut
  reproduces (for recognised windings only).
* ``ind_extraction.lvs`` -- ``extract_devices(GeneralNTerminalExtractor.new(
  'inductor', 2), ...)`` and ``...('inductor3', 3)``: the two device classes
  these entries are named after, with two and three ports over the same
  ``ind*_sub`` substrate/well marker.
"""

from __future__ import annotations

from .extraction_inductor import InductorDevice
from .rules import RuleProvenance

_PIN = "5cccb161f7492697cfa52eb14dc03beb00bdca9e"
_RULE_DECK = "ihp-sg13g2/libs.tech/klayout/tech/lvs/rule_decks/"

INDUCTOR = InductorDevice(
    name="inductor",
    marker=(27, 0),  # Ind.drawing
    pin=(27, 2),  # Ind.pin
    pin_label=(27, 25),  # Ind.text (LA / LB / LC)
    device_text=(63, 0),  # TEXT_0 (`inductor2`)
    windings=((126, 0), (134, 0)),  # TopMetal1.drawing, TopMetal2.drawing
    port_metal=(134, 0),  # TopMetal2.drawing
    pins_join_every_winding=True,  # and TopMetal1: connect() is global
    provenance=RuleProvenance(
        source_repo="IHP-GmbH/IHP-Open-PDK",
        source_path=_RULE_DECK + "ind_derivations.lvs",
        rule_id="inductor",
        commit=_PIN,
    ),
)

INDUCTOR3 = InductorDevice(
    name="inductor3",
    marker=(27, 0),  # Ind.drawing
    pin=(27, 2),  # Ind.pin
    pin_label=(27, 25),  # Ind.text (LA / LB / LC)
    device_text=(63, 0),  # TEXT_0 (`inductor3`)
    windings=((126, 0), (134, 0)),  # TopMetal1.drawing, TopMetal2.drawing
    port_metal=(126, 0),  # TopMetal1.drawing (connect(ind_pin, topmetal1_con))
    pins_join_every_winding=True,  # and TopMetal2: connect() is global
    device_text_glob="inductor3*",
    centre_tap=True,
    port_a_metal=(126, 0),  # ind_la_tm1 = ind_port_la.and(topmetal1)
    port_b_metal=(126, 0),  # ind_lb_tm1 = ind_port_lb.and(topmetal1)
    centre_tap_metal=(134, 0),  # ind_lc_tm2 = ind_port_lc.and(topmetal2)
    provenance=RuleProvenance(
        source_repo="IHP-GmbH/IHP-Open-PDK",
        source_path=_RULE_DECK + "ind_derivations.lvs",
        rule_id="inductor3",
        commit=_PIN,
    ),
)
