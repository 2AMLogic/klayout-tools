"""``klt signoff --attest --records --resolve``: a conflicted pair, regenerated
and reconciled (issue #5946).

Every fixture is two genuinely diverging commits merged with real git into an
unmerged index. The pair is re-derived -- never copied from a parent -- and
held against both branches: a member both changed is refused until accepted,
a judgment dropped or judged differently is refused, and every refusal
leaves both artifacts as they were."""

from __future__ import annotations

import hashlib
import json
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from helpers.signoff_record_git import commit_all as _commit
from helpers.signoff_record_git import git as _git
from helpers.signoff_record_git import init_repo, merge_conflicting, stage
from klayout_tools import signoff_records as rec
from klayout_tools.cli import main
from test_signoff import _OK, _attest_repo, _inventory, _write_inventory
from test_signoff_attest_record_format import (
    RECORDS,
    _attest,
    _check,
    _lines,
    _records_path,
)
from test_signoff_attest_record_grading import _graded, _verdict

_Edit = Callable[[Path], None]
_LITERAL = ["covered/a.md", "covered/b.md", "covered/c.md"]
_CI = "command:audit:name=ci-run"
_GLOB = [{"glob": "covered/*.md"}]


def _write(repo: Path, path: str, text: str) -> None:
    (repo / path).parent.mkdir(parents=True, exist_ok=True)
    (repo / path).write_text(text)


def _both(*edits: _Edit) -> _Edit:
    def apply(repo: Path) -> None:
        for edit in edits:
            edit(repo)

    return apply


def _settled(side: str) -> _Edit:
    """Edit one end of ``covered/a.md``; two branches editing opposite ends
    merge cleanly, into bytes neither attested."""
    lines = ["top", "1", "2", "3", "bottom"]
    lines[0 if side == "left" else -1] = f"{side} {lines[0 if side == 'left' else -1]}"
    text = "\n".join(lines) + "\n"
    return lambda repo: _write(repo, "covered/a.md", text)


def _reworded(word: str) -> _Edit:
    """Change the ``ci-run`` declaration on a branch."""

    def edit(repo: Path) -> None:
        path = repo / "attest" / "item10.json"
        document = json.loads(path.read_text())
        document["checks"][0]["argv"] = [sys.executable, "-c", f"print('{word}')"]
        path.write_text(json.dumps(document, indent=2))

    return edit


def _adds(*names: str) -> _Edit:
    """Add one audit command per name to the inventory beside ``ci-run``."""

    def edit(repo: Path) -> None:
        path = repo / "attest" / "item10.json"
        document = json.loads(path.read_text())
        document["checks"] += [{"name": name, "argv": _OK} for name in names]
        path.write_text(json.dumps(document, indent=2))

    return edit


def _settled_inventory(
    repo: Path, *names: str, ci_argv: list[str] | None = None
) -> None:
    """Resolve the conflicted inventory: the covered set HEAD declares, with
    ``ci-run`` plus one audit per name."""
    head = json.loads(_git(repo, "show", "HEAD:attest/item10.json").stdout)
    checks = [{"name": "ci-run", "argv": ci_argv or _OK}]
    checks += [{"name": name, "argv": _OK} for name in names]
    _write_inventory(
        repo,
        10,
        _inventory(10, schema_version=2, hygiene=head["hygiene"], checks=checks),
    )


def _merge(
    tmp_path, monkeypatch, hygiene: list, left: _Edit, right: _Edit
) -> tuple[Path, str]:
    """An item-10 audit over ``hygiene``, attested in record format and
    committed on ``main``; ``left`` then ``right`` each edit the tree,
    re-attest and commit; ``HEAD`` is ``left`` mid-merge with ``right``."""
    repo = _attest_repo(tmp_path)
    init_repo(repo, monkeypatch)
    for name in ("a", "b", "c"):
        _write(
            repo,
            f"covered/{name}.md",
            "top\n1\n2\n3\nbottom\n" if name == "a" else f"{name}\n",
        )
    inventory = _write_inventory(
        repo,
        10,
        _inventory(
            10,
            schema_version=2,
            hygiene=hygiene,
            checks=[{"name": "ci-run", "argv": _OK}],
        ),
    )
    _commit(repo, "sources")
    assert _attest(repo, 10, inventory)[0] == 0
    _commit(repo, "attestation")
    for name, edit in (("left", left), ("right", right)):
        assert _git(repo, "checkout", "-q", "-b", name, "main").returncode == 0
        edit(repo)
        _commit(repo, f"{name} edit")  # glob membership reads the index
        assert _attest(repo, 10, inventory)[0] == 0
        _commit(repo, name)
    assert _git(repo, "checkout", "-q", "left").returncode == 0
    return repo, inventory


