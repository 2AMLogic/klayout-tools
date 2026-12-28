"""``klt signoff --migrate-records``: classic attestation evidence to the
record format, in place (issue #5947).

A classic ``klt signoff --attest`` envelope becomes the judgment envelope a
fresh ``--records`` run would commit plus the records file beside it,
byte for byte, with every judgment carried verbatim; the manifest pin moves
to the inventory's hash; and both gates (``--check`` and ``--manifest``)
say the same before and after. Refusals are in
``test_signoff_attest_migrate_refusal.py``."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from klayout_tools import signoff_records as rec
from klayout_tools.cli import main
from klayout_tools.signoff_attest import build_attestation, render_envelope
from test_signoff import _OK, _attest_repo, _manifest, _write_inventory
from test_signoff_attest_canonical_yaml import (
    _edit_workflow,
    _yaml_inv,
)
from test_signoff_attest_canonical_yaml import (
    _repo as _yaml_repo,
)
from test_signoff_attest_record_format import _attest, _check
from test_signoff_attest_record_grading import (
    _add_job,
    _continue_on_error,
    _graded,
    _verdict,
)

MIGRATE = ["signoff", "--migrate-records"]


def _classic(
    repo: Path, capsys, item: int, inventory: str, name: str | None = None
) -> Path:
    """A classic envelope for ``item``, minted on disk and pinned by hash."""
    envelope = repo / "evidence" / (name or f"classic{item}.json")
    code = main(
        [
            "signoff",
            "--attest",
            str(item),
            "--inventory",
            inventory,
            "-o",
            str(envelope),
        ]
    )
    capsys.readouterr()
    assert code == 0
    return envelope


def _cite(envelope: Path) -> dict:
    pinned = json.loads(envelope.read_text())["provenance"]["input"]["content_hash"]
    return {"file": str(envelope), "content_hash": pinned}


def _manifest_file(repo: Path, evidence: dict) -> str:
    path = repo / "manifest.json"
    path.write_text(json.dumps(_manifest(evidence=evidence), indent=2) + "\n")
    return str(path)


def _migrate(manifest: str, capsys) -> tuple[int, dict]:
    code = main([*MIGRATE, "--manifest", manifest, "--format", "json"])
    return code, json.loads(capsys.readouterr().out)


def _records(envelope: Path) -> Path:
    return envelope.with_suffix(".records")


def _lines(envelope: Path) -> list[dict]:
    return rec.parse_records(_records(envelope).read_text()) or []


def _tree(repo: Path) -> dict[str, bytes]:
    return {
        str(path.relative_to(repo)): path.read_bytes()
        for path in sorted(repo.rglob("*"))
        if path.is_file() and ".git" not in path.parts
    }


def _gates(repo: Path, item: int, inventory: str, envelope: Path, capsys) -> tuple:
    """``(--check exit, --check status, --manifest verdict)`` of one item."""
    code, result = _check(item, inventory, envelope, capsys)
    return (
        code,
        result["status"],
        result["fresh_status"],
        _verdict(_graded(repo, envelope, item)),
    )


# --- the conversion is what a fresh --records run would commit ---------------- #


@pytest.mark.parametrize("item", [1, 9, 10])
@pytest.mark.parametrize("cite", ["object", "bare"])
def test_converted_pair_is_byte_identical_to_a_fresh_records_mint(
    tmp_path, capsys, item, cite
):
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, item)
    classic = _classic(repo, capsys, item, inventory)
    citation = _cite(classic) if cite == "object" else str(classic)
    manifest = _manifest_file(repo, {str(item): citation})
    before = _gates(repo, item, inventory, classic, capsys)

    code, result = _migrate(manifest, capsys)

    assert (code, result["status"], result["refused_count"]) == (0, "migrated", 0)
    [(record)] = result["migrated"]
    assert (record["item"], record["members"], record["records"]) == (
        str(item),
        len(_lines(classic)),
        f"evidence/classic{item}.records",
    )
    fresh = build_attestation(item, inventory, records=str(_records(classic)))
    assert classic.read_text() == render_envelope(rec.committed_view(fresh))
    assert _records(classic).read_text() == rec.render_records(
        fresh["records"]["lines"], fresh["source"]
    )
    pinned = json.loads(Path(manifest).read_text())["evidence"][str(item)]
    inventory_pin = fresh["provenance"]["input"]["content_hash"]
    if cite == "bare":  # an entry that pins nothing is never given a pin
        assert pinned == str(classic) and record["new_content_hash"] is None
    else:
        assert pinned == {"file": str(classic), "content_hash": inventory_pin}
        assert record["old_content_hash"] != inventory_pin or item != 1
    assert (
        _gates(repo, item, inventory, classic, capsys)
        == before
        == (0, "match", "pass", ("met", None))
    )


def _body(check: dict) -> str:
    """One judgment check without the ``id`` the record format adds."""
    return json.dumps({k: v for k, v in check.items() if k != "id"}, sort_keys=True)


def test_judgments_are_carried_verbatim_under_a_sorted_id(tmp_path, capsys):
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(
        repo,
        10,
        hygiene=["README.md", {"path": "LICENSE", "attest": "presence"}],
        checks=[
            {"name": "ci-run", "argv": _OK},
            {"name": "lint", "argv": _OK, "local_only": True},
        ],
    )
    classic = _classic(repo, capsys, 10, inventory)
    committed = json.loads(classic.read_text())

    assert _migrate(_manifest_file(repo, {"10": _cite(classic)}), capsys)[0] == 0

    converted = json.loads(classic.read_text())
    judgments = converted["attestation"]["checks"]
    assert [check["id"] for check in judgments] == [
        "command:audit:name=ci-run",
        "command:audit:name=lint",
    ]
    assert sorted(map(_body, judgments)) == sorted(
        json.dumps(check, sort_keys=True)
        for check in committed["attestation"]["checks"]
        if check["check"] != "present"
    )
    assert judgments[1]["local_only"] is True
    assert converted["attestation"]["covered"] == ["LICENSE", "README.md"]
    assert converted["provenance"] == {
        **committed["provenance"],
        "input": {
            "path": {"path": "attest/item10.json", "scope": "repo"},
            "content_hash": committed["provenance"]["input"]["content_hash"],
            "records": {"path": "evidence/classic10.records", "scope": "repo"},
        },
    }
    assert _lines(classic) == [
        {"path": "LICENSE", "role": "hygiene", "attest": "presence"},
        {
            "path": "README.md",
            "role": "hygiene",
            "sha256": hashlib.sha256(b"# ota\n").hexdigest(),
        },
    ]


def test_item_1_pin_moves_from_the_input_set_digest_to_the_inventory(tmp_path, capsys):
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, 1)
    classic = _classic(repo, capsys, 1, inventory)
    combined = _cite(classic)["content_hash"]
    manifest = _manifest_file(repo, {"1": _cite(classic)})

    code, result = _migrate(manifest, capsys)

    [(entry)] = result["migrated"]
    assert entry["old_content_hash"] == combined
    assert entry["new_content_hash"] != combined
    assert json.loads(Path(manifest).read_text())["evidence"]["1"] == {
        "file": str(classic),
        "content_hash": entry["new_content_hash"],
    }
    assert code == 0


# --- idempotence, mixed checkouts, what is left alone ----------------------- #


def test_running_it_again_changes_no_byte(tmp_path, capsys):
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, 10)
    classic = _classic(repo, capsys, 10, inventory)
    manifest = _manifest_file(repo, {"10": _cite(classic)})
    assert _migrate(manifest, capsys)[0] == 0
    before = _tree(repo)

    code, result = _migrate(manifest, capsys)

    assert (code, result["status"], result["skipped_count"]) == (0, "unchanged", 1)
    assert result["skipped"][0]["reason"] == "already_records"
    assert _tree(repo) == before


def test_a_mixed_checkout_converts_only_the_classic_items(tmp_path, capsys):
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, 10)
    done = _attest(repo, 10, inventory, capsys)[1]
    classic = _classic(repo, capsys, 1, _write_inventory(repo, 1))
    drc = repo / "evidence" / "drc.json"
    drc.write_text('{"schema_version": 1, "kind": "drc", "status": "pass"}')
    manifest = _manifest_file(
        repo,
        {
            "10": {"file": str(done), "content_hash": _cite(done)["content_hash"]},
            "1": _cite(classic),
            "3": str(drc),
            "4": {"command": ["true"]},
        },
    )

    code, result = _migrate(manifest, capsys)

    assert (code, result["migrated_count"], result["refused_count"]) == (0, 1, 0)
    assert result["migrated"][0]["item"] == "1"
    assert {skip["item"] for skip in result["skipped"]} == {"10", "3", "4"}
    assert [skip["reason"] for skip in result["skipped"]] == [
        "already_records",
        "not_an_attestation",
        "not_an_attestation",
    ]
    assert json.loads(done.read_text())["kind"] == "generic-records"
    assert json.loads(drc.read_text())["kind"] == "drc"


def test_an_unconverted_classic_envelope_still_checks_the_same(tmp_path, capsys):
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, 10)
    classic = _classic(repo, capsys, 10, inventory)
    (repo / "LICENSE").write_text("edited\n")
    manifest = _manifest_file(repo, {"10": _cite(classic), "1": str(repo / "x.json")})
    before = _tree(repo)

    code, result = _migrate(manifest, capsys)

    assert code == 3
    assert result["refused"][0]["reason"] == "stale_evidence"
    assert _tree(repo) == before
    assert _gates(repo, 10, inventory, classic, capsys) == (
        3,
        "drifted",
        "pass",
        ("unmet", "stale_evidence"),
    )
    assert _tree(repo) == before


@pytest.mark.parametrize("item", [1, 10])
def test_checking_either_format_leaves_the_checkout_untouched(tmp_path, capsys, item):
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, item)
    classic = _classic(repo, capsys, item, inventory)
    manifest = _manifest_file(repo, {str(item): _cite(classic)})
    before = _tree(repo)

    assert _check(item, inventory, classic, capsys)[0] == 0
    assert _tree(repo) == before
    assert _migrate(manifest, capsys)[0] == 0
    after = _tree(repo)
    assert _check(item, inventory, classic, capsys)[0] == 0
    assert _tree(repo) == after


# --- both gates, before and after: a changed or removed pinned member -------- #


@pytest.mark.parametrize("mutation", ["edit", "delete"])
@pytest.mark.parametrize("fmt", ["classic", "records"])
def test_a_changed_or_removed_member_fails_both_gates_in_either_format(
    tmp_path, capsys, mutation, fmt
):
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, 10)
    classic = _classic(repo, capsys, 10, inventory)
    if fmt == "records":
        assert _migrate(_manifest_file(repo, {"10": _cite(classic)}), capsys)[0] == 0
    expected = (
        "unmet",
        "stale_evidence" if mutation == "edit" else "unverifiable_provenance",
    )

    (repo / "LICENSE").unlink() if mutation == "delete" else (
        repo / "LICENSE"
    ).write_text("x\n")

    code, status, fresh, verdict = _gates(repo, 10, inventory, classic, capsys)
    assert (code, status, fresh) == (
        3,
        "drifted",
        "fail" if mutation == "delete" else "pass",
    )
    assert verdict == expected


# --- the yaml selector ------------------------------------------------------ #


@pytest.mark.parametrize(
    ("edit", "gates"),
    [
        (None, (0, "match", "pass", ("met", None))),
        (lambda text: "# a comment\n" + text, (0, "match", "pass", ("met", None))),
        (_add_job, (0, "match", "pass", ("met", None))),
        (_continue_on_error, (3, "drifted", "pass", ("unmet", "stale_evidence"))),
    ],
    ids=["untouched", "comment", "unrelated-job", "semantic"],
)
def test_a_yaml_selector_converts_and_both_gates_agree(tmp_path, capsys, edit, gates):
    repo = _yaml_repo(tmp_path)
    inventory = _yaml_inv(repo, "jobs.signoff")
    classic = _classic(repo, capsys, 10, inventory, name="classic10.json")
    assert _migrate(_manifest_file(repo, {"10": _cite(classic)}), capsys)[0] == 0
    (line,) = [line for line in _lines(classic) if line["path"].endswith("ci.yml")]
    assert (line["attest"], line["select"], "sha256" in line) == (
        "yaml",
        "jobs.signoff",
        True,
    )
    if edit is not None:
        _edit_workflow(repo, edit)

    assert _gates(repo, 10, inventory, classic, capsys) == gates


# --- usage ------------------------------------------------------------------ #


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["--manifest", "-"],
        ["--manifest", "m.json", "--attest", "9"],
        ["--manifest", "m.json", "-o", "out.json"],
        ["--manifest", "m.json", "--repin"],
        ["evidence.json", "--manifest", "m.json"],
        ["--manifest", "missing.json"],
    ],
)
def test_usage_errors(tmp_path, capsys, argv):
    capsys.readouterr()
    assert main([*MIGRATE, *argv]) in (1, 2)
    assert capsys.readouterr().err


def test_text_rendering_names_each_outcome(tmp_path, capsys):
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, 10)
    classic = _classic(repo, capsys, 10, inventory)
    (repo / "LICENSE").unlink()
    drc = repo / "evidence" / "drc.json"
    drc.write_text('{"schema_version": 1, "kind": "drc", "status": "pass"}')
    gone = repo / "evidence" / "gone.json"
    manifest = _manifest_file(
        repo, {"10": _cite(classic), "3": str(drc), "4": str(gone)}
    )

    assert main([*MIGRATE, "--manifest", manifest]) == 3

    out = capsys.readouterr().out
    assert "1 citation(s) are not klt signoff --attest envelopes" in out
    assert f"skipped item 4 ({gone}):\n  unreadable" in out
    assert "refused item 10: stale_evidence" in out
    assert "0 converted, 2 skipped, 1 refused (not rewritten)" in out
    assert "git add" not in out


# --- text rendering, every outcome ------------------------------------------ #


def test_text_rendering_covers_every_outcome(tmp_path, capsys):
    repo = _attest_repo(tmp_path)
    moved = _classic(repo, capsys, 1, _write_inventory(repo, 1))
    same = _classic(repo, capsys, 10, _write_inventory(repo, 10), name="classic10.json")
    bare = _classic(repo, capsys, 9, _write_inventory(repo, 9), name="classic9.json")
    hand = repo / "evidence" / "hand.json"
    hand.write_text('{"schema_version": 1, "kind": "generic", "status": "pass"}')
    manifest = _manifest_file(
        repo,
        {
            "1": _cite(moved),
            "10": _cite(same),
            "9": str(bare),
            "11": [[{"file": str(hand)}], [str(repo / "gone.json")]],
        },
    )

    assert main([*MIGRATE, "--manifest", manifest, "--repo-root", str(repo)]) == 0

    out = capsys.readouterr().out
    assert "skipped item 11[1][0] (" in out and "\n  unreadable" in out
    assert "1 citation(s) are not klt signoff --attest envelopes: left alone" in out
    assert (
        f"converted item 1 ({moved}): 3 pin(s) -> evidence/classic1.records, "
        "1 judgment(s) carried; manifest pin sha256:"
    ) in out
    assert "manifest pin unchanged" in out
    assert "manifest entry unpinned, left so" in out
    assert "3 converted, 2 skipped, 0 refused (rewritten)" in out
    assert "next: git add the .records file(s)" in out


@pytest.mark.parametrize("evidence", [{}, None])
def test_text_says_so_when_there_is_nothing_to_convert(tmp_path, capsys, evidence):
    repo = _attest_repo(tmp_path)
    manifest = _manifest_file(repo, evidence)

    code, result = _migrate(manifest, capsys)
    main([*MIGRATE, "--manifest", manifest])

    assert (code, result["status"], result["migrated_count"]) == (0, "unchanged", 0)
    out = capsys.readouterr().out
    assert "no classic attestation to convert (not rewritten)" in out


def test_an_item_2_stream_envelope_is_skipped_not_converted(tmp_path, capsys):
    repo = _attest_repo(tmp_path)
    envelope = repo / "evidence" / "item2.json"
    envelope.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "kind": "generic",
                "status": "pass",
                "t1_item": 2,
                "attestation": {"producer": "klt signoff --attest", "checks": []},
            }
        )
    )
    manifest = _manifest_file(repo, {"2": str(envelope)})

    code, result = _migrate(manifest, capsys)

    assert (code, result["skipped"][0]["reason"]) == (0, "stream_attestation")
    assert json.loads(envelope.read_text())["kind"] == "generic"


@pytest.mark.parametrize("text", ["{not json", "[1, 2]", '{"evidence": []}'])
def test_an_unreadable_or_malformed_manifest_is_an_error(tmp_path, capsys, text):
    path = tmp_path / "m.json"
    path.write_text(text)

    assert main([*MIGRATE, "--manifest", str(path)]) == 1

    assert capsys.readouterr().err


def test_a_missing_repo_root_is_refused_before_the_manifest_is_read(tmp_path, capsys):
    assert (
        main([*MIGRATE, "--manifest", "m.json", "--repo-root", "/nonexistent-5947"])
        == 1
    )
    assert (
        "--repo-root '/nonexistent-5947' is not an existing directory"
        in capsys.readouterr().err
    )
