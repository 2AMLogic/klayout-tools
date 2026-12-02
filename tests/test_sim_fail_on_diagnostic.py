"""Tests for the ``options.fail_on_diagnostic`` selectability check (issue #8552).

A code ``klt sim`` attaches only *after* a corner is graded can never match the
option, so naming one is a loud application error rather than an accepted-but-inert
selection (the silent-pass defect). Split out of ``test_sim.py``, which sits at its
file-size cap; the plain accepted/unknown-code cases stay there.
"""

from __future__ import annotations

import pytest

from klayout_tools import sim, sim_fail_on_diagnostic


@pytest.mark.parametrize("code", ["waveform_too_large", "convergence_retry"])
def test_validate_fail_on_diagnostic_names_post_grading_records(code):
    """Both codes used to sit in the selectable vocabulary (issue #8552); they are
    named as emitted-never-selectable rather than passed off as typos."""
    with pytest.raises(sim.SimError, match="emitted, never selectable"):
        sim._validate_fail_on_diagnostic([code])


@pytest.mark.parametrize("code", sorted(sim._GRADING_MARKER_CODES))
def test_validate_fail_on_diagnostic_rejects_every_grading_marker_code(code):
    """Issue #8552: no code attached downstream of the `fail_on_diagnostic`
    match may sit in the selectable vocabulary -- accepted-but-inert is the
    silent-pass defect, so every marker is a loud application error."""
    assert code not in sim.DIAGNOSTIC_CODES
    with pytest.raises(sim.SimError, match="emitted, never selectable") as excinfo:
        sim._validate_fail_on_diagnostic([code])
    assert code in str(excinfo.value)
    for other in sorted(sim._GRADING_MARKER_CODES):
        assert other in str(excinfo.value)


def test_require_selectable_code_accepts_every_graded_code():
    for code in sorted(sim.DIAGNOSTIC_CODES):
        assert sim_fail_on_diagnostic.require_selectable_code(code) is None


def test_require_selectable_code_distinguishes_unknown_from_post_grading():
    with pytest.raises(sim.SimError, match="unknown diagnostic code"):
        sim_fail_on_diagnostic.require_selectable_code("singular-matrix")
    with pytest.raises(sim.SimError, match="emitted, never selectable"):
        sim_fail_on_diagnostic.require_selectable_code("inconclusive")
