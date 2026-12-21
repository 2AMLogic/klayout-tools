"""Cross-family invariants of ``klt pdk stackup`` that the IHP and asap7
curation added or had to preserve (issue #10062): ``supported_families``, the
additive ``substrate_layers`` report key, and the guarantee that the legacy
``substrate`` block and the sky130/gf180mcu resistance reporting did not move.

Installs are fabricated under ``tmp_path`` (the pattern
``tests/test_pdk_stackup.py`` uses); no real PDK is downloaded. The per-table
checks against each family's own published figures live in
``tests/test_pdk_stackup_ihp.py`` and ``tests/test_pdk_stackup_asap7.py``.
"""

import json

import pytest

from helpers.pdk_install_fixtures import make_install
from helpers.pdk_install_fixtures import (
    pdk_isolation_with_home as pdk_isolation_with_home,
)
from klayout_tools import pdk_stackup
from klayout_tools.cli import main

pytestmark = pytest.mark.usefixtures("pdk_isolation_with_home")

# --------------------------------------------------------------------------- #
# Which families are curated.
# --------------------------------------------------------------------------- #


def test_supported_families_lists_every_curated_family():
    assert pdk_stackup.supported_families() == [
        "asap7",
        "gf180mcu",
        "sg13cmos5l",
        "sg13g2",
        "sky130",
    ]


@pytest.mark.parametrize(
    ("variant", "family"),
    [
        ("sky130C", "sky130"),
        ("ihp-sg13g2", "sg13g2"),
        ("ihp-sg13cmos5l", "sg13cmos5l"),
        ("sg13g2", "sg13g2"),
        ("asap7", "asap7"),
    ],
)
def test_variant_prefixes_resolve_install_and_deck_spellings(variant, family):
    assert pdk_stackup.substrate(variant)["family"] == family


@pytest.mark.parametrize("variant", ["ihp130", "sg13", "fakepdkA"])
def test_a_different_process_still_fails_loudly(variant):
    """lambdapdk's `ihp130` is a different IHP process, and `sg13` matches
    neither sg13g2 nor sg13cmos5l in full: an uncurated variant is an error
    naming what *is* curated, never a partial stack."""
    with pytest.raises(pdk_stackup.PdkStackupError, match=variant) as excinfo:
        pdk_stackup.substrate(variant)
    assert "asap7" in str(excinfo.value) and "sg13g2" in str(excinfo.value)


#: (variant, family, substrate_layers names bottom-to-top)
_FAMILIES = [
    ("sky130A", "sky130", ["substrate"]),
    ("gf180mcuD", "gf180mcu", ["substrate"]),
    ("ihp-sg13g2", "sg13g2", ["bulk", "epi"]),
    ("ihp-sg13cmos5l", "sg13cmos5l", ["bulk", "epi"]),
    ("asap7", "asap7", ["substrate"]),
]

_LEGACY_SUBSTRATE_FIELDS = {
    "name": "substrate",
    "material": "silicon",
    "z0_um": -725.0,
    "z1_um": 0.0,
    "resistivity_ohm_cm": 10.0,
    "permittivity": 11.9,
    "loss_tangent": None,
}


def _install(root, variant):
    if variant == "asap7":
        # The lambdapdk tree shape `klt pdk` discovers without a descriptor.
        for part in ("base/setup/klayout", "base/apr", "libs"):
            (root / variant / part).mkdir(parents=True)
        return root
    make_install(root, variant, assets=("libs_ref",))
    return root


def _report(variant, **kwargs):
    root = _install(kwargs.pop("tmp_path") / "install", variant)
    return pdk_stackup.stackup(root=str(root), variant=variant, **kwargs)


# --------------------------------------------------------------------------- #
# The legacy block is byte-for-byte what it was.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("variant", ["sky130", "sky130A", "gf180mcu", "gf180mcuD"])
def test_direct_substrate_reader_still_returns_the_existing_values(variant):
    entry = pdk_stackup.substrate(variant)
    assert {
        key: entry[key] for key in _LEGACY_SUBSTRATE_FIELDS
    } == _LEGACY_SUBSTRATE_FIELDS
    assert entry["family"] == variant.rstrip("ABCD")
    assert "resistivity_ohm_cm" in entry["source"] and "z0_um" in entry["source"]
    assert (
        "NOT sky130-specific" in entry["source"]
        or "NOT gf180mcu-specific" in (entry["source"])
    )


