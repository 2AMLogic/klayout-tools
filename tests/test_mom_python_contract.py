"""MoM input validation and Touchstone serialization without a native solve."""

import json

import klayout.db as kdb
import pytest

from klayout_tools.mom import MomError, _stackup_boxes, run_mom, write_touchstone_s2p
from klayout_tools.mom_winding import winding_touchstone_comments


@pytest.mark.parametrize(
    ("qualities", "peak", "srf", "expected_peak", "expected_srf"),
    [
        (
            [1, 4, 2],
            4,
            None,
            "4 dimensionless, bracketed by sweep samples at 1e+09 and 3e+09 Hz",
            "self-resonant frequency: not bracketed by the sweep "
            "(1e+09 to 3e+09 Hz, 3 points); not extrapolated",
        ),
        (
            [2, 1, -1],
            None,
            2.5e9,
            "not bracketed by the sweep (1e+09 to 3e+09 Hz, 3 points); "
            "not extrapolated",
            "self-resonant frequency (first Im Z crossing, inductive to capacitive): "
            "2.5e+09 Hz, bracketed by sweep samples at 2e+09 and 3e+09 Hz",
        ),
    ],
)
def test_winding_comments_report_q_peak_and_resonance_independently(
    qualities, peak, srf, expected_peak, expected_srf
):
    frequencies = [1e9, 2e9, 3e9]
    report = {
        "full_wave_sweep": [
            {"frequency_hz": f, "winding_two_port": {"port_q": q}}
            for f, q in zip(frequencies, qualities, strict=True)
        ],
        "winding_two_port_summary": {
            "sweep_min_hz": 1e9,
            "sweep_max_hz": 3e9,
            "port_q_peak": peak,
            "port_q_peak_frequency_hz": 2e9 if peak is not None else None,
            "port_q_peak_bracket_hz": [1e9, 3e9] if peak is not None else None,
            "self_resonant_frequency_hz": srf,
            "self_resonant_bracket_hz": [2e9, 3e9] if srf is not None else None,
        },
    }
    lines = winding_touchstone_comments(report)
    assert f"port Q at 2e+09 Hz: {qualities[1]}" in lines
    assert f"port Q peak: {expected_peak}" in lines
    assert ("port Q peak frequency: 2e+09 Hz" in lines) == (peak is not None)
    assert expected_srf in lines


def test_write_touchstone_s2p_known_good_output():
    """A hand-built report with a single frequency point round-trips to a
    known-good Touchstone body: the option line matches the shared
    reference impedance, and the data line orders S11 S21 S12 S22 (the
    Touchstone spec's 2-port-specific column-major order) with real/
    imaginary values matching the JSON fields exactly (repr()'d, so the
    decimal text round-trips the float bit-for-bit -- no lossy magnitude/
    phase conversion)."""
    report = {
        "file": "plate.gds",
        "spec": "plate.mom.json",
        "ports": [
            {"position_um": 0.0, "reference_impedance_ohm": 452.0},
            {"position_um": 500.0, "reference_impedance_ohm": 452.0},
        ],
        "full_wave_sweep": [
            {
                "frequency_hz": 1.0e9,
                "s_parameters": {
                    "s11_real": 8.5e-13,
                    "s11_imag": -9.6e-15,
                    "s12_real": 0.999936,
                    "s12_imag": -0.011323,
                    "s21_real": 0.999936,
                    "s21_imag": -0.011323,
                    "s22_real": 8.5e-13,
                    "s22_imag": -9.6e-15,
                },
            }
        ],
    }

    text = write_touchstone_s2p(report)
    lines = text.splitlines()

    # Header comments (`!`) then exactly one option line (`#`) then exactly
    # one data line for this single-frequency sweep.
    comment_lines = [line for line in lines if line.startswith("!")]
    assert comment_lines  # at least one, for provenance
    assert "# HZ S RI R 452.0" in lines
    data_lines = [line for line in lines if line and not line.startswith(("!", "#"))]
    assert data_lines == [
        "1000000000.0 8.5e-13 -9.6e-15 0.999936 -0.011323 0.999936 "
        "-0.011323 8.5e-13 -9.6e-15"
    ]
    assert text.endswith("\n")