def _merged(tmp_path, monkeypatch, hygiene: list, left: _Edit, right: _Edit):
    repo, inventory = _merge(tmp_path, monkeypatch, hygiene, left, right)
    return repo, inventory, merge_conflicting(repo, "right")


def _same_member(
    tmp_path, monkeypatch, left: _Edit | None = None, right: _Edit | None = None
):
    """Both branches changed opposite ends of ``covered/a.md`` -- git merges
    the source cleanly, so the merged file matches neither attested pin --
    and left also renewed ``b.md``, right ``c.md``."""
    return _merged(
        tmp_path,
        monkeypatch,
        _LITERAL,
        _both(
            _settled("left"),
            lambda repo: _write(repo, "covered/b.md", "left b\n"),
            left or (lambda repo: None),
        ),
        _both(
            _settled("right"),
            lambda repo: _write(repo, "covered/c.md", "right c\n"),
            right or (lambda repo: None),
        ),
    )


def _artifacts(repo: Path) -> tuple[Path, Path]:
    return _records_path(repo, 10), repo / "evidence" / "item10.json"


def _bytes(repo: Path) -> tuple[bytes, bytes]:
    records, envelope = _artifacts(repo)
    return records.read_bytes(), envelope.read_bytes()


def _pins_at(repo: Path, rev: str, path: str) -> str:
    text = _git(repo, "show", f"{rev}:{RECORDS.format(item=10)}").stdout
    [line] = [line for line in rec.parse_records(text) or [] if line["path"] == path]
    return line["sha256"]


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _envelope(repo: Path) -> dict:
    return json.loads(_artifacts(repo)[1].read_text())


def _resolve(repo: Path, inventory: str, capsys, *accept: str, fmt: str = "json"):
    """``--resolve`` on the repo: the exit code, and stdout / stderr parsed
    as JSON when they hold it (the error envelope goes to stderr)."""
    records, envelope = _artifacts(repo)
    argv = [
        "signoff",
        "--attest",
        "10",
        "--inventory",
        inventory,
        "--records",
        str(records),
        "-o",
        str(envelope),
        "--resolve",
        "--format",
        fmt,
    ]
    for path in accept:
        argv += ["--accept-member", path]
    capsys.readouterr()  # the fixture's own generate-mode renders
    code = main(argv)
    captured = capsys.readouterr()
    if fmt != "json":
        return code, captured.out, captured.err

    def parsed(stream: str):
        try:
            return json.loads(stream)
        except ValueError:
            return stream

    return code, parsed(captured.out), parsed(captured.err)


def _stage_pair_and_grade(repo: Path, envelope: Path) -> tuple[str, object]:
    stage(repo, RECORDS.format(item=10), "evidence/item10.json")
    return _verdict(_graded(repo, envelope, 10))


# --- a member both branches changed ------------------------------------------ #


