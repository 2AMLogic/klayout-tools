"""Rescaled supply sources, which a compared portable deck does not show."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import _stub_subprocess_run
from klayout_tools import sim
from test_sim import _write_request
from test_sim_compare_decks import _compare, _edit

BODY = """\
Va a 0 PWL(0 0 1u 1.8)
Vb b 0 PWL(0 0 1u 1.0)
R1 a out 1k
R2 b out 1k
"""
# The ID gives a single rail's voltage but not its name.
RAIL = "default/1.200V/27C"


def _run(root, source):
    (root / ".git").mkdir(parents=True)
    (root / "body.spice").write_text(BODY)
    request = {
        "netlist": "body.spice",
        "analysis": {"kind": "tran", "args": "10n 3u"},
        "corners": {"supply_v": {source: [1.2]}, "supply_waveforms": [source]},
        "options": {
            "keep_artifacts": True,
            "portable_artifacts": True,
            "threads_per_worker": 1,
        },
    }
    data = sim.run_sim(
        str(_write_request(root, request)),
        backend="local",
        artifacts_dir=str(root / "out"),
    )
    report = root / "report.json"
    report.write_text(json.dumps(data))
    return report


def _as_batch(data):
    data["corners"][0]["job_id"] = "job-1"
    data["environment"]["remote"] = {"job_id": "job-1"}


@pytest.mark.usefixtures("real_build_identity_git", "bare_name_ngspice_resolution")
@pytest.mark.parametrize("batch", [False, True], ids=["local", "batch"])
def test_rescaling_another_source_is_different(tmp_path, monkeypatch, capsys, batch):
    _stub_subprocess_run(monkeypatch)
    left, repeat, other = (
        _run(tmp_path / name, source)
        for name, source in (("A", "va"), ("B", "va"), ("C", "vb"))
    )
    if batch:
        for report in (left, repeat, other):
            _edit(report, _as_batch)
    decks = [
        Path(json.loads(report.read_text())["corners"][0]["artifacts"]["deck"])
        for report in (left, other)
    ]
    assert "$CORNER_DIR/netlist.supply_waveforms.cir" in decks[0].read_text()
    copies = [deck.with_name("netlist.supply_waveforms.cir") for deck in decks]
    assert copies[0].read_text() != copies[1].read_text()

    assert _compare(left, repeat, corner=RAIL) == 0
    capsys.readouterr()
    assert _compare(left, other, "--format", "json", corner=RAIL) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["deck"] == "identical"
    assert result["inputs_match"] is False