@pytest.mark.parametrize("variant", ["sky130A", "gf180mcuD"])
def test_report_substrate_is_the_direct_reader_s_result(tmp_path, variant):
    """The report's `substrate` is exactly `substrate(variant)` without the
    `family` key it adds -- so the two readers cannot drift apart."""
    report = _report(variant, tmp_path=tmp_path)

    assert report["substrate"] == {
        key: value
        for key, value in pdk_stackup.substrate(variant).items()
        if key != "family"
    }
    assert {
        key: report["substrate"][key] for key in _LEGACY_SUBSTRATE_FIELDS
    } == _LEGACY_SUBSTRATE_FIELDS


# --------------------------------------------------------------------------- #
# `substrate_layers`: additive, ordered, contiguous, spanning.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(("variant", "family", "names"), _FAMILIES)
def test_every_family_emits_substrate_layers_bottom_to_top(
    tmp_path, variant, family, names
):
    report = _report(variant, tmp_path=tmp_path)

    assert report["family"] == family
    assert not any("no curated table for variant" in w for w in report["warnings"])
    layers = report["substrate_layers"]
    assert [layer["name"] for layer in layers] == names
    for layer in layers:
        assert set(layer) == set(report["substrate"])  # same field set
        assert layer["source"]
        assert layer["z0_um"] is None or layer["z0_um"] < layer["z1_um"]
    for lower, upper in zip(layers, layers[1:], strict=False):
        assert lower["z0_um"] < lower["z1_um"] <= upper["z0_um"] < upper["z1_um"]
        assert lower["z1_um"] == upper["z0_um"]  # contiguous
    # ... and together they span exactly the legacy interval.
    assert layers[0]["z0_um"] == report["substrate"]["z0_um"]
    assert layers[-1]["z1_um"] == report["substrate"]["z1_um"] == 0.0


@pytest.mark.parametrize(("variant", "family", "names"), _FAMILIES)
def test_substrate_layers_keys_come_before_conductors_in_the_cli_json(
    tmp_path, capsys, variant, family, names
):
    root = _install(tmp_path / "install", variant)

    exit_code = main(["pdk", "stackup", "--pdk-root", str(root), "--format", "json"])

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert list(payload).index("substrate") < list(payload).index("substrate_layers")
    assert list(payload).index("substrate_layers") < list(payload).index("conductors")
    assert [layer["name"] for layer in payload["substrate_layers"]] == names
    assert payload["schema_version"] == 1  # additive: no version bump


@pytest.mark.parametrize(
    "variant",
    ["sky130A", "sky130B", "gf180mcuA", "gf180mcuB", "gf180mcuC", "gf180mcuD"],
)
def test_uniform_substrate_is_its_own_single_layer(tmp_path, variant):
    """sky130 and gf180mcu are uniform bulk: the legacy block *is* the one
    layer, so nothing new is asserted about their wafer."""
    report = _report(variant, tmp_path=tmp_path)

    assert report["substrate_layers"] == [report["substrate"]]
    assert report["substrate_layers"][0] is not report["substrate"]  # a copy


def test_substrate_layers_copies_do_not_alias_the_curated_table(tmp_path):
    """A caller mutating a reported layer must not corrupt the curated table
    a later call reads."""
    report = _report("ihp-sg13g2", tmp_path=tmp_path)
    report["substrate_layers"][0]["resistivity_ohm_cm"] = 1.0
    report["substrate"]["resistivity_ohm_cm"] = 1.0

    again = _report("ihp-sg13g2", tmp_path=tmp_path / "second")

    assert again["substrate_layers"][0]["resistivity_ohm_cm"] == 50.0
    assert again["substrate"]["resistivity_ohm_cm"] == 50.0


# --------------------------------------------------------------------------- #
# Text rendering.
# --------------------------------------------------------------------------- #


def test_text_output_renders_each_substrate_layer(tmp_path, capsys):
    root = _install(tmp_path / "install", "ihp-sg13g2")

    assert main(["pdk", "stackup", "--pdk-root", str(root)]) == 0
    out = capsys.readouterr().out

    assert "pdk: ihp-sg13g2 (sg13g2)" in out
    assert "substrate layer bulk (silicon): z = -753.75 .. -3.75 um" in out
    assert "substrate layer epi (silicon): z = -3.75 .. 0 um" in out
    assert "resistivity = 20 ohm*cm" in out
    assert "Metal1" in out and "TopMetal2" in out and "4.1" in out


def test_text_output_renders_unpublished_substrate_figures_as_absent(tmp_path, capsys):
    root = _install(tmp_path / "install", "asap7")

    assert main(["pdk", "stackup", "--pdk-root", str(root)]) == 0
    out = capsys.readouterr().out

    assert "pdk: asap7 (asap7)" in out
    assert "bottom at z = - um" in out  # wafer thickness: not published
    assert "resistivity = - ohm*cm" in out  # doping: not published
    assert "substrate layer" not in out  # uniform bulk: the one line suffices
    assert "M9" in out and "2.9" in out