def test_a_member_both_branches_changed_is_refused_until_accepted(
    tmp_path, capsys, monkeypatch
):
    repo, inventory, unmerged = _same_member(tmp_path, monkeypatch)
    records, envelope = _artifacts(repo)
    assert unmerged == [RECORDS.format(item=10)]
    merged = _digest(repo / "covered/a.md")
    assert merged not in (
        _pins_at(repo, "left", "covered/a.md"),
        _pins_at(repo, "right", "covered/a.md"),
    )
    before = _bytes(repo)

    code, out, err = _resolve(repo, inventory, capsys)

    assert (code, out) == (1, "")
    assert err["error"]["command"] == "signoff"
    [entry] = err["error"]["resolve"]["members"]["changed_on_both_sides"]
    assert (entry["path"], entry["accepted"]) == ("covered/a.md", False)
    assert entry["ours"]["sha256"] == _pins_at(repo, "left", "covered/a.md")
    assert entry["theirs"]["sha256"] == _pins_at(repo, "right", "covered/a.md")
    assert "both branches changed the pin of 'covered/a.md'" in err["error"]["message"]
    assert "--accept-member covered/a.md" in err["error"]["message"]
    assert _bytes(repo) == before

    code, out, err = _resolve(repo, inventory, capsys, fmt="text")
    assert (code, out) == (1, "")
    assert "both branches changed the pin of 'covered/a.md'" in err
    assert _bytes(repo) == before

    code, out, err = _resolve(repo, inventory, capsys, "covered/a.md")

    assert code == 0, err
    pins = {line["path"]: line["sha256"] for line in _lines(repo, 10)}
    assert pins["covered/a.md"] == merged
    assert (
        pins["covered/b.md"]
        == _pins_at(repo, "left", "covered/b.md")
        == _digest(repo / "covered/b.md")
    )
    assert (
        pins["covered/c.md"]
        == _pins_at(repo, "right", "covered/c.md")
        == _digest(repo / "covered/c.md")
    )
    block = out["resolve"]
    assert block["merge"] == {
        "ours": _git(repo, "rev-parse", "left").stdout.strip(),
        "theirs": _git(repo, "rev-parse", "right").stdout.strip(),
        "base": _git(repo, "rev-parse", "main").stdout.strip(),
    }
    assert block["members"]["changed_on_both_sides"] == [{**entry, "accepted": True}]
    assert block["members"]["changed_on_one_side"] == [
        {"path": "covered/b.md", "side": "ours", "change": "renewed"},
        {"path": "covered/c.md", "side": "theirs", "change": "renewed"},
    ]
    assert block["members"]["same_on_both"] == 0
    assert block["judgments"]["shared"] == [_CI]
    assert "resolve" not in _envelope(repo)
    assert "resolve" not in records.read_text()
    assert _check(10, inventory, envelope, capsys)[:1] == (0,)

    assert _stage_pair_and_grade(repo, envelope) == ("met", None)


def test_the_text_render_names_what_was_reconciled(tmp_path, capsys, monkeypatch):
    repo, inventory, _ = _same_member(tmp_path, monkeypatch)

    code, out, err = _resolve(repo, inventory, capsys, "covered/a.md", fmt="text")

    assert code == 0, err
    lines = out.splitlines()
    assert (
        f"resolve: merging {_git(repo, 'rev-parse', 'right').stdout.strip()[:7]} "
        f"into {_git(repo, 'rev-parse', 'left').stdout.strip()[:7]} "
        f"(base {_git(repo, 'rev-parse', 'main').stdout.strip()[:7]})"
    ) in lines
    assert (
        "  member changed on both sides, merged bytes accepted: covered/a.md" in lines
    )
    assert "  member renewed on ours: covered/b.md" in lines
    assert "  member renewed on theirs: covered/c.md" in lines
    assert (
        "  judgments: 1 shared, 0 from ours, 0 from theirs, 0 new in the resolution"
        in lines
    )
    assert (
        lines[-1]
        == "  stage the records file and the envelope to record the resolution"
    )


def test_an_acceptance_naming_an_unchanged_member_is_refused(
    tmp_path, capsys, monkeypatch
):
    repo, inventory, _ = _same_member(tmp_path, monkeypatch)
    before = _bytes(repo)

    code, _, err = _resolve(repo, inventory, capsys, "covered/b.md")

    assert code == 1
    assert (
        "--accept-member 'covered/b.md': neither branch changed that member"
        in err["error"]["message"]
    )
    assert "(changed on both sides: covered/a.md)" in err["error"]["message"]
    assert _bytes(repo) == before


def test_a_literal_member_still_required_but_missing_refuses(
    tmp_path, capsys, monkeypatch
):
    repo, inventory, _ = _same_member(tmp_path, monkeypatch)
    before = _bytes(repo)
    (repo / "covered/c.md").unlink()

    code, out, _ = _resolve(repo, inventory, capsys, "covered/a.md")

    assert code == 3
    assert out["status"] == "fail"
    [failed] = [check for check in out["attestation"]["checks"] if not check["passed"]]
    assert (failed["check"], failed["path"]) == ("present", "covered/c.md")
    assert _bytes(repo) == before


# --- membership conflicts in both artifacts ---------------------------------- #


