"""Real-ngspice coverage for `options.waveform_vectors` (issue #8317).

Twelve independent DC nodes, all `.save`d under `save_mode: "netlist"`, each
graded by a `.meas tran FIND` card, plus an `energy` measurement (which reads
its own rawfile) on the unexported node 12. Exporting only `v(n1)`/`v(n2)`
brings the rawfile under a 17,000-byte cap the full set exceeds, while every
measurement -- including the rawfile-reading one -- is unchanged.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools import sim

pytestmark = pytest.mark.skipif(
    shutil.which("ngspice") is None, reason="ngspice is not installed"
)

_CAP = 17000


def _body(n12_volts: int = 12) -> str:
    lines = ["* twelve independent DC nodes"]
    for k in range(1, 13):
        volts = n12_volts if k == 12 else k
        lines += [f"V{k} n{k} 0 DC {volts}", f"R{k} n{k} 0 1k"]
    lines.append(".save i(v12) " + " ".join(f"v(n{k})" for k in range(1, 13)))
    return "\n".join(lines) + "\n"


def _run(tmp_path: Path, name: str, *, vectors=None, n12_volts=12) -> dict:
    work = tmp_path / name
    work.mkdir()
    (work / "body.spice").write_text(_body(n12_volts))
    measurements = [
        {
            "name": f"m{k}",
            "spice": f".meas tran m{k} FIND v(n{k}) AT=100n",
            "unit": "V",
            "limits": {"min": k - 0.05, "max": k + 0.05},
        }
        for k in range(1, 13)
    ]
    measurements.append(
        {"name": "e12", "unit": "J", "energy": {"source": "v12", "voltage": "v(n12)"}}
    )
    options = {
        "save_mode": "netlist",
        "waveforms": True,
        "keep_artifacts": True,
        "waveform_max_bytes": _CAP,
        "ngspice_init": [],
    }
    if vectors is not None:
        options["waveform_vectors"] = vectors
    request = work / "request.json"
    request.write_text(
        json.dumps(
            {
                "netlist": "body.spice",
                "backend": "local",
                "analysis": {"kind": "tran", "args": "1n 200n"},
                "measurements": measurements,
                "options": options,
            }
        )
    )
    report = sim.run_sim(str(request), artifacts_dir=str(work / "art"))
    assert isinstance(report, dict)
    return report["corners"][0]


def _values(corner: dict) -> dict:
    return {m["name"]: m["value"] for m in corner["measurements"]}


def test_selection_exports_subset_and_keeps_every_measurement(tmp_path):
    plain = _run(tmp_path, "plain")
    selected = _run(tmp_path, "selected", vectors=["v(n1)", "v(n2)"])

    # Without selection the full saved set is over the cap: no waveform.
    assert plain["artifacts"]["raw_bytes"] > _CAP
    assert plain["artifacts"]["waveform"] is None
    assert "waveform_too_large" in {d["code"] for d in plain["diagnostics"]}

    # With selection the cap is judged on the exported subset.
    assert selected["artifacts"]["raw_bytes"] <= _CAP
    assert selected["diagnostics"] == []
    assert selected["waveform_vectors"] == ["v(n1)", "v(n2)"]
    waveform = json.loads(Path(selected["artifacts"]["waveform"]).read_text())
    assert [v["name"] for v in waveform["variables"]] == ["time", "v(n1)", "v(n2)"]
    first, last = waveform["points"][0], waveform["points"][-1]
    assert first[0] == 0.0 and last[0] == pytest.approx(200e-9)
    assert first[1:] == [1.0, 2.0]

    # Every measurement resolves, identically, including the rawfile-reading
    # energy measurement on the unexported node 12.
    assert selected["status"] == plain["status"] == "pass"
    assert _values(selected) == _values(plain)
    for k in range(1, 13):
        assert _values(selected)[f"m{k}"] == pytest.approx(k)
    assert _values(selected)["e12"] == pytest.approx(12 * 12e-3 * 200e-9, rel=1e-6)


def test_unexported_node_fault_still_fails_its_limit(tmp_path):
    corner = _run(tmp_path, "fault", vectors=["v(n1)", "v(n2)"], n12_volts=3)
    statuses = {m["name"]: m["status"] for m in corner["measurements"]}
    assert statuses["m12"] == "fail"
    assert _values(corner)["m12"] == pytest.approx(3.0)
    assert corner["status"] == "fail"
    assert corner["artifacts"]["waveform"] is not None


def test_unknown_selected_vector_warns_and_keeps_measurements(tmp_path):
    corner = _run(tmp_path, "missing", vectors=["v(n1)", "v(nope)"])
    assert corner["status"] == "pass"
    assert corner["artifacts"]["waveform"] is None
    (diag,) = corner["diagnostics"]
    assert diag["code"] == "waveform_vectors_missing"
    assert "v(nope)" in diag["message"]
