"""gf180mcu: a recognised resistor's heads are not a diode near miss (#9427).

`klt extract`'s diode near-miss detector (issue #2365) reports n+ (or p+ in
Nwell) diffusion with a contact and no `diode_mk` as "geometry that extracted
as no device at all". The two heads of an `nplus_u`/`pplus_u` resistor
(issue #9403; fixtures from `test_extract_gf180mcu_unsalicided_resistors`)
have exactly that shape, but they are the `C` terminals of an extracted
resistor. The detector now counts them as claimed, the way it counts a MOS
island and well/substrate taps -- and nothing else: bare implanted diffusion
drawn beside a resistor is still reported.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from test_extract_gf180mcu_unsalicided_resistors import (
    _COMP,
    _NPLUS,
    _PPLUS,
    _RHO,
    _box_um,
    _extract,
    _fixture_for,
    _npolyf,
    _one_device,
)

#: diffusion class -> the diode class its unmarked heads are a near miss of
_NEAR_MISS_DIODE = {"nplus_u": "diode_nd2ps_06v0", "pplus_u": "diode_pd2nw_06v0"}


def _near_miss_warnings(report: dict) -> list[str]:
    return [w for w in report["warnings"] if "drawn-layer predicate" in w]


@pytest.mark.parametrize("name", sorted(_RHO))
def test_a_recognised_resistor_raises_no_diode_near_miss(
    tmp_path: Path, name: str
) -> None:
    """`warnings == []` on a correct body -- the diffusion classes' heads and
    the poly classes alike -- with the extracted device unchanged."""
    report = _extract(_fixture_for(name), tmp_path, name)
    _one_device(report, name)
    assert report["warnings"] == []


def test_ppolyf_u_stays_warning_free(tmp_path: Path) -> None:
    """The same SAB + RES_MK poly body is `ppolyf_u` under Pplus, whose halo
    the detector already ignores."""
    report = _extract(_npolyf(_PPLUS), tmp_path, "ppolyf_u")
    _one_device(report, "ppolyf_u")
    assert report["warnings"] == []


@pytest.mark.parametrize("name", sorted(_NEAR_MISS_DIODE))
def test_a_genuine_near_miss_beside_a_resistor_still_warns(
    tmp_path: Path, name: str
) -> None:
    """Bare implanted diffusion with a contact -- no `diode_mk`, no resistor
    mark -- drawn beside a resistor (inside its Nwell for `pplus_u`) is still
    reported, as one candidate: the resistor's own two heads are no longer
    counted, and the resistor itself extracts unchanged."""
    fix = _fixture_for(name)
    fix.draw(_COMP, _box_um(3.0, 1.5, 5.0, 2.5))
    fix.draw(_NPLUS if name == "nplus_u" else _PPLUS, _box_um(2.77, 1.27, 5.23, 2.73))
    fix.draw((33, 0), _box_um(3.9, 1.9, 4.1, 2.1))  # Contact
    fix.draw((34, 0), _box_um(3.7, 1.7, 4.3, 2.3))  # Metal1

    report = _extract(fix, tmp_path, f"{name}_near_miss")

    _one_device(report, name)
    (warning,) = _near_miss_warnings(report)
    assert warning.startswith(f"1 candidate '{_NEAR_MISS_DIODE[name]}' region matches")
