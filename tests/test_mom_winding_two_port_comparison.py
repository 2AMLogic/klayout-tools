"""Replay of the recorded two-port spiral comparison (issue #10061): `klt mom`
against geode-fem, `examples/em/spiral_two_port/comparison.json`.

No FEM solver, mesher or native extension is needed except where a test says
so: the recorded samples are reduced again by the example's own code, so the
recorded values, error estimates and findings cannot drift from them. See
`docs/design/mom-validation.md`'s "Two-port winding result".
"""

from __future__ import annotations

import copy
import itertools
import json
import math
import runpy
import sys
from pathlib import Path

import pytest

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/em/spiral_two_port"
RESULTS = EXAMPLE / "comparison.json"


@pytest.fixture(scope="module")
def compare():
    """The globals of `compare.py`."""
    saved = sys.path.copy()
    try:
        yield runpy.run_path(str(EXAMPLE / "compare.py"))["main"].__globals__
    finally:
        sys.path[:] = saved


@pytest.fixture(scope="module")
def recorded():
    return json.loads(RESULTS.read_text())


def _assert_close(actual, expected, path="cross_check"):
    if isinstance(expected, dict):
        assert actual.keys() == expected.keys(), path
        for key, value in expected.items():
            _assert_close(actual[key], value, f"{path}.{key}")
    elif isinstance(expected, float):
        assert actual == pytest.approx(expected, rel=1e-9, abs=1e-15), path
    else:
        assert actual == expected, path


def test_recorded_cross_check_follows_from_the_recorded_samples(compare, recorded):
    assert compare["missing_runs"](recorded) == []
    _assert_close(compare["cross_check"](recorded), recorded["cross_check"])


def test_recorded_fem_runs_match_the_committed_sources(compare, recorded):
    for name, run in recorded["fem"].items():
        assert run["driver_sha256"] == compare["driver_sha256"](), name
        assert run["mesh_sha256"] == compare["mesh_source_sha256"](), name


def test_every_fem_run_drives_the_same_terminal_as_klt_mom(recorded):
    for name, run in recorded["fem"].items():
        assert run["port1_um"] == [-30.0, -30.0], name


@pytest.mark.parametrize("port", [None, [0.0, 0.0]])
def test_replay_refuses_a_missing_or_reversed_fem_port(compare, recorded, port):
    results = copy.deepcopy(recorded)
    run = results["fem"]["wafer/medium"]
    if port is None:
        del run["port1_um"]
    else:
        run["port1_um"] = port
    with pytest.raises(ValueError, match="wafer/medium.*must drive port 1"):
        compare["cross_check"](results)


def test_fem_drives_the_outer_sheet_and_shorts_the_inner_one(compare):
    """Pass a small Cartesian mesh through the same boundary export as gmsh."""
    np = pytest.importorskip("numpy")
    import fem_mesh

    args = fem_mesh.parser().parse_args(
        ["--stack", "grounded_oxide", "--out", "unused"]
    )
    domain = fem_mesh._Domain(args)
    # One brick between each pair of consecutive wall coordinates. Omit the
    # conductor volume and split every remaining brick into six tetrahedra.
    axes = []
    for axis, center in enumerate((domain.cx, domain.cy)):
        walls = {center - domain.half, center + domain.half}
        for box in domain.boxes:
            walls.update((box[axis], box[axis + 2]))
        axes.append(sorted(walls))
    axes.append([0.0, fem_mesh.Z0_UM, fem_mesh.Z1_UM, domain.top])
    nodes = np.array(list(itertools.product(*axes)))
    ids = np.arange(len(nodes)).reshape(tuple(map(len, axes)))
    steps = np.eye(3, dtype=int)
    # Walk from a brick's lower to upper corner, one axis step at a time.
    paths = [
        np.vstack(([0, 0, 0], steps[list(order)].cumsum(axis=0)))
        for order in itertools.permutations(range(3))
    ]
    tets = []
    for cell in np.ndindex(*(n - 1 for n in ids.shape)):
        x, y, z = nodes[ids[cell]]
        if z == fem_mesh.Z0_UM and any(
            x0 <= x < x1 and y0 <= y < y1 for x0, y0, x1, y1 in domain.boxes
        ):
            continue
        tets.extend(ids[tuple((cell + path).T)] for path in paths)
    faces = fem_mesh._faces(nodes, np.array(tets), domain)

    # Independently identify both whole sheets on the exported triangles.
    def triangles(vertices, axis, fixed, center):
        c = nodes[np.asarray(vertices)]
        on_foot = (c[:, :, axis] == fixed) & (abs(c[:, :, 1 - axis] - center) <= 1)
        on_sheet = (on_foot & (c[:, :, 2] >= 0) & (c[:, :, 2] <= 3)).all(axis=1)
        return on_sheet.sum()

    driven, pec = faces["port_faces"], faces["pec_faces"]
    assert len(driven) == triangles(driven, 1, -30, -30) == 2
    assert triangles(pec, 1, -30, -30) == 0
    assert triangles(pec, 0, 0, 0) == 2


