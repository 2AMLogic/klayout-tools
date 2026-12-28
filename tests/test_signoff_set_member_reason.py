"""A set binding's `unverifiable` members each say why (issue #11247).

`klt signoff --attest 1` binds its whole input set through
`provenance.input.paths`, and #9471's `reason`/`hint` covered only the
single-path binding: an inventory nobody `git add`ed graded
`unverifiable_provenance` with the member a bare `status: "unverifiable"`,
no `detail.hint`, and `--attest` itself passing (attest reads the file; the
grade reads the index). Each `unverifiable` working-tree member now carries
its own `reason` from the #9471 vocabulary, so with mixed causes none is
hidden, and the unmet item carries the `hint` of the first one's remedy.
`verified` and `stale` members, `met` citations and the verdict are
unchanged. In its own file so `tests/test_signoff_unverifiable_input_reason.py`
stays under the line ratchet; it reuses `tests/test_signoff_input_index_basis.py`'s
checkout helpers, as that suite does.
"""

from __future__ import annotations

import json
import sys

from klayout_tools.cli.color import PLAIN
from klayout_tools.cli.signoff_cmd import _print_tier_report_text
from klayout_tools.signoff import build_tier_report
from klayout_tools.signoff_attest import build_attestation
from klayout_tools.signoff_input_set import member_set_digest
from test_signoff import _hash_of, _item, _manifest, _write
from test_signoff_input_index_basis import _git, _git_checkout

_OK = [sys.executable, "-c", "import sys; sys.exit(0)"]
_A_V = "module m; endmodule\n"


def _members(item: dict) -> list[dict]:
    return item["detail"]["artifact_binding"]["members"]


def _rows(members: list[dict]) -> list[tuple]:
    """`(path, status, reason)` per member -- `None` where there is none."""
    return [
        (
            m["path"] if isinstance(m["path"], str) else m["path"]["path"],
            m["status"],
            m.get("reason"),
        )
        for m in members
    ]


def _write_json(path, payload: dict) -> str:
    path.write_text(json.dumps(payload, indent=2) + "\n")
    return str(path)


# -- hand-written sets --------------------------------------------------------


def _set_member(repo, path: str) -> dict:
    """A set member binding `path` of `repo` at its current bytes."""
    return {
        "path": {"path": path, "scope": "repo"},
        "content_hash": _hash_of(repo / path),
    }


def _pinned_set(repo, members: list[dict]) -> dict:
    """Grade a hand-written item-1 citation bound to the `members` set."""
    combined = member_set_digest((m["path"], m["content_hash"]) for m in members)
    envelope_path = _write(
        repo,
        "item1.json",
        {
            "schema_version": 1,
            "kind": "generic",
            "status": "pass",
            "t1_item": 1,
            "summary": "design sources attested",
            "provenance": {
                "klt_version": "0.5.0",
                "klayout_version": "0.30.10",
                "pdk": None,
                "deck": None,
                "input": {"content_hash": combined, "paths": members},
            },
        },
    )
    return _item(
        build_tier_report(
            _manifest(evidence={"1": {"file": envelope_path, "content_hash": combined}})
        ),
        1,
    )


def test_mixed_causes_each_member_keeps_its_own_reason(tmp_path):
    """AC 2: with more than one cause no cause is hidden. The `untracked`
    member and the `not_found` one each say so; the `hint` is the remedy of
    the first, and the row's verdict is neither cause's to change."""
    repo = _git_checkout(tmp_path)
    (repo / "inv.json").write_text('{"ota": "pin-bounded"}\n')
    (repo / "ota.gds").write_text("GDS-BYTES")
    _git(repo, "add", "ota.gds")
    _git(repo, "commit", "-qm", "evidence")
    members = [_set_member(repo, "inv.json"), _set_member(repo, "ota.gds")]
    (repo / "ota.gds").unlink()

    item = _pinned_set(repo, members)

    assert item["reason"] == "unverifiable_provenance"
    assert _rows(_members(item)) == [
        ("inv.json", "unverifiable", "untracked"),
        ("ota.gds", "unverifiable", "not_found"),
    ]
    assert "git add" in item["detail"]["hint"]


