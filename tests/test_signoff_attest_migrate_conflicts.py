"""``klt signoff --migrate-records`` checks the classic evidence as the
grader does and judges every planned write together (issue #5947).

Helpers come from the two sibling migration test modules."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from helpers.signoff_record_git import commit_all as _commit
from helpers.signoff_record_git import init_repo
from klayout_tools import signoff_attest_migrate as walk
from klayout_tools._provenance import sha256_file
from klayout_tools.cli import main
from test_signoff import _attest_repo, _inventory, _write_inventory
from test_signoff_attest_git_source import _git
from test_signoff_attest_legacy_binding import _legacy_item1
from test_signoff_attest_migrate import (
    MIGRATE,
    _cite,
    _classic,
    _manifest_file,
    _migrate,
    _records,
    _tree,
)
from test_signoff_attest_migrate_refusal import _write
from test_signoff_manifest_glob import _hygiene_repo


def _reasons(result: dict) -> dict[str, str]:
    return {record["item"]: record["reason"] for record in result["refused"]}


def _refused_untouched(repo: Path, manifest: str, capsys) -> dict:
    before = _tree(repo)
    code, result = _migrate(manifest, capsys)
    assert (code, result["migrated_count"]) == (3, 0)
    assert _tree(repo) == before
    return result


# --- the classic binding ---------------------------------------------------- #


def test_an_item_1_aggregate_its_members_do_not_produce_is_refused(tmp_path, capsys):
    """Migrating would turn a failing signoff into a passing one."""
    repo = _attest_repo(tmp_path)
    classic = _classic(repo, capsys, 1, _write_inventory(repo, 1))
    wrong = "sha256:" + "1" * 64
    _write(classic, lambda doc: doc["provenance"]["input"].update(content_hash=wrong))
    manifest = _manifest_file(repo, {"1": _cite(classic)})

    result = _refused_untouched(repo, manifest, capsys)

    assert _reasons(result) == {"1": "stale_evidence"}


def test_a_legacy_item_1_binding_is_refused_beside_an_eligible_item(tmp_path, capsys):
    repo = _attest_repo(tmp_path)
    _, legacy = _legacy_item1(repo)
    eligible = _classic(repo, capsys, 10, _write_inventory(repo, 10))
    before = legacy.read_bytes()
    manifest = _manifest_file(repo, {"1": _cite(legacy), "10": _cite(eligible)})

    code, result = _migrate(manifest, capsys)

    assert (code, result["migrated_count"]) == (3, 1)
    assert _reasons(result) == {"1": "unsupported"}
    assert "legacy single-path" in result["refused"][0]["detail"]
    assert legacy.read_bytes() == before


@pytest.mark.parametrize("item", [1, 10])
def test_a_binding_that_names_another_file_is_refused(tmp_path, capsys, item):
    repo = _attest_repo(tmp_path)
    classic = _classic(repo, capsys, item, _write_inventory(repo, item))

    def rebind(doc):
        block = doc["provenance"]["input"]
        if item == 1:
            block["paths"] = "everything"
        else:
            block["path"]["path"] = "LICENSE"

    _write(classic, rebind)
    manifest = _manifest_file(repo, {str(item): _cite(classic)})

    result = _refused_untouched(repo, manifest, capsys)

    assert _reasons(result) == {str(item): "malformed_evidence"}


@pytest.mark.parametrize("edited", [False, True], ids=["intact", "changed-pin"])
def test_git_and_local_item_1_sources_convert(tmp_path, capsys, edited):
    repo = _attest_repo(tmp_path)
    upstream = tmp_path / "vendor"
    upstream.mkdir()
    _git(upstream, "init", "-q")
    (upstream / "cell.sch").write_text("v {vendor}\n")
    _git(upstream, "add", ".")
    _git(upstream, "commit", "-qm", "upstream")
    source = {
        "repo": "../vendor",
        "commit": _git(upstream, "rev-parse", "HEAD"),
        "path": "cell.sch",
        "sha256": sha256_file(str(upstream / "cell.sch")),
    }
    sources = [source, "design/ota.sch"]
    inventory = _write_inventory(
        repo, 1, _inventory(1, schema_version=2, sources=sources)
    )
    classic = _classic(repo, capsys, 1, inventory)
    if edited:
        shutil.rmtree(upstream)
    manifest = _manifest_file(repo, {"1": _cite(classic)})

    code, result = _migrate(manifest, capsys)

    if edited:
        assert (code, _reasons(result)) == (3, {"1": "stale_evidence"})
    else:
        assert (code, result["migrated_count"]) == (0, 1), result["refused"]
        assert json.loads(classic.read_text())["kind"] == "generic-records"
        assert '"scope":"git"' in _records(classic).read_text()


# --- membership and missing evidence ---------------------------------------- #


def test_a_file_that_joined_an_inventory_glob_is_refused(tmp_path, capsys):
    repo, inventory = _hygiene_repo(tmp_path, [{"glob": "docs/*"}])
    (repo / "docs").mkdir(exist_ok=True)
    (repo / "docs" / "a.md").write_text("a\n")
    _commit(repo, "member")
    classic = _classic(repo, capsys, 10, inventory, name="classic10.json")
    (repo / "docs" / "b.md").write_text("b\n")
    _commit(repo, "grew")
    manifest = _manifest_file(repo, {"10": _cite(classic)})

    result = _refused_untouched(repo, manifest, capsys)

    assert _reasons(result) == {"10": "stale_evidence"}
    assert "docs/b.md (not attested)" in result["refused"][0]["detail"]


def test_a_removed_presence_only_member_is_refused(tmp_path, capsys):
    repo = _attest_repo(tmp_path)
    hygiene = [{"path": "README.md", "attest": "presence"}, "LICENSE"]
    inventory = _write_inventory(
        repo, 10, _inventory(10, schema_version=2, hygiene=hygiene)
    )
    classic = _classic(repo, capsys, 10, inventory)
    (repo / "README.md").unlink()
    manifest = _manifest_file(repo, {"10": _cite(classic)})

    result = _refused_untouched(repo, manifest, capsys)

    assert _reasons(result) == {"10": "stale_evidence"}
    assert "README.md (missing)" in result["refused"][0]["detail"]


@pytest.mark.parametrize("pinned", [True, False])
def test_a_missing_envelope_is_a_refusal_not_a_skip(tmp_path, capsys, pinned):
    repo = _attest_repo(tmp_path)
    gone = str(repo / "evidence" / "gone.json")
    cite = {"file": gone, "content_hash": "sha256:" + "0" * 64} if pinned else gone
    manifest = _manifest_file(repo, {"10": cite})

    result = _refused_untouched(repo, manifest, capsys)

    assert _reasons(result) == {"10": "unreadable_evidence"}


# --- the writes judged together --------------------------------------------- #


def test_an_envelope_another_item_attests_is_not_rewritten(tmp_path, capsys):
    repo = _attest_repo(tmp_path)
    read = _classic(repo, capsys, 1, _write_inventory(repo, 1))
    hygiene = ["README.md", "evidence/classic1.json"]
    inventory = _write_inventory(repo, 10, hygiene=hygiene)
    reading = _classic(repo, capsys, 10, inventory)
    before = read.read_bytes()
    manifest = _manifest_file(repo, {"1": _cite(read), "10": _cite(reading)})

    code, result = _migrate(manifest, capsys)

    assert (code, result["migrated_count"]) == (3, 1)
    assert _reasons(result) == {"1": "conflicting_artifact"}
    assert read.read_bytes() == before and not _records(read).exists()
    assert json.loads(reading.read_text())["kind"] == "generic-records"


def test_two_envelopes_sharing_a_records_path_are_both_refused(tmp_path, capsys):
    repo = _attest_repo(tmp_path)
    first = _classic(repo, capsys, 10, _write_inventory(repo, 10), name="audit.json")
    second = _classic(repo, capsys, 9, _write_inventory(repo, 9), name="audit.envelope")
    manifest = _manifest_file(repo, {"10": _cite(first), "9": _cite(second)})

    result = _refused_untouched(repo, manifest, capsys)

    assert set(_reasons(result).values()) == {"conflicting_artifact"}
    assert "audit.records" in result["refused"][0]["detail"]


def test_one_stale_pin_refuses_every_citation_of_that_envelope(tmp_path, capsys):
    repo = _attest_repo(tmp_path)
    classic = _classic(repo, capsys, 10, _write_inventory(repo, 10))
    stale = {"file": str(classic), "content_hash": "sha256:" + "0" * 64}
    manifest = _manifest_file(repo, {"10": [_cite(classic), stale]})

    result = _refused_untouched(repo, manifest, capsys)

    assert [record["reason"] for record in result["refused"]] == [
        "conflicting_artifact",
        "stale_manifest_pin",
    ]


def test_a_manifest_another_item_attests_is_not_repinned(tmp_path, capsys):
    repo = _attest_repo(tmp_path)
    moving = _classic(repo, capsys, 1, _write_inventory(repo, 1))
    (repo / "manifest.json").write_text("{}\n")
    inventory = _write_inventory(repo, 10, hygiene=["README.md", "manifest.json"])
    reading = _classic(repo, capsys, 10, inventory)
    manifest = _manifest_file(repo, {"1": _cite(moving), "10": _cite(reading)})
    _classic(repo, capsys, 10, inventory)  # re-attest against the final manifest

    code, result = _migrate(manifest, capsys)

    assert code == 3
    assert _reasons(result)["1"] == "conflicting_artifact"


def test_a_records_file_another_items_glob_would_swallow_is_refused(
    tmp_path, capsys, monkeypatch
):
    repo = _attest_repo(tmp_path)
    init_repo(repo, monkeypatch)
    (repo / "evidence" / "classic1.recipe").write_text("member\n")
    _commit(repo, "base")
    hygiene = [{"glob": "evidence/classic1.rec*"}]
    inventory = _write_inventory(
        repo, 10, _inventory(10, schema_version=2, hygiene=hygiene)
    )
    globbing = _classic(repo, capsys, 10, inventory, name="classic10.json")
    other = _classic(repo, capsys, 1, _write_inventory(repo, 1), name="classic1.json")
    manifest = _manifest_file(repo, {"10": _cite(globbing), "1": _cite(other)})

    code, result = _migrate(manifest, capsys)

    assert (code, result["migrated_count"]) == (3, 1)
    assert _reasons(result) == {"1": "conflicting_artifact"}
    assert "evidence/classic1.rec*" in result["refused"][0]["detail"]
    assert not _records(other).exists()


@pytest.mark.parametrize("taken", ["records", "envelope"])
def test_a_destination_that_moved_before_publication_writes_nothing(
    tmp_path, capsys, monkeypatch, taken
):
    repo = _attest_repo(tmp_path)
    classic = _classic(repo, capsys, 10, _write_inventory(repo, 10))
    manifest = _manifest_file(repo, {"10": _cite(classic)})
    publish = walk.publish_together
    after: dict[str, bytes] = {}

    def race(artifacts, refusal):
        if taken == "records":
            _records(classic).write_text('{"inventory":"attest/other.json"}\n')
        else:
            classic.write_text("{}\n")
        after.update(_tree(repo))
        return publish(artifacts, refusal)

    monkeypatch.setattr(walk, "publish_together", race)

    assert main([*MIGRATE, "--manifest", manifest]) == 1

    assert _tree(repo) == after
    expected = "attest/other.json" if taken == "records" else "changed while"
    assert expected in capsys.readouterr().err


# --- conflicting writer flags ----------------------------------------------- #


def test_migrate_with_repin_is_a_usage_error_that_writes_nothing(tmp_path, capsys):
    repo = _attest_repo(tmp_path)
    classic = _classic(repo, capsys, 10, _write_inventory(repo, 10))
    stale = {"file": str(classic), "content_hash": "sha256:" + "0" * 64}
    manifest = _manifest_file(repo, {"10": stale})
    before = _tree(repo)

    assert main([*MIGRATE, "--repin", "--manifest", manifest]) == 2

    assert "cannot be combined with --repin" in capsys.readouterr().err
    assert _tree(repo) == before