def test_recorded_solves_are_converged_and_checked(recorded):
    checks = 0
    for name, run in recorded["fem"].items():
        assert max(p["residual_rel"] for p in run["points"]) < 1e-8, name
        if check := run.get("solver_check"):
            # geode-fem's own direct solve against the exported system.
            assert check["pardiso_z_ohm"] == pytest.approx(
                check["faer_z_ohm"], rel=1e-7
            ), name
            checks += 1
    assert checks == 2, "one solver check per stack"


@pytest.mark.parametrize("side, name", [("fem", "wafer/fine"), ("mom", "wafer/fine")])
def test_a_run_of_another_preset_is_refused(compare, recorded, side, name):
    results = copy.deepcopy(recorded)
    results[side][name]["preset"]["panel_size_um" if side == "mom" else "h_um"] = 9.0
    with pytest.raises(ValueError, match="does not match its preset"):
        compare["cross_check"](results)


def test_mixed_fem_sources_are_refused(compare, recorded):
    results = copy.deepcopy(recorded)
    results["fem"]["wafer/fine"]["driver_sha256"] = "0" * 64
    with pytest.raises(ValueError, match="mixed"):
        compare["cross_check"](results)


def test_the_differences_beyond_the_error_are_the_reported_findings(recorded):
    """Each is filed or explained in the validation guide; a new one, or a
    widened estimate that hides one, fails here."""
    found = {
        (stack, key)
        for stack in ("grounded_oxide", "wafer")
        for key, row in recorded["cross_check"][stack]["quantities"].items()
        if row["exceeds_estimate"]
    }
    both = ("q_peak", "q_peak_frequency_hz", "srf_hz")
    assert found == {
        *((stack, key) for stack in ("grounded_oxide", "wafer") for key in both),
        # The return strap and ports, which `klt mom` does not have.
        ("wafer", "l_1ghz_h"),
    }


def test_the_named_causes_account_for_what_they_are_said_to(recorded):
    for stack in ("grounded_oxide", "wafer"):
        check = recorded["cross_check"][stack]
        # Distributing the shunt closes the SRF gap (#11946) ...
        srf = check["quantities"]["srf_hz"]["relative_difference"]
        line = check["line_diagnostic"]["srf_hz"]["relative_difference"]
        # Both shipped SRFs are over 8% low. The diagnostic moves across
        # the FEM reference and removes more than half that discrepancy.
        assert srf > 0.08
        assert -srf / 2 < line < 0
        # ... and then only the current's crowding brings Q back (#12006).
        q = check["line_diagnostic"]["q_peak"]
        fem = check["quantities"]["q_peak"]["fem"]
        assert q["value"] > 1.04 * fem
        assert q["with_loss_factor"] == pytest.approx(fem, rel=0.06)
    wafer = recorded["cross_check"]["wafer"]
    conductors = wafer["unmatched"]["closure_h"] - wafer["unmatched"]["cross_section_h"]
    assert wafer["quantities"]["l_1ghz_h"]["difference"] == pytest.approx(
        conductors, abs=5e-12
    )


# The summary and the sampling rule, on a circuit with closed forms: a series
# R-L branch with a capacitor across the port.
_R, _L, _C = 3.0, 0.6e-9, 40e-15


