"""The ``npc`` cap sky130 asks around every poly contact (issues #2934, #11397).

sky130's ``licon.15`` wants ``npc`` 0.1um around every ``licon`` on ``poly``.
``klt gen`` draws that cap itself, so the curated deck can enforce the rule
on a generated cell: each generator that lands a licon on poly declares the
hidden ``npc_*`` PCell parameters (:func:`declare_npc_params`), the per-family
resolvers of :mod:`klayout_tools.gen_layer_params` fill them
(:func:`npc_layer_params`), and the PCell caps its cuts through
:func:`klayout_tools.gen._draw_npc_over_poly_contacts` -- ``mos_array`` and
``diff_pair`` since #2934, ``res_array`` in every flavour and ``esd_device``'s
``gate_contact`` stack since #11397. A
contact some other party lands on a bare-poly gate port is that party's to
cap (``docs/cli/gen.md``, ``gate_contact``).

Split out of :mod:`klayout_tools.gen_layer_params` and
:mod:`klayout_tools.gen_pcells._common_params` when #11397 gave
more generators the plumbing, to respect their per-file size ratchets.
This module imports nothing from the generators.
"""

from __future__ import annotations

from typing import Any

from .gen_layer_tables import PDK_ROLE_LAYERS

#: Margin (um) the ``npc`` box grows beyond each poly-contact licon (issue
#: #2934): 0.1um, sky130 rule ``licon.15`` from the PDK's ``sky130A.lydrc``
#: (``sky130A.tech``'s cifoutput grows only 0.095um; ``sky130A_mr.drc`` has
#: no such rule). A family absent here draws no ``npc``.
_PDK_NPC_MARGIN_UM: dict[str, float] = {"sky130": 0.1}

#: ``npc.2`` same-layer spacing (um); closer ``npc`` shapes are merged
#: (``sky130A_mr.drc`` marks it "should be manually merged").
_PDK_NPC_MIN_SPACE_UM: dict[str, float] = {"sky130": 0.27}


def npc_layer_params(family: str) -> dict[str, Any]:
    """The four hidden ``npc_*`` PCell params of ``family``: the layer, whether
    the family caps poly contacts at all (it has an ``npc`` role and a margin),
    and the margin and minimum spacing its caps are grown and merged with.
    A family without them resolves an absent layer, ``npc_present=False`` and
    zero margins, so its PCell draws nothing (issue #2934, #11397)."""
    import klayout.db as kdb

    pair = PDK_ROLE_LAYERS[family].get("npc")
    npc = kdb.LayerInfo(*pair) if pair is not None else None
    margin = _PDK_NPC_MARGIN_UM.get(family, 0.0)
    return {
        "npc_layer": npc if npc is not None else kdb.LayerInfo(0, 0),
        "npc_present": npc is not None and margin > 0,
        "npc_margin_um": margin if npc is not None else 0.0,
        "npc_min_space_um": _PDK_NPC_MIN_SPACE_UM.get(family, 0.0),
    }


def declare_npc_params(pcell: Any, kdb: Any) -> None:
    """Declare the ``npc_*`` hidden PCell parameters :func:`npc_layer_params`
    fills, on a generator that lands a licon on poly."""
    pcell.param(
        "npc_layer",
        pcell.TypeLayer,
        "npc drawing layer (only used when npc_present)",
        default=kdb.LayerInfo(0, 0),
        hidden=True,
    )
    pcell.param(
        "npc_present",
        pcell.TypeBoolean,
        "Whether npc_layer is a real layer this PDK family needs "
        "over each poly-contact licon",
        default=False,
        hidden=True,
    )
    pcell.param(
        "npc_margin_um",
        pcell.TypeDouble,
        "Harness-resolved margin npc grows beyond each poly-contact "
        "licon (only used when npc_present)",
        default=0.0,
        hidden=True,
    )
    pcell.param(
        "npc_min_space_um",
        pcell.TypeDouble,
        "Harness-resolved minimum npc spacing; closer shapes merge "
        "(only used when npc_present)",
        default=0.0,
        hidden=True,
    )
