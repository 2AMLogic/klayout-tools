"""The live tech-LEF overlay of ``klt pdk stackup`` through IHP-Open-PDK's
own ``lef/*_tech.lef`` layout (issue #10062), the curated-resistance fallback
when no tech LEF is there, and the proof that the IHP lookup is opt-in.

IHP stages a single corner-invariant tech LEF under ``<lib>/lef/`` next to the
merged cell LEF, with no ``techlef/`` directory at all
(``ihp-sg13g2/libs.ref/sg13g2_stdcell/lef/sg13g2_tech.lef`` at IHP-Open-PDK
``266cbed6``), so the open_pdks-only enumeration ``klt pdk em-limits`` uses
never saw it. Installs are fabricated under ``tmp_path`` (the pattern
``tests/test_pdk_stackup.py`` uses); the tech LEF carries the real file's own
electrical statements. The curated table itself is checked in
``tests/test_pdk_stackup_ihp.py``.
"""

from functools import partial

import pytest

from helpers.pdk_install_fixtures import make_install
from helpers.pdk_install_fixtures import (
    pdk_isolation_with_home as pdk_isolation_with_home,
)
from klayout_tools import pdk_em, pdk_stackup

pytestmark = pytest.mark.usefixtures("pdk_isolation_with_home")

# --------------------------------------------------------------------------- #
# 3. Live tech-LEF overlay through IHP's `lef/*_tech.lef` layout.
# --------------------------------------------------------------------------- #

_make_install = partial(make_install, assets=("libs_ref",))

#: The electrical statements of the pinned `sg13g2_tech.lef` /
#: `sg13cmos5l_tech.lef`, verbatim.
_TECH_LEF = """\
VERSION 5.7 ;
UNITS
  DATABASE MICRONS 1000 ;
END UNITS

LAYER GatPoly
  TYPE MASTERSLICE ;
END GatPoly

LAYER Cont
  TYPE CUT ;
  RESISTANCE 22.0 ;
END Cont

LAYER Metal1
  TYPE ROUTING ;
  DIRECTION HORIZONTAL ;
  PITCH 0.42 ;
  WIDTH 0.16 ;
  HEIGHT 0.930 ;
  THICKNESS 0.40 ;
  RESISTANCE RPERSQ 0.135 ;
  CAPACITANCE  CPERSQDIST 3.49E-05 ;
END Metal1

LAYER Via1
  TYPE CUT ;
  RESISTANCE 20 ;
END Via1

LAYER TopMetal1
  TYPE ROUTING ;
  DIRECTION VERTICAL ;
  PITCH 3.28 ;
  WIDTH 1.64 ;
  HEIGHT 6.160 ;
  THICKNESS 2.0 ;
  RESISTANCE RPERSQ 0.021 ;
END TopMetal1
"""


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _ihp_install(root, variant="ihp-sg13g2", *, with_lef=True):
    """IHP-Open-PDK's real layout: a single corner-invariant
    `lef/<process>_tech.lef` next to the merged cell LEF, no `techlef/`."""
    process = variant.removeprefix("ihp-")
    variant_dir = _make_install(root, variant)
    libs_ref = variant_dir / "libs.ref"
    _write(libs_ref / f"{process}_io" / "lef" / f"{process}_io.lef", "# cells only\n")
    if with_lef:
        _write(
            libs_ref / f"{process}_stdcell" / "lef" / f"{process}_tech.lef", _TECH_LEF
        )
    return variant_dir


@pytest.mark.parametrize("variant", ["ihp-sg13g2", "ihp-sg13cmos5l"])
def test_lef_dir_tech_lef_is_the_source_and_its_values_are_reported(tmp_path, variant):
    """The reported source is the `lef/*_tech.lef` file itself and the
    electrical values come from it -- a tech LEF that declares a field always
    wins over the curated fallback."""
    root = tmp_path / "install"
    _ihp_install(root, variant)
    process = variant.removeprefix("ihp-")

    report = pdk_stackup.stackup(root=str(root), variant=variant)

    assert report["sources"] == [
        {
            "cell_library": f"{process}_stdcell",
            "corner": "nom",
            "tech_lef": str(
                root
                / variant
                / "libs.ref"
                / f"{process}_stdcell"
                / "lef"
                / f"{process}_tech.lef"
            ),
        }
    ]
    assert report["available_corners"] == ["nom"]
    metal1 = next(c for c in report["conductors"] if c["name"] == "Metal1")
    assert metal1["lef_thickness_um"] == 0.40
    assert metal1["sheet_resistance_ohm_per_sq"] == 0.135
    assert metal1["resistance_source"] == "tech-lef"
    assert metal1["conductivity_S_per_m"] == pytest.approx(1.0 / (0.135 * 0.42e-6))
    via1 = next(c for c in report["conductors"] if c["name"] == "Via1")
    assert via1["via_resistance_ohm"] == 20.0
    assert via1["resistance_source"] == "tech-lef"
    assert any("THICKNESS 0.4 um differs" in w for w in report["warnings"])