# --------------------------------------------------------------------------- #
# sky130 / gf180mcu resistance reporting is unchanged by the fallback.
# --------------------------------------------------------------------------- #


def _write_nom_tlef(variant_dir, cell_library, layers_text):
    techlef = variant_dir / "libs.ref" / cell_library / "techlef"
    techlef.mkdir(parents=True)
    (techlef / f"{cell_library}__nom.tlef").write_text(layers_text, encoding="utf-8")


_SKY130_MET1 = """\
LAYER met1
  TYPE ROUTING ;
  THICKNESS 0.35 ;
  RESISTANCE RPERSQ 0.125 ;
END met1
"""


@pytest.mark.parametrize("variant", ["sky130A", "gf180mcuD"])
def test_legacy_families_without_a_tech_lef_keep_their_null_resistance(
    tmp_path, variant
):
    """Their open sources publish no resistance outside the tech LEF, so the
    curated fallback has nothing to offer them: the fields stay null and the
    pre-existing warning is emitted word for word."""
    make_install(tmp_path / "install", variant, assets=("libs_ref",))

    report = pdk_stackup.stackup(root=str(tmp_path / "install"))

    met1 = next(c for c in report["conductors"] if c["name"] == "met1")
    assert met1["sheet_resistance_ohm_per_sq"] is None
    assert met1["conductivity_S_per_m"] is None
    assert met1["resistance_source"] is None
    assert report["warnings"] == [
        "no tech LEF found under this install's libs.ref: thickness and"
        " resistance fall back to the curated table and conductivity is"
        " unavailable"
    ]


def test_sky130_tech_lef_resistance_is_still_reported_from_the_lef(tmp_path):
    variant_dir = make_install(tmp_path / "install", "sky130A", assets=("libs_ref",))
    _write_nom_tlef(variant_dir, "sky130_fd_sc_hd", _SKY130_MET1)

    report = pdk_stackup.stackup(root=str(tmp_path / "install"))

    met1 = next(c for c in report["conductors"] if c["name"] == "met1")
    assert met1["sheet_resistance_ohm_per_sq"] == 0.125
    assert met1["resistance_source"] == "tech-lef"
    assert met1["conductivity_S_per_m"] == pytest.approx(1.0 / (0.125 * 0.36e-6))
    assert not any("curated published value" in w for w in report["warnings"])


# --------------------------------------------------------------------------- #
# The first consumer of the legacy block: `klt extract`'s spreading estimate.
# --------------------------------------------------------------------------- #


def test_spreading_resistance_now_estimates_for_ihp_with_the_bulk_figure():
    """Curating IHP gives `klt extract --substrate-spreading` a resistivity
    where it had none: the legacy block's bulk figure and IHP's own wafer
    thickness, with the epi left to `substrate_layers`."""
    from klayout_tools.substrate_resistance import (
        resolve_substrate_model,
        substrate_spreading_report,
    )

    model = resolve_substrate_model("sg13g2")
    assert model["pdk_family"] == "sg13g2"
    assert model["resistivity_ohm_cm"] == 50.0
    assert model["substrate_thickness_um"] == 753.75
    assert model["warnings"] == []
    assert "substrate_layers" in model["source"]

    tap = {"x_um": 0.0, "y_um": 0.0, "area_um2": 0.25, "radius_um": 0.282}
    report = substrate_spreading_report("VSUB", [tap, {**tap, "x_um": 30.0}], "sg13g2")

    assert report["pairs"][0]["resistance_ohm"] > 0.0
    assert resolve_substrate_model("sg13cmos5l")["resistivity_ohm_cm"] == 50.0


def test_spreading_resistance_reports_nothing_for_asap7_rather_than_a_guess():
    """asap7 is curated but publishes no doping: the model says so instead of
    substituting a typical figure, and the geometry is still reported."""
    from klayout_tools.substrate_resistance import (
        resolve_substrate_model,
        substrate_spreading_report,
    )

    model = resolve_substrate_model("asap7")
    assert model["pdk_family"] == "asap7"
    assert model["resistivity_ohm_cm"] is None
    assert model["substrate_thickness_um"] is None
    assert any("states no resistivity_ohm_cm" in w for w in model["warnings"])

    tap = {"x_um": 0.0, "y_um": 0.0, "area_um2": 0.25, "radius_um": 0.282}
    report = substrate_spreading_report("VSUB", [tap, {**tap, "x_um": 30.0}], "asap7")

    assert report["tap_count"] == 2
    assert report["pairs"][0]["resistance_ohm"] is None
