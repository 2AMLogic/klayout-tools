"""Report-only deck drift for LVS and ERC citations (#9650)."""

from __future__ import annotations

import json

import pytest

import klayout_tools.signoff_deck_drift as module
from klayout_tools._provenance import content_hash
from klayout_tools.cli import main
from klayout_tools.signoff import build_tier_report
from klayout_tools.signoff_deck_drift import deck_drift_disclosure
from klayout_tools.signoff_runset import RUNSET_ENGINE
from test_signoff import (
    ERC_CLEAN_ENVELOPE,
    LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE,
    _power_delivery_evidence,
)
from test_signoff_deck_drift import OTHER, RUNNING, _entry, _provenance, _write


def _evidence(tmp_path, deck_hash=RUNNING):
    layout = tmp_path / "design.gds"
    layout.write_bytes(b"layout bytes")
    reference = tmp_path / "design.spice"
    reference.write_text(".subckt INV A Z VPWR VGND\n.ends INV\n")
    provenance = _provenance(deck_hash=deck_hash)
    provenance["input"]["content_hash"] = content_hash(str(layout))
    return _power_delivery_evidence(
        tmp_path,
        erc_envelope={
            **ERC_CLEAN_ENVELOPE,
            "file": str(layout),
            "provenance": provenance,
        },
        lvs_envelope={
            **LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE,
            "layout": str(layout),
            "reference": str(reference),
            "environment": {
                "layout_sha256": content_hash(str(layout)).removeprefix("sha256:"),
                "reference_sha256": content_hash(str(reference)).removeprefix(
                    "sha256:"
                ),
            },
            "provenance": provenance,
        },
    )


def _manifest_for(erc, lvs):
    return {
        "block": "demo-block",
        "kind": "analog",
        "evidence": {"4": lvs, "11": [erc, lvs]},
    }


def _item(report, item_id):
    return next(item for item in report["items"] if item["id"] == item_id)


def test_lvs_and_erc_disclosure_agrees_with_each_verbs_check(tmp_path, capsys):
    verdicts = []
    for state, deck_hash, exit_status in (
        ("current", RUNNING, 0),
        ("stale", OTHER, 3),
        ("unverifiable", None, 3),
    ):
        erc, lvs = _evidence(tmp_path, deck_hash)
        report = build_tier_report(_manifest_for(erc, lvs))
        lvs_item, power_item = _item(report, 4), _item(report, 11)
        verdicts.append(
            (
                report["tier"],
                lvs_item["tier"],
                lvs_item["status"],
                lvs_item["reason"],
                power_item["tier"],
                power_item["status"],
                power_item["reason"],
            )
        )
        assert lvs_item["status"] == power_item["status"] == "met"
        for kind, path, item in (("lvs", lvs, lvs_item), ("erc", erc, power_item)):
            assert main([kind, "--check", path, "--format", "json"]) == exit_status
            checks = json.loads(capsys.readouterr().out)["checks"]
            row = next(
                row for row in checks if row["field"] == "provenance.deck.content_hash"
            )
            assert (row["expected"], row["actual"]) == (deck_hash, RUNNING)
            assert [check["field"] for check in checks if not check["match"]] == (
                [] if state == "current" else ["provenance.deck.content_hash"]
            )
            citation = item["citation"]
            assert citation["kind"] == kind
            running = None if deck_hash is None else row["actual"]
            assert citation["deck_drift"] == _entry(
                state, cited=deck_hash, running=running
            )
        assert [
            part["deck_drift"]["state"] for part in power_item["citation"]["parts"]
        ] == [
            state,
            state,
        ]
    assert verdicts[0] == verdicts[1] == verdicts[2]


