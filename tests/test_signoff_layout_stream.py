"""Item 2's layout stream must be the one the physical checks ran on (issue #9884).

``klt signoff --manifest`` graded every T1 item on its own, so an item-2
attestation of one layout stream stayed ``met`` while the DRC, LVS or ERC/LVS
report cited beside it hashed another. The grader now compares the physical
reports it already resolved against the streams item 2 attests.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools._provenance import sha256_file
from klayout_tools.cli import main
from klayout_tools.signoff import build_tier_report
from klayout_tools.signoff_attest import render_envelope
from klayout_tools.signoff_attest_stream import build_stream_attestation
from klayout_tools.signoff_layout_stream import attested_stream_digests, recorded
from test_signoff import (
    DRC_CLEAN_ENVELOPE,
    DRC_VIOLATIONS_ENVELOPE,
    ERC_CLEAN_ENVELOPE,
    LVS_MATCH_ENVELOPE,
    LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE,
    _full_t1_evidence,
    _power_delivery_evidence,
    _write,
)
from test_signoff_attest_item2 import _hash, _repo
from test_signoff_attest_item2_inputs import _inputs_repo, _inv

REASON = "layout_stream_mismatch"


def _gds(path: Path, side: int) -> str:
    """A one-box stream whose ``side`` gives it a digest of its own."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    layout.create_cell("top").shapes(layout.layer(1, 0)).insert(
        kdb.Box(0, 0, side, side)
    )
    layout.write(str(path))
    return str(path)


def _on_stream(envelope: dict, digest: str, *, role: str | None = None) -> dict:
    """``envelope`` with its ``provenance.input`` hashing ``digest``."""
    role_field = {"role": role} if role else {}
    return {
        **envelope,
        "provenance": {
            **envelope["provenance"],
            "input": {"content_hash": digest, **role_field},
        },
    }


def _physical(tmp_path, digest: str, item: str, tag: str = "") -> list[str]:
    """The evidence entry of a passing item 3, 4 or 11 report hashing
    ``digest``: one path, or for item 11 its ``erc``/``lvs`` part paths."""
    if item == "11":
        return _power_delivery_evidence(
            tmp_path,
            erc_envelope=_on_stream(ERC_CLEAN_ENVELOPE, digest),
            lvs_envelope=_on_stream(LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE, digest),
            prefix=f"{tag}-pd",
        )
    envelope, name = {
        "3": (DRC_CLEAN_ENVELOPE, "drc"),
        "4": (LVS_MATCH_ENVELOPE, "lvs"),
    }[item]
    return [_write(tmp_path, f"{tag}-{name}.json", _on_stream(envelope, digest))]


class _Rig:
    """A repo holding two different streams and an item-2 attest helper."""

    def __init__(self, tmp_path) -> None:
        self.repo = _repo(tmp_path)
        self.a = _gds(self.repo / "layout" / "a.gds", 1000)
        self.b = _gds(self.repo / "layout" / "b.gds", 2000)
        self.ha, self.hb = _digest(self.a), _digest(self.b)

    def attest(self, *streams, name="item2", inventory=None) -> dict:
        """A file-backed manifest entry citing an attestation of ``streams``."""
        given: str | list[str] = streams[0] if len(streams) == 1 else list(streams)
        envelope = build_stream_attestation(given, inventory_path=inventory)
        path = self.repo / "evidence" / f"{name}.json"
        path.write_text(render_envelope(envelope))
        return {"file": str(path), "content_hash": _hash(envelope)}


def _digest(path: str) -> str:
    return f"sha256:{sha256_file(path)}"


def _grade(evidence: dict, kind="analog") -> dict:
    return build_tier_report({"block": "demo", "kind": kind, "evidence": evidence})


def _row(report: dict, item_id: int, partition=None) -> dict:
    return next(
        i for i in report["items"] if i["id"] == item_id and i["partition"] == partition
    )


def _item_2(evidence: dict, kind="analog", partition=None) -> dict:
    return _row(_grade(evidence, kind), 2, partition)


def _named(row: dict) -> list[tuple]:
    return [
        (c["item"], c["kind"], c["citation"], c["content_hash"])
        for c in row["detail"][REASON]["conflicts"]
    ]


def _full_checklist(rig: _Rig, tmp_path, drc_digest: str) -> dict:
    """Every T1 item passing on stream ``a`` -- item 2 attested, the rest
    cited -- except item 3, cited on ``drc_digest``."""
    return {
        **_full_t1_evidence(tmp_path),
        "2": rig.attest(rig.a),
        "3": _physical(tmp_path, drc_digest, "3")[0],
        "4": _physical(tmp_path, rig.ha, "4")[0],
        "11": _physical(tmp_path, rig.ha, "11"),
    }


