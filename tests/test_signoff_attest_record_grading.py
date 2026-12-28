"""The record format under the manifest grader and under git (issue #5945).

Two things the closed first attempt (PR #6269) got wrong are acceptance
criteria here, by operator ruling of 2026-12-23: an item-1 inventory the
classic path accepts must not be refused as ``provenance_narrower_than_
attested`` under ``--records``, and for ``attest: "yaml"`` with a ``select``
the CLI ``--check`` and the manifest grader must agree.
"""

from __future__ import annotations

import hashlib
import json

import pytest

from helpers.signoff_record_git import commit_all as _commit
from helpers.signoff_record_git import git as _git
from helpers.signoff_record_git import init_repo
from klayout_tools import signoff_records as rec
from klayout_tools.cli import main
from klayout_tools.signoff import build_tier_report
from klayout_tools.signoff_attest_canonical_yaml import content_digest
from test_signoff import _attest_repo, _inventory, _item, _manifest, _write_inventory
from test_signoff_attest_canonical_yaml import (
    _CI,
    _WORKFLOW,
    _edit_workflow,
    _WORKFLOW_RESPelled,
    _yaml_inv,
)
from test_signoff_attest_canonical_yaml import (
    _repo as _yaml_repo,
)
from test_signoff_attest_record_format import (
    RECORDS,
    _attest,
    _check,
    _item1_inventory,
    _line_text,
    _lines,
    _records_path,
    _rewrite_lines,
)
from test_signoff_manifest_glob import _hygiene_repo, _sources_repo


def _graded(repo, envelope, item: int) -> dict:
    pin = json.loads(envelope.read_text())["provenance"]["input"]["content_hash"]
    manifest = _manifest(
        evidence={str(item): {"file": str(envelope), "content_hash": pin}}
    )
    return _item(build_tier_report(manifest, repo_root=str(repo)), item)


def _verdict(graded: dict) -> tuple[str, object]:
    return graded["status"], graded.get("reason")


# --- an accepted inventory stays accepted (operator criterion) -------------- #


@pytest.mark.parametrize("item", [1, 9, 10])
def test_an_inventory_the_classic_path_accepts_is_met_under_records(
    tmp_path, capsys, item
):
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, item)
    classic = repo / "evidence" / "classic.json"
    argv = ["signoff", "--attest", str(item), "--inventory", inventory]
    assert main([*argv, "-o", str(classic)]) == 0
    capsys.readouterr()

    code, envelope = _attest(repo, item, inventory, capsys)

    assert code == 0
    graded = _graded(repo, envelope, item)
    assert _verdict(graded) == ("met", None), graded
    binding = graded["citation"]["artifact_binding"]
    assert binding["attestation"]["record_format"] == rec.RECORD_FORMAT
    assert {member["status"] for member in binding["members"]} == {"verified"}
    assert {line["path"] for line in _lines(repo, item)} == {
        member["path"]["path"] for member in binding["members"]
    }
    assert _check(item, inventory, envelope, capsys)[:1] == (0,)


@pytest.mark.parametrize(
    "item,new_path", [(1, "design/new.sch"), (10, "records/new.md")]
)
def test_records_grade_reexpands_the_inventory_glob(tmp_path, capsys, item, new_path):
    repo, inventory = (
        _sources_repo(tmp_path)
        if item == 1
        else _hygiene_repo(tmp_path, [{"glob": "records/*.md"}])
    )
    code, envelope = _attest(repo, item, inventory, capsys)
    assert code == 0
    _commit(repo, "attestation")
    (repo / new_path).write_text("new file\n")

    assert _verdict(_graded(repo, envelope, item)) == ("met", None)
    assert _check(item, inventory, envelope, capsys)[0] == 0

    assert _git(repo, "add", new_path).returncode == 0
    row = _graded(repo, envelope, item)
    assert _verdict(row) == ("unmet", "stale_evidence")
    [member] = row["detail"]["artifact_binding"]["members"]
    assert (member["path"], member["reason"]) == (new_path, "unattested_glob_match")
    assert _check(item, inventory, envelope, capsys)[0] == 3


def test_renaming_a_record_within_a_glob_reports_both_names(tmp_path, capsys):
    repo, inventory = _hygiene_repo(tmp_path, [{"glob": "records/*.md"}])
    code, envelope = _attest(repo, 10, inventory, capsys)
    assert code == 0
    _commit(repo, "attestation")
    assert _git(repo, "mv", "records/a.md", "records/new.md").returncode == 0

    row = _graded(repo, envelope, 10)
    assert _verdict(row) == ("unmet", "stale_evidence")
    missing, added = row["detail"]["artifact_binding"]["members"]
    assert (missing["path"], missing["status"], missing["reason"]) == (
        "records/a.md",
        "unverifiable",
        "untracked",
    )
    assert "klt signoff --attest" in row["detail"]["hint"]
    assert (added["path"], added["reason"]) == (
        "records/new.md",
        "unattested_glob_match",
    )


