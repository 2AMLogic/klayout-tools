"""CLI surface of the per-variant split (`klt pdk stackup`, issue #10063).

The JSON payload and text rendering for sky130B and each gf180mcu variant, the
``--pdk`` / ``$PDK`` / ``--pdk-root`` precedence, and the error envelope for a
bare selector with no exact install.
"""

import json

import pytest

from _pdk_stackup_support import (
    _GF180MCU_GDS,
    _GF180MCU_VARIANTS,
    _assert_curated_stack_is_contiguous,
    _expected_gf180mcu_names,
    _gf180mcu_variant_install,
    _make_install,
    _sky130_ab_install,
    _sky130_install,
    _top_curated_thickness,
)
from helpers.pdk_install_fixtures import (
    pdk_isolation_with_home as pdk_isolation_with_home,
)
from klayout_tools.cli import main

pytestmark = pytest.mark.usefixtures("pdk_isolation_with_home")


def test_cli_json_payload_for_sky130b(tmp_path, capsys):
    """Acceptance criterion: `klt pdk stackup --pdk sky130B` reports the
    0.565 um ReRAM via1 and met2-met5 lifted 0.295 um, in a stack that is
    still contiguous."""
    root = tmp_path / "install"
    _sky130_ab_install(root)

    exit_code = main(
        [
            "pdk",
            "stackup",
            "--pdk-root",
            str(root),
            "--pdk",
            "sky130B",
            "--format",
            "json",
        ]
    )

    assert exit_code == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert payload["schema_version"] == 1
    assert payload["pdk"] == "sky130B"
    assert payload["family"] == "sky130"
    assert payload["thickness_source"] == "curated"
    assert payload["curated_source"]["references"]
    assert "sky130B/libs.tech/magic/sky130B.tech" in " ".join(
        payload["curated_source"]["references"]
    )
    assert len(payload["conductors"]) == 11
    via = next(c for c in payload["conductors"] if c["name"] == "via")
    assert via["thickness_um"] == 0.565
    assert via["z1_um"] == pytest.approx(2.3011)
    met5 = next(c for c in payload["conductors"] if c["name"] == "met5")
    assert met5["z0_um"] == pytest.approx(5.6661)
    passivation = next(d for d in payload["dielectrics"] if d["name"] == "passivation")
    assert passivation["z0_um"] == pytest.approx(5.6661)
    assert passivation["z1_um"] == pytest.approx(7.5261)
    _assert_curated_stack_is_contiguous(payload)


