"""Glob members graded through a records file (issues #10732 and #5945).

``klt signoff --manifest`` re-expands an attested inventory's globs and refuses
a tracked match the attestation does not account for. A record-format envelope
commits no ``present`` check: its members are the lines of the records file, so
that is where the re-expansion has to look. Both must hold: a current records
attestation of a glob inventory is ``met``, and a file the glob gained later is
refused and named, as for a classic envelope.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools.cli import main
from test_signoff_attest_glob import _OK, _bench_inv, _git, _tracked_repo
from test_signoff_manifest_glob import (
    _added,
    _cite,
    _commit,
    _copy_without_git,
    _graded,
    _hygiene_repo,
    _sources_repo,
    _unverified,
)


def _bench_repo(tmp_path) -> tuple[Path, str]:
    repo = _tracked_repo(tmp_path)
    (repo / "benches").mkdir()
    (repo / "benches" / "gain.json").write_text("{}\n")
    inventory = _bench_inv(repo, [{"glob": "benches/*.json"}], cold_start={"argv": _OK})
    _commit(repo, "bench")
    return repo, inventory


def _globbed_hygiene_repo(tmp_path) -> tuple[Path, str]:
    return _hygiene_repo(tmp_path, ["README.md", {"glob": "records/*.md"}])


_REPOS = {
    1: (_sources_repo, "design/late.sch"),
    9: (_bench_repo, "benches/late.json"),
    10: (_globbed_hygiene_repo, "records/late.md"),
}


def _records_path(repo: Path) -> Path:
    return repo / "evidence" / "item.records"


def _attested(tmp_path, item: int, capsys) -> tuple[Path, dict]:
    """A committed ``--records`` attestation and a manifest citing it."""
    make, _late = _REPOS[item]
    repo, inventory = make(tmp_path)
    (repo / "evidence").mkdir(exist_ok=True)
    envelope = repo / "evidence" / f"item{item}.json"
    argv = ["signoff", "--attest", str(item), "--inventory", inventory]
    argv += ["--records", str(_records_path(repo)), "-o", str(envelope)]
    code = main(argv)
    assert code == 0, capsys.readouterr()
    capsys.readouterr()
    _commit(repo, "attest")
    return repo, _cite(repo, item, inventory, json.loads(envelope.read_text()))


@pytest.mark.parametrize("item", sorted(_REPOS))
def test_a_current_records_attestation_of_a_glob_inventory_is_met(
    tmp_path, capsys, item
):
    _repo, manifest = _attested(tmp_path, item, capsys)
    row = _graded(manifest, item)
    assert (row["status"], row.get("reason")) == ("met", None)


@pytest.mark.parametrize("item", sorted(_REPOS))
def test_a_tracked_file_the_glob_gained_is_refused_and_named(tmp_path, capsys, item):
    repo, manifest = _attested(tmp_path, item, capsys)
    late = _REPOS[item][1]
    (repo / late).write_text("late\n")
    assert _graded(manifest, item)["status"] == "met"

    _git("add", late, cwd=repo)
    row = _graded(manifest, item)
    assert (row["status"], row["reason"]) == ("unmet", "stale_evidence")
    assert _unverified(row) == [_added(late)]


def test_a_line_of_another_role_does_not_account_for_a_glob_match(tmp_path, capsys):
    """The role is part of a member's identity, as for a ``present`` check."""
    repo, manifest = _attested(tmp_path, 10, capsys)
    records = _records_path(repo)
    lines = [json.loads(line) for line in records.read_text().splitlines()]
    globbed = [line for line in lines if line["path"].startswith("records/")]
    assert globbed
    for line in globbed:
        line["role"] = "bench"
    records.write_text("".join(json.dumps(line) + "\n" for line in lines))
    _commit(repo, "roles")

    row = _graded(manifest, 10)
    assert (row["status"], row["reason"]) == ("unmet", "stale_evidence")
    assert _unverified(row) == [_added(line["path"]) for line in globbed]


def test_a_records_glob_without_a_git_index_is_unverifiable(tmp_path, capsys):
    repo, _manifest = _attested(tmp_path, 10, capsys)
    manifest = _copy_without_git(repo, tmp_path / "plain")
    row = _graded(manifest, 10, tmp_path / "plain")
    assert (row["status"], row["reason"]) == ("unmet", "unverifiable_provenance")
    assert [m["reason"] for m in _unverified(row)] == ["glob_unlistable"]
