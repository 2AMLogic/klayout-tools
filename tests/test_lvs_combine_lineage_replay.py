"""``klt lvs --check --rerun`` over the fold-lineage evidence (issue #9208).

The replay comparison rules for ``details.constituents`` /
``details.combined_parameters``: an unchanged report replays, a changed
constituent or combined parameter drifts, and a report committed before the
evidence existed still replays. Shares its fixtures with
``tests/test_lvs_combine_lineage.py`` (the per-file size ratchet keeps the
two apart).
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

from klayout_tools.cli import main
from klayout_tools.lvs import rerun_lvs_report
from klayout_tools.lvs_combine_evidence import combine_evidence
from klayout_tools.lvs_combine_lineage import (
    FoldLineage,
    capture_fold_input,
    fold_lineage,
)
from test_lvs_combine_lineage import (
    _LINEAGE_KEYS,
    _MIRROR_REFERENCE,
    _TWO_FINGER_LAYOUT,
    _carries_lineage,
    _has_lineage,
    _run,
    _write,
    tmp_path,
)

__all__ = ["tmp_path"]


def test_fold_lineage_refuses_a_fold_it_cannot_reproduce(tmp_path):
    """Lineage is reported only where the replay equals KLayout's own fold:
    a survivor whose connectivity the replay did not predict voids it."""
    import klayout.db as kdb

    netlist = kdb.Netlist()
    netlist.read(
        _write(tmp_path / "layout.spice", _TWO_FINGER_LAYOUT), kdb.NetlistSpiceReader()
    )
    fold_input = capture_fold_input(netlist, None)
    pristine = copy.deepcopy(fold_input)
    netlist.combine_devices()

    lineage = fold_lineage(fold_input, netlist)
    assert [key[2] for key in lineage.folds] == ["$6"]
    assert [key[2] for key in lineage.folds[("TOP", "NFET", "$6")]] == ["$6", "$48"]
    assert lineage.verified == {"TOP"}

    circuit = netlist.circuit_by_name("TOP")
    survivor = next(d for d in circuit.each_device() if d.expanded_name() == "$6")
    survivor.connect_terminal(0, circuit.create_net("stray"))
    refused = fold_lineage(pristine, netlist)
    assert (refused.folds, refused.verified) == ({}, frozenset())


def test_combine_evidence_is_absent_without_a_fold(tmp_path):
    import klayout.db as kdb

    netlist = kdb.Netlist()
    netlist.read(
        _write(tmp_path / "layout.spice", _TWO_FINGER_LAYOUT), kdb.NetlistSpiceReader()
    )
    device = next(netlist.circuit_by_name("TOP").each_device())

    assert combine_evidence(None, device, None) is None
    assert combine_evidence(FoldLineage(), device, device) is None


def _committed(tmp_path: Path) -> str:
    report = _run(
        tmp_path, _TWO_FINGER_LAYOUT, _MIRROR_REFERENCE, {"combine_devices": True}
    )
    return _write(tmp_path / "lvs.json", json.dumps(report))


def test_rerun_replays_an_unchanged_report_and_sees_a_changed_constituent(
    tmp_path, capsys
):
    report_path = _committed(tmp_path)

    assert main(["lvs", "--check", report_path, "--rerun", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["drift"] == []

    report = json.loads(Path(report_path).read_text())
    index = next(i for i, m in enumerate(report["mismatches"]) if _has_lineage(m))
    details = report["mismatches"][index]["details"]
    details["constituents"]["layout"][1]["device"] = "\\$49"
    details["combined_parameters"]["layout"]["w_um"] = 9.0
    Path(report_path).write_text(json.dumps(report))

    result = rerun_lvs_report(report_path)
    assert result["status"] == "drifted"
    fields = [entry["field"] for entry in result["drift"]]
    assert f"mismatches.{index}.details.constituents.layout.1.device" in fields
    assert f"mismatches.{index}.details.combined_parameters.layout.w_um" in fields


def test_rerun_tolerates_a_legacy_report_without_the_evidence(tmp_path, capsys):
    report_path = _committed(tmp_path)
    report = json.loads(Path(report_path).read_text())
    for entry in report["mismatches"]:
        details = entry.get("details")
        if isinstance(details, dict):
            kept = {k: v for k, v in details.items() if k not in _LINEAGE_KEYS}
            entry["details"] = kept or None
    Path(report_path).write_text(json.dumps(report))

    assert main(["lvs", "--check", report_path, "--rerun", "--format", "json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert (payload["status"], payload["drift"]) == ("match", [])
    assert _carries_lineage(payload["fresh"])
