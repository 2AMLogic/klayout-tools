"""``--resolve`` and the judgment envelope, outside a merge, and its flags
(issue #5946). The fixtures and the member reconciliation are in
``test_signoff_attest_record_resolve.py``."""

from __future__ import annotations

import gzip
import json
import sys

import pytest

from helpers.signoff_record_git import git as _git
from helpers.signoff_record_git import init_repo, stage
from klayout_tools import signoff_attest_resolve_merge as merge
from klayout_tools.cli import main
from test_signoff import _attest_repo, _write_inventory
from test_signoff_attest_migrate import (
    MIGRATE,
    _cite,
    _classic,
    _manifest_file,
    _tree,
)
from test_signoff_attest_record_format import RECORDS, _attest, _check
from test_signoff_attest_record_resolve import (
    _CI,
    _LITERAL,
    _adds,
    _artifacts,
    _bytes,
    _envelope,
    _merged,
    _resolve,
    _reworded,
    _same_member,
    _settled_inventory,
)

# --- judgments ---------------------------------------------------------------- #


def test_judgments_contributed_on_both_branches_are_kept_in_id_order(
    tmp_path, capsys, monkeypatch
):
    repo, inventory, unmerged = _merged(
        tmp_path, monkeypatch, _LITERAL, _adds("left"), _adds("right")
    )
    assert set(unmerged) >= {"evidence/item10.json", "attest/item10.json"}
    records, envelope = _artifacts(repo)
    _settled_inventory(repo, "left", "right")
    stage(repo, "attest/item10.json")

    code, out, err = _resolve(repo, inventory, capsys)

    assert code == 0, err
    assert [check["id"] for check in _envelope(repo)["attestation"]["checks"]] == [
        _CI,
        "command:audit:name=left",
        "command:audit:name=right",
    ]
    assert out["resolve"]["judgments"] == {
        "shared": [_CI],
        "from_ours": ["command:audit:name=left"],
        "from_theirs": ["command:audit:name=right"],
        "removed": [],
        "new": [],
        "altered": [],
        "incompatible": [],
        "missing": [],
    }
    assert _check(10, inventory, envelope, capsys)[:1] == (0,)


def test_a_judgment_new_in_the_resolution_is_reported_not_refused(
    tmp_path, capsys, monkeypatch
):
    repo, inventory, _ = _merged(
        tmp_path, monkeypatch, _LITERAL, _adds("left"), _adds("right")
    )
    _settled_inventory(repo, "left", "right", "settled-by-hand")
    stage(repo, "attest/item10.json")

    code, out, err = _resolve(repo, inventory, capsys)

    assert code == 0, err
    assert out["resolve"]["judgments"]["new"] == ["command:audit:name=settled-by-hand"]


def test_identical_judgments_appear_once(tmp_path, capsys, monkeypatch):
    repo, inventory, _ = _same_member(
        tmp_path, monkeypatch, left=_adds("shared"), right=_adds("shared")
    )

    code, out, err = _resolve(repo, inventory, capsys, "covered/a.md")

    assert code == 0, err
    ids = [check["id"] for check in _envelope(repo)["attestation"]["checks"]]
    assert ids == [_CI, "command:audit:name=shared"]
    assert out["resolve"]["judgments"]["shared"] == ids


def test_a_judgment_dropped_by_the_resolution_is_refused(tmp_path, capsys, monkeypatch):
    repo, inventory, _ = _merged(
        tmp_path, monkeypatch, _LITERAL, _adds("left"), _adds("right")
    )
    _settled_inventory(repo, "left")
    stage(repo, "attest/item10.json")
    before = _bytes(repo)

    code, out, err = _resolve(repo, inventory, capsys)

    assert (code, out) == (1, "")
    assert err["error"]["resolve"]["judgments"]["missing"] == [
        "command:audit:name=right"
    ]
    assert (
        "dropped 'command:audit:name=right' (attested on theirs)"
        in err["error"]["message"]
    )
    assert _bytes(repo) == before


def test_a_judgment_judged_differently_on_both_sides_is_refused(
    tmp_path, capsys, monkeypatch
):
    repo, inventory, unmerged = _merged(
        tmp_path, monkeypatch, _LITERAL, _reworded("left"), _reworded("right")
    )
    assert set(unmerged) >= {"evidence/item10.json", "attest/item10.json"}
    _settled_inventory(repo, ci_argv=[sys.executable, "-c", "print('left')"])
    stage(repo, "attest/item10.json")
    before = _bytes(repo)

    code, out, err = _resolve(repo, inventory, capsys)

    assert (code, out) == (1, "")
    [entry] = err["error"]["resolve"]["judgments"]["incompatible"]
    assert entry["id"] == _CI
    assert "left" in entry["ours"]["argv"][2] and "right" in entry["theirs"]["argv"][2]
    assert (
        "both branches judged 'command:audit:name=ci-run' differently"
        in err["error"]["message"]
    )
    assert _bytes(repo) == before


