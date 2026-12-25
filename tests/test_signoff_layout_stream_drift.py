"""A layout-stream citation is refused when the layout it ran on drifted
(issues #9705, #10181, #10212).

``klt drc``, ``klt extract`` and ``klt erc`` each record the layout stream
they ran on (their ``file`` field) and its ``provenance.input.content_hash``,
and ``klt signoff`` re-hashes that file into ``citation.input_verified``.
Until #10181 only item 4's ``lvs`` citation refused on a mismatch (#9705): a
``drc`` report for item 3, an ``extract`` report for item 2 and the ``erc``
part of an item 11 citation stayed ``met`` with ``input_verified: false``
published inside the citation the grader approved, while ``klt <verb>
--check`` on the same report exited ``3``. Until #10212 the refusal matched
the ``(kind, item)`` pair, so the same ``drc`` report cited for item 2 stayed
``met`` the same way; the refusal now follows the report kind, on every item
that accepts it. The rest of that boundary -- item 11's ``lvs`` part, the
``wrong_kind`` gate, and the ``sim``/``pex`` kinds that stay disclosure-only
-- is in ``test_signoff_layout_stream_boundary``.

The cases commit the checked-in ``examples/signoff`` DRC report and GDS in a
real git checkout and grade from a different working directory -- the harness
the ``lvs`` sibling (``test_signoff_lvs_layout_drift``) uses -- so the layout
is placed by the cited report's own location, not by where the grader runs.
The ``extract`` and ``erc`` envelopes are the passing fixtures from
``test_signoff`` bound to the same tracked GDS and its original digest; item
11's supply spec and ``lvs`` part never change, so only the ERC layout drifts.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.signoff import build_tier_report, check_tier_report
from test_signoff import (
    ERC_CLEAN_ENVELOPE,
    ERC_MISSING_TIE_ENVELOPE,
    ERC_SUPPLY_SPEC,
    EXTRACT_ENVELOPE,
    LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE,
    _drc_evidence_beside_its_layout,
    _erc_evidence,
    _hash_of,
    _manifest,
)
from test_signoff_input_index_basis import _git, _git_checkout

EXAMPLES = Path(__file__).resolve().parent.parent / "examples" / "signoff"
HERE = "examples/signoff"
DRC = f"{HERE}/drc.json"
LAYOUT = f"{HERE}/block.gds"
EXTRACT = f"{HERE}/extract.json"
#: Item 11's compound citation: the ``erc`` part leads, its ``lvs`` part follows.
ERC = f"{HERE}/erc.json"
PD_LVS = f"{HERE}/pd-lvs.json"
#: A second report over its own byte-identical copy of the layout, for the
#: list-form and grouped cases.
OTHER_LAYOUT = f"{HERE}/block_other.gds"
DRC_OTHER = f"{HERE}/drc_other.json"
ERC_OTHER = f"{HERE}/erc_other.json"
PD_LVS_OTHER = f"{HERE}/pd-lvs_other.json"

DIGEST = _hash_of(EXAMPLES / "block.gds")

#: ``(item id, evidence entry)`` for each kind that re-hashes a layout stream,
#: on every item that accepts one kind of it: the same ``drc`` report serves
#: item 3 and, since #10212, item 2, which names no evidence of its own.
CASES = [
    pytest.param(3, DRC, id="item-3-drc"),
    pytest.param(2, EXTRACT, id="item-2-extract"),
    pytest.param(2, DRC, id="item-2-drc"),
    pytest.param(11, [ERC, PD_LVS], id="item-11-erc"),
]


def _bound(envelope: dict, layout: str = LAYOUT) -> dict:
    """``envelope`` as a report that ran on ``layout`` at its original digest."""
    return {
        **envelope,
        "file": {"path": layout, "scope": "repo"},
        "provenance": {
            **envelope["provenance"],
            "input": {"content_hash": DIGEST, "role": "layout"},
        },
    }


def _checkout(tmp_path: Path, *, erc_envelope: dict = ERC_CLEAN_ENVELOPE) -> Path:
    """A git checkout committing the example DRC report and GDS, an
    ``extract`` report and an item 11 ``(erc, lvs)`` pair over the same GDS,
    and -- for the list-form and grouped cases -- a second DRC report and
    item 11 pair over a byte-identical copy of the GDS under another name."""
    repo = _git_checkout(tmp_path, "evidence", gitignore="")
    target = repo / HERE
    target.mkdir(parents=True)
    for name in ("drc.json", "block.gds"):
        shutil.copy(EXAMPLES / name, target / name)
    shutil.copy(EXAMPLES / "block.gds", repo / OTHER_LAYOUT)
    (target / "extract.json").write_text(json.dumps(_bound(EXTRACT_ENVELOPE)))
    other = json.loads((EXAMPLES / "drc.json").read_text())
    other["file"] = {"path": OTHER_LAYOUT, "scope": "repo"}
    (target / "drc_other.json").write_text(json.dumps(other))
    for prefix, layout in (("erc", LAYOUT), ("erc_other", OTHER_LAYOUT)):
        _erc_evidence(
            repo,
            _bound(erc_envelope, layout),
            ERC_SUPPLY_SPEC,
            prefix=f"{HERE}/{prefix}",
        )
    for name in ("pd-lvs.json", "pd-lvs_other.json"):
        (target / name).write_text(json.dumps(LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "evidence")
    return repo


def _cite(repo: Path, evidence, *, pinned: bool = False):
    """``evidence`` with every path made absolute against ``repo`` -- a bare
    path, a list-form entry or an item 11 group list alike; the leading
    report of a flat entry is pinned to the original digest when ``pinned``."""
    if isinstance(evidence, list) and evidence and isinstance(evidence[0], list):
        return [_cite(repo, group) for group in evidence]
    members = evidence if isinstance(evidence, list) else [evidence]
    cited = [str(repo / member) for member in members]
    if pinned:
        cited[0] = {"file": cited[0], "content_hash": DIGEST}
    return cited if isinstance(evidence, list) else cited[0]


def _evidence_manifest(repo: Path, item_id: int, evidence, **cite) -> dict:
    return {
        "block": "demo",
        "kind": "analog",
        "evidence": {str(item_id): _cite(repo, evidence, **cite)},
    }


def _grade(repo: Path, item_id: int, evidence, monkeypatch, tmp_path, **cite) -> dict:
    """The item as graded from outside the checkout."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir(exist_ok=True)
    monkeypatch.chdir(elsewhere)
    report = build_tier_report(_evidence_manifest(repo, item_id, evidence, **cite))
    return next(item for item in report["items"] if item["id"] == item_id)


