"""MoM input validation and Touchstone serialization without a native solve."""

import json

import klayout.db as kdb
import pytest

from klayout_tools.mom import MomError, run_mom, write_touchstone_s2p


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