def test_write_touchstone_s2p_single_frequency_sweep_is_one_data_line():
    """Edge case: a one-point sweep produces exactly one data line (not an
    off-by-one or an empty file)."""
    report = {
        "ports": [
            {"position_um": 0.0, "reference_impedance_ohm": 50.0},
            {"position_um": 500.0, "reference_impedance_ohm": 50.0},
        ],
        "full_wave_sweep": [
            {
                "frequency_hz": 2.4e9,
                "s_parameters": {
                    "s11_real": 0.0,
                    "s11_imag": 0.0,
                    "s12_real": 1.0,
                    "s12_imag": 0.0,
                    "s21_real": 1.0,
                    "s21_imag": 0.0,
                    "s22_real": 0.0,
                    "s22_imag": 0.0,
                },
            }
        ],
    }
    text = write_touchstone_s2p(report)
    data_lines = [
        line for line in text.splitlines() if line and not line.startswith(("!", "#"))
    ]
    assert len(data_lines) == 1


def test_write_touchstone_s2p_no_s_parameters_is_a_clear_error():
    """`ports` unset in the originating spec -- no `s_parameters` in the
    report -- must raise a clear MomError, not crash or write an invalid
    file."""
    report = {
        "full_wave_sweep": [{"frequency_hz": 1.0e9}],
    }
    with pytest.raises(MomError, match="no S-parameters"):
        write_touchstone_s2p(report)


def test_write_touchstone_s2p_no_full_wave_sweep_is_a_clear_error():
    """A report from a spec that never set `frequencies_hz`/`ports` at all
    (no `full_wave_sweep` key whatsoever) is the same clear error, not a
    KeyError."""
    report = {}
    with pytest.raises(MomError, match="no S-parameters"):
        write_touchstone_s2p(report)


def test_write_touchstone_s2p_mismatched_port_impedances_is_a_clear_error():
    """Differing per-port reference impedances (the Design Note's
    unsupported case) raise a clear MomError -- never silently averaged."""
    report = {
        "ports": [
            {"position_um": 0.0, "reference_impedance_ohm": 50.0},
            {"position_um": 500.0, "reference_impedance_ohm": 75.0},
        ],
        "full_wave_sweep": [
            {
                "frequency_hz": 1.0e9,
                "s_parameters": {
                    "s11_real": 0.0,
                    "s11_imag": 0.0,
                    "s12_real": 1.0,
                    "s12_imag": 0.0,
                    "s21_real": 1.0,
                    "s21_imag": 0.0,
                    "s22_real": 0.0,
                    "s22_imag": 0.0,
                },
            }
        ],
    }
    with pytest.raises(MomError, match="differing"):
        write_touchstone_s2p(report)


def test_repeated_conductor_requires_consistent_conductivity(tmp_path):
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    top.shapes(layout.layer(1, 0)).insert(kdb.Box(0, 0, 1000, 1000))
    gds = tmp_path / "wire.gds"
    layout.write(str(gds))

    # Missing layers are allowed in a shared stackup. Their material still
    # applies to the named conductor when it appears on a populated layer.
    conductor = {"conductor": "wire", "z0_um": 0.0, "z1_um": 1.0}
    spec = tmp_path / "wire.json"
    spec.write_text(
        json.dumps(
            {
                "background_permittivity": 3.9,
                "stackup": [
                    {**conductor, "layer": "2/0", "conductivity_S_per_m": 1e7},
                    {**conductor, "layer": "1/0", "conductivity_S_per_m": 2e7},
                ],
            }
        )
    )

    with pytest.raises(MomError, match="conductor 'wire' has conflicting conductivity"):
        run_mom(str(gds), str(spec))


