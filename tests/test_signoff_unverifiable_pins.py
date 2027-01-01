"""``klt signoff --check`` compares every pinned item 11 part whose stored file
is unavailable, not only the part the row reports (issue #12460)."""

from __future__ import annotations

import json

import pytest

from klayout_tools.cli import main
from test_signoff import LVS_MATCH_ENVELOPE, _manifest, _write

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
