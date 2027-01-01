"""``klt signoff --check`` compares every pinned item 11 part whose stored file
is unavailable, not only the part the row reports (issue #12460)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import artifact_objects as store
from klayout_tools.cli import main
from test_artifact_store import broker as broker
from test_signoff import LVS_MATCH_ENVELOPE, _manifest, _power_delivery_evidence, _write
from test_signoff_artifact_citation import _store, _write_manifest

INPUT_HASH = "sha256:" + "a" * 64


@pytest.mark.parametrize("grouped", [False, True])
@pytest.mark.parametrize(
    "leading, reason",
    [
        ("pinned", "artifact_unavailable"),
        ("unpinned", "artifact_unavailable"),
        ("stale", "stale_evidence"),
    ],
)
def test_check_detects_repin_of_a_later_compound_part(
    tmp_path, capsys, grouped, leading, reason
):
    """Item 11 shows its first failure, but every unavailable pin is compared."""
    lvs = _write(tmp_path, "lvs.json", LVS_MATCH_ENVELOPE)
    first = {
        "pinned": {"file": "artifact:lvs", "content_hash": INPUT_HASH},
        "unpinned": "artifact:lvs",
        "stale": {"file": lvs, "content_hash": "sha256:" + "0" * 64},
    }[leading]

    def run(pin, *options):
        group = [first, {"file": "artifact:erc", "content_hash": pin}]
        evidence = {"11": [[lvs], group] if grouped else group}
        block = _write(tmp_path, "block.json", _manifest(evidence=evidence))
        code = main(["signoff", "--format", "json", "--manifest", block, *options])
        return code, json.loads(capsys.readouterr().out)

    def graded(report):
        item = report["items"][10]
        return item["citations_graded"][1] if grouped else item

    _, report = run(INPUT_HASH)
    check = ("--check", _write(tmp_path, "report.json", report))
    code, same = run(INPUT_HASH, *check)
    assert (code, same["status"], same["drift"]) == (0, "match", [])

    changed = INPUT_HASH[:-1] + "2"
    code, result = run(changed, *check)
    assert (code, result["status"]) == (3, "drifted")
    index = 1 if leading == "pinned" else 0
    for side, pin in ((report, INPUT_HASH), (result["fresh"], changed)):
        row = graded(side)
        assert (row["status"], row["reason"]) == ("unmet", reason)
        claims = row["detail"]["unverifiable_pins"]
        assert len(claims) == index + 1
        assert claims[index]["part_index"] == 1
        assert "pointer" not in claims[index]
        assert claims[index]["artifact"] == "artifact:erc"
        assert claims[index]["expected_content_hash"] == pin
        assert claims[index]["content_hash_pin"] == "unverifiable"
    row_path = "items.10.citations_graded.1" if grouped else "items.10"
    assert result["drift"] == [
        {
            "field": f"{row_path}.detail.unverifiable_pins.{index}"
            ".expected_content_hash",
            "committed": INPUT_HASH,
            "fresh": changed,
        }
    ]


@pytest.mark.parametrize("grouped", [False, True])
@pytest.mark.parametrize("offline", [False, True])
def test_check_detects_pin_moved_within_one_stored_file(
    broker, tmp_path, capsys, monkeypatch, grouped, offline
):
    """Move the same pin from LVS to ERC behind an unpinned leading part."""
    paths = _power_delivery_evidence(tmp_path, kind="digital")
    document = {
        key: json.loads(Path(path).read_text())
        for key, path in zip(("erc", "lvs", "par"), paths, strict=True)
    }
    document["lvs"]["provenance"]["input"]["content_hash"] = INPUT_HASH
    uri, entry = _store(broker, json.dumps(document).encode())
    manifest = _write_manifest(tmp_path, entry)
    if offline:
        monkeypatch.delenv(store.ENV_BROKER)
    parts = [{"file": uri, "pointer": p} for p in ("/par", "/lvs", "/erc")]

    def run(pin_index, *options):
        group = [part.copy() for part in parts]
        group[pin_index]["content_hash"] = INPUT_HASH
        evidence = {"11": [parts, group] if grouped else group}
        block = _manifest(kind="digital", evidence=evidence)
        args = ["signoff", "--format", "json", "--artifact-manifest", manifest]
        code = main(
            [*args, "--manifest", _write(tmp_path, "block.json", block), *options]
        )
        return code, json.loads(capsys.readouterr().out)

    _, report = run(1)
    check = ("--check", _write(tmp_path, "report.json", report))
    code, same = run(1, *check)
    assert (code, same["status"], same["drift"]) == (0, "match", [])
    code, result = run(2, *check)
    assert (code, result["status"]) == (3, "drifted")
    original, fresh = report["items"][10], result["fresh"]["items"][10]
    if offline:
        for item in (original, fresh):
            assert (item["status"], item["reason"]) == ("unmet", "artifact_unavailable")
            assert "expected_content_hash" not in item["detail"]
            row = item["citations_graded"][1] if grouped else item
            (claim,) = row["detail"]["unverifiable_pins"]
            assert claim["artifact"] == uri
            assert claim["expected_content_hash"] == INPUT_HASH
        row_path = "items.10.citations_graded.1" if grouped else "items.10"
        prefix = f"{row_path}.detail.unverifiable_pins.0"
        assert {d["field"]: (d["committed"], d["fresh"]) for d in result["drift"]} == {
            f"{prefix}.part_index": (1, 2),
            f"{prefix}.pointer": ("/lvs", "/erc"),
        }
    else:
        assert original["status"] == "met"
        assert (fresh["status"], fresh["reason"]) == ("unmet", "stale_evidence")

    code, restored = run(1, *check)
    assert (code, restored["status"], restored["drift"]) == (0, "match", [])
