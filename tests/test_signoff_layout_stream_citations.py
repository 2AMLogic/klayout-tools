"""Layout stream comparison across compound and command-backed citations."""

from __future__ import annotations

import json
import sys

import pytest

from klayout_tools.cli import main
from test_signoff import (
    ERC_CLEAN_ENVELOPE,
    LVS_MATCH_ENVELOPE,
    LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE,
    _power_delivery_evidence,
    _write,
)
from test_signoff_layout_stream import REASON, _named, _on_stream, _Rig, _row


@pytest.mark.parametrize("failure", ["stale_evidence", "artifact_unavailable"])
@pytest.mark.parametrize("lvs_first", [False, True], ids=["lvs-last", "lvs-first"])
def test_item_11_compares_parts_after_a_resolution_failure(
    tmp_path, capsys, failure, lvs_first
):
    rig = _Rig(tmp_path)
    erc_file, lvs_file = _power_delivery_evidence(
        tmp_path,
        erc_envelope=_on_stream(ERC_CLEAN_ENVELOPE, rig.ha),
        lvs_envelope=_on_stream(LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE, rig.hb),
    )
    unavailable = "artifact:missing"
    erc = (
        {"file": unavailable}
        if failure == "artifact_unavailable"
        else {"file": erc_file, "content_hash": rig.hb}
    )
    runs = tmp_path / "runs.txt"
    script = tmp_path / "cite.py"
    script.write_text(
        "from pathlib import Path\n"
        f"with Path({str(runs)!r}).open('a') as runs:\n"
        "    runs.write('run\\n')\n"
        f"print(Path({lvs_file!r}).read_text())\n"
    )
    command = [sys.executable, str(script)]
    lvs = {"command": command, "content_hash": rig.hb}
    parts = [lvs, erc] if lvs_first else [erc, lvs]
    if failure == "stale_evidence":
        # A second failure must not replace the stale pin's diagnostic.
        parts.append(unavailable)
    evidence = {"2": rig.attest(rig.a), "11": parts}
    manifest = _write(
        tmp_path,
        "manifest.json",
        {"block": "demo", "kind": "analog", "evidence": evidence},
    )

    assert main(["signoff", "--manifest", manifest, "--format", "json"]) == 3
    report = json.loads(capsys.readouterr().out)
    item_11 = _row(report, 11)
    assert item_11["reason"] == failure
    if failure == "artifact_unavailable":
        assert item_11["detail"]["artifact"] == unavailable
    item_2 = _row(report, 2)
    assert item_2["reason"] == REASON
    assert _named(item_2) == [(11, "lvs", " ".join(command), rig.hb)]
    assert report["t1_met_count"] == 0
    assert runs.read_text() == "run\n"


def test_command_conflicts_name_the_working_directory_in_json_and_text(
    tmp_path, capsys, monkeypatch
):
    rig = _Rig(tmp_path)
    monkeypatch.chdir(tmp_path)
    command = [sys.executable, "-m", "json.tool", "lvs.json"]
    members = []
    for cell, digest in (("cell-a", rig.ha), ("cell-b", rig.hb), ("cell-c", rig.hb)):
        directory = tmp_path / cell
        directory.mkdir()
        _write(directory, "lvs.json", _on_stream(LVS_MATCH_ENVELOPE, digest))
        members.append({"command": command, "cwd": cell})
    manifest = _write(
        tmp_path,
        "manifest.json",
        {
            "block": "demo",
            "kind": "analog",
            "evidence": {"2": rig.attest(rig.a), "4": members},
        },
    )

    assert main(["signoff", "--manifest", manifest, "--format", "json"]) == 3
    row = _row(json.loads(capsys.readouterr().out), 2)
    conflicts = row["detail"][REASON]["conflicts"]
    label = " ".join(command)
    assert [(c["citation"], c["cwd"], c["content_hash"]) for c in conflicts] == [
        (label, "cell-b", rig.hb),
        (label, "cell-c", rig.hb),
    ]
    assert main(["signoff", "--manifest", manifest, "--format", "text"]) == 3
    lines = [
        line
        for line in capsys.readouterr().out.splitlines()
        if "layout stream: item 4" in line
    ]
    assert len(lines) == 2
    for line, cell in zip(lines, ("cell-b", "cell-c"), strict=True):
        assert f"{label} [cwd={cell}]" in line
