"""``klt mom``'s ``stackup_from_pdk`` on the IHP and asap7 families (issue
#10062): a spec names an IHP or ASAP7 conductor and the resolved entry carries
that conductor's GDS mapping and z-interval from the newly curated tables,
with the homogeneous background permittivity derived from their dielectric
slabs. ``tests/test_mom_stackup_from_pdk.py`` owns the sky130 coverage; this
module is its IHP/asap7 twin and is separate because that file sits at its
file-size-ratchet ceiling.

The resolution helper is tested directly against fabricated hermetic installs
under ``$PDK_ROOT`` (the pattern ``tests/test_pdk_stackup.py`` uses); the
end-to-end solves additionally need the ``klt_mom_native`` extension and are
skipped, with a reason, when it is not built.
"""

import json

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import make_install
from helpers.pdk_install_fixtures import (
    pdk_isolation_with_home as pdk_isolation_with_home,
)
from klayout_tools.cli import main
from klayout_tools.mom import MomError, _resolve_stackup_from_pdk, run_mom

pytestmark = pytest.mark.usefixtures("pdk_isolation_with_home")

#: The real electrical statements of `lef/sg13g2_tech.lef` (IHP-Open-PDK
#: 266cbed6) for the levels these tests resolve.
_IHP_TECH_LEF = """\
VERSION 5.7 ;
UNITS
  DATABASE MICRONS 1000 ;
END UNITS

LAYER Metal1
  TYPE ROUTING ;
  THICKNESS 0.40 ;
  RESISTANCE RPERSQ 0.135 ;
END Metal1

LAYER TopMetal1
  TYPE ROUTING ;
  THICKNESS 2.0 ;
  RESISTANCE RPERSQ 0.021 ;
END TopMetal1

LAYER TopMetal2
  TYPE ROUTING ;
  THICKNESS 3.0 ;
  RESISTANCE RPERSQ 0.0145 ;
END TopMetal2
"""

#: Geometry-only, like the real `asap7_tech_1x_201209.lef`.
_ASAP7_TECH_LEF = """\
VERSION 5.8 ;
UNITS
 DATABASE MICRONS 1000 ;
END UNITS

LAYER M8
  TYPE ROUTING ;
  DIRECTION HORIZONTAL ;
 WIDTH 0.04 ;
END M8
"""

#: pdk -> ((conductor, gds_layer, z0_um, z1_um), (top conductor, ...), eps_r)
_EXPECTED = {
    "ihp-sg13g2": (
        ("TopMetal1", "126/0", 6.43, 8.43),
        ("TopMetal2", "134/0", 11.23, 14.23),
        4.1,
    ),
    "asap7": (
        ("M8", "80/0", 0.6972, 0.7772),
        ("M9", "90/0", 0.8652, 0.9452),
        2.9,
    ),
}


def _um(value):
    return int(round(value / 0.001))