def test_stackup_reads_exact_outlines_in_top_cell_coordinates():
    layout = kdb.Layout()
    layout.dbu = 0.5
    top = layout.create_cell("TOP")
    child = layout.create_cell("WINDINGS")
    top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans(20, 40)))

    ring = kdb.Polygon(kdb.Box(0, 0, 20, 20))
    ring.insert_hole(kdb.Box(4, 4, 8, 8))
    child.shapes(layout.layer(1, 0)).insert(ring)
    path = kdb.Path([kdb.Point(0, 0), kdb.Point(20, 0)], 4, 4, 6)
    child.shapes(layout.layer(2, 0)).insert(path)
    child.shapes(layout.layer(3, 0)).insert(kdb.Box(0, 0, 20, 20))

    spec = {
        "stackup": [
            {"layer": "1/0", "conductor": "ring", "z0_um": 1, "z1_um": 2},
            {"layer": "2/0", "conductor": "path", "z0_um": 3, "z1_um": 4},
            {"layer": "3/0", "conductor": "box", "z0_um": 5, "z1_um": 6},
        ]
    }
    _, _, outlines, _ = _stackup_boxes(layout, top, spec, "stackup.json")

    (ring_outline,) = outlines["ring"]
    assert (ring_outline["z0_um"], ring_outline["z1_um"]) == (1, 2)
    assert {tuple(point) for point in ring_outline["points_um"]} == {
        (10, 20),
        (10, 30),
        (20, 30),
        (20, 20),
    }
    (hole,) = ring_outline["holes_um"]
    assert {tuple(point) for point in hole} == {(12, 22), (12, 24), (14, 24), (14, 22)}

    (path_outline,) = outlines["path"]
    assert (path_outline["z0_um"], path_outline["z1_um"]) == (3, 4)
    assert path_outline["holes_um"] == []
    assert {tuple(point) for point in path_outline["points_um"]} == {
        (8, 19),
        (8, 21),
        (23, 21),
        (23, 19),
    }
    assert outlines["box"] == []


def test_cli_shunt_only_renders_the_native_report(tmp_path, monkeypatch, capsys):
    """The report adapter must accept a sweep with no full-wave fields."""
    import klayout_tools.mom as mom
    from klayout_tools.cli import main

    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    top.shapes(layout.layer(1, 0)).insert(kdb.Box(0, 0, 1000, 1000))
    gds = tmp_path / "pad.gds"
    layout.write(str(gds))
    spec = tmp_path / "pad.json"
    spec.write_text(
        json.dumps(
            {
                "background_permittivity": 1,
                "frequencies_hz": [1e9],
                "shunt_only": True,
                "stackup": [
                    {"z0_um": -1, "z1_um": 0, "permittivity": 3.9},
                    {"layer": "1/0", "conductor": "pad", "z0_um": 0, "z1_um": 0},
                ],
            }
        )
    )

    class Native:
        @staticmethod
        def solve_mom_json(payload):
            request = json.loads(payload)
            assert request["shunt_only"] and request["frequencies_hz"] == [1e9]
            return json.dumps(
                {
                    "panel_count": 4,
                    "conductors": ["pad"],
                    "capacitance_matrix_ff": [[1]],
                    "warnings": [],
                    "shunt_sweep": [
                        {
                            "frequency_hz": 1e9,
                            "capacitance_matrix_real_ff": [[1]],
                            "capacitance_matrix_imag_ff": [[0]],
                            "admittance_matrix_real_s": [[0]],
                            "admittance_matrix_imag_s": [[6.2831853e-6]],
                        }
                    ],
                }
            )

    monkeypatch.setattr(mom, "_load_native", lambda: Native)
    assert main(["mom", str(gds), str(spec)]) == 0
    text = capsys.readouterr().out
    assert "layered shunt at 1e+09 Hz" in text
    assert "6.28319e-06" in text