@pytest.mark.parametrize(
    ("variant", "conductor_count", "top", "top_gds", "top_lef"),
    [
        ("gf180mcuA", 5, "met3", "42/0", 3.035),
        ("gf180mcuB", 7, "met4", "46/0", 1.19),
        ("gf180mcuC", 9, "met5", "81/0", 0.99),
        ("gf180mcuD", 9, "met5", "81/0", 1.19),
    ],
)
def test_cli_json_payload_for_each_gf180mcu_variant(
    tmp_path, capsys, variant, conductor_count, top, top_gds, top_lef
):
    """Acceptance criterion: `klt pdk stackup` for each gf180mcu variant
    emits that variant's true metal count, GDS mapping and both
    top-metal thickness readings."""
    root = tmp_path / "install"
    _gf180mcu_variant_install(root, variant)

    exit_code = main(
        [
            "pdk",
            "stackup",
            "--pdk-root",
            str(root),
            "--pdk",
            variant,
            "--format",
            "json",
        ]
    )

    assert exit_code == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert payload["pdk"] == variant
    assert payload["family"] == "gf180mcu"
    references = " ".join(payload["curated_source"]["references"])
    assert "libs.tech/magic/" in references
    if variant != "gf180mcuD":
        # gf180mcuD's table is the family default and keeps its `<variant>`
        # placeholder; the variant-specific tables name their own file.
        assert f"{variant}/libs.tech/magic/{variant}.tech" in references
    conductors = payload["conductors"]
    assert len(conductors) == conductor_count
    assert [c["gds_layer"] for c in conductors] == [
        _GF180MCU_GDS[name]
        for name in _expected_gf180mcu_names((conductor_count + 1) // 2)
    ]
    top_entry = conductors[-1]
    assert top_entry["name"] == top
    assert top_entry["gds_layer"] == top_gds
    assert top_entry["curated_thickness_um"] == _top_curated_thickness(variant, top)
    assert top_entry["lef_thickness_um"] == top_lef
    assert top_entry["thickness_source"] == "curated"
    assert any(
        f"{top}: tech LEF THICKNESS {top_lef:g} um differs" in w
        for w in payload["warnings"]
    )
    _assert_curated_stack_is_contiguous(payload)


def test_cli_explicit_pdk_overrides_env_pdk(tmp_path, capsys, monkeypatch):
    root = tmp_path / "install"
    for variant in ("gf180mcuA", "gf180mcuD"):
        _gf180mcu_variant_install(root, variant)
    monkeypatch.setenv("PDK_ROOT", str(root))
    monkeypatch.setenv("PDK", "gf180mcuA")

    assert main(["pdk", "stackup", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["pdk"] == "gf180mcuA"

    exit_code = main(["pdk", "stackup", "--pdk", "gf180mcuD", "--format", "json"])

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["pdk"] == "gf180mcuD"
    assert len(payload["conductors"]) == 9


def test_cli_omitted_selector_defaults_to_the_first_sorted_gf180mcu_variant(
    tmp_path, capsys, monkeypatch
):
    root = tmp_path / "install"
    for variant in _GF180MCU_VARIANTS:
        _gf180mcu_variant_install(root, variant)
    monkeypatch.setenv("PDK_ROOT", str(root))

    exit_code = main(["pdk", "stackup", "--format", "json"])

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["pdk"] == "gf180mcuA"
    assert len(payload["conductors"]) == 5
    assert payload["conductors"][-1]["lef_thickness_um"] == 3.035
    assert all(
        source["tech_lef"].startswith(str(root / "gf180mcuA"))
        for source in payload["sources"]
    )


def test_cli_explicit_pdk_root_restricts_discovery(tmp_path, capsys, monkeypatch):
    other = tmp_path / "other"
    _sky130_install(other)
    root = tmp_path / "install"
    _gf180mcu_variant_install(root, "gf180mcuC")
    monkeypatch.setenv("PDK_ROOT", str(other))

    exit_code = main(["pdk", "stackup", "--pdk-root", str(root), "--format", "json"])

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["pdk"] == "gf180mcuC"
    assert payload["root"] == str(root)


@pytest.mark.parametrize(
    ("selector", "installed"),
    [("sky130", "sky130B"), ("gf180mcu", "gf180mcuD")],
)
def test_cli_bare_selector_without_an_exact_install_emits_the_error_envelope(
    tmp_path, capsys, selector, installed
):
    """A bare family-name selector is an install name, not an alias: against
    a pinned root holding only suffixed variants it is the usual
    `PdkNotFoundError` envelope (exit 1), never a guessed variant."""
    root = tmp_path / "install"
    _make_install(root, installed)

    exit_code = main(
        [
            "pdk",
            "stackup",
            "--pdk-root",
            str(root),
            "--pdk",
            selector,
            "--format",
            "json",
        ]
    )

    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)
    assert error["schema_version"] == 1
    assert error["error"]["command"] == "pdk stackup"
    assert f"variant '{selector}'" in error["error"]["message"]


@pytest.mark.parametrize("selector", ["sky130", "gf180mcu"])
def test_cli_exact_bare_named_install_resolves(tmp_path, capsys, selector):
    root = tmp_path / "install"
    _make_install(root, selector)

    exit_code = main(["pdk", "stackup", "--pdk-root", str(root), "--format", "json"])

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["pdk"] == selector
    assert payload["family"] == selector
    assert len(payload["conductors"]) == (11 if selector == "sky130" else 9)


def test_cli_text_renders_sky130b(tmp_path, capsys):
    root = tmp_path / "install"
    _sky130_ab_install(root)

    exit_code = main(["pdk", "stackup", "--pdk-root", str(root), "--pdk", "sky130B"])

    assert exit_code == 0
    out = capsys.readouterr().out
    assert "pdk: sky130B (sky130)" in out
    via_line = next(line for line in out.splitlines() if line.startswith("via "))
    assert "0.565" in via_line
    assert "5.6661" in out  # met5's shifted z0
    assert "7.5261" in out  # ... and the shifted passivation top