def _append(repo: Path, path: str) -> None:
    """Change the named layout after the reports were written."""
    with (repo / path).open("ab") as handle:
        handle.write(b"edited after the reports ran")


@pytest.mark.parametrize("item_id, evidence", CASES)
def test_matching_layout_is_met_and_verified(tmp_path, monkeypatch, item_id, evidence):
    repo = _checkout(tmp_path)

    item = _grade(repo, item_id, evidence, monkeypatch, tmp_path)

    assert (item["status"], item["reason"]) == ("met", None)
    assert item["citation"]["input_verified"] is True


@pytest.mark.parametrize("item_id, evidence", CASES)
@pytest.mark.parametrize("pinned", [False, True], ids=["unpinned", "pinned"])
def test_drifted_layout_is_stale_evidence(
    tmp_path, monkeypatch, item_id, evidence, pinned
):
    """The layout is changed and the reports left alone. The verdict comes
    from the grader's own re-hash, so it is the same whether the manifest
    pins the report's digest or omits its optional pin."""
    repo = _checkout(tmp_path)
    _append(repo, LAYOUT)

    item = _grade(repo, item_id, evidence, monkeypatch, tmp_path, pinned=pinned)

    assert (item["status"], item["reason"]) == ("unmet", "stale_evidence")
    assert item["citation"] is None
    assert "detail" not in item


