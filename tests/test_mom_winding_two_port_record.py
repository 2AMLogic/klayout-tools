"""What the two-port spiral comparison's record accepts (issue #10061): runs
of one solver build and one stackup, composed from the anchors it holds.

The native extension is needed only where a test says so.
"""

from __future__ import annotations

import copy
import json

import pytest

from helpers import spiral_two_port_record

compare = spiral_two_port_record.compare
recorded = spiral_two_port_record.recorded


def _fixture_with(monkeypatch, layer, **changes):
    """Change one layer of `driver.STACKUP`."""
    import spiral_mom

    driver = spiral_mom._driver()
    driver.STACKUP = copy.deepcopy(driver.STACKUP)
    driver.STACKUP[layer].update(changes)
    monkeypatch.setattr(spiral_mom, "_driver", lambda: driver)
    return spiral_mom


def test_a_changed_anchor_invalidates_its_composed_runs(compare, recorded, tmp_path):
    results = copy.deepcopy(recorded)
    anchor = results["mom"]["wafer/anchor_seg15"]
    point = next(p for p in anchor["points"] if p["frequency_hz"] == 9e9)
    point["substrate_impedance_ohm"][0] += 0.25
    with pytest.raises(ValueError, match="recorded anchors"):
        compare["cross_check"](results)

    out = tmp_path / "comparison.json"
    out.write_text(json.dumps(recorded))
    compare["save"](out, "mom", "wafer/anchor_seg15", anchor)
    saved = json.loads(out.read_text())
    assert "cross_check" not in saved
    assert "wafer/fine" in compare["missing_runs"](saved)
    assert "wafer/preset_mesh" in saved["mom"]  # made from `anchor_seg30`

    # A writer that computed its run from the old anchor saves nothing.
    before = out.read_text()
    with pytest.raises(ValueError, match="was not computed from the anchors"):
        compare["save"](out, "mom", "wafer/fine", recorded["mom"]["wafer/fine"])
    assert out.read_text() == before


@pytest.mark.parametrize("build", [None, "0" * 16])
def test_runs_of_more_than_one_solver_build_are_refused(compare, recorded, build):
    results = copy.deepcopy(recorded)
    results["mom"]["grounded_oxide/fine"]["solver_fingerprint"] = build
    with pytest.raises(ValueError, match="solver builds"):
        compare["cross_check"](results)


def test_only_shunt_solves_may_be_carried_over_from_another_build(compare, recorded):
    carried = {n for n, r in recorded["mom"].items() if "reused_from_fingerprint" in r}
    assert carried <= {"wafer/shunt_panel5", "wafer/shunt_panel2p5"}
    # Shunt runs solved by the recorded build carry no marker, and pass.
    fresh = copy.deepcopy(recorded)
    for name in carried:
        del fresh["mom"][name]["reused_from_fingerprint"]
    compare["cross_check"](fresh)
    # A solve by the recorded build agrees with the carried samples.
    (direct,) = recorded["mom"]["wafer/direct_panel_fine"]["points"]
    shunt = recorded["mom"]["wafer/shunt_panel2p5"]["points"]
    point = next(p for p in shunt if p["frequency_hz"] == direct["frequency_hz"])
    assert point["shunt_admittance_s"] == pytest.approx(
        direct["shunt_admittance_s"], rel=1e-9
    )
    results = copy.deepcopy(recorded)
    results["mom"]["grounded_oxide/fine"]["reused_from_fingerprint"] = "0" * 16
    with pytest.raises(ValueError, match="must be solved"):
        compare["cross_check"](results)


def test_a_rerun_by_another_solver_build_is_never_mixed_in(compare, recorded, tmp_path):
    out = tmp_path / "comparison.json"
    out.write_text(json.dumps(recorded))
    other = "0" * 16

    # A composed run from another build than its anchors saves nothing.
    composed = {**recorded["mom"]["wafer/fine"], "solver_fingerprint": other}
    before = out.read_text()
    with pytest.raises(ValueError, match="was not computed from the anchors"):
        compare["save"](out, "mom", "wafer/fine", composed)
    assert out.read_text() == before

    # A direct run from another build drops every run of the recorded one.
    direct = {
        **recorded["mom"]["wafer/direct_panel_fine"],
        "solver_fingerprint": other,
    }
    compare["save"](out, "mom", "wafer/direct_panel_fine", direct)
    saved = json.loads(out.read_text())
    assert list(saved["mom"]) == ["wafer/direct_panel_fine"]
    assert saved["fem"] == recorded["fem"]
    assert "cross_check" not in saved