def test_a_stale_set_member_still_decides_the_row_and_keeps_its_shape(tmp_path):
    """AC 4: `verified` and `stale` members are unchanged. A stale member
    makes the row `stale_evidence` with no `hint`, as before; the untracked
    member beside it says so all the same."""
    repo = _git_checkout(tmp_path)
    (repo / "inv.json").write_text('{"ota": "pin-bounded"}\n')
    (repo / "ota.gds").write_text("GDS-BYTES")
    _git(repo, "add", "ota.gds")
    _git(repo, "commit", "-qm", "evidence")
    members = [_set_member(repo, "ota.gds"), _set_member(repo, "inv.json")]
    (repo / "ota.gds").write_text("GDS-EDITED")

    item = _pinned_set(repo, members)

    assert item["reason"] == "stale_evidence"
    assert _rows(_members(item)) == [
        ("ota.gds", "stale", None),
        ("inv.json", "unverifiable", "untracked"),
    ]
    assert "hint" not in item["detail"]


def test_attested_checks_refusal_keeps_the_members_reason(tmp_path):
    """AC 5: the unverified-member list the attested-checks refusal rebuilds
    drops no `reason`. Items 9 and 10 bind the inventory alone, so a listed
    file the index does not track is refused by that re-hash instead -- and
    the cause and the hint read the same there."""
    repo = _git_checkout(tmp_path)
    (repo / "README.md").write_text("# ota\n")
    (repo / "NOTES.md").write_text("# notes nobody added\n")
    inventory = _write_json(
        repo / "inv.json",
        {
            "schema_version": 1,
            "kind": "t1-attestation-inventory",
            "t1_item": 10,
            "hygiene": ["README.md", "NOTES.md"],
            "checks": [{"name": "ci-run", "argv": _OK}],
        },
    )
    _git(repo, "add", "README.md", "inv.json")
    _git(repo, "commit", "-qm", "inventory")
    envelope = build_attestation(10, inventory)
    envelope_path = _write(repo, "att.json", envelope)

    item = _item(
        build_tier_report(
            _manifest(
                evidence={
                    "10": {
                        "file": envelope_path,
                        "content_hash": envelope["provenance"]["input"]["content_hash"],
                    }
                }
            )
        ),
        10,
    )

    assert (item["status"], item["reason"]) == ("unmet", "unverifiable_provenance")
    assert _members(item) == [
        {
            "path": "NOTES.md",
            "content_hash": _hash_of(repo / "NOTES.md"),
            "status": "unverifiable",
            "reason": "untracked",
        }
    ]
    assert "git add" in item["detail"]["hint"]


# -- the issue's own reproduction, through the real producer ------------------


def _sources(tmp_path, *, add: tuple[str, ...] = ("a.v", "n.v")):
    """The issue's step 1 in a real checkout: `a.v` and its copy `n.v`, of
    which exactly `add` are committed."""
    repo = _git_checkout(tmp_path)
    for name in ("a.v", "n.v"):
        (repo / name).write_text(_A_V)
    _git(repo, "add", *add)
    _git(repo, "commit", "-qm", "sources")
    return repo


def _item1_inventory(repo, *, add: bool = False) -> str:
    """The issue's step 2: a schema 1 item 1 inventory over `a.v` with one
    derived entry for `n.v`, never `git add`ed unless `add`."""
    inventory = _write_json(
        repo / "inv.json",
        {
            "schema_version": 1,
            "kind": "t1-attestation-inventory",
            "t1_item": 1,
            "sources": ["a.v"],
            "derived": [
                {"path": "n.v", "generator": "cp a.v n.v", "check": {"argv": _OK}}
            ],
        },
    )
    if add:
        _git(repo, "add", "inv.json")
        _git(repo, "commit", "-qm", "inventory")
    return inventory


