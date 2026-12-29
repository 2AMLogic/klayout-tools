"""``mos_array``'s dummy knobs and dummy-device marker (issues #491, #11783).

Split out of ``mos_array.py`` (file-size ratchet). Declares the caller-facing
``dummy``/``dummy_rows``/``dummy_marker``/``dummy_ports`` params plus the
hidden, harness-resolved ``dummy_layer``/``dummy_present`` pair, and draws
the PDK dummy-device marker. The placement itself lives in
:func:`klayout_tools.gen_mos_array_dummy._mos_array_dummy_cells`.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ._common_params import declare_dummy_marker_params

if TYPE_CHECKING:
    from ._mos_array_attrs import _MosArrayAttrs


def declare_mos_array_dummy_params(pcell: Any, kdb: Any) -> None:
    """Declare the four dummy knobs and the hidden marker layer."""
    pcell.param(
        "dummy",
        pcell.TypeInt,
        "Dummy unit-device columns added on each side of the array",
        default=1,
    )
    pcell.param(
        "dummy_rows",
        pcell.TypeInt,
        "Dummy unit-device rows added below and above the array, each spanning "
        "the real and dummy columns, so with dummy >= 1 they close a ring with "
        "corners: (rows+2*dummy_rows) x (cols+2*dummy) units are drawn "
        "(issue #11783). 0 (default) draws none",
        default=0,
    )
    pcell.param(
        "dummy_marker",
        pcell.TypeBoolean,
        "Cover each dummy unit's gate with the PDK's dummy-device marker so "
        "`klt extract` drops it. False leaves the marker off, so dummies "
        "extract as ordinary devices that an LVS schematic can list as tied "
        "off; device_count still counts the rows x cols array only "
        "(issue #11783). True (default) draws it",
        default=True,
    )
    pcell.param(
        "dummy_ports",
        pcell.TypeBoolean,
        "Report the dummy units' S/D/G as D<k>_S/D<k>_D/D<k>_G ports "
        "(series fingers: D<k>_S<n>/D<k>_D<n>/D<k>_G<n>) so a "
        "gen-compose request can tie them off. False (default) "
        "reports only the real units' ports, byte-for-byte as before "
        "(issue #2904)",
        default=False,
    )
    pcell.param(
        "dummy_layer",
        pcell.TypeLayer,
        "PDK dummy-device marker drawing layer, covering each dummy "
        "unit device's gate footprint (only used when dummy_present)",
        default=kdb.LayerInfo(0, 0),
        hidden=True,
    )
    declare_dummy_marker_params(pcell)


def _insert_dummy_markers(
    pcell: _MosArrayAttrs,
    cell: Any,
    layout: Any,
    info: dict[str, Any],
    unit_boxes: dict[str, list[tuple[float, float, float, float]]],
    dbu: float,
) -> None:
    """Dummy-device marker (issue #491): drawn only over dummy_cells' gate
    footprint (unit_boxes["poly"], the exact geometry `klt extract`'s
    nfet_gate/pfet_gate regions are built from) -- never over a real cell --
    so the deck's existing dummy-suppression guards (#295/#462) drop these
    gates from the extracted netlist instead of reporting them as unmatched
    devices under `klt lvs`. ``dummy_marker=False`` (#11783) leaves it off, so
    the dummies extract as ordinary devices."""
    wanted = pcell.dummy_present and pcell.dummy_marker
    if not wanted or not info["dummy_cells"]:
        return
    from klayout_tools.gen import _insert_boxes

    li_dummy = layout.layer(pcell.dummy_layer)
    for c in info["dummy_cells"]:
        _insert_boxes(cell, li_dummy, dbu, unit_boxes["poly"], c["x0_um"], c["y0_um"])