@pytest.mark.parametrize("kind", ["erc", "lvs"])
@pytest.mark.parametrize("deck_name", [None, "no_such_deck", []])
def test_missing_or_unresolvable_deck_name(kind, deck_name):
    provenance = _provenance(deck_hash=OTHER, deck_name=deck_name)
    if deck_name is None:
        del provenance["deck"]["name"]
    assert deck_drift_disclosure(kind, {"provenance": provenance}) == {
        "deck_drift": _entry("unverifiable", cited=OTHER, running=None)
    }


def test_lvs_runset_has_no_deck_hash_check(tmp_path, capsys):
    _, lvs = _evidence(tmp_path, OTHER)
    report = json.loads((tmp_path / "pd-lvs.json").read_text())
    runset = tmp_path / "deck.lvs"
    runset.write_text("# foundry runset")
    report.update(engine=RUNSET_ENGINE, deck_file=str(runset))
    report["provenance"]["runset"] = {"content_hash": content_hash(str(runset))}
    _write(tmp_path, "pd-lvs.json", report)

    assert main(["lvs", "--check", lvs, "--format", "json"]) == 0
    fields = {row["field"] for row in json.loads(capsys.readouterr().out)["checks"]}
    assert "provenance.runset.content_hash" in fields
    assert "provenance.deck.content_hash" not in fields
    assert deck_drift_disclosure("lvs", report) == {
        "deck_drift": _entry("unverifiable", cited=OTHER, running=None)
    }


@pytest.mark.parametrize("grouped", [False, True])
def test_text_names_stale_lvs_and_erc_citations(tmp_path, capsys, grouped):
    erc, lvs = _evidence(tmp_path, OTHER)
    manifest = _manifest_for(erc, lvs)
    if grouped:
        current_dir = tmp_path / "current"
        current_dir.mkdir()
        manifest["evidence"]["11"] = [list(_evidence(current_dir)), [erc, lvs]]
    path = _write(tmp_path, "manifest.json", manifest)

    assert main(["signoff", "--manifest", path, "--format", "text"]) == 3
    text = capsys.readouterr().out
    lvs_text, power_text = text.split("[MET  ] T1 #4", 1)[1].split("[MET  ] T1 #11")
    assert lvs_text.count("deck_drift: stale") == 1
    lines = [line for line in power_text.splitlines() if "deck_drift: stale" in line]
    assert len(lines) == 2
    assert "pd-erc.json" in lines[0]
    assert "pd-lvs.json" in lines[1]
    if grouped:
        assert all("member 2 of 2" in line for line in lines)


@pytest.mark.parametrize("shape", ["flat", "grouped", "grouped_unmet"])
def test_signoff_check_ignores_running_deck_changes(
    tmp_path, capsys, monkeypatch, shape
):
    erc, lvs = _evidence(tmp_path)
    manifest = _manifest_for(erc, lvs)
    if shape != "flat":
        other_dir = tmp_path / "other"
        other_dir.mkdir()
        other_erc, other_lvs = _evidence(other_dir)
        second = [other_lvs] if shape == "grouped_unmet" else [other_erc, other_lvs]
        manifest["evidence"]["11"] = [[erc, lvs], second]
    committed = build_tier_report(manifest)
    assert _item(committed, 4)["citation"]["deck_drift"]["state"] == "current"
    assert _item(committed, 11)["status"] == (
        "unmet" if shape == "grouped_unmet" else "met"
    )
    committed_path = _write(tmp_path, "committed.json", committed)
    manifest_path = _write(tmp_path, "manifest.json", manifest)
    monkeypatch.setattr(module, "deck_content_hash", lambda name: OTHER)

    assert (
        main(
            [
                "signoff",
                "--manifest",
                manifest_path,
                "--check",
                committed_path,
                "--format",
                "json",
            ]
        )
        == 0
    )
    result = json.loads(capsys.readouterr().out)
    assert result["drift"] == result["doc_drift_fields"] == []
    power_item = _item(result["fresh"], 11)
    citations = power_item.get("citations") or [power_item["citation"]]
    assert all(
        part["deck_drift"]["state"] == "stale"
        for citation in citations
        for part in citation["parts"]
    )