@pytest.mark.parametrize("restored", ["original", "rewritten", "absent"])
def test_a_judgment_restored_after_a_branch_deleted_it(
    tmp_path, capsys, monkeypatch, restored
):
    def remove_ci(repo):
        _adds("left")(repo)
        path = repo / "attest/item10.json"
        doc = json.loads(path.read_bytes())
        del doc["checks"][0]
        path.write_text(json.dumps(doc, indent=2))

    repo, inventory, _ = _merged(
        tmp_path, monkeypatch, _LITERAL, remove_ci, _adds("right")
    )
    _settled_inventory(repo, "left", "right")
    path = repo / "attest/item10.json"
    doc = json.loads(path.read_bytes())
    if restored == "rewritten":
        doc["checks"][0]["argv"] = ["git", "--version"]
    if restored == "absent":
        del doc["checks"][0]
    path.write_text(json.dumps(doc, indent=2))
    stage(repo, "attest/item10.json")
    before = _bytes(repo)

    code, out, err = _resolve(repo, inventory, capsys)

    if restored == "rewritten":
        assert code == 1
        judgments = err["error"]["resolve"]["judgments"]
        [altered] = judgments["altered"]
        assert altered["id"] == _CI
        assert altered["resolved"]["argv"] == ["git", "--version"]
        assert _bytes(repo) == before
    else:
        assert code == 0, err
        judgments = out["resolve"]["judgments"]
        assert (_CI in judgments["from_theirs"]) == (restored == "original")
        assert _check(10, inventory, _artifacts(repo)[1], capsys)[0] == 0
    assert _CI not in judgments["new"]
    assert (_CI in judgments["removed"]) == (restored == "absent")


# --- no merge in progress, and flag misuse ----------------------------------- #


@pytest.mark.parametrize("encoding", ["canonical", "gzip", "compact"])
def test_resolve_on_a_clean_pair_is_a_byte_for_byte_no_op(
    tmp_path, capsys, monkeypatch, encoding
):
    repo = _attest_repo(tmp_path)
    init_repo(repo, monkeypatch)
    inventory = _write_inventory(repo, 10)
    assert _attest(repo, 10, inventory, capsys)[0] == 0
    records, envelope = _artifacts(repo)
    if encoding != "canonical":
        doc = json.loads(envelope.read_bytes())
        doc["provenance"]["klt_version"] = "previous-build"
        compact = json.dumps(doc).encode()
        envelope.write_bytes(gzip.compress(compact) if encoding == "gzip" else compact)
        records.write_bytes(records.read_bytes().replace(b"\n", b"\r\n"))
        stage(repo, str(records), str(envelope))
        assert _check(10, inventory, envelope, capsys)[0] == 0
    before = (*_bytes(repo), records.stat().st_mtime_ns, envelope.stat().st_mtime_ns)

    code, out, err = _resolve(repo, inventory, capsys)

    assert code == 0, err
    assert out["resolve"] == {"merge": None}
    assert (
        *_bytes(repo),
        records.stat().st_mtime_ns,
        envelope.stat().st_mtime_ns,
    ) == before

    code, out, err = _resolve(repo, inventory, capsys, fmt="text")
    assert code == 0, err
    assert "resolve: no merge in progress -- nothing to reconcile" in out.splitlines()


@pytest.mark.parametrize(
    "argv,message",
    [
        (["--resolve"], "--resolve applies to the record format"),
        (["--accept-member", "README.md"], "--accept-member requires --resolve"),
    ],
)
def test_flag_pairings_are_refused(tmp_path, capsys, argv, message):
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, 10)

    code = main(
        [
            "signoff",
            "--attest",
            "10",
            "--inventory",
            inventory,
            "-o",
            str(repo / "evidence" / "item10.json"),
            "--format",
            "json",
            *argv,
        ]
    )
    captured = capsys.readouterr()

    assert code == 1
    assert message in json.loads(captured.err)["error"]["message"]
    assert not (repo / "evidence" / "item10.json").exists()


def test_an_acceptance_without_a_merge_is_refused(tmp_path, capsys, monkeypatch):
    repo = _attest_repo(tmp_path)
    init_repo(repo, monkeypatch)
    inventory = _write_inventory(repo, 10)
    assert _attest(repo, 10, inventory, capsys)[0] == 0
    capsys.readouterr()
    before = _bytes(repo)

    code, _, err = _resolve(repo, inventory, capsys, "README.md")

    assert code == 1
    assert "no merge is in progress" in err["error"]["message"]
    assert _bytes(repo) == before


def test_the_flags_need_attest(tmp_path, capsys):
    code = main(["signoff", "--resolve", "--format", "json"])

    assert code == 1
    assert (
        "only apply to --attest"
        in json.loads(capsys.readouterr().err)["error"]["message"]
    )


@pytest.mark.parametrize(
    "argv", [["--resolve"], ["--accept-member", "README.md"]], ids=["resolve", "accept"]
)
def test_the_flags_are_refused_beside_migrate_records(tmp_path, capsys, argv):
    # ``--migrate-records`` writes, and dispatches before the ``--attest``
    # flag checks: it must refuse these itself, not convert and ignore them.
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, 10)
    classic = _classic(repo, capsys, 10, inventory)
    manifest = _manifest_file(repo, {"10": _cite(classic)})
    before = _tree(repo)

    code = main([*MIGRATE, "--manifest", manifest, "--format", "json", *argv])

    assert code == 2
    assert argv[0] in json.loads(capsys.readouterr().err)["error"]["message"]
    assert _tree(repo) == before


