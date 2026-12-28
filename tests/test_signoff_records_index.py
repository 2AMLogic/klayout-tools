"""A records file the git index does not track, on both gates (issue #11578).

In record format the committed evidence is a pair, and the two gates read
it on different bases: `klt signoff --manifest` drops an untracked candidate
before opening it (issue #5857), while `--attest --check` reads the working
tree. So the state `--records` itself leaves -- both files written, neither
staged -- graded `unverifiable_provenance` under the one `records_unreadable`
reason a malformed file also carries, no `detail.hint`, and `--check` said
`match`. Now `--check` reports the file `untracked` and exits 3, the grader
says `records_untracked` with the `git add` remedy in `detail.hint` and in
text, and `git add` of the records file alone reconciles the two.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.signoff_record_git import commit_all as _commit
from helpers.signoff_record_git import git as _git
from helpers.signoff_record_git import init_repo
from klayout_tools import signoff_records_index as records_index
from klayout_tools.cli import main
from klayout_tools.cli.color import PLAIN
from klayout_tools.cli.signoff_cmd import _print_tier_report_text
from klayout_tools.cli.signoff_tier_text import print_unmet_listings
from klayout_tools.signoff import build_tier_report
from test_signoff import _attest_repo, _item, _manifest, _write_inventory
from test_signoff_attest_record_format import (
    RECORDS,
    _attest,
    _check,
    _item1_inventory,
    _records_path,
)
from test_signoff_attest_record_grading import _graded, _verdict

_ITEM = 10
_RECORDS = RECORDS.format(item=_ITEM)
_UNTRACKED_ENTRY = {
    "field": f"records.{_RECORDS}",
    "committed": "untracked",
    "fresh": "tracked by the git index",
}


def _minted(tmp_path, capsys, monkeypatch, item: int = _ITEM) -> tuple:
    """A real checkout whose record-format pair nobody staged: the state
    right after ``--records`` wrote it. The inventory and every covered
    file are committed, as a repo that regenerates evidence has them."""
    repo = _attest_repo(tmp_path)
    init_repo(repo, monkeypatch)
    inventory = _write_inventory(repo, item, _item1_inventory() if item == 1 else None)
    _commit(repo, "base")
    code, envelope = _attest(repo, item, inventory, capsys)
    assert code == 0
    return repo, inventory, envelope


def _rendered(repo, envelope: Path, item: int, capsys) -> tuple[dict, str]:
    """The graded row, and the ``--format text`` report it was rendered in."""
    pin = json.loads(envelope.read_text())["provenance"]["input"]["content_hash"]
    manifest = _manifest(
        evidence={str(item): {"file": str(envelope), "content_hash": pin}}
    )
    report = build_tier_report(manifest, repo_root=str(repo))
    _print_tier_report_text(report, PLAIN)
    return _item(report, item), capsys.readouterr().out


def _check_text(item, inventory, envelope) -> int:
    return main(
        [
            "signoff",
            "--attest",
            str(item),
            "--inventory",
            inventory,
            "--check",
            str(envelope),
        ]
    )


# --- --check: the index state is part of the gate ---------------------------- #


@pytest.mark.parametrize("how", ["never_added", "rm_cached"])
def test_check_refuses_a_records_file_the_index_does_not_track(
    tmp_path, capsys, monkeypatch, how
):
    """AC 1: never added, or added and ``git rm --cached`` with the file left
    on disk -- ``--check`` is not ``match``, exits 3, and names the file and
    its state in JSON and in text, while the re-attested run still passes."""
    repo, inventory, envelope = _minted(tmp_path, capsys, monkeypatch)
    if how == "rm_cached":
        assert _git(repo, "add", _RECORDS).returncode == 0
        assert _git(repo, "rm", "-q", "--cached", _RECORDS).returncode == 0

    code, result = _check(_ITEM, inventory, envelope, capsys)

    assert (code, result["status"], result["fresh_status"]) == (3, "drifted", "pass")
    assert result["drift"] == [_UNTRACKED_ENTRY]
    code = _check_text(_ITEM, inventory, envelope)
    out = capsys.readouterr().out
    assert code == 3
    assert f"  records.{_RECORDS}:" in out
    assert "      committed: 'untracked'" in out


def test_staging_the_records_file_alone_reconciles_both_gates(
    tmp_path, capsys, monkeypatch
):
    """AC 2: ``git add`` of the records file and nothing else -- the envelope
    stays untracked -- and the same ``--check`` is ``match`` (exit 0) while
    ``--manifest`` grades ``met``. No byte of either artifact changed."""
    repo, inventory, envelope = _minted(tmp_path, capsys, monkeypatch)
    before = (_records_path(repo, _ITEM).read_bytes(), envelope.read_bytes())
    assert _git(repo, "add", _RECORDS).returncode == 0
    assert _git(repo, "status", "--porcelain", "evidence").stdout.startswith("??")

    code, result = _check(_ITEM, inventory, envelope, capsys)

    assert (code, result["status"], result["drift"]) == (0, "match", [])
    assert _verdict(_graded(repo, envelope, _ITEM)) == ("met", None)
    assert (_records_path(repo, _ITEM).read_bytes(), envelope.read_bytes()) == before


# --- the grader: the cause, and the remedy ----------------------------------- #


def test_the_grader_names_an_untracked_records_file_and_its_remedy(
    tmp_path, capsys, monkeypatch
):
    """AC 3: still ``unmet`` / ``unverifiable_provenance``, but the member
    says ``records_untracked``, the hint is the ``git add`` remedy, and the
    text report carries both."""
    repo, _inventory, envelope = _minted(tmp_path, capsys, monkeypatch)

    row, out = _rendered(repo, envelope, _ITEM, capsys)

    assert _verdict(row) == ("unmet", "unverifiable_provenance")
    assert row["detail"]["artifact_binding"]["members"] == [
        {
            "path": _RECORDS,
            "content_hash": None,
            "status": "unverifiable",
            "reason": "records_untracked",
        }
    ]
    assert "git add" in row["detail"]["hint"]
    lines = out.splitlines()
    member = lines.index(f"        member {_RECORDS}: unverifiable (records_untracked)")
    assert lines[member - 1] == "        reason: unverifiable_provenance"
    assert lines[member + 1].startswith("        hint: the git index does not track")
    assert "git add" in lines[member + 1]


@pytest.mark.parametrize(
    ("damage", "check_says"),
    [("empty", "empty"), ("malformed", "malformed"), ("deleted", "missing")],
)
def test_a_tracked_records_file_that_cannot_be_read_is_not_untracked(
    tmp_path, capsys, monkeypatch, damage, check_says
):
    """AC 3: the split is by index state, not by legibility. A staged file
    that is empty or malformed, or a tracked one deleted from the working
    tree, keeps ``records_unreadable``, and ``--check`` reports the damage
    with no ``untracked`` entry."""
    repo, inventory, envelope = _minted(tmp_path, capsys, monkeypatch)
    records = _records_path(repo, _ITEM)
    assert _git(repo, "add", _RECORDS).returncode == 0
    if damage == "deleted":
        records.unlink()
    else:
        records.write_text("" if damage == "empty" else "not json\n")

    [member] = _graded(repo, envelope, _ITEM)["detail"]["artifact_binding"]["members"]

    assert (member["path"], member["reason"]) == (_RECORDS, "records_unreadable")
    code, result = _check(_ITEM, inventory, envelope, capsys)
    assert code == 3
    assert [entry["committed"] for entry in result["drift"]] == [check_says]


def test_a_tree_with_no_index_never_says_untracked(tmp_path, capsys):
    """A ``.git`` entry with no index behind it (the fixture's stub, a
    ``.git``-less copy's analogue) keeps the #5857 fallback: the file is
    read, both gates pass, and no path asks for trouble."""
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, _ITEM)
    code, envelope = _attest(repo, _ITEM, inventory, capsys)
    assert code == 0

    code, result = _check(_ITEM, inventory, envelope, capsys)
    assert (code, result["status"]) == (0, "match")
    assert _verdict(_graded(repo, envelope, _ITEM)) == ("met", None)
    assert records_index.untracked(None) is False


def test_an_unmet_items_hint_is_rendered_under_its_reason(capsys):
    """The ``hint:`` line is the item's ``detail.hint``; an item with none
    renders exactly as before."""
    print_unmet_listings({"detail": {"hint": "git add it"}})
    assert capsys.readouterr().out == "        hint: git add it\n"
    for item in ({"detail": {}}, {}, {"detail": {"hint": ""}}):
        print_unmet_listings(item)
    assert capsys.readouterr().out == ""


# --- the producer says what it expects of the index -------------------------- #


def test_the_records_output_says_to_stage_the_file(tmp_path, capsys):
    """AC 4: generate mode names the records file and the staging it needs."""
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, _ITEM)
    code = main(
        [
            "signoff",
            "--attest",
            str(_ITEM),
            "--inventory",
            inventory,
            "--records",
            str(_records_path(repo, _ITEM)),
            "-o",
            str(repo / "evidence" / "item10.json"),
            "--format",
            "text",
        ]
    )

    assert code == 0
    assert (
        f"records: {_RECORDS} (3 files) -- git add it before --check or --manifest"
        in capsys.readouterr().out
    )


@pytest.mark.parametrize("placement", ["after_owner", "before_owner"])
def test_records_is_recognised_by_its_owner_line_alone(tmp_path, capsys, placement):
    """AC 5: what ``--records`` may overwrite follows the owner line, the
    first non-blank one. Conflict markers *after* it still say whose file it
    is -- regenerated, exit 0. Markers *before* it hide the owner -- refused
    with exit 1, nothing written."""
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, _ITEM)
    assert _attest(repo, _ITEM, inventory)[0] == 0
    records = _records_path(repo, _ITEM)
    good = records.read_text()
    owner, *members = good.splitlines(keepends=True)
    conflict = "<<<<<<< HEAD\n=======\n>>>>>>> pr\n"
    records.write_text(
        owner + conflict + "".join(members)
        if placement == "after_owner"
        else conflict + good
    )
    damaged = records.read_text()

    code = _attest(repo, _ITEM, inventory)[0]

    if placement == "after_owner":
        assert code == 0
        assert records.read_text() == good
    else:
        assert code == 1
        assert "is not a records file" in capsys.readouterr().err
        assert records.read_text() == damaged