def test_same_stream_keeps_the_whole_checklist_at_t1(tmp_path):
    rig = _Rig(tmp_path)

    report = _grade(_full_checklist(rig, tmp_path, rig.ha))

    assert (report["tier"], report["t1_met_count"]) == ("T1", 11)
    assert "detail" not in _row(report, 2)


@pytest.mark.parametrize(
    ("item", "kinds"), [("3", ["drc"]), ("4", ["lvs"]), ("11", ["erc", "lvs"])]
)
def test_a_physical_report_on_another_stream_withholds_item_2(tmp_path, item, kinds):
    rig = _Rig(tmp_path)
    physical = _physical(tmp_path, rig.hb, item)

    report = _grade({"2": rig.attest(rig.a), item: physical})

    row = _row(report, 2)
    assert (row["status"], row["reason"], row["citation"]) == ("unmet", REASON, None)
    mismatch = row["detail"][REASON]
    assert mismatch["attested"] == [rig.ha]
    assert _named(row) == [
        (int(item), kind, path, rig.hb)
        for kind, path in zip(kinds, physical, strict=True)
    ]
    assert row["detail"]["hint"]
    # The cited report keeps its own grade; only item 2's credit is withdrawn.
    assert _row(report, int(item))["status"] == "met"
    assert report["t1_met_count"] == 1
    assert report["unmet_reason_counts"][REASON] == 1


def test_full_t1_is_withheld_when_only_the_drc_cited_another_stream(tmp_path):
    rig = _Rig(tmp_path)

    report = _grade(_full_checklist(rig, tmp_path, rig.hb))

    assert report["tier"] is None
    assert report["t1_met_count"] == 10
    assert _row(report, 2)["reason"] == REASON


def test_a_command_backed_item_2_is_judged_without_a_second_run(tmp_path):
    rig = _Rig(tmp_path)
    entry = rig.attest(rig.a)
    runs = tmp_path / "runs.txt"
    script = tmp_path / "cite.py"
    script.write_text(
        "import pathlib, sys\n"
        "pathlib.Path(sys.argv[2]).open('a').write('run\\n')\n"
        "print(pathlib.Path(sys.argv[1]).read_text())\n"
    )
    command = {
        "command": ["python3", str(script), entry["file"], str(runs)],
        "cwd": str(rig.repo),
        "content_hash": entry["content_hash"],
    }

    same = _item_2({"2": command, "3": _physical(tmp_path, rig.ha, "3")})
    assert same["status"] == "met"
    assert runs.read_text() == "run\n"

    other = _item_2({"2": command, "3": _physical(tmp_path, rig.hb, "3")})
    assert other["reason"] == REASON
    assert runs.read_text() == "run\nrun\n"


@pytest.mark.parametrize("tag_generator", [True, False])
def test_an_inventory_binding_compares_only_its_stream_members(tmp_path, tag_generator):
    repo, stream = _inputs_repo(tmp_path)
    envelope = build_stream_attestation(
        stream, inventory_path=_inv(repo, inputs=["tools/gen.py"])
    )
    if not tag_generator:
        generator = next(
            p for p in envelope["provenance"]["input"]["paths"] if p["role"] == "input"
        )
        del generator["role"]
    committed = repo / "evidence" / "item2.json"
    committed.write_text(render_envelope(envelope))
    item2 = {"file": str(committed), "content_hash": _hash(envelope)}
    stream_hash, input_hash = (
        member["content_hash"] for member in envelope["provenance"]["input"]["paths"]
    )

    def graded(digest: str) -> dict:
        return _item_2({"2": item2, "3": _physical(tmp_path, digest, "3")})

    assert graded(stream_hash)["status"] == "met"
    row = graded(input_hash)
    assert row["reason"] == REASON
    assert row["detail"][REASON]["attested"] == [stream_hash]


def test_a_multi_stream_attestation_covers_each_member_stream(tmp_path):
    rig = _Rig(tmp_path)
    attested = rig.attest(rig.a, rig.b)

    def graded(digest: str) -> dict:
        return _item_2({"2": attested, "3": _physical(tmp_path, digest, "3")})

    assert graded(rig.ha)["status"] == "met"
    assert graded(rig.hb)["status"] == "met"
    row = graded("sha256:" + "c" * 64)
    assert row["reason"] == REASON
    assert row["detail"][REASON]["attested"] == sorted([rig.ha, rig.hb])


