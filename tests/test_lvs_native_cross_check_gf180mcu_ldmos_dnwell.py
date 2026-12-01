"""Curated vs. native ``gf180mcu.lvs`` on N-LDMOS and DNWELL (issue #8438).

The foundry runset subtracts DNWELL from the N-LDMOS gate/source/drain
derivations (``mos_derivations.lvs`` lines 109-113). The curated deck now
does the same (``MOSFlavour.exclude_layers``). Both must agree on the device
count wherever DNWELL sits: zero when it covers the device, unchanged when
it only sits closer than MDN.14's 6 um (a DRC violation, not an extraction
change).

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


def _counts(layout, tmp_path: Path, name: str) -> tuple[int, int]:
    path = _write_gds(layout, tmp_path / f"{name}.gds")
    curated = run_extract(path, "gf180mcu", output=str(tmp_path / f"{name}.spice"))
    native = _run_native(path)
    return sum(curated["device_counts"].values()), native["device_count"]


@pytest.mark.parametrize("mirrored", [False, True])
@pytest.mark.parametrize("dnwell", [False, True], ids=["absent", "covering"])
def test_single_finger_ldnmos_dnwell_count_matches_native(tmp_path, mirrored, dnwell):
    layout = make_ldmos_layout("n", mirrored=mirrored)
    if dnwell:
        _add_dnwell(layout, -2.5, -2.5, 5, 3)
    expected = 0 if dnwell else 1
    assert _counts(layout, tmp_path, "single") == (expected, expected)


@pytest.mark.parametrize(
    ("gap", "expected"),
    [(None, 2), ("cover", 0), (5.995, 2), (6.000, 2), (6.005, 2)],
    ids=["absent", "covering", "5.995um", "6.000um", "6.005um"],
)
def test_two_finger_spacing_controls_match_native(tmp_path, gap, expected):
    """The operator's five controls: only overlap changes either count."""
    assert _counts(_spacing_layout(gap), tmp_path, "pcell") == (expected, expected)


@pytest.mark.parametrize("mirrored", [False, True])
@pytest.mark.parametrize(
    ("thickness", "expected"),
    [(0.735, 0), (0.74, 0), (0.745, 2), (1.0, 2)],
)
def test_dnwell_stripe_crossing_gate_matches_native(
    tmp_path, thickness, expected, mirrored
):
    """The foundry's +-0.37 um close bridges a stripe of 0.74 um or less."""
    layout = _add_dnwell(_wide_ldmos(4.0, mirrored), -2.0, 1.5, 5.0, 1.5 + thickness)
    assert _counts(layout, tmp_path, "stripe") == (expected, expected)
