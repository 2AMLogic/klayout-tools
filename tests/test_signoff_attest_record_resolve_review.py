"""``--resolve`` review regressions (issue #5946): a surviving judgment must
be the one the resolution produces, a parent's envelope must be this audit's,
another audit's conflicts do not block this one, and git's ``diff3`` style
does not lose a records file's ownership. The fixtures are in
``test_signoff_attest_record_resolve.py``."""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from helpers.signoff_record_git import git as _git
from helpers.signoff_record_git import init_repo, merge_conflicting, stage
from klayout_tools import signoff_attest_resolve_merge as merge
from klayout_tools import signoff_records_guard as guard
from klayout_tools.cli import main
from test_signoff import _OK, _attest_repo, _inventory
from test_signoff_attest_record_format import _attest, _check
from test_signoff_attest_record_resolve import (
    _GLOB,
    _LITERAL,
    _adds,
    _artifacts,
    _bytes,
    _commit,
    _envelope,
    _merged,
    _resolve,
    _same_member,
    _settled_inventory,
    _write,
)
from test_signoff_attest_record_resolve_parents import _argv

_RIGHT = "command:audit:name=right"

# --- a surviving judgment is the one the resolution produces ------------------ #


def test_a_command_the_resolution_rewrote_is_not_credited_to_its_branch(
    tmp_path, capsys, monkeypatch
):
    repo, inventory, _ = _merged(
        tmp_path, monkeypatch, _LITERAL, _adds("left"), _adds("right")
    )
    _settled_inventory(repo, "left", "right")
    path = repo / "attest" / "item10.json"
    document = json.loads(path.read_text())
    document["checks"][-1]["argv"] = [*_OK, "replaced"]
    path.write_text(json.dumps(document, indent=2))
    stage(repo, "attest/item10.json")
    before = _bytes(repo)

    code, out, err = _resolve(repo, inventory, capsys)

    assert (code, out) == (1, "")
    [entry] = err["error"]["resolve"]["judgments"]["altered"]
    assert entry["id"] == _RIGHT
    assert entry["attested"]["argv"] == _OK
    assert entry["resolved"]["argv"] == [*_OK, "replaced"]
    assert (
        f"'{_RIGHT}' (attested on theirs, differs in argv)" in (err["error"]["message"])
    )
    assert _bytes(repo) == before


def test_how_an_outcome_was_obtained_is_not_a_changed_judgment():
    attested = {"argv": _OK, "exit_status": 0}
    rerun = {**attested, "ledger_sourced": True, "carried": {"run": 1}}

    assert merge._differing(attested, rerun) == []
    assert merge._differing(attested, {**rerun, "cwd": "x"}) == ["cwd"]


# --- a parent's envelope is this audit's -------------------------------------- #


def test_a_parent_envelope_of_another_audit_is_refused(tmp_path, capsys, monkeypatch):
    """The right branch publishes a second audit at this audit's envelope
    path: its judgments are not contributions to this one."""

    def takeover(repo: Path) -> None:
        other = repo / "attest" / "other.json"
        other.write_text(
            json.dumps(
                _inventory(10, hygiene=["LICENSE"], checks=[{"name": "o", "argv": _OK}])
            )
        )
        _git(repo, "add", "-A")
        code = main(
            [
                "signoff",
                "--attest",
                "10",
                "--inventory",
                str(other),
                "--records",
                str(repo / "attest" / "other.records"),
                "-o",
                str(repo / "evidence" / "item10.json"),
            ]
        )
        assert code == 0
        _commit(repo, "other audit at the same envelope")

    # ``_merge`` re-attests item10 after each edit, so publish afterwards.
    repo, inventory, _ = _merged(
        tmp_path, monkeypatch, _LITERAL, _adds("left"), _adds("right")
    )
    assert _git(repo, "merge", "--abort").returncode == 0
    assert _git(repo, "checkout", "-q", "right").returncode == 0
    takeover(repo)
    assert _git(repo, "checkout", "-q", "left").returncode == 0
    merge_conflicting(repo, "right")
    _settled_inventory(repo, "left", "right")
    stage(repo, "attest/item10.json")
    before = _bytes(repo)

    code, out, err = _resolve(repo, inventory, capsys)

    assert (code, out) == (1, "")
    assert (
        "records the audit of 'attest/other.json' with records "
        "'attest/other.records', not of 'attest/item10.json'"
    ) in err["error"]["message"]
    assert _bytes(repo) == before