def test_each_mixed_signal_row_reads_its_own_partition_s_citations(tmp_path):
    rig = _Rig(tmp_path)
    drc_a = _physical(tmp_path, rig.ha, "3", "a")[0]
    drc_b = _physical(tmp_path, rig.hb, "3", "b")[0]
    items_2 = {
        "2.analog": rig.attest(rig.a, name="a"),
        "2.digital": rig.attest(rig.b, name="b"),
    }

    def statuses(item_3: dict) -> list[tuple[str, str | None]]:
        report = _grade({**items_2, **item_3}, kind="mixed-signal")
        return [
            (_row(report, 2, p)["status"], _row(report, 2, p)["reason"])
            for p in ("analog", "digital")
        ]

    assert statuses({"3.analog": drc_a, "3.digital": drc_b}) == [
        ("met", None),
        ("met", None),
    ]
    # A bare-key report is selected for both partitions.
    assert statuses({"3": drc_a}) == [("met", None), ("unmet", REASON)]


def test_list_members_are_each_compared_and_named(tmp_path):
    rig = _Rig(tmp_path)
    on_a = _physical(tmp_path, rig.ha, "4", "a")[0]
    on_b = _physical(tmp_path, rig.hb, "4", "b")[0]

    assert _item_2({"2": rig.attest(rig.a), "4": [on_a, on_a]})["status"] == "met"
    row = _item_2({"2": rig.attest(rig.a), "4": [on_a, on_b]})
    assert _named(row) == [(4, "lvs", on_b, rig.hb)]


def test_a_grouped_item_11_names_the_part_on_another_stream(tmp_path):
    rig = _Rig(tmp_path)
    on_a = _physical(tmp_path, rig.ha, "11", "a")
    on_b = _physical(tmp_path, rig.hb, "11", "b")

    assert _item_2({"2": rig.attest(rig.a), "11": [on_a, on_a]})["status"] == "met"
    row = _item_2({"2": rig.attest(rig.a), "11": [on_a, on_b]})
    assert [(c[0], c[1], c[3]) for c in _named(row)] == [
        (11, "erc", rig.hb),
        (11, "lvs", rig.hb),
    ]


@pytest.mark.parametrize("source", ["file", "command"])
def test_nested_conflicts_identify_each_pointer_in_json_and_text(
    tmp_path, capsys, source
):
    rig = _Rig(tmp_path)
    bundle = _write(
        tmp_path,
        "bundle.json",
        {
            "one": _on_stream(LVS_MATCH_ENVELOPE, rig.ha),
            "two": _on_stream(LVS_MATCH_ENVELOPE, rig.hb),
            "three": _on_stream(LVS_MATCH_ENVELOPE, rig.hb),
        },
    )
    command = [sys.executable, "-m", "json.tool", bundle]
    entry = {"file": bundle} if source == "file" else {"command": command}
    evidence = {
        "2": rig.attest(rig.a),
        "4": [{**entry, "pointer": p} for p in ("/one", "/two", "/three")],
    }
    manifest = _write(
        tmp_path,
        "manifest.json",
        {"block": "demo", "kind": "analog", "evidence": evidence},
    )

    assert main(["signoff", "--manifest", manifest, "--format", "json"]) == 3
    row = _row(json.loads(capsys.readouterr().out), 2)
    conflicts = row["detail"][REASON]["conflicts"]
    label = bundle if source == "file" else " ".join(command)
    assert [(c["citation"], c["pointer"], c["content_hash"]) for c in conflicts] == [
        (label, "/two", rig.hb),
        (label, "/three", rig.hb),
    ]
    assert main(["signoff", "--manifest", manifest, "--format", "text"]) == 3
    lines = [
        line
        for line in capsys.readouterr().out.splitlines()
        if "layout stream: item 4" in line
    ]
    assert len(lines) == 2
    for line, pointer in zip(lines, ("/two", "/three"), strict=True):
        assert f"{label}#{pointer}" in line


_NO_DIGEST = {
    **DRC_CLEAN_ENVELOPE,
    "provenance": {
        k: v for k, v in DRC_CLEAN_ENVELOPE["provenance"].items() if k != "input"
    },
}