def _write_layout(path, layers):
    """One 20x2 um bar per (layer, datatype), stacked in y."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    for index, (layer, datatype) in enumerate(layers):
        top.shapes(layout.layer(layer, datatype)).insert(
            kdb.Box.new(_um(0), _um(4 * index), _um(20), _um(4 * index + 2))
        )
    layout.write(str(path))


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _install(root, pdk, *, with_tech_lef=True):
    """A fabricated install in the family's own supported layout: IHP with
    its corner-invariant `lef/*_tech.lef`, asap7 as the descriptor root
    `scripts/assemble-asap7-pdk-root.py` writes."""
    if pdk.startswith("ihp-"):
        variant_dir = make_install(root, pdk, assets=("libs_ref",))
        if with_tech_lef:
            process = pdk.removeprefix("ihp-")
            lef = variant_dir / "libs.ref" / f"{process}_stdcell" / "lef"
            _write(lef / f"{process}_tech.lef", _IHP_TECH_LEF)
        return
    descriptor = root / "asap7"
    (descriptor / "klayout" / "tech").mkdir(parents=True)
    _write(
        descriptor / "klt-pdk.json",
        json.dumps(
            {
                "schema_version": 1,
                "variant": "asap7",
                "assets": {"libs_ref": "libs", "klayout": "klayout"},
                "liberty": {},
                "views": {},
            }
        ),
    )
    if with_tech_lef:
        _write(
            descriptor
            / "libs"
            / "asap7sc7p5t_rvt"
            / "techlef"
            / "asap7sc7p5t_rvt__nom.tlef",
            _ASAP7_TECH_LEF,
        )


@pytest.fixture(params=["ihp-sg13g2", "asap7"])
def _pdk_root(request, monkeypatch, tmp_path):
    """Each new family under ``$PDK_ROOT``, exactly how `mom._resolve_
    stackup_from_pdk` resolves in production (no spec- or CLI-level root)."""
    root = tmp_path / "install"
    _install(root, request.param)
    monkeypatch.setenv("PDK_ROOT", str(root))
    return request.param


def test_resolves_a_representative_conductor_mapping_and_interval(_pdk_root):
    """The GDS mapping and z-interval come from the family's curated table,
    and the background permittivity from its dielectric slabs."""
    conductor, gds, z0, z1 = _EXPECTED[_pdk_root][0]

    entries, echo, derived = _resolve_stackup_from_pdk(
        {"pdk": _pdk_root, "layers": [conductor]}, "spec.json"
    )

    assert entries[0]["layer"] == gds
    assert entries[0]["conductor"] == conductor
    assert entries[0]["z0_um"] == pytest.approx(z0)
    assert entries[0]["z1_um"] == pytest.approx(z1)
    assert derived == _EXPECTED[_pdk_root][2]
    assert echo["pdk"] == _pdk_root
    assert echo["corner"] == "nom"


def test_conductivity_comes_from_the_tech_lef_for_ihp_and_the_table_for_asap7(
    _pdk_root,
):
    entries, _echo, _bg = _resolve_stackup_from_pdk(
        {"pdk": _pdk_root, "layers": [_EXPECTED[_pdk_root][0][0]]}, "spec.json"
    )

    if _pdk_root == "ihp-sg13g2":
        # TopMetal1: the tech LEF's RESISTANCE RPERSQ over its curated thickness
        assert entries[0]["conductivity_S_per_m"] == pytest.approx(
            1.0 / (0.021 * 2.0e-6)
        )
    else:
        # M8: the 1x tech LEF states no resistance, so ISQED Table II's 0.36
        assert entries[0]["conductivity_S_per_m"] == pytest.approx(
            1.0 / (0.36 * 0.08e-6)
        )


@pytest.mark.parametrize(
    ("pdk", "layers"),
    [
        ("ihp-sg13g2", ["Metal1", "Metal2", "TopMetal1", "TopMetal2"]),
        ("ihp-sg13cmos5l", ["Metal1", "Via1", "Metal4", "TopVia1", "TopMetal1"]),
        ("asap7", ["M1", "V1", "M5", "V8", "M9"]),
    ],
)
def test_every_level_of_each_new_family_resolves(monkeypatch, tmp_path, pdk, layers):
    """All three new families resolve every one of their conductors, thin and
    thick, metal and via -- without any tech LEF at all, since a family's
    interlayer dielectric is uniform and its geometry is curated."""
    root = tmp_path / "install"
    _install(root, pdk, with_tech_lef=False)
    monkeypatch.setenv("PDK_ROOT", str(root))

    entries, echo, derived = _resolve_stackup_from_pdk(
        {"pdk": pdk, "layers": layers}, "spec.json"
    )

    assert echo["pdk"] == pdk
    assert [entry["conductor"] for entry in entries] == layers
    assert derived == (2.9 if pdk == "asap7" else 4.1)
    assert entries[0]["z0_um"] == pytest.approx(0.0 if pdk == "asap7" else 1.04)
    for entry in entries:
        assert entry["z1_um"] > entry["z0_um"]
        if entry["conductor"].startswith(("V", "Via", "TopVia")):
            assert "conductivity_S_per_m" not in entry


def test_an_ihp_via_resolves_to_its_mapping_without_a_conductivity(
    monkeypatch, tmp_path
):
    root = tmp_path / "install"
    _install(root, "ihp-sg13g2")
    monkeypatch.setenv("PDK_ROOT", str(root))

    entries, _echo, _bg = _resolve_stackup_from_pdk(
        {"pdk": "ihp-sg13g2", "layers": ["TopVia2"]}, "spec.json"
    )

    assert entries[0]["layer"] == "133/0"
    assert (entries[0]["z0_um"], entries[0]["z1_um"]) == pytest.approx((8.43, 11.23))
    assert "conductivity_S_per_m" not in entries[0]


def test_an_explicit_background_permittivity_skips_the_derivation(_pdk_root):
    """The existing contract: a spec that states its own homogeneous
    background keeps it; the slabs are then not consulted at all."""
    entries, _echo, derived = _resolve_stackup_from_pdk(
        {"pdk": _pdk_root, "layers": [_EXPECTED[_pdk_root][0][0]]},
        "spec.json",
        derive_background_permittivity=False,
    )

    assert derived is None
    assert len(entries) == 1


def test_a_conductor_the_family_lacks_names_what_is_available(_pdk_root):
    with pytest.raises(MomError) as excinfo:
        _resolve_stackup_from_pdk({"pdk": _pdk_root, "layers": ["met1"]}, "spec.json")

    message = str(excinfo.value)
    assert "met1" in message
    assert _EXPECTED[_pdk_root][1][0] in message


# --------------------------------------------------------------------------- #
# End to end through the solver (needs the `klt_mom_native` extension).
# --------------------------------------------------------------------------- #


def _require_native():
    pytest.importorskip(
        "klt_mom_native",
        reason=(
            "klt_mom_native is not built -- run `maturin develop --release` "
            "in native/mom/ (see docs/cli/mom.md#building-the-native-extension)"
        ),
    )


def test_run_mom_end_to_end_reports_the_resolved_mapping_and_interval(
    _pdk_root, tmp_path
):
    """The solver run's own `stackup_from_pdk` echo carries the curated GDS
    mapping and z-interval, and the derived background is the family's."""
    _require_native()
    (conductor, gds, z0, z1), top, background = _EXPECTED[_pdk_root]
    gds_path = tmp_path / "layout.gds"
    _write_layout(
        gds_path,
        [(int(gds.split("/")[0]), 0), (int(top[1].split("/")[0]), 0)],
    )
    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps(
            {"stackup_from_pdk": {"pdk": _pdk_root, "layers": [conductor, top[0]]}}
        )
    )

    report = run_mom(str(gds_path), str(spec))

    assert report["background_permittivity"] == background
    echoed = report["stackup_from_pdk"]["conductors"]
    assert [entry["layer"] for entry in echoed] == [gds, top[1]]
    for entry, expected in zip(echoed, [(z0, z1), top[2:]], strict=True):
        assert (entry["z0_um"], entry["z1_um"]) == pytest.approx(expected)
    assert len(report["capacitance_matrix_ff"]) == 2


def test_cli_json_output_carries_the_family_echo(_pdk_root, tmp_path, capsys):
    _require_native()
    conductor, gds, _z0, _z1 = _EXPECTED[_pdk_root][0]
    gds_path = tmp_path / "layout.gds"
    _write_layout(gds_path, [(int(gds.split("/")[0]), 0)])
    spec = tmp_path / "spec.json"
    spec.write_text(
        json.dumps({"stackup_from_pdk": {"pdk": _pdk_root, "layers": [conductor]}})
    )

    exit_code = main(["mom", str(gds_path), str(spec), "--format", "json"])

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["stackup_from_pdk"]["pdk"] == _pdk_root
    assert payload["stackup_from_pdk"]["conductors"][0]["layer"] == gds
    assert payload["background_permittivity"] == _EXPECTED[_pdk_root][2]
