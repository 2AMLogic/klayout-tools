"""gf180mcu 6V native-Vt NMOS (`nfet_06v0_nvt`) MOS flavour via NAT (issue #8334).

Split out of `test_extract.py` (the per-file size ratchet forbids growing it).

The PDK runset derives the native gate as `ngate_nat = ngate_6v_n_dw.and(nat)`
(`mos_derivations.lvs` L101) and extracts it as `mos4('nfet_06v0_nvt')`
(`mos_extraction.lvs` L153). `ngate_6v_n_dw` is the Dualgate NMOS gate outside
`nwell OR dnwell_n`, so the curated flavour needs NAT (5/0) AND Dualgate
(55/0), outside both Nwell (21/0, `nfet_only`) and DNWELL (12/0,
`not_markers`).

Two geometries are known divergences from the runset that this issue
deliberately does not close (a recognition-policy change): NAT without
Dualgate and NAT under DNWELL both give *no MOS card* in the runset, while the
curated extractor falls through to an ordinary 3.3 V / 6 V NFET.
"""

from __future__ import annotations

from pathlib import Path

import klayout.db as kdb

from klayout_tools.extract import run_extract
from test_extract import _draw_gf180mcu_nmos, _make_pdk_install, _write_gds

NAT = (5, 0)
DUALGATE = (55, 0)
DNWELL = (12, 0)
NWELL = (21, 0)

_MARKER_BOX = kdb.Box(-500, -500, 3500, 1500)


def _bound_models(tmp_path, name, layout):
    path = _write_gds(layout, tmp_path / f"{name}.gds")
    root = _make_pdk_install(tmp_path, "gf180mcuD")
    report = run_extract(
        path,
        "gf180mcu",
        pdk_variant="gf180mcuD",
        pdk_root=root,
        output=str(tmp_path / f"{name}.spice"),
    )
    lines = [
        line
        for line in Path(report["netlist_path"]).read_text().splitlines()
        if line and line[0] in ("M", "X")
    ]
    return report, lines


def _single_gate_layout(markers) -> kdb.Layout:
    """One gf180mcu NMOS (`_draw_gf180mcu_nmos`) with every marker in
    ``markers`` drawn over the whole device."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    _draw_gf180mcu_nmos(top, layout, 0, "S", drain_label="D")
    for layer, datatype in markers:
        top.shapes(layout.layer(layer, datatype)).insert(_MARKER_BOX)
    return layout


def _models(lines):
    return sorted(line.split()[5] for line in lines)


def test_nat_dualgate_nfet_binds_native_model(tmp_path):
    """PDK native NMOS control: runset 6 V native."""
    report, lines = _bound_models(tmp_path, "nat", _single_gate_layout([NAT, DUALGATE]))
    assert report["device_counts"] == {"nfet": 1}
    assert _models(lines) == ["nfet_06v0_nvt"]


def test_dualgate_nfet_without_nat_stays_regular_6v(tmp_path):
    """NAT removed control: runset 6 V regular."""
    report, lines = _bound_models(tmp_path, "no_nat", _single_gate_layout([DUALGATE]))
    assert report["device_counts"] == {"nfet": 1}
    assert _models(lines) == ["nfet_06v0"]


def test_nat_dualgate_over_nwell_never_binds_native(tmp_path):
    """Nwell (21/0) excludes the native flavour (`nfet_only`): the device is a
    6 V PMOS, never `nfet_06v0_nvt`."""
    report, lines = _bound_models(
        tmp_path, "nwell", _single_gate_layout([NAT, DUALGATE, NWELL])
    )
    assert report["device_counts"] == {"pfet": 1}
    assert _models(lines) == ["pfet_06v0"]


def test_nat_dualgate_under_dnwell_falls_through_to_06v0(tmp_path):
    """DNWELL (12/0) excludes the native flavour (`not_markers`); the gate falls
    through to the `06v0` flavour like any DNWELL-enclosed Dualgate NMOS.

    Known divergence: the PDK runset emits *no MOS card* here
    (`ngate_6v_n_dw` is `.not(nwell OR dnwell_n)`)."""
    report, lines = _bound_models(
        tmp_path, "dnwell", _single_gate_layout([NAT, DUALGATE, DNWELL])
    )
    assert report["device_counts"] == {"nfet": 1}
    assert _models(lines) == ["nfet_06v0"]


def test_nat_without_dualgate_takes_default_3v3(tmp_path):
    """NAT without Dualgate is claimed by neither `06v0_nvt` nor `06v0`; it
    takes the default split and binds `nfet_03v3`.

    Known divergence: the PDK runset emits *no MOS card* here (`nat` is in
    `nmos_exclude`, `mos_derivations.lvs` L79, and the native gate needs
    `ngate_6v_n_dw`, L101)."""
    report, lines = _bound_models(tmp_path, "nat_only", _single_gate_layout([NAT]))
    assert report["device_counts"] == {"nfet": 1}
    assert _models(lines) == ["nfet_03v3"]


def _split_gate_layout(nat_box: kdb.Box) -> kdb.Layout:
    """Two NMOS gates on one Comp strip with a shared middle S/D (gates at
    x=1300..1700 and x=3300..3700), all under Dualgate, NAT at ``nat_box``."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")

    def d(layer, box):
        top.shapes(layout.layer(*layer)).insert(box)

    d((22, 0), kdb.Box(0, 0, 5000, 1000))  # Comp
    for gx in (1300, 3300):
        d((30, 0), kdb.Box(gx, -300, gx + 400, 1300))  # Poly2
    for name, cx in (("S", 500), ("M", 2500), ("D", 4500)):
        d((33, 0), kdb.Box(cx - 150, 300, cx + 150, 700))  # Contact
        d((34, 0), kdb.Box(cx - 350, 200, cx + 350, 800))  # Metal1
        top.shapes(layout.layer(34, 10)).insert(kdb.Text(name, kdb.Trans(cx, 500)))
    d(DUALGATE, kdb.Box(-500, -500, 5500, 1500))
    d(NAT, nat_box)
    return layout


def test_split_gate_nat_on_one_gate_classifies_per_gate(tmp_path):
    """NAT over only the first gate (it also covers part of the shared S/D):
    one `nfet_06v0_nvt` and one `nfet_06v0`. Classification is per gate
    (#5301); the shared diffusion does not decide it. Matches the runset's
    one native plus one regular 6 V."""
    report, lines = _bound_models(
        tmp_path, "split", _split_gate_layout(kdb.Box(1000, -500, 2000, 1500))
    )
    assert report["device_counts"] == {"nfet": 2}
    assert _models(lines) == ["nfet_06v0", "nfet_06v0_nvt"]


def test_nat_straddling_gate_claims_whole_gate(tmp_path):
    """NAT over only part of the first gate still claims that whole gate (the
    existing any-overlap straddle policy); the second gate stays regular."""
    report, lines = _bound_models(
        tmp_path, "straddle", _split_gate_layout(kdb.Box(1000, -500, 1500, 1500))
    )
    assert report["device_counts"] == {"nfet": 2}
    assert _models(lines) == ["nfet_06v0", "nfet_06v0_nvt"]