def _attested_item1(repo, inventory: str):
    """The issue's step 3 (`klt signoff --attest 1`, exit 0): the envelope
    written beside the sources, with the digest a manifest must pin."""
    envelope = build_attestation(1, inventory)
    path = repo / "att.json"
    path.write_text(json.dumps(envelope))
    return str(path), envelope["provenance"]["input"]["content_hash"]


def _grade_item1(envelope_path: str, digest: str) -> dict:
    """The issue's step 4: a `digital` manifest citing it for item 1."""
    return _item(
        build_tier_report(
            _manifest(
                kind="digital",
                evidence={"1": {"file": envelope_path, "content_hash": digest}},
            )
        ),
        1,
    )


def test_untracked_inventory_in_an_attested_set_is_named_untracked(tmp_path):
    """AC 1-2: the issue's own grade. `--attest` read the inventory and bound
    it; the grading index does not track it, so that member -- and only that
    member -- is `unverifiable`, now saying `untracked` beside the `git add`
    remedy."""
    repo = _sources(tmp_path)
    envelope_path, digest = _attested_item1(repo, _item1_inventory(repo))

    item = _grade_item1(envelope_path, digest)

    assert (item["status"], item["reason"]) == ("unmet", "unverifiable_provenance")
    assert item["citation"] is None
    assert _rows(_members(item)) == [
        ("a.v", "verified", None),
        ("inv.json", "unverifiable", "untracked"),
        ("n.v", "verified", None),
    ]
    assert _members(item)[1] == {
        "path": {"path": "inv.json", "scope": "repo"},
        "content_hash": _hash_of(repo / "inv.json"),
        "status": "unverifiable",
        "reason": "untracked",
    }
    assert "git add" in item["detail"]["hint"]


def test_adding_the_inventory_to_the_index_turns_the_same_attestation_met(
    tmp_path,
):
    """AC 4: the issue's step 5. `git add inv.json`, change nothing else --
    `met`, every member `verified`, no `reason`, no `detail`."""
    repo = _sources(tmp_path)
    envelope_path, digest = _attested_item1(repo, _item1_inventory(repo))
    assert _rows(_members(_grade_item1(envelope_path, digest)))[1][2] == "untracked"

    _git(repo, "add", "inv.json")

    after = _grade_item1(envelope_path, digest)
    assert after["status"] == "met"
    assert after["citation"]["input_verified"] is True
    assert not after.get("detail")
    assert _rows(after["citation"]["artifact_binding"]["members"]) == [
        ("a.v", "verified", None),
        ("inv.json", "verified", None),
        ("n.v", "verified", None),
    ]


def test_untracked_source_member_is_untracked_beside_a_tracked_inventory(tmp_path):
    """The cause is each member's own: an inventory the index tracks reads
    `verified` next to a derived source it does not."""
    repo = _sources(tmp_path, add=("a.v",))
    inventory = _item1_inventory(repo, add=True)
    envelope_path, digest = _attested_item1(repo, inventory)

    item = _grade_item1(envelope_path, digest)

    assert (item["status"], item["reason"]) == ("unmet", "unverifiable_provenance")
    assert _rows(_members(item)) == [
        ("a.v", "verified", None),
        ("inv.json", "verified", None),
        ("n.v", "unverifiable", "untracked"),
    ]
    assert "git add" in item["detail"]["hint"]


def test_text_row_names_the_untracked_set_member(tmp_path, capsys):
    """AC 3: `member inv.json: unverifiable (untracked)` under the reason
    line; the verified members read as before."""
    repo = _sources(tmp_path)
    envelope_path, digest = _attested_item1(repo, _item1_inventory(repo))
    result = build_tier_report(
        _manifest(
            kind="digital",
            evidence={"1": {"file": envelope_path, "content_hash": digest}},
        )
    )

    _print_tier_report_text(result, PLAIN)

    lines = capsys.readouterr().out.splitlines()
    index = lines.index("        member inv.json: unverifiable (untracked)")
    assert lines[index - 2 : index + 2] == [
        "        reason: unverifiable_provenance",
        "        member a.v: verified",
        "        member inv.json: unverifiable (untracked)",
        "        member n.v: verified",
    ]
