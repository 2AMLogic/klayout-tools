"""Kept-artifact behaviour of ``measurements[].crossings`` (issue #8412): the
``crossings_<k>.raw`` an edge list is read from is intermediate data, so a
corner kept with ``options.keep_artifacts: true`` drops it once the series is
extracted -- and keeps it only when the extraction failed.

Runs against the stubbed ``ngspice`` harness ``tests/test_sim_crossings.py``
uses, so no real simulator is needed.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from klayout_tools import sim
from test_sim_crossings import (
    _DECL,
    _TRIANGLE,
    _rawfile,
    _stub_ngspice,
    _write_body,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_MALFORMED = "not a rawfile at all\n"
_NO_SAMPLES = _rawfile([])


def _also_write_rawfiles(monkeypatch, extra_raws: dict[str, str]) -> None:
    """Chain onto the stubbed `ngspice -b` so it also leaves ``extra_raws``
    (name -> content) in the corner directory, as one deck `write` line per
    crossings entry would (the base stub writes only ``crossings_0.raw``)."""
    stubbed_run = sim.subprocess.run

    def run(cmd, **kwargs):
        completed = stubbed_run(cmd, **kwargs)
        for name, content in extra_raws.items():
            Path(kwargs["cwd"], name).write_text(content, encoding="utf-8")
        return completed

    monkeypatch.setattr(sim.subprocess, "run", run)


def _kept_request(tmp_path: Path, measurements: list[dict]) -> Path:
    _write_body(tmp_path)
    return _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "analysis": {"kind": "tran", "args": "1n 4n"},
            "measurements": measurements,
            "options": {"keep_artifacts": True},
        },
    )


def _kept_corner_dir(report: dict) -> Path:
    return Path(report["corners"][0]["artifacts"]["deck"]).parent


def test_kept_corner_drops_the_rawfile_once_the_series_is_extracted(
    tmp_path, monkeypatch
):
    """`keep_artifacts: true` keeps the deck and log for provenance, not the
    whole-waveform `crossings_<k>.raw` the edge list was read from -- the
    series is already in the report, and is the same one either way."""
    _write_body(tmp_path)
    _stub_ngspice(monkeypatch, raw=_rawfile(_TRIANGLE))
    base = {
        "netlist": "body.spice",
        "analysis": {"kind": "tran", "args": "1n 4n"},
        "measurements": [
            {
                "name": "t_out",
                "crossings": {"signal": "v(out)", "level": 0.5, "edge": "either"},
            }
        ],
    }
    (tmp_path / "drop.json").write_text(json.dumps(base))

    dropped = sim.run_sim(str(tmp_path / "drop.json"))
    kept = sim.run_sim(
        str(_kept_request(tmp_path, base["measurements"])),
        artifacts_dir=str(tmp_path / "kept"),
    )

    (dropped_corner,) = dropped["corners"]
    (kept_corner,) = kept["corners"]
    assert kept_corner["diagnostics"] == []
    assert kept_corner["measurements"] == dropped_corner["measurements"]
    (measurement,) = kept_corner["measurements"]
    assert (measurement["value"], measurement["status"]) == (4, "pass")
    assert measurement["crossings"]["times"] == pytest.approx(
        [0.5e-9, 1.5e-9, 2.5e-9, 3.5e-9]
    )
    corner_dir = _kept_corner_dir(kept)
    assert (corner_dir / "corner.cir").is_file()
    assert (corner_dir / "ngspice.log").is_file()
    assert not (corner_dir / "crossings_0.raw").exists()


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        (None, "did not resolve"),
        (_MALFORMED, "could not read its crossings rawfile"),
        (_NO_SAMPLES, "yielded no samples"),
    ],
    ids=["unresolved", "malformed", "no-samples"],
)
def test_kept_corner_keeps_the_rawfile_of_a_failed_measurement(
    tmp_path, monkeypatch, raw, message
):
    """A rawfile the extractor could not reduce is the evidence behind the
    `measurement` diagnostic, so it stays in the kept corner untouched."""
    request = _kept_request(tmp_path, [_DECL])
    _stub_ngspice(monkeypatch, raw=raw)

    report = sim.run_sim(str(request), artifacts_dir=str(tmp_path / "kept"))

    (corner,) = report["corners"]
    (measurement,) = corner["measurements"]
    assert (measurement["status"], measurement["value"]) == ("error", None)
    assert "crossings" not in measurement
    (diagnostic,) = corner["diagnostics"]
    assert diagnostic["code"] == "measurement"
    assert message in diagnostic["message"]
    sidecar = _kept_corner_dir(report) / "crossings_0.raw"
    if raw is None:
        assert not sidecar.exists()
    else:
        assert sidecar.read_text() == raw


def test_kept_corner_drops_every_crossings_rawfile(tmp_path, monkeypatch):
    request = _kept_request(
        tmp_path,
        [
            _DECL,
            {
                "name": "t_fall",
                "crossings": {"signal": "v(a)", "level": 0.5, "edge": "fall"},
            },
        ],
    )
    _stub_ngspice(monkeypatch, raw=_rawfile(_TRIANGLE))
    _also_write_rawfiles(monkeypatch, {"crossings_1.raw": _rawfile(_TRIANGLE)})

    report = sim.run_sim(str(request), artifacts_dir=str(tmp_path / "kept"))

    assert report["status"] == "pass"
    assert [m["value"] for m in report["corners"][0]["measurements"]] == [2, 2]
    corner_dir = _kept_corner_dir(report)
    assert not (corner_dir / "crossings_0.raw").exists()
    assert not (corner_dir / "crossings_1.raw").exists()


def test_kept_corner_keeps_only_the_failed_measurements_rawfile(tmp_path, monkeypatch):
    request = _kept_request(
        tmp_path,
        [
            {"name": "bad", "crossings": {"signal": "v(out)", "level": 0.5}},
            {
                "name": "good",
                "crossings": {"signal": "v(a)", "level": 0.5, "edge": "fall"},
            },
        ],
    )
    _stub_ngspice(monkeypatch, raw=_MALFORMED)
    _also_write_rawfiles(monkeypatch, {"crossings_1.raw": _rawfile(_TRIANGLE)})

    report = sim.run_sim(str(request), artifacts_dir=str(tmp_path / "kept"))

    bad, good = report["corners"][0]["measurements"]
    assert (bad["status"], good["status"], good["value"]) == ("error", "pass", 2)
    corner_dir = _kept_corner_dir(report)
    assert (corner_dir / "crossings_0.raw").read_text() == _MALFORMED
    assert not (corner_dir / "crossings_1.raw").exists()


def test_a_failed_removal_leaves_the_measurement_untouched(tmp_path, monkeypatch):
    """A read-only corner directory must not turn a good measurement into an
    error: the unlink is best-effort."""
    request = _kept_request(tmp_path, [_DECL])
    _stub_ngspice(monkeypatch, raw=_rawfile(_TRIANGLE))
    real_remove = os.remove
    refused: list[str] = []

    def refusing_remove(path, *args, **kwargs):
        if str(path).endswith("crossings_0.raw"):
            refused.append(str(path))
            raise PermissionError(13, "Permission denied", str(path))
        return real_remove(path, *args, **kwargs)

    monkeypatch.setattr(os, "remove", refusing_remove)

    report = sim.run_sim(str(request), artifacts_dir=str(tmp_path / "kept"))

    (corner,) = report["corners"]
    (measurement,) = corner["measurements"]
    assert (measurement["value"], measurement["status"]) == (2, "pass")
    assert measurement["crossings"]["times"] == pytest.approx([0.5e-9, 2.5e-9])
    assert corner["diagnostics"] == []
    assert report["status"] == "pass"
    sidecar = _kept_corner_dir(report) / "crossings_0.raw"
    assert refused == [str(sidecar)]
    assert sidecar.is_file()