@pytest.mark.parametrize(
    "drc",
    [
        None,
        _NO_DIGEST,
        _on_stream(DRC_CLEAN_ENVELOPE, "sha256:" + "n" * 64, role="netlist"),
        _on_stream(DRC_CLEAN_ENVELOPE, ""),
    ],
)
def test_nothing_to_compare_leaves_both_rows_as_they_were(tmp_path, drc):
    rig = _Rig(tmp_path)
    cited = {} if drc is None else {"3": _write(tmp_path, "drc.json", drc)}

    report = _grade({"2": rig.attest(rig.a), **cited})

    assert _row(report, 2)["status"] == "met"
    assert "detail" not in _row(report, 2)
    assert [_row(report, 3)] == _grade(cited)["items"][2:3]


def test_an_item_2_that_already_failed_keeps_its_own_reason(tmp_path):
    rig = _Rig(tmp_path)
    stale_pin = {**rig.attest(rig.a), "content_hash": "sha256:" + "0" * 64}

    row = _item_2({"2": stale_pin, "3": _physical(tmp_path, rig.hb, "3")})

    assert row["reason"] == "stale_evidence"
    assert REASON not in row.get("detail", {})


def test_missing_item_2_digest_preserves_grade_with_a_hashed_report(tmp_path):
    item2 = _write(tmp_path, "layout.json", _NO_DIGEST)
    original = _item_2({"2": item2})
    assert original["status"] == "met"

    physical = _physical(tmp_path, "sha256:" + "a" * 64, "3")
    report = _grade({"2": item2, "3": physical})

    assert _row(report, 2) == original
    assert report["t1_met_count"] == 2


@pytest.mark.parametrize(
    ("item", "envelope"),
    [
        (3, LVS_MATCH_ENVELOPE),
        (3, ERC_CLEAN_ENVELOPE),
        (4, DRC_CLEAN_ENVELOPE),
        (4, ERC_CLEAN_ENVELOPE),
        (11, DRC_CLEAN_ENVELOPE),
    ],
    ids=["3-lvs", "3-erc", "4-drc", "4-erc", "11-drc"],
)
def test_wrong_kind_report_cannot_withhold_item_2(tmp_path, item, envelope):
    rig = _Rig(tmp_path)
    wrong = _write(tmp_path, "wrong.json", _on_stream(envelope, rig.hb))
    report = _grade({"2": rig.attest(rig.a), str(item): wrong})

    assert _row(report, item)["reason"] == "wrong_kind"
    assert _row(report, 2)["status"] == "met"


def test_a_failing_physical_report_is_still_a_cited_one(tmp_path):
    rig = _Rig(tmp_path)
    failing = _write(
        tmp_path, "bad.json", _on_stream(DRC_VIOLATIONS_ENVELOPE, rig.hb, role="layout")
    )

    report = _grade({"2": rig.attest(rig.a), "3": failing})

    assert _row(report, 3)["reason"] == "check_failed"
    assert _named(_row(report, 2)) == [(3, "drc", failing, rig.hb)]


@pytest.mark.parametrize(
    ("members", "expected"),
    [
        (
            [
                {"path": "a.gds", "content_hash": "sha256:a", "role": "stream"},
                {"path": "gen.py", "content_hash": "sha256:g", "role": "input"},
            ],
            {"sha256:a"},
        ),
        (
            [
                {"path": "a.gds", "content_hash": "sha256:a"},
                "x",
                {"path": "", "content_hash": ""},
            ],
            {"sha256:a"},
        ),
    ],
)
def test_a_set_binding_contributes_only_its_well_formed_stream_members(
    members, expected
):
    envelope = {"provenance": {"input": {"paths": members, "content_hash": "sha256:s"}}}

    assert attested_stream_digests("generic", envelope) == expected


def test_text_report_names_each_conflicting_report(tmp_path, capsys):
    rig = _Rig(tmp_path)
    drc = _physical(tmp_path, rig.hb, "3")[0]
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "block": "demo",
                "kind": "analog",
                "evidence": {"2": rig.attest(rig.a), "3": drc},
            }
        )
    )

    assert main(["signoff", "--manifest", str(manifest), "--format", "text"]) == 3

    lines = capsys.readouterr().out.splitlines()
    assert "        reason: " + REASON in lines
    assert f"        layout stream: item 2 attests {rig.ha}" in lines
    assert (
        f"        layout stream: item 3 drc ({drc}) hashed {rig.hb}, "
        "which item 2 did not attest"
    ) in lines


def test_a_resolution_made_outside_a_row_is_returned_unrecorded():
    resolution = {"kind": "drc"}

    assert recorded(resolution) is resolution