def test_glob_additions_on_both_branches_resolve_in_both_artifacts(
    tmp_path, capsys, monkeypatch
):
    repo, inventory, unmerged = _merged(
        tmp_path,
        monkeypatch,
        _GLOB,
        lambda repo: _write(repo, "covered/0-left.md", "left\n"),
        lambda repo: _write(repo, "covered/0-right.md", "right\n"),
    )
    records, envelope = _artifacts(repo)
    assert set(unmerged) == {RECORDS.format(item=10), "evidence/item10.json"}

    code, out, err = _resolve(repo, inventory, capsys)

    assert code == 0, err
    changes = {
        e["path"]: (e["side"], e["change"])
        for e in out["resolve"]["members"]["changed_on_one_side"]
    }
    assert changes == {
        "covered/0-left.md": ("ours", "added"),
        "covered/0-right.md": ("theirs", "added"),
    }
    covered = set(_envelope(repo)["attestation"]["covered"])
    assert covered == {line["path"] for line in _lines(repo, 10)}
    assert covered >= {"covered/0-left.md", "covered/0-right.md", "covered/a.md"}
    assert _check(10, inventory, envelope, capsys)[:1] == (0,)

    assert _stage_pair_and_grade(repo, envelope) == ("met", None)


@pytest.mark.parametrize("change", ["delete", "rename"])
def test_a_member_one_branch_removed_disappears(tmp_path, capsys, monkeypatch, change):
    def removed(repo: Path) -> None:
        if change == "delete":
            (repo / "covered/b.md").unlink()
        else:
            assert _git(repo, "mv", "covered/b.md", "covered/b2.md").returncode == 0

    repo, inventory, unmerged = _merged(
        tmp_path,
        monkeypatch,
        _GLOB,
        _both(removed, _adds("left")),
        _both(lambda repo: _write(repo, "covered/c.md", "right c\n"), _adds("right")),
    )
    assert set(unmerged) >= {"attest/item10.json", "evidence/item10.json"}
    _settled_inventory(repo, "left", "right")
    stage(repo, "attest/item10.json")
    records, envelope = _artifacts(repo)

    code, out, err = _resolve(repo, inventory, capsys)

    assert code == 0, [c for c in out["attestation"]["checks"] if not c["passed"]]
    paths = {line["path"] for line in _lines(repo, 10)}
    assert "covered/b.md" not in paths
    assert ("covered/b2.md" in paths) == (change == "rename")
    changes = {
        (e["path"], e["side"], e["change"])
        for e in out["resolve"]["members"]["changed_on_one_side"]
    }
    assert ("covered/b.md", "ours", "removed") in changes
    assert (("covered/b2.md", "ours", "added") in changes) == (change == "rename")
    assert ("covered/c.md", "theirs", "renewed") in changes
    covered = set(_envelope(repo)["attestation"]["covered"])
    assert covered == paths
    assert [check["id"] for check in _envelope(repo)["attestation"]["checks"]] == [
        _CI,
        "command:audit:name=left",
        "command:audit:name=right",
    ]
    assert _check(10, inventory, envelope, capsys)[:1] == (0,)

    assert _stage_pair_and_grade(repo, envelope) == ("met", None)


# --- unresolved inputs -------------------------------------------------------- #


def test_an_unresolved_inventory_is_refused_before_any_check(
    tmp_path, capsys, monkeypatch
):
    repo, inventory, unmerged = _merged(
        tmp_path, monkeypatch, _LITERAL, _adds("left"), _adds("right")
    )
    assert {"evidence/item10.json", "attest/item10.json"} <= set(unmerged)
    before = _bytes(repo)
    conflicted = (repo / "attest" / "item10.json").read_bytes()
    assert b"<<<<<<<" in conflicted

    code, out, err = _resolve(repo, inventory, capsys)

    assert (code, out) == (1, "")
    assert "still unmerged: 'attest/item10.json'" in err["error"]["message"]
    assert "resolve" not in err["error"]
    assert _bytes(repo) == before
    assert (repo / "attest" / "item10.json").read_bytes() == conflicted


def test_an_unmerged_covered_file_is_refused_under_evidence_conflicts(
    tmp_path, capsys, monkeypatch
):
    """Evidence conflicts must not cause an otherwise unmerged input to be
    re-attested: the same line of ``a.md`` changed on both sides, so the
    source itself is unmerged beside the records file."""
    repo, inventory, unmerged = _merged(
        tmp_path,
        monkeypatch,
        _LITERAL,
        lambda repo: _write(repo, "covered/a.md", "left\n"),
        lambda repo: _write(repo, "covered/a.md", "right\n"),
    )
    assert set(unmerged) == {RECORDS.format(item=10), "covered/a.md"}
    before = _bytes(repo)

    code, _, err = _resolve(repo, inventory, capsys, "covered/a.md")

    assert code == 1
    assert "still unmerged: 'covered/a.md'" in err["error"]["message"]
    assert _bytes(repo) == before