def test_install_without_a_tech_lef_falls_back_to_the_curated_resistance(tmp_path):
    """The missing-LEF case: geometry was curated all along, resistance comes
    from the curated ITF figures, `resistance_source` says so, and a warning
    names each reported value -- nothing is silently substituted."""
    root = tmp_path / "install"
    _ihp_install(root, with_lef=False)

    report = pdk_stackup.stackup(root=str(root))

    assert report["sources"] == []
    metal1 = next(c for c in report["conductors"] if c["name"] == "Metal1")
    assert metal1["lef_thickness_um"] is None
    assert metal1["thickness_source"] == "curated"
    assert metal1["sheet_resistance_ohm_per_sq"] == 0.110
    assert metal1["resistance_source"] == "curated"
    assert metal1["conductivity_S_per_m"] == pytest.approx(1.0 / (0.110 * 0.42e-6))
    via1 = next(c for c in report["conductors"] if c["name"] == "Via1")
    assert via1["via_resistance_ohm"] == 9.0
    assert via1["resistance_source"] == "curated"
    assert not any("conductivity is unavailable" in w for w in report["warnings"])
    assert any(
        "Metal1: no tech LEF at corner 'nom' declares RESISTANCE RPERSQ;"
        " reporting the curated published value 0.11 ohm/sq" in w
        for w in report["warnings"]
    )
    assert any(
        "Via1: no tech LEF at corner 'nom' declares RESISTANCE;"
        " reporting the curated published value 9 ohm per cut" in w
        for w in report["warnings"]
    )


def test_a_corner_the_install_does_not_ship_falls_back_too(tmp_path):
    root = tmp_path / "install"
    _ihp_install(root)

    report = pdk_stackup.stackup(root=str(root), corner="typical")

    assert report["sources"] == []
    assert any("corner 'typical'" in w for w in report["warnings"])
    metal1 = next(c for c in report["conductors"] if c["name"] == "Metal1")
    assert metal1["sheet_resistance_ohm_per_sq"] == 0.110
    assert metal1["resistance_source"] == "curated"


def test_em_limits_still_reports_nothing_for_the_lef_dir_layout(tmp_path):
    """The IHP lookup is opt-in: `em_limits` keeps documenting an install
    whose libraries ship no `techlef/` directory as an empty result."""
    root = tmp_path / "install"
    variant_dir = _ihp_install(root)
    libs_ref = str(variant_dir / "libs.ref")

    assert pdk_em.discover_tech_lefs(libs_ref) == []
    assert [
        (s["cell_library"], s["corner"])
        for s in pdk_em.discover_tech_lefs(libs_ref, include_lef_dir=True)
    ] == [("sg13g2_stdcell", "nom")]
    report = pdk_em.em_limits(root=str(root))
    assert report["sources"] == []
    assert report["layers"] == []


def test_a_techlef_directory_is_never_second_guessed_by_the_lef_dir(tmp_path):
    """A library shipping `techlef/` does not fall back to `lef/` -- the same
    guard `pdk._resolve_tech_lef` applies."""
    root = tmp_path / "install"
    variant_dir = _ihp_install(root)
    _write(variant_dir / "libs.ref" / "sg13g2_stdcell" / "techlef" / "x.tlef", "")

    found = pdk_em.discover_tech_lefs(
        str(variant_dir / "libs.ref"), include_lef_dir=True
    )

    assert [s["tech_lef"].rsplit("/", 1)[-1] for s in found] == ["x.tlef"]