def test_glob_match_requires_its_role_in_the_records_file(tmp_path, capsys):
    repo, inventory = _hygiene_repo(tmp_path, [{"glob": "records/*.md"}])
    code, envelope = _attest(repo, 10, inventory, capsys)
    assert code == 0
    lines = _lines(repo, 10)
    lines[0]["role"] = "testbench_dependency"
    _rewrite_lines(repo, 10, lines)
    _commit(repo, "misclassified record")

    row = _graded(repo, envelope, 10)
    assert _verdict(row) == ("unmet", "stale_evidence")
    [member] = row["detail"]["artifact_binding"]["members"]
    assert (member["path"], member["reason"]) == (
        lines[0]["path"],
        "unattested_glob_match",
    )


_SOURCE = {1: "design/ota.sch", 9: "tb/ota_ac.spice", 10: "README.md"}
_EXPECTED = {
    "untouched": ("met", None),
    "edit": ("unmet", "stale_evidence"),
    "delete": ("unmet", "unverifiable_provenance"),
    "inventory": ("unmet", "stale_evidence"),
}


def _mutate(repo, item: int, mutation: str) -> None:
    target = repo / _SOURCE[item]
    if mutation == "edit":
        target.write_text("edited after attestation\n")
    elif mutation == "delete":
        target.unlink()
    elif mutation == "inventory":
        path = repo / "attest" / f"item{item}.json"
        path.write_text(path.read_text() + "\n")


@pytest.mark.parametrize("item", [1, 9, 10])
@pytest.mark.parametrize("mutation", sorted(_EXPECTED))
def test_classic_and_records_graders_agree_on_every_mutation(
    tmp_path, capsys, item, mutation
):
    """Gate parity: the same tree grades the same verdict and reason under
    either format, so moving the per-file pins out of the envelope neither
    drops nor weakens one."""
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, item)
    classic = repo / "evidence" / "classic.json"
    argv = ["signoff", "--attest", str(item), "--inventory", inventory]
    assert main([*argv, "-o", str(classic)]) == 0
    assert _attest(repo, item, inventory, capsys)[0] == 0

    _mutate(repo, item, mutation)

    records = repo / "evidence" / f"item{item}.json"
    assert _verdict(_graded(repo, classic, item)) == _verdict(
        _graded(repo, records, item)
    )


@pytest.mark.parametrize("mutation", sorted(_EXPECTED))
def test_each_mutation_has_the_verdict_the_parity_test_compares(
    tmp_path, capsys, mutation
):
    """Names the expected verdicts, so the parity test above cannot pass on
    two equally wrong answers."""
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, 1, _item1_inventory())
    code, envelope = _attest(repo, 1, inventory, capsys)
    assert code == 0

    _mutate(repo, 1, mutation)
    graded = _graded(repo, envelope, 1)

    assert _verdict(graded) == _EXPECTED[mutation]
    if mutation == "delete":
        members = graded["detail"]["artifact_binding"]["members"]
        [missing] = [member for member in members if member["status"] == "unverifiable"]
        assert (missing["path"]["path"], missing["reason"]) == (_SOURCE[1], "not_found")
        assert "restore" in graded["detail"]["hint"]
    if mutation == "edit":
        stale = graded["detail"]["artifact_binding"]["members"]
        assert [
            (m["path"]["path"], m["status"]) for m in stale if m["status"] != "verified"
        ] == [("design/ota.sch", "stale")]


def _drop_record(repo, envelope, member) -> None:
    body = json.loads(envelope.read_text())
    body["attestation"]["covered"].remove(member)
    envelope.write_text(json.dumps(body))
    rows = [row for row in _lines(repo, 1) if row["path"] != member]
    _rewrite_lines(repo, 1, rows)


def test_presence_only_deletion_is_not_graded_under_either_format(tmp_path, capsys):
    """The classic grader re-hashes no presence-only entry (issue #5615); the
    records line for one is a trace, not a pin, so the verdicts agree --
    and ``--check`` still fails it."""
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(
        repo, 10, hygiene=["README.md", {"path": "LICENSE", "attest": "presence"}]
    )
    classic = repo / "evidence" / "classic.json"
    argv = ["signoff", "--attest", "10", "--inventory", inventory]
    assert main([*argv, "-o", str(classic)]) == 0
    assert _attest(repo, 10, inventory, capsys)[0] == 0

    (repo / "LICENSE").unlink()

    records = repo / "evidence" / "item10.json"
    assert _verdict(_graded(repo, classic, 10)) == ("met", None)
    assert _verdict(_graded(repo, records, 10)) == ("met", None)
    assert _check(10, inventory, records, capsys)[0] == 3