# --- another audit's conflicts ------------------------------------------------ #


@pytest.mark.parametrize("compressed", [False, True])
def test_a_staged_envelope_created_during_the_merge_stays_with_its_audit(
    tmp_path, capsys, monkeypatch, compressed
):
    repo, inventory, _ = _same_member(tmp_path, monkeypatch)
    records, _ = _artifacts(repo)
    blue = repo / "evidence/blue.json"
    blue_inventory = repo / "attest/blue.json"
    blue_inventory.write_text(json.dumps(_inventory(10, hygiene=["LICENSE"])))
    assert main(_colour(repo, "blue")) == 0
    if compressed:
        blue.write_bytes(gzip.compress(blue.read_bytes()))
    stage(repo, "attest/blue.json", "attest/blue.records", "evidence/blue.json")
    capsys.readouterr()
    assert _check(10, str(blue_inventory), blue, capsys)[0] == 0
    before = records.read_bytes(), blue.read_bytes()

    code = main(
        [*_argv(repo, inventory, records, blue), "--accept-member", "covered/a.md"]
    )

    assert code == 1
    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "conflicting audit ownership" in message
    assert "attest/blue.json" in message and "attest/blue.records" in message
    assert (records.read_bytes(), blue.read_bytes()) == before
    assert _check(10, str(blue_inventory), blue, capsys)[0] == 0


def test_a_duplicate_parent_judgment_refuses_before_mapping_ids(
    tmp_path, capsys, monkeypatch
):
    repo, inventory, _ = _same_member(tmp_path, monkeypatch)
    assert _git(repo, "merge", "--abort").returncode == 0
    _, envelope = _artifacts(repo)
    doc = _envelope(repo)
    checks = doc["attestation"]["checks"]
    [ci] = checks
    checks.insert(0, {**ci, "argv": ["git", "--version"]})
    envelope.write_text(json.dumps(doc))
    _commit(repo, "duplicate the judgment")
    capsys.readouterr()
    assert _check(10, inventory, envelope, capsys)[0] == 3
    merge_conflicting(repo, "right")
    before = _bytes(repo)

    code, _, err = _resolve(repo, inventory, capsys, "covered/a.md")

    assert code == 1
    assert "duplicate" in err["error"]["message"]
    assert ci["id"] in err["error"]["message"]
    assert err["error"]["resolve"]["judgments"]["duplicates"] == [ci["id"]]
    assert _bytes(repo) == before


def _colour(repo: Path, colour: str) -> list[str]:
    return [
        "signoff",
        "--attest",
        "10",
        "--inventory",
        str(repo / "attest" / f"{colour}.json"),
        "--records",
        str(repo / "attest" / f"{colour}.records"),
        "-o",
        str(repo / "evidence" / f"{colour}.json"),
        "--format",
        "json",
    ]


def test_two_independent_audits_do_not_block_each_other(tmp_path, capsys, monkeypatch):
    repo = _attest_repo(tmp_path)
    init_repo(repo, monkeypatch)
    colours = ("red", "blue")
    for colour in colours:
        _write(repo, f"{colour}/a.md", "top\n1\n2\n3\nbottom\n")
        (repo / "attest" / f"{colour}.json").write_text(
            json.dumps(
                _inventory(
                    10,
                    schema_version=2,
                    hygiene=[{"glob": f"{colour}/*.md"}],
                    checks=[{"name": "ci", "argv": _OK}],
                )
            )
        )
    _commit(repo, "sources")
    for colour in colours:
        assert main(_colour(repo, colour)) == 0
    _commit(repo, "attestations")
    for side, text in (
        ("left", "left\n1\n2\n3\nbottom\n"),
        ("right", "top\n1\n2\n3\nright\n"),
    ):
        assert _git(repo, "checkout", "-q", "-b", side, "main").returncode == 0
        for colour in colours:
            _write(repo, f"{colour}/a.md", text)
            assert main(_colour(repo, colour)) == 0
        _commit(repo, side)
    assert _git(repo, "checkout", "-q", "left").returncode == 0
    assert set(merge_conflicting(repo, "right")) == {
        "attest/red.records",
        "attest/blue.records",
    }

    for colour in colours:  # Either could go first: red does, blue unmerged.
        argv = [*_colour(repo, colour), "--resolve"]
        argv += ["--accept-member", f"{colour}/a.md"]
        capsys.readouterr()
        assert main(argv) == 0, capsys.readouterr().err
        stage(repo, f"attest/{colour}.records")