def test_a_run_solved_on_another_stackup_is_never_published(
    compare, recorded, tmp_path
):
    results = copy.deepcopy(recorded)
    other = results["mom"]["grounded_oxide/fine"]
    other["inputs"]["stackup"][0]["conductivity_S_per_m"] = 4.0e7
    with pytest.raises(ValueError, match="grounded_oxide/fine.*another stackup"):
        compare["cross_check"](results)

    # Saved while the fixture had that value, the next run drops it.
    out = tmp_path / "comparison.json"
    out.write_text(json.dumps(results))
    name = "grounded_oxide/panel_fine"
    compare["save"](out, "mom", name, recorded["mom"][name])
    saved = json.loads(out.read_text())
    assert compare["missing_runs"](saved) == ["grounded_oxide/fine"]
    assert "cross_check" not in saved

    # And it cannot be added to a record of the fixture as it is now.
    before = out.read_text()
    with pytest.raises(ValueError, match="fixture's stackup"):
        compare["save"](out, "mom", "grounded_oxide/fine", other)
    assert out.read_text() == before


def test_the_wafers_return_ground_is_part_of_its_stackup(
    compare, recorded, monkeypatch
):
    spiral_mom = _fixture_with(monkeypatch, 1, ground_plane=False)
    with pytest.raises(ValueError, match="another stackup"):
        compare["cross_check"](recorded)
    # Nor do runs that agree on having none compare: the FEM grounds its floor.
    results = copy.deepcopy(recorded)
    for side in ("mom", "fem"):
        for run in results[side].values():
            stack = run["preset"].get("stack", "wafer")
            run["inputs"] = spiral_mom.physical_inputs(stack)
    with pytest.raises(ValueError, match="no ground plane"):
        compare["cross_check"](results)


def test_composing_from_anchors_of_another_stackup_is_refused(
    compare, recorded, tmp_path
):
    pytest.importorskip("klt_mom_native", reason="klt_mom_native is not built")
    import spiral_mom

    results = copy.deepcopy(recorded)
    for run in results["mom"].values():
        run["solver_fingerprint"] = spiral_mom.solver_fingerprint()
    anchor = results["mom"]["wafer/anchor_seg15"]
    anchor["inputs"]["stackup"][0]["conductivity_S_per_m"] = 4.0e7
    with pytest.raises(ValueError, match="another stackup"):
        spiral_mom.run_mom_preset("wafer/fine", tmp_path, results)


def test_recomposition_follows_a_change_of_winding_conductivity(
    compare, tmp_path, monkeypatch
):
    """A direct wafer solve against the recomposed one with another metal. The
    anchors are the direct solve's own parts, so interpolating them is exact."""
    pytest.importorskip("klt_mom_native", reason="klt_mom_native is not built")
    spiral_mom = _fixture_with(monkeypatch, 0, conductivity_S_per_m=4.0e7)
    preset = compare["MOM_RUNS"]["wafer/preset_mesh"]
    mesh = {"stack": "wafer", "segment_size_um": 30.0, "panel_size_um": 20.0}
    (direct,) = spiral_mom.mom_evaluator(mesh, tmp_path)([1e9])
    z_sub = complex(*direct["substrate_impedance_ohm"])
    g = direct["shunt_admittance_s"][0]
    anchors = [
        {
            "frequency_hz": k * 1e9,
            "substrate_impedance_ohm": [k * z_sub.real, k * z_sub.imag],
            "shunt_admittance_s": [k**2 * g, 0.0],
        }
        for k in (1, 2, 3, 4)
    ]
    composed = spiral_mom.composed_evaluator(preset, anchors, tmp_path, anchors)
    (point,) = composed([1e9])
    assert point["series_impedance_ohm"] == pytest.approx(
        direct["series_impedance_ohm"], rel=1e-3
    )