# --- the branches' own artifacts --------------------------------------------- #


@pytest.mark.parametrize(
    "text,fragment,carried",
    [
        ("<<<<<<< HEAD\n=======\n>>>>>>> right\n", "is not a records file", ["r"]),
        (
            '{"inventory":"attest/other.json"}\n',
            "holds the pins of the audit of 'attest/other.json'",
            ["r", "attest/other.json", "attest/item10.json"],
        ),
    ],
)
def test_a_branch_records_file_that_is_no_ones_or_someone_elses_refuses(
    text, fragment, carried
):
    block = {"merge": {}, "members": {}, "judgments": {}}

    with pytest.raises(merge.Refusal, match=fragment) as caught:
        merge._side_lines(text.encode(), "ours", "o", "r", "attest/item10.json", block)

    assert caught.value.resolve is block
    assert caught.value.carried == carried


def test_a_branch_envelope_that_is_not_record_format_refuses():
    block = {"merge": {}, "members": {}, "judgments": {}}
    classic = json.dumps({"kind": "generic", "attestation": {"checks": []}}).encode()

    with pytest.raises(merge.Refusal, match="not a record-format envelope"):
        merge._side_envelope(classic, "theirs", "t", "e.json", ("i.json", "r"), block)


def test_three_way_merges_by_key():
    base = {"k": 1, "gone": 1, "kept": 1}
    ours = {"k": 2, "kept": 1, "new-o": 1}
    theirs = {"k": 3, "kept": 1, "new-t": 1}

    merged, clashes = merge.three_way(base, ours, theirs)

    assert merged == {"kept": 1, "new-o": 1, "new-t": 1, "k": None, "gone": None}
    assert clashes == ["k"]


# --- git itself: an octopus merge, no repository, no merge base ---------------- #


def test_an_octopus_merge_is_refused(tmp_path, capsys, monkeypatch):
    repo, inventory, _ = _same_member(tmp_path, monkeypatch)
    heads = repo / ".git" / "MERGE_HEAD"
    heads.write_text(heads.read_text() + _git(repo, "rev-parse", "main").stdout)
    before = _bytes(repo)

    code, out, err = _resolve(repo, inventory, capsys)

    assert (code, out) == (1, "")
    assert "MERGE_HEAD names 2 parents (an octopus merge)" in err["error"]["message"]
    assert _bytes(repo) == before


def test_resolve_fails_closed_where_git_cannot_describe_the_tree(tmp_path, capsys):
    """A ``.git`` entry with no repository behind it: the ordinary write
    attests, but ``--resolve`` cannot ask what is unmerged, so it refuses."""
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, 10)
    assert _attest(repo, 10, inventory, capsys)[0] == 0
    records = repo / "attest" / "item10.records"
    envelope = repo / "evidence" / "item10.json"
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
        "--format",
        "json",
    ]
    assert main(argv) == 0
    capsys.readouterr()
    before = (records.read_bytes(), envelope.read_bytes())

    assert main([*argv, "--resolve"]) == 1

    assert (
        "could not locate MERGE_HEAD"
        in json.loads(capsys.readouterr().err)["error"]["message"]
    )
    assert (records.read_bytes(), envelope.read_bytes()) == before


def test_no_merge_base_and_no_blob_are_absent_not_errors(tmp_path, monkeypatch):
    from klayout_tools import signoff_attest_resolve_git as git_facts

    repo, inventory, _ = _same_member(tmp_path, monkeypatch)
    root = str(repo)
    sides = git_facts.merge_sides(root)

    assert sides is not None and sides.base == git_facts.git_text(
        root, "merge-base", "HEAD", sides.theirs
    )
    assert git_facts.blob(root, None, "anywhere") is None
    assert git_facts.blob(root, sides.base, "no/such/path") is None
    assert git_facts.unmerged_paths(root) == [RECORDS.format(item=10)]
    assert git_facts.blob(root, sides.ours, "attest") is None  # A directory.
    assert git_facts.blob(root, sides.ours, "../outside") is None


@pytest.mark.parametrize("lost", ["HEAD:{}", "HEAD:attest"], ids=["blob", "tree"])
def test_an_unreadable_git_object_refuses_rather_than_reads_as_absent(
    tmp_path, capsys, monkeypatch, lost
):
    repo, inventory, _ = _same_member(tmp_path, monkeypatch)
    rel = RECORDS.format(item=10)
    oid = _git(repo, "rev-parse", lost.format(rel)).stdout.strip()
    (repo / ".git" / "objects" / oid[:2] / oid[2:]).unlink()
    before = _bytes(repo)

    code, out, err = _resolve(repo, inventory, capsys)

    assert (code, out) == (1, "")
    assert f"could not read '{rel}'" in err["error"]["message"]
    assert _bytes(repo) == before