def _rlc(frequencies_hz):
    out = []
    for f in frequencies_hz:
        w = 2.0 * math.pi * f
        z = 1.0 / (1.0 / complex(_R, w * _L) + 1j * w * _C)
        out.append({"frequency_hz": f, "z_ohm": [z.real, z.imag]})
    return out


def test_sampling_and_summary_recover_a_known_resonance(compare):
    points = compare["sample"](_rlc)
    summary = compare["summarize"](points)
    srf = math.sqrt(1.0 / (_L * _C) - (_R / _L) ** 2) / (2.0 * math.pi)
    # Q = w (L - C R^2 - w^2 L^2 C) / R peaks at w^2 = (L - C R^2)/(3 L^2 C).
    w_peak = math.sqrt((_L - _C * _R**2) / (3.0 * _L**2 * _C))
    q_peak = w_peak * (_L - _C * _R**2 - (w_peak * _L) ** 2 * _C) / _R
    assert summary["srf_hz"] == pytest.approx(srf, rel=1e-4)
    assert summary["q_peak"] == pytest.approx(q_peak, rel=2e-3)
    assert summary["q_peak_frequency_hz"] == pytest.approx(
        w_peak / (2.0 * math.pi), rel=3e-2
    )
    assert abs(summary["srf_hz"] - srf) <= summary["sampling_error"]["srf_hz"] + 1.0


def test_summary_never_extrapolates(compare):
    with pytest.raises(ValueError, match="do not bracket"):
        compare["summarize"](_rlc([1e9, 2e9, 4e9]))


def test_extrapolation_sums_shrinking_steps_only(compare):
    reference, error, ratio = compare["extrapolate"]([1.0, 1.5, 1.75])
    assert (reference, error, ratio) == pytest.approx((2.0, 0.25, 0.5))
    # A step that grows, or turns back, leaves the finest value.
    assert compare["extrapolate"]([1.0, 1.1, 1.3])[:2] == pytest.approx((1.3, 0.2))
    assert compare["extrapolate"]([1.0, 1.5, 1.4])[:2] == pytest.approx((1.4, 0.1))


def test_interpolating_the_substrate_correction_is_not_the_disagreement(
    compare, recorded
):
    """Direct `klt mom` solves between the anchors against the interpolation."""
    check = recorded["cross_check"]["wafer"]["interpolation_check"]
    assert check["max_relative_to_series_impedance"] < 5e-4
    assert len(recorded["mom"]["wafer/between_seg30"]["points"]) >= 5


def test_closure_filaments_follow_the_neumann_closed_form():
    closure = runpy.run_path(str(EXAMPLE / "spiral_unmatched.py"))
    length, apart = 100.0, 20.0
    bar = ((0.0, 0.0, 0.0), (length, 0.0, 0.0))
    other = ((0.0, apart, 0.0), (length, apart, 0.0))
    d = math.hypot(apart, closure["RADIUS_UM"])
    expected = (
        2e-7
        * length
        * 1e-6
        * (math.asinh(length / d) - math.hypot(1.0, d / length) + d / length)
    )
    assert closure["mutual_h"](bar, other) == pytest.approx(expected, rel=1e-4)
    across = ((50.0, -10.0, 5.0), (50.0, 10.0, 5.0))
    assert closure["mutual_h"](bar, across) == 0.0


def test_cross_section_solution_follows_the_round_wire_closed_forms():
    """A round wire over a plane: capacitance `2 pi eps / acosh(h / a)`, and a
    surface current that loses `h / sqrt(h^2 - a^2)` times a uniform one."""
    unmatched = runpy.run_path(str(EXAMPLE / "spiral_unmatched.py"))
    height, radius, sides = 4.0, 2.0, 80
    circle = [
        (
            radius * math.cos(2.0 * math.pi * i / sides),
            height + radius * math.sin(2.0 * math.pi * i / sides),
        )
        for i in range(sides)
    ]
    q, loss = unmatched["tem_line"](circle, True)
    assert q == pytest.approx(1.0 / math.acosh(height / radius), rel=2e-3)
    assert loss == pytest.approx(height / math.sqrt(height**2 - radius**2), rel=2e-3)


