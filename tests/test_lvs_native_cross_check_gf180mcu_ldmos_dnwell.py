"""Curated vs. native ``gf180mcu.lvs`` on N-LDMOS and DNWELL (issue #8438).

The foundry runset subtracts DNWELL from the N-LDMOS gate/source/drain
derivations (``mos_derivations.lvs`` lines 109-113). The curated deck now
does the same (``MOSFlavour.exclude_layers``). Both extractors must agree on the
widths of the surviving fingers. DNWELL overlap can remove, narrow, or split them.
A spacing violation alone leaves their widths unchanged.

A sibling of ``test_lvs_native_extraction_cross_check_gf180mcu.py``, which
sits at its file-size ceiling; it reuses that module's availability gate
and native runner, and skips without a ``klayout`` binary and gf180mcuD.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from helpers.gf180mcu_ldmos import make_ldmos_layout
from klayout_tools.extract import run_extract
from test_extract_gf180mcu_ldmos_dnwell import (
    _BOTTOM_OVERLAPS,
    _CROSSING,
    _add_dnwell,
    _spacing_layout,
    _wide_ldmos,
)
from test_lvs_native_extraction_cross_check_gf180mcu import (
    _SKIP_NO_GF180MCU_LVS_CROSS_CHECK,
    _run_native,
    _write_gds,
)

pytestmark = _SKIP_NO_GF180MCU_LVS_CROSS_CHECK


def _assert_widths_match(layout, tmp_path: Path, name: str, widths: list[float]):
    path = _write_gds(layout, tmp_path / f"{name}.gds")
    curated = run_extract(path, "gf180mcu", output=str(tmp_path / f"{name}.spice"))
    native = _run_native(path)
    assert (
        sum(curated["device_counts"].values()) == native["device_count"] == len(widths)
    )
    assert sorted(d["params"]["w_um"] for d in curated["devices"]) == pytest.approx(
        widths
    )
    assert sorted(d["params"]["W"] for d in native["devices"]) == pytest.approx(widths)


@pytest.mark.parametrize("mirrored", [False, True])
@pytest.mark.parametrize("dnwell", [False, True], ids=["absent", "covering"])
def test_single_finger_ldnmos_dnwell_matches_native(tmp_path, mirrored, dnwell):
    layout = make_ldmos_layout("n", mirrored=mirrored)
    if dnwell:
        _add_dnwell(layout, -2.5, -2.5, 5, 3)
    _assert_widths_match(layout, tmp_path, "single", [] if dnwell else [1.0])


@pytest.mark.parametrize(
    "gap",
    [None, "cover", 5.995, 6.000, 6.005],
    ids=["absent", "covering", "5.995um", "6.000um", "6.005um"],
)
def test_two_finger_spacing_controls_match_native(tmp_path, gap):
    widths = [] if gap == "cover" else [4.0, 4.0]
    _assert_widths_match(_spacing_layout(gap), tmp_path, "pcell", widths)


@pytest.mark.parametrize("mirrored", [False, True])
@pytest.mark.parametrize("case", sorted(_CROSSING))
def test_dnwell_stripe_crossing_gate_matches_native(tmp_path, case, mirrored):
    """The foundry's +-0.37 um close bridges a stripe of 0.74 um or less."""
    thickness, widths = _CROSSING[case]
    layout = _add_dnwell(_wide_ldmos(4.0, mirrored), -2.0, 1.5, 5.0, 1.5 + thickness)
    _assert_widths_match(layout, tmp_path, "stripe", widths)


@pytest.mark.parametrize(("covered_um", "expected_w"), _BOTTOM_OVERLAPS)
def test_dnwell_over_bottom_width_matches_native(tmp_path, covered_um, expected_w):
    layout = _add_dnwell(_wide_ldmos(4.0, False), -2.0, -1.0, 5.0, covered_um)
    _assert_widths_match(layout, tmp_path, "bottom", [expected_w])