@pytest.mark.parametrize(
    "inventory,named",
    [
        ({"hygiene": ["./x/a.md"]}, "x/a.md"),
        ({"hygiene": [{"glob": "x//*.md"}]}, "x/a.md"),
        ({"hygiene": [{"path": "x/a.md", "attest": "presence"}]}, "x/a.md"),
        ({"checks": [{"argv": ["sh", "a.sh"], "cwd": "x"}]}, "x/a.sh"),
        ({"checks": [{"argv": ["run", "--config=x/c.toml"]}]}, "x/c.toml"),
        ({"envelope_checks": {"x/e.json": {"argv": ["run"]}}}, "x/e.json"),
    ],
)
def test_the_inputs_an_inventory_names_hold_up_resolution(inventory, named):
    from klayout_tools.signoff_attest_resolve import _named_by

    assert _named_by(inventory, [named, "attest/other.records"], ".") == [named]


# --- merge.conflictStyle=diff3 ------------------------------------------------ #


@pytest.mark.parametrize("style", ["merge", "diff3", "zdiff3"])
def test_first_pairs_added_on_both_branches_resolve_in_any_conflict_style(
    tmp_path, capsys, monkeypatch, style
):
    repo = _attest_repo(tmp_path)
    init_repo(repo, monkeypatch)
    _write(repo, "covered/a.md", "a\n")
    inventory = str(repo / "attest" / "item10.json")
    Path(inventory).write_text(
        json.dumps(
            _inventory(
                10,
                schema_version=2,
                hygiene=_GLOB,
                checks=[{"name": "ci-run", "argv": _OK}],
            )
        )
    )
    _commit(repo, "sources, no evidence pair yet")
    for side in ("left", "right"):
        assert _git(repo, "checkout", "-q", "-b", side, "main").returncode == 0
        _write(repo, f"covered/{side}.md", f"{side}\n")
        _commit(repo, f"{side} member")
        assert _attest(repo, 10, inventory)[0] == 0
        _commit(repo, side)
    assert _git(repo, "checkout", "-q", "left").returncode == 0
    assert _git(repo, "config", "merge.conflictStyle", style).returncode == 0
    assert len(merge_conflicting(repo, "right")) == 2
    records, envelope = _artifacts(repo)
    assert records.read_text().startswith("<<<<<<<") == (style == "diff3")

    code, _, err = _resolve(repo, inventory, capsys)

    assert code == 0, err
    assert _envelope(repo)["attestation"]["covered"] == [
        "covered/a.md",
        "covered/left.md",
        "covered/right.md",
    ]
    assert _check(10, inventory, envelope, capsys)[:1] == (0,)


@pytest.mark.parametrize(
    "text",
    [
        "<<<<<<< HEAD\nnotes\n=======\n>>>>>>> right\n",
        '<<<<<<< HEAD\n{"inventory": "attest/other.json"}\n>>>>>>> right\n',
        '<<<<<<< HEAD\n{"inventory": "i.json"}\nnotes\n>>>>>>> right\n',
        "<<<<<<< HEAD\n=======\n>>>>>>> right\n",
        "notes\n",
    ],
)
def test_a_conflicted_destination_that_is_not_this_audits_is_kept(tmp_path, text):
    """Unmerged in the index is not enough: the working file may have been
    overwritten since the merge."""
    records = tmp_path / "r"
    records.write_text(text)

    problem = guard.ownership_problem(str(records), "i.json", conflicted=True)

    assert problem is not None and "not a records file" in problem