@pytest.mark.parametrize(
    "text", ["", "not json\n", "<<<<<<< HEAD\n=======\n>>>>>>> pr\n"]
)
def test_an_empty_malformed_or_conflicted_records_file_is_never_met(
    tmp_path, capsys, text
):
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, 1, _item1_inventory())
    code, envelope = _attest(repo, 1, inventory, capsys)
    assert code == 0
    _records_path(repo, 1).write_text(text)

    graded = _graded(repo, envelope, 1)

    assert _verdict(graded) == ("unmet", "unverifiable_provenance")


# --- yaml + select: one rule on both surfaces (operator criterion) ---------- #


def _yaml_attested(tmp_path, capsys) -> tuple:
    repo = _yaml_repo(tmp_path)
    inventory = _yaml_inv(repo, "jobs.signoff")
    code, envelope = _attest(repo, 10, inventory, capsys)
    assert code == 0
    return repo, inventory, envelope


def test_a_yaml_select_line_records_the_canonical_digest_and_its_rule(tmp_path, capsys):
    repo, _inventory, _envelope = _yaml_attested(tmp_path, capsys)

    (line,) = [line for line in _lines(repo, 10) if line["path"] == _CI]

    assert line == {
        "path": _CI,
        "role": "hygiene",
        "attest": "yaml",
        "select": "jobs.signoff",
        "sha256": content_digest(_WORKFLOW.encode(), "jobs.signoff", "<where>").split(
            ":"
        )[1],
    }


def _add_job(text: str) -> str:
    return text.replace("  lint:", "  newlint:\n    steps: [{run: x}]\n  lint:")


def _continue_on_error(text: str) -> str:
    return text.replace("  signoff:", "  signoff:\n    continue-on-error: true")


@pytest.mark.parametrize(
    ("edit", "status", "verdict"),
    [
        (None, "match", ("met", None)),
        (lambda text: "# a comment\n" + text, "match", ("met", None)),
        (_add_job, "match", ("met", None)),
        (lambda text: _WORKFLOW_RESPelled, "match", ("met", None)),
        (_continue_on_error, "drifted", ("unmet", "stale_evidence")),
    ],
    ids=["untouched", "comment", "unrelated-job", "respelled", "semantic"],
)
def test_check_and_grader_agree_for_a_yaml_select_entry(
    tmp_path, capsys, edit, status, verdict
):
    repo, inventory, envelope = _yaml_attested(tmp_path, capsys)
    if edit is not None:
        _edit_workflow(repo, edit)

    code, result = _check(10, inventory, envelope, capsys)

    assert result["status"] == status
    assert code == (0 if status == "match" else 3)
    assert _verdict(_graded(repo, envelope, 10)) == verdict
    if status == "drifted":
        assert [entry["field"] for entry in result["drift"]] == [
            f"records.{_CI}.sha256"
        ]


# --- the point of the format: plain git merges disjoint PRs ----------------- #


def _git_repo(tmp_path, monkeypatch) -> tuple:
    repo = _attest_repo(tmp_path)
    init_repo(repo, monkeypatch)
    sources = ["design/a.sch", "design/b.sch", "design/c.sch"]
    for name in sources:
        (repo / name).write_text(f"v {{{name}}}\n")
    inventory = _write_inventory(
        repo, 1, _inventory(1, sources=sources, derived=_item1_inventory()["derived"])
    )
    assert _attest(repo, 1, inventory)[0] == 0
    _commit(repo, "base")
    return repo, inventory


def _renew(repo, inventory: str, branch: str, name: str) -> None:
    """One PR: edit a covered file, re-attest (renewing its line), commit."""
    assert _git(repo, "checkout", "-q", "-b", branch, "main").returncode == 0
    (repo / name).write_text(f"edited on {branch}\n")
    assert _attest(repo, 1, inventory)[0] == 0
    _commit(repo, branch)