@pytest.mark.parametrize("item_id, evidence", CASES)
def test_missing_layout_keeps_its_grade(tmp_path, monkeypatch, item_id, evidence):
    """Nothing could be re-hashed (``input_verified: null``), so nothing is
    claimed stale: the grade is the one it always was."""
    repo = _checkout(tmp_path)
    (repo / LAYOUT).unlink()

    item = _grade(repo, item_id, evidence, monkeypatch, tmp_path)

    assert (item["status"], item["reason"]) == ("met", None)
    assert item["citation"]["input_verified"] is None


def test_untracked_layout_keeps_its_grade(tmp_path, monkeypatch):
    repo = _checkout(tmp_path)
    _git(repo, "rm", "-q", "--cached", LAYOUT)
    _append(repo, LAYOUT)

    item = _grade(repo, 3, DRC, monkeypatch, tmp_path)

    assert (item["status"], item["reason"]) == ("met", None)
    assert item["citation"]["input_verified"] is None


def test_a_drifted_layout_moves_only_its_own_item(tmp_path):
    """What a changed layout moves, stated as a test (#10181): the drifted
    report's own item goes ``unmet``/``stale_evidence`` with ``citation:
    null``, and every other row of the report renders byte-identically to one
    graded with an unchanged layout."""
    unchanged_dir = tmp_path / "unchanged"
    unchanged_dir.mkdir()
    changed_dir = tmp_path / "changed"
    changed_dir.mkdir()
    unchanged_path, _ = _drc_evidence_beside_its_layout(unchanged_dir)
    changed_path, layout_path = _drc_evidence_beside_its_layout(changed_dir)
    layout_path.write_bytes(b"rewritten")

    unchanged = build_tier_report(_manifest(evidence={"3": unchanged_path}))
    changed = build_tier_report(_manifest(evidence={"3": changed_path}))

    def item_3(result):
        return next(item for item in result["items"] if item["id"] == 3)

    assert unchanged["t1_met_count"] == changed["t1_met_count"] + 1
    assert (item_3(unchanged)["status"], item_3(unchanged)["reason"]) == ("met", None)
    assert item_3(unchanged)["citation"]["input_verified"] is True
    assert (item_3(changed)["status"], item_3(changed)["reason"]) == (
        "unmet",
        "stale_evidence",
    )
    assert item_3(changed)["citation"] is None
    assert [item for item in unchanged["items"] if item["id"] != 3] == [
        item for item in changed["items"] if item["id"] != 3
    ]


def test_later_member_of_an_item_3_list_names_the_stale_report(tmp_path, monkeypatch):
    repo = _checkout(tmp_path)
    _append(repo, OTHER_LAYOUT)

    item = _grade(repo, 3, [DRC, DRC_OTHER], monkeypatch, tmp_path)

    assert (item["status"], item["reason"]) == ("unmet", "stale_evidence")
    assert item["citation"] is None
    assert item["detail"]["failed_citations"] == [str(repo / DRC_OTHER)]
    assert [g["input_verified"] for g in item["citations_graded"]] == [True, None]
    assert [
        (g["citation"], g["status"], g["reason"]) for g in item["citations_graded"]
    ] == [
        (str(repo / DRC), "met", None),
        (str(repo / DRC_OTHER), "unmet", "stale_evidence"),
    ]
    assert (item["members_covered"], item["members_total"]) == (1, 2)


def test_later_group_of_a_grouped_item_11_names_the_stale_group(tmp_path, monkeypatch):
    repo = _checkout(tmp_path)
    _append(repo, OTHER_LAYOUT)

    item = _grade(
        repo, 11, [[ERC, PD_LVS], [ERC_OTHER, PD_LVS_OTHER]], monkeypatch, tmp_path
    )

    assert (item["status"], item["reason"]) == ("unmet", "stale_evidence")
    assert item["citation"] is None
    assert item["detail"] == {"failed_citations": [str(repo / ERC_OTHER)]}
    assert item["citations_graded"] == [
        {
            "citation": str(repo / ERC),
            "status": "met",
            "reason": None,
            "content_hash": DIGEST,
            "input_verified": True,
        },
        {
            "citation": str(repo / ERC_OTHER),
            "status": "unmet",
            "reason": "stale_evidence",
            "content_hash": DIGEST,
            "input_verified": False,
        },
    ]
    assert (item["members_covered"], item["members_total"]) == (1, 2)
    # The current group is credited in full; the stale one carries its parts.
    assert "power_delivery" in item["citations"][0]
    assert "power_delivery" not in item["citations"][1]
    assert [part["file"] for part in item["citations"][1]["parts"]] == [
        str(repo / ERC_OTHER),
        str(repo / PD_LVS_OTHER),
    ]


