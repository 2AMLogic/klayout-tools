"""Exercise the extraction-to-solver interface on the corpus SKY130 inverter."""

from pathlib import Path

import pytest

from klayout_tools import mom
from klayout_tools.extract import ExtractError, run_extract

_INVERTER = Path(__file__).parent / "corpus" / "sky130" / "sky130_fd_sc_hd__inv_1.gds"


def test_crosscheck_passes_metal_geometry_and_selects_the_named_conductor(
    tmp_path, monkeypatch
):
    def solve(conductors, permittivity, *, panel_size_um):
        signal, ground = conductors
        assert (signal["name"], ground["name"]) == ("net", "gnd")
        assert permittivity == 3.9
        assert signal["boxes"]
        gaps = [box["z0_um"] for box in signal["boxes"]]
        for metal, plate in zip(signal["boxes"], ground["boxes"], strict=True):
            gap = metal["z0_um"]
            assert metal["z1_um"] == gap > 0
            assert plate["z0_um"] == plate["z1_um"] == 0
            for axis in ("x", "y"):
                assert plate[f"{axis}0_um"] == pytest.approx(
                    metal[f"{axis}0_um"] - 3 * gap
                )
                assert plate[f"{axis}1_um"] == pytest.approx(
                    metal[f"{axis}1_um"] + 3 * gap
                )
        assert panel_size_um == pytest.approx(
            min(mom.DEFAULT_PANEL_SIZE_UM, min(gaps) / 4)
        )
        return {
            "conductors": ["gnd", "net"],
            "capacitance_matrix_ff": [[0.75, -0.2], [-0.2, 0.42]],
            "panel_count": 17,
            "warnings": ["recorded solver warning"],
        }

    monkeypatch.setattr(mom, "solve_capacitance_matrix", solve)
    report = run_extract(
        str(_INVERTER),
        "sky130",
        str(tmp_path / "inv.spice"),
        parasitics=True,
        mom_net="Y",
    )
    crosscheck = report["parasitics"]["mom_crosscheck"]
    entry = next(net for net in report["parasitics"]["nets"] if net["net"] == "Y")
    assert entry["capacitance_ff"] == crosscheck["mom_capacitance_ff"] == 0.42
    assert crosscheck["panel_count"] == 17
    assert "recorded solver warning" in crosscheck["warnings"]


def test_crosscheck_surfaces_solver_failure_as_an_extraction_error(
    tmp_path, monkeypatch
):
    def fail(*args, **kwargs):
        raise mom.MomError("solver unavailable")

    monkeypatch.setattr(mom, "solve_capacitance_matrix", fail)
    with pytest.raises(
        ExtractError, match="--mom-net cross-check failed: solver unavailable"
    ):
        run_extract(
            str(_INVERTER),
            "sky130",
            str(tmp_path / "inv.spice"),
            parasitics=True,
            mom_net="Y",
        )
