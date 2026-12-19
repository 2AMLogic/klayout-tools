"""``diff_pair``'s flanking dummy columns (issue #8609).

Split out of ``diff_pair.py`` (file-size ratchet). Declares the
caller-facing ``dummy``/``dummy_ports`` knobs plus the hidden,
harness-resolved ``dummy_layer``/``dummy_present`` pair
(``_device_layer_params`` already supplies both), and draws the PDK
dummy-device marker over each dummy's gate footprint -- the ``mos_array``
convention (issues #491, #2904). The placement itself lives in
:func:`klayout_tools.gen_diff_pair._diff_pair_layout`.
"""

from __future__ import annotations

from typing import Any

from ._common_params import declare_dummy_marker_params


def declare_diff_pair_dummy_params(pcell: Any, kdb: Any) -> None:
    """Declare ``dummy``, ``dummy_ports`` and the hidden marker layer."""
    pcell.param(
        "dummy",
        pcell.TypeInt,
        "Dummy unit-device columns added on each side of both rows, at the "
        "resolved column pitch, each covered by the PDK's dummy-device "
        "marker where the deck defines one so `klt extract` drops it "
        "(issue #8609). 0 (default) draws none",
        default=0,
    )
    pcell.param(
        "dummy_ports",
        pcell.TypeBoolean,
        "Report each dummy unit's S/D/G as D<k>_S/D<k>_D/D<k>_G ports (k "
        "from 0, row-major, left to right) so a gen-compose request can tie "
        "them off. False (default) reports only the active devices' ports "
        "(issue #8609)",
        default=False,
    )
    pcell.param(
        "dummy_layer",
        pcell.TypeLayer,
        "PDK dummy-device marker drawing layer, covering each dummy unit "
        "device's gate footprint (only used when dummy_present)",
        default=kdb.LayerInfo(0, 0),
        hidden=True,
    )
    declare_dummy_marker_params(pcell)


def draw_pcell_dummy_marks(pcell: Any, info: dict[str, Any]) -> None:
    """Draw the marker over each flanking dummy's gate footprint only, never
    an active one, so ``klt extract``'s dummy-suppression guards (#295/#462)
    drop exactly the dummies -- see the equivalent block in
    ``_MosArrayPCell.produce_impl`` (issue #491). A family with no marker
    role (``dummy_present`` false) or ``dummy=0`` draws nothing."""
    if not pcell.dummy_present or not info["dummy_cells"]:
        return
    from klayout_tools.gen import _insert_boxes

    li_dummy = pcell.layout.layer(pcell.dummy_layer)
    for c in info["dummy_cells"]:
        _insert_boxes(
            pcell.cell,
            li_dummy,
            pcell.layout.dbu,
            info["unit"]["boxes_um"]["poly"],
            c["x0_um"],
            c["y0_um"],
        )
