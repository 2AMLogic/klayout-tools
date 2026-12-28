"""gf180mcu's 3.3 V junction diodes -- `diode_nd2ps_03v3` and `diode_pd2nw_03v3`
(issue #9873).

`diode_derivations.lvs` tells the 3.3 V diodes from the 6 V ones only by the
voltage predicate: ``ncomp_lv = ncomp.not(v5_xtor).not(dualgate)``, and the same
for ``pcomp_lv``. So these carry the same terminals as the ``_06v0`` classes in
:mod:`.gf180mcu`, with ``Dualgate`` (55/0) and ``v5_xtor`` (112/1) in the
diffusion terminal's ``excludes`` rather than ``requires``.
:data:`DIODES_03V3` is spliced into that deck's ``diodes`` beside the 6 V pair,
which stays in the primary module. A size-split: the primary module sits at its
file-size ceiling, and this one never imports it back.

Provenance: this module is listed in ``gf180mcu.DRC_RULE_SOURCES``, so
``provenance.deck.content_hash`` covers the device declarations made here.
"""

from __future__ import annotations

from . import DiodeDevice
from .gf180mcu_lvs_provenance import _gf180mcu_lvs_provenance

DIODES_03V3: tuple[DiodeDevice, ...] = (
    DiodeDevice(
        name="diode_nd2ps_03v3",  # gf180mcu_fd_pr__diode_nd2ps_03v3
        marker=(115, 5),  # diode_mk
        # Anode = the p-substrate; gf180mcu draws no mask for it, so the
        # device's own mark footprint (kept outside every well) stands in
        # and is tied to `substrate_net`.
        anode=None,
        anode_excludes=(
            (21, 0),  # Nwell  -- upstream's `diode_nd2ps_exclude` head term
            (12, 0),  # DNWELL -> the `_dn` deep-nwell variant
        ),
        cathode=(22, 0),  # Comp (n+ diffusion)
        cathode_requires=(
            (32, 0),  # Nplus    -- n+ doped (`ncomp`)
        ),
        cathode_excludes=(
            (21, 0),  # Nwell  -- n+ inside Nwell is a well tap, not this
            (12, 0),  # DNWELL -> the `_dn` deep-nwell variant
            (30, 0),  # Poly2   \
            (110, 5),  # RES_MK  | modelled subset of `diode_exclude`
            (127, 5),  # DRC_BJT /
            (55, 0),  # Dualgate -> the `_06v0` flavour
            (112, 1),  # v5_xtor -> upstream's 5V flavour
        ),
        provenance=_gf180mcu_lvs_provenance(
            "libs.tech/klayout/tech/lvs/rule_decks/diode_extraction.lvs",
            "gf180mcu_fd_pr__diode_nd2ps_03v3",
        ),
    ),
    DiodeDevice(
        name="diode_pd2nw_03v3",  # gf180mcu_fd_pr__diode_pd2nw_03v3
        marker=(115, 5),  # diode_mk
        anode=(22, 0),  # Comp (p+ diffusion)
        anode_requires=(
            (31, 0),  # Pplus    -- p+ doped (`pcomp`)
        ),
        anode_excludes=(
            (12, 0),  # DNWELL -> the `_dn` deep-nwell variant
            (30, 0),  # Poly2   \
            (110, 5),  # RES_MK  | modelled subset of `diode_exclude`
            (127, 5),  # DRC_BJT /
            (55, 0),  # Dualgate -> the `_06v0` flavour
            (112, 1),  # v5_xtor -> upstream's 5V flavour
        ),
        cathode=(21, 0),  # Nwell -- shares this deck's own well node
        cathode_excludes=(
            (12, 0),  # DNWELL -> the `_dn` deep-nwell variant
        ),
        provenance=_gf180mcu_lvs_provenance(
            "libs.tech/klayout/tech/lvs/rule_decks/diode_extraction.lvs",
            "gf180mcu_fd_pr__diode_pd2nw_03v3",
        ),
    ),
)