def test_text_report_names_the_stale_group(tmp_path, capsys):
    repo = _checkout(tmp_path)
    _append(repo, OTHER_LAYOUT)
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            _evidence_manifest(repo, 11, [[ERC, PD_LVS], [ERC_OTHER, PD_LVS_OTHER]])
        )
    )

    main(["signoff", "--manifest", str(manifest), "--format", "text"])

    out = capsys.readouterr().out
    assert "groups: 1/2 cited groups graded met" in out
    assert f"input CHANGED (member 2 of 2): {repo / ERC_OTHER}" in out
    assert "reason: stale_evidence" in out


def test_a_failing_erc_report_keeps_its_own_reason(tmp_path, monkeypatch):
    """The layout refusal is the last check, as it is for item 4: a report
    that failed on its own terms says so, whatever its layout now hashes to."""
    repo = _checkout(tmp_path, erc_envelope=ERC_MISSING_TIE_ENVELOPE)
    _append(repo, LAYOUT)

    item = _grade(repo, 11, [ERC, PD_LVS], monkeypatch, tmp_path)

    assert (item["status"], item["reason"]) == ("unmet", "supply_not_continuous")


@pytest.mark.parametrize("item_id, evidence", CASES)
@pytest.mark.parametrize("drifted", [False, True])
def test_json_contract_from_outside_the_checkout(
    tmp_path, monkeypatch, capsys, item_id, evidence, drifted
):
    repo = _checkout(tmp_path)
    if drifted:
        _append(repo, LAYOUT)
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(_evidence_manifest(repo, item_id, evidence)))
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    main(["signoff", "--manifest", str(manifest), "--format", "json"])

    item = next(
        item
        for item in json.loads(capsys.readouterr().out)["items"]
        if item["id"] == item_id
    )
    expected = ("unmet", "stale_evidence") if drifted else ("met", None)
    assert (item["status"], item["reason"]) == expected


@pytest.mark.parametrize("item_id, evidence", CASES)
def test_text_report_refuses_the_drifted_layout(tmp_path, capsys, item_id, evidence):
    """No `MET` row beside an `input: CHANGED` line: the row itself refuses."""
    repo = _checkout(tmp_path)
    _append(repo, LAYOUT)
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(_evidence_manifest(repo, item_id, evidence)))

    main(["signoff", "--manifest", str(manifest), "--format", "text"])

    out = capsys.readouterr().out
    row = next(line for line in out.splitlines() if f"T1 #{item_id} " in line)
    assert row.startswith("[UNMET]")
    assert "reason: stale_evidence" in out
    assert "input:" not in out


@pytest.mark.parametrize("item_id, evidence", CASES)
def test_check_of_a_record_saved_before_the_edit_sees_the_new_verdict(
    tmp_path, item_id, evidence
):
    """A tier report rendered while the layout still matched no longer
    reproduces once it drifts: the item's own ``status``/``reason`` moved."""
    repo = _checkout(tmp_path)
    manifest = _evidence_manifest(repo, item_id, evidence)
    committed = tmp_path / "committed.json"
    committed.write_text(json.dumps(build_tier_report(manifest)))
    _append(repo, LAYOUT)

    result = check_tier_report(str(committed), manifest)

    assert result["status"] == "drifted"
    fields = [entry["field"] for entry in result["drift"]]
    assert any(field.endswith(".status") for field in fields)
    assert any(field.endswith(".reason") for field in fields)
