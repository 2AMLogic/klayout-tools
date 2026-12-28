"""sg13cmos5l's spiral-inductor recognition entries (issue #10072).

Kept out of ``sg13cmos5l.py`` (file-size ratchet); that module hands
:data:`INDUCTOR` and :data:`INDUCTOR3` to ``EXTRACTION_DECK.inductors``.

cmos5l's LVS deck extracts the same two inductor families sg13g2's does
(``inductor2`` and ``inductor3``, issues #6726 and #10071), on the same
``IND`` layers, over a shorter metal stack. Read from the pinned sources:

* ``IHP-GmbH/ihp-sg13cmos5l`` at ``607e18d4bd9214a52575c194b4181ef449f9252f``
  (the commit ``sg13cmos5l.py`` pins; archived 2026-09-23, now the
  ``ihp-sg13cmos5l/`` subtree of IHP-Open-PDK),
  ``libs.tech/klayout/tech/lvs/sg13cmos5l.lvs``: its "CMOS5L STACK
  OVERRIDES" block rebinds the metals a coil is built from, because cmos5l
  has no TopMetal2 -- ``ind_wind = topmetal1``, ``ind_cross =
  metal4.join(metal3)``, ``ind_wind_con = [topmetal1_con]`` and
  ``ind_cross_con = [metal4_con.not(ind_drw), metal3_con.not(ind_drw)]``
  ("See SG13CMOS5L_os_layout_rules.pdf section 6.6, Fig. 6.9") -- and it
  ``%include``s ``rule_decks/ind_derivations.lvs``, ``ind_connections.lvs``
  (through ``devices_connections.lvs``) and ``ind_extraction.lvs``.
* Those three rule decks and ``layers_definitions.lvs`` are symlinks into a
  sibling ``ihp-sg13g2`` checkout at the commit ``.github/ihp-sg13g2.ref``
  pins, ``d2cc0355f26235c777dfcc6867b390fa1e78083f`` of
  ``IHP-GmbH/IHP-Open-PDK`` -- the pin ``sg13cmos5l.py``'s
  ``_cmos5l_shared_g2_provenance`` already cites. There ``ind_drw`` is
  ``get_polygons(27, 0)``, ``ind_pin`` ``get_polygons(27, 2)``, ``ind_text``
  ``labels(27, 25)`` and ``text_drw`` ``labels(63, 0)``; the shared
  recognition takes the core from ``ind_wind.join(ind_cross)``, and
  ``inductor3``'s ``LA``/``LB`` pins from ``ind_cross`` (``ind_la_cross``,
  ``ind_lb_cross``) and its ``LC`` pin from ``ind_wind`` (``ind_lc_wind``).
* ``libs.tech/klayout/tech/sg13cmos5l.lyp``: ``IND.drawing`` 27/0,
  ``IND.pin`` 27/2, ``IND.text`` 27/25, ``TEXT.drawing`` 63/0,
  ``Metal3.drawing`` 30/0, ``Metal4.drawing`` 50/0 and ``TopMetal1.drawing``
  126/0 -- none on ``cmos5l_forbidden_check.lvs``'s list.

``windings`` is ``ind_wind`` plus ``ind_cross``, so Metal4 or Metal3 routing
under a recognised marker is coil metal and is cut like the winding. klt
takes one ``port_metal`` per entry, so ``inductor3``'s outer ends are
recognised on Metal4 -- the underpass the ``spiral_inductor`` generator
draws under TopMetal1 -- and a coil whose outer ends leave on Metal3 is not
recognised.
"""

from __future__ import annotations

from .extraction_inductor import InductorDevice
from .rules import RuleProvenance

_PIN = "d2cc0355f26235c777dfcc6867b390fa1e78083f"
_RULE_DECK = "ihp-sg13g2/libs.tech/klayout/tech/lvs/rule_decks/"

INDUCTOR = InductorDevice(
    name="inductor",
    marker=(27, 0),  # IND.drawing
    pin=(27, 2),  # IND.pin
    pin_label=(27, 25),  # IND.text (LA / LB / LC)
    device_text=(63, 0),  # TEXT.drawing (`inductor2`)
    windings=(
        (126, 0),
        (50, 0),
        (30, 0),
    ),  # TopMetal1, Metal4, Metal3 (ind_wind, ind_cross)
    port_metal=(126, 0),  # TopMetal1.drawing (ind_wind_con)
    provenance=RuleProvenance(
        source_repo="IHP-GmbH/IHP-Open-PDK",
        source_path=_RULE_DECK + "ind_derivations.lvs",
        rule_id="inductor",
        commit=_PIN,
    ),
)

INDUCTOR3 = InductorDevice(
    name="inductor3",
    marker=(27, 0),  # IND.drawing
    pin=(27, 2),  # IND.pin
    pin_label=(27, 25),  # IND.text (LA / LB / LC)
    device_text=(63, 0),  # TEXT.drawing (`inductor3`)
    windings=((126, 0), (50, 0), (30, 0)),  # TopMetal1, Metal4, Metal3
    port_metal=(50, 0),  # Metal4.drawing (ind_cross_con)
    device_text_glob="inductor3*",
    centre_tap=True,
    port_a_metal=(50, 0),  # ind_la_cross = ind_port_la.and(ind_cross), Metal4
    port_b_metal=(50, 0),  # ind_lb_cross, Metal4
    centre_tap_metal=(126, 0),  # ind_lc_wind = ind_port_lc.and(ind_wind)
    provenance=RuleProvenance(
        source_repo="IHP-GmbH/IHP-Open-PDK",
        source_path=_RULE_DECK + "ind_derivations.lvs",
        rule_id="inductor3",
        commit=_PIN,
    ),
)