def _digest(path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_prs_touching_disjoint_files_merge_with_plain_git(
    tmp_path, capsys, monkeypatch
):
    repo, inventory = _git_repo(tmp_path, monkeypatch)
    _renew(repo, inventory, "pr-a", "design/a.sch")
    _renew(repo, inventory, "pr-c", "design/c.sch")
    envelope = repo / "evidence" / "item1.json"
    # A renewed line moves no byte of the envelope: only that file's own line.
    assert _git(repo, "diff", "--name-only", "main", "pr-a").stdout.split() == [
        RECORDS.format(item=1),
        "design/a.sch",
    ]

    assert _git(repo, "checkout", "-q", "pr-a").returncode == 0
    merged = _git(repo, "merge", "--no-edit", "pr-c")

    assert merged.returncode == 0, merged.stdout + merged.stderr
    merged_lines = {line["path"]: line["sha256"] for line in _lines(repo, 1)}
    assert [merged_lines[name] for name in ("design/a.sch", "design/c.sch")] == [
        _digest(repo / name) for name in ("design/a.sch", "design/c.sch")
    ]
    capsys.readouterr()  # the branches' generate-mode text, before the JSON below
    code, result = _check(1, inventory, envelope, capsys)

    assert (code, result["status"], result["fresh_status"]) == (0, "match", "pass")
    assert _verdict(_graded(repo, envelope, 1)) == ("met", None)


def test_two_prs_renewing_the_same_file_still_conflict(tmp_path, monkeypatch):
    repo, inventory = _git_repo(tmp_path, monkeypatch)
    _renew(repo, inventory, "pr-a1", "design/a.sch")
    _renew(repo, inventory, "pr-a2", "design/a.sch")

    assert _git(repo, "checkout", "-q", "pr-a1").returncode == 0

    assert _git(repo, "merge", "--no-edit", "pr-a2").returncode != 0


# --- a pinned Git source is verified from its object database ---------------- #


@pytest.mark.parametrize("mutation", ["missing_database", "narrowed_coverage"])
def test_a_pinned_git_source_line_is_required_and_verified(
    tmp_path, capsys, mutation, monkeypatch
):
    """The grading basis is the git index (issue #5857), so the committed
    artifacts are committed here before grading, as a real repo has them."""
    repo = _attest_repo(tmp_path)
    init_repo(repo, monkeypatch)
    (repo / "vendor").write_text("library\n")
    _commit(repo, "base")
    source = {
        "repo": ".",
        "commit": _git(repo, "rev-parse", "HEAD").stdout.strip(),
        "path": "vendor",
        "sha256": _digest(repo / "vendor"),
    }
    inventory = _write_inventory(repo, 1, schema_version=2, sources=[source])
    code, envelope = _attest(repo, 1, inventory, capsys)
    assert code == 0
    _commit(repo, "evidence")

    graded = _graded(repo, envelope, 1)

    assert _verdict(graded) == ("met", None)
    assert {m["status"] for m in graded["citation"]["artifact_binding"]["members"]} == {
        "verified"
    }

    (git_member,) = (
        row["path"] for row in _lines(repo, 1) if isinstance(row["path"], dict)
    )
    if mutation == "missing_database":
        (repo / ".git").rename(repo / "objects-elsewhere")
    else:
        _drop_record(repo, envelope, git_member)
    row = _graded(repo, envelope, 1)
    assert _verdict(row) == ("unmet", "unverifiable_provenance")
    if mutation == "narrowed_coverage":
        [gap] = row["detail"]["artifact_binding"]["members"]
        assert (gap["path"], gap["reason"]) == (git_member, "records_incomplete")


def test_an_uncommitted_records_file_cannot_be_verified(tmp_path, capsys, monkeypatch):
    """Issue #5857: the index, not the working tree, is the grading basis --
    an uncommitted records file is as unverifiable as an uncommitted input,
    and names that cause (issue #11578)."""
    repo = _attest_repo(tmp_path)
    init_repo(repo, monkeypatch)
    inventory = _write_inventory(repo, 1, _item1_inventory())
    _commit(repo, "base")
    code, envelope = _attest(repo, 1, inventory, capsys)  # records: uncommitted
    assert code == 0

    graded = _graded(repo, envelope, 1)

    assert _verdict(graded) == ("unmet", "unverifiable_provenance")
    assert [m["reason"] for m in graded["detail"]["artifact_binding"]["members"]] == [
        "records_untracked"
    ]
    assert "git add" in graded["detail"]["hint"]


# --- the envelope states its coverage; the records file must match it ------- #


@pytest.mark.parametrize("damage", ["dropped", "added"])
def test_records_that_do_not_match_the_attested_coverage_are_refused(
    tmp_path, capsys, damage
):
    """A records file that drops an attested member, or vouches for one the
    attestation never covered, is unverifiable -- never ``met``."""
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, 1, _item1_inventory())
    code, envelope = _attest(repo, 1, inventory, capsys)
    assert code == 0
    records = _records_path(repo, 1)
    lines = records.read_text().splitlines(keepends=True)
    if damage == "dropped":
        records.write_text("".join(line for line in lines if "ota.sch" not in line))
        name = "design/ota.sch"
    else:
        stray = {"path": "zz/extra.txt", "role": "source", "sha256": "0" * 64}
        records.write_text(records.read_text() + _line_text(stray))
        name = "zz/extra.txt"

    graded = _graded(repo, envelope, 1)

    assert _verdict(graded) == ("unmet", "unverifiable_provenance")
    assert graded["detail"]["artifact_binding"]["members"] == [
        {
            "path": name,
            "content_hash": None,
            "status": "unverifiable",
            "reason": "records_incomplete",
        }
    ]