def test_recomposed_wafer_model_matches_klt_mom(compare, recorded, tmp_path):
    """The wafer sweeps recompose `klt mom`'s two-port model from its parts.
    At an anchor frequency and the preset's mesh that is the direct solve.
    The substrate correction and the reference both come from the record, so
    a later change to that correction does not stale this check."""
    pytest.importorskip("klt_mom_native", reason="klt_mom_native is not built")
    anchors = recorded["mom"]["wafer/anchor_seg30"]["points"]
    direct = next(p for p in anchors if p["frequency_hz"] == 37e9)
    preset = compare["MOM_RUNS"]["wafer/preset_mesh"]
    assert preset["conductance_from"] == "wafer/anchor_seg30"
    evaluate = runpy.run_path(str(EXAMPLE / "spiral_mom.py"))["composed_evaluator"]
    composed = evaluate(preset, anchors, tmp_path, anchors)
    (point,) = composed([direct["frequency_hz"]])
    assert point["z_ohm"] == pytest.approx(direct["z_ohm"], rel=1e-3)


def test_the_sampling_term_goes_through_the_reference(compare, recorded):
    """The reference combines runs nonlinearly, so its sampling error is its
    own change under the coarser rule, not one input run's."""

    def reference(runs, key):
        levels = [runs[n]["resampled"][key] for n in ("medium", "fine", "finer")]
        box = runs["box_large"]["resampled"][key] - runs["medium"]["resampled"][key]
        return compare["extrapolate"](levels)[0] + box

    for stack in ("grounded_oxide", "wafer"):
        check = recorded["cross_check"][stack]
        for key, row in check["quantities"].items():
            shift = abs(reference(check["fem_runs"], key) - row["fem"])
            assert row["fem_error"]["sampling"] == pytest.approx(shift, abs=1e-15)


def test_the_wafer_conductance_is_solved_at_each_runs_panel_size(compare, recorded):
    for name, preset in compare["MOM_RUNS"].items():
        if preset["stack"] != "wafer":
            continue
        source = preset["conductance_from"]
        anchor = compare["MOM_ANCHOR_RUNS"][source]
        assert anchor["panel_size_um"] == preset["panel_size_um"], name
        # ... and the recorded samples used it: `G / f^2` is within its range.
        solved = [
            a["shunt_admittance_s"][0] / a["frequency_hz"] ** 2
            for a in recorded["mom"][source]["points"]
        ]
        for point in recorded["mom"][name]["points"]:
            used = point["shunt_admittance_s"][0] / point["frequency_hz"] ** 2
            assert min(solved) * (1 - 1e-9) <= used <= max(solved) * (1 + 1e-9), name


def test_wafer_panel_refinement_against_a_direct_solve(recorded):
    mom = recorded["mom"]
    check, composed = mom["wafer/direct_panel_fine"], mom["wafer/panel_fine"]
    assert check["preset"]["panel_size_um"] == composed["preset"]["panel_size_um"]
    assert (
        check["preset"]["segment_size_um"]
        == composed["preset"]["series_segment_size_um"]
    )
    (direct,) = check["points"]
    point = next(
        p for p in composed["points"] if p["frequency_hz"] == direct["frequency_hz"]
    )
    # At this anchor the conductance is the full solver's wafer result.
    assert point["shunt_admittance_s"][0] == pytest.approx(
        direct["shunt_admittance_s"][0], rel=1e-9
    )
    # The direct solve also refines the substrate mesh from 15 to 7.5 um.
    assert complex(*point["z_ohm"]) == pytest.approx(
        complex(*direct["z_ohm"]), rel=4e-4
    )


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
    assert "wafer/substrate_step" in saved["mom"]  # made from `anchor_seg30`

    # A writer that computed its run from the old anchor saves nothing.
    before = out.read_text()
    with pytest.raises(ValueError, match="was not computed from the anchors"):
        compare["save"](out, "mom", "wafer/fine", recorded["mom"]["wafer/fine"])
    assert out.read_text() == before


