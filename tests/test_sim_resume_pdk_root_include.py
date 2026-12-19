"""Same-path ``$PDK_ROOT`` include controls for the resume closure key
(issue #8395, review of #8399).

Split from ``test_sim_resume_include_closure.py`` to stay under the
per-file size ratchet; the shared helpers are imported from there.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools import sim
from test_sim_resume_include_closure import (
    _interrupt_after_first_record,
    _Interrupted,
    _local_request,
    _vout,
    needs_ngspice,
)

# --------------------------------------------------------------------------- #
# A same-path `$PDK_ROOT` include edited or deleted between runs (review of
# #8399): the target string is unchanged, so only its bytes can tell.
# --------------------------------------------------------------------------- #


def _pdk_request(tmp_path, monkeypatch) -> Path:
    pdk = tmp_path / "pdk"
    pdk.mkdir()
    monkeypatch.setenv("PDK_ROOT", str(pdk))
    (pdk / "qualification.inc").write_text("R2 out 0 1000\n")
    (tmp_path / "body.spice").write_text(
        "R1 power out 1k\nVdd power 0 DC {vdd}\n.param vdd=1.0\n"
        '.include "$PDK_ROOT/qualification.inc"\nC1 out 0 1n\n'
    )
    return _local_request(tmp_path)


def _pdk_partial(tmp_path, monkeypatch) -> tuple[Path, Path]:
    request = _pdk_request(tmp_path, monkeypatch)
    artifacts = tmp_path / "results"
    with monkeypatch.context() as patch:
        _interrupt_after_first_record(patch)
        with pytest.raises(_Interrupted):
            sim.run_sim(str(request), artifacts_dir=str(artifacts), resume=True)
    return request, artifacts


@needs_ngspice
def test_unchanged_pdk_root_include_still_resumes(tmp_path, monkeypatch):
    request, artifacts = _pdk_partial(tmp_path, monkeypatch)

    resumed = sim.run_sim(str(request), artifacts_dir=str(artifacts), resume=True)

    assert resumed["environment"]["resume"]["resumed_corners"] == 1
    assert resumed["status"] == "pass"


@needs_ngspice
def test_same_path_pdk_root_edit_invalidates_a_partial_local_checkpoint(
    tmp_path, monkeypatch
):
    request, artifacts = _pdk_partial(tmp_path, monkeypatch)
    (tmp_path / "pdk" / "qualification.inc").write_text("R2 out 0 900\n")

    resumed = sim.run_sim(str(request), artifacts_dir=str(artifacts), resume=True)
    fresh = sim.run_sim(str(request), artifacts_dir=str(tmp_path / "fresh"))

    assert resumed["environment"]["resume"]["resumed_corners"] == 0
    assert _vout(resumed) == _vout(fresh)
    assert resumed["status"] == fresh["status"] == "fail"


@needs_ngspice
def test_deleted_pdk_root_include_is_never_answered_from_recorded_measurements(
    tmp_path, monkeypatch
):
    request, artifacts = _pdk_partial(tmp_path, monkeypatch)
    (tmp_path / "pdk" / "qualification.inc").unlink()

    resumed = sim.run_sim(str(request), artifacts_dir=str(artifacts), resume=True)

    assert resumed["environment"]["resume"]["resumed_corners"] == 0
    assert 0.5 not in _vout(resumed)
    assert resumed["status"] != "pass"