def test_closing_a_sweep_releases_pardiso_even_after_an_error():
    np = pytest.importorskip("numpy")
    sweep_type = runpy.run_path(str(EXAMPLE / "fem_solve.py"))["Sweep"]
    # No MKL: stand in for the constructor and the library call.
    sweep = sweep_type.__new__(sweep_type)
    sweep.np, sweep.n, sweep.analysed = np, 2, True
    phases = []
    sweep._pardiso = lambda phase, *arrays: phases.append(phase)
    with pytest.raises(RuntimeError, match="boom"), sweep:
        raise RuntimeError("boom")
    sweep.close()
    assert phases == [-1]


@pytest.mark.parametrize("build", [None, "0" * 16])
def test_runs_of_more_than_one_solver_build_are_refused(compare, recorded, build):
    results = copy.deepcopy(recorded)
    results["mom"]["grounded_oxide/fine"]["solver_fingerprint"] = build
    with pytest.raises(ValueError, match="solver builds"):
        compare["cross_check"](results)


def test_only_shunt_solves_may_be_carried_over_from_another_build(compare, recorded):
    carried = {n for n, r in recorded["mom"].items() if "reused_from_fingerprint" in r}
    assert carried == {"wafer/shunt_panel5", "wafer/shunt_panel2p5"}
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


def test_staging_never_writes_to_the_supplied_checkout(compare, tmp_path):
    checkout = tmp_path / "geode-fem"
    keep = checkout / "examples/spiral_two_port/keep.txt"
    keep.parent.mkdir(parents=True)
    keep.write_text("mine")
    # `--work` set to the checkout's parent would stage inside the input.
    with pytest.raises(ValueError, match="pass another --work"):
        compare["build_driver"](checkout, tmp_path)
    assert keep.read_text() == "mine"


def test_staging_replaces_only_its_own_directory(compare, tmp_path, monkeypatch):
    keep = tmp_path / "work/geode-fem/examples/spiral_two_port/keep.txt"
    keep.parent.mkdir(parents=True)
    keep.write_text("mine")

    class Done:
        stdout = compare["GEODE_FEM_COMMIT"]

    monkeypatch.setattr(compare["subprocess"], "run", lambda *a, **k: Done())
    monkeypatch.delenv("CARGO_TARGET_DIR", raising=False)
    build = compare["build_driver"]
    with pytest.raises(ValueError, match="was not staged by this script"):
        build(tmp_path / "input", tmp_path / "work")
    assert keep.read_text() == "mine"

    # What it staged itself it may stage again.
    keep.unlink()
    keep.parent.rmdir()
    for _ in range(2):
        build(tmp_path / "input", tmp_path / "work")
    assert (keep.parent / "Cargo.toml").is_file()


def test_the_fem_materials_follow_the_stackup(compare, recorded, monkeypatch):
    """A change to `driver.STACKUP` reaches the FEM mesh, and marks the
    recorded FEM runs as made from another stackup."""
    np = pytest.importorskip("numpy")
    import fem_mesh
    import spiral_mom

    driver = spiral_mom._driver()
    winding, wafer, oxide = copy.deepcopy(driver.STACKUP)
    winding["conductivity_S_per_m"] = 4.0e7
    wafer.update(conductivity_S_per_m=5000.0, permittivity=11.0, z0_um=-500.0)
    oxide["permittivity"] = 4.1
    driver.STACKUP = [winding, wafer, oxide]
    monkeypatch.setattr(spiral_mom, "_driver", lambda: driver)

    args = fem_mesh.parser().parse_args(["--stack", "wafer", "--out", "unused"])
    domain = fem_mesh._Domain(args)
    assert domain.floor == -500.0
    assert domain.inputs["winding_conductivity_s_per_m"] == 4.0e7
    # One tetrahedron below `z = 0` and one above it.
    corners = [(0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, -1), (0, 0, 1)]
    materials = fem_mesh._materials(
        np.array(corners, dtype=float), np.array([[0, 1, 2, 3], [0, 1, 2, 4]]), domain
    )
    assert materials == {"eps_r": [11.0, 4.1], "sigma_s_per_m": [5000.0, 0.0]}
    with pytest.raises(ValueError, match="another stackup"):
        compare["cross_check"](recorded)
