"""An ``artifact:`` citation grades the same whatever the process cwd is
(issue #9478).

``resolution["file"]`` is the citation label exactly as the manifest wrote it;
for an ``artifact:`` URI that is not a path, and ``os.path.abspath`` of it
lands under the process cwd. A site that derives the evidence directory from
the label therefore lets ``find_repo_root`` walk into whatever checkout the
grader happens to sit in -- and resolve a repo-scoped input *there*, a root the
evidence never implied. Every site must derive it from the materialized file
(``resolution["local_file"]``).

The three sites share one setup. The cited envelope names a repo-scoped input
``design.txt`` and the process cwd is either an **unrelated** git checkout that
happens to track a ``design.txt`` with those exact bytes, or a **neutral**
directory with no checkout. The materialized evidence lives in a temp
directory outside any repo, so with no ``--repo-root`` the input is
unresolvable from every cwd -- and must be reported so from both."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools.env_provenance import find_repo_root
from klayout_tools.signoff import (
    _attested_checks_refusal,
    _bound_artifact,
    _normalize_evidence_entry,
    _resolve_evidence,
    artifact_resolution,
    build_tier_report,
)
from klayout_tools.signoff_artifact import evidence_dir_of, evidence_file_of
from klayout_tools.signoff_attest_canonical_yaml import content_digest
from test_artifact_store import broker as broker
from test_signoff_artifact_citation import (
    INPUT_BYTES,
    INPUT_HASH,
    _envelope,
    _store,
    _write_manifest,
)
from test_signoff_input_index_basis import _git, _git_checkout

YAML_BYTES = b"key: value\n"
YAML_HASH = content_digest(YAML_BYTES, None, "config.yml")
REPO_INPUT = {"path": "design.txt", "scope": "repo"}


@pytest.fixture
def cwds(tmp_path):
    """``{"unrelated": <git checkout tracking design.txt/config.yml>,
    "neutral": <plain directory>}`` -- the two process cwds a grade is run
    from. The unrelated checkout tracks the *committed* files, which is what
    the git-index basis (issue #5857) requires of a candidate."""
    unrelated = _git_checkout(tmp_path, "unrelated")
    (unrelated / "design.txt").write_bytes(INPUT_BYTES)
    (unrelated / "config.yml").write_bytes(YAML_BYTES)
    _git(unrelated, "add", "design.txt", "config.yml")
    _git(unrelated, "commit", "-qm", "track the inputs")
    neutral = tmp_path / "neutral"
    neutral.mkdir()
    return {"unrelated": unrelated, "neutral": neutral}


def _resolve(file):
    """The real resolver over one file-backed manifest entry, as grading does."""
    return _resolve_evidence(_normalize_evidence_entry({"file": file}))


def _cited(broker, tmp_path, envelope):
    """``(uri, manifest_path)`` of ``envelope`` stored in the fake broker."""
    uri, entry = _store(broker, json.dumps(envelope).encode())
    return uri, _write_manifest(tmp_path, entry)


def _from_each_cwd(cwds, monkeypatch, grade):
    """``grade()`` run from the unrelated checkout and from the neutral dir."""
    results = {}
    for name in ("unrelated", "neutral"):
        monkeypatch.chdir(cwds[name])
        results[name] = grade()
    return results


def _attested(input_path, checks):
    envelope = _envelope(input_path)
    # Item 9 keeps the single-inventory binding; item 1 would be refused as
    # ``provenance_narrower_than_attested`` before the re-hash this suite is about.
    envelope["t1_item"] = 9
    envelope["attestation"] = {"producer": "klt signoff --attest", "checks": checks}
    return envelope


def _item_nine(uri, manifest_path):
    manifest = {
        "block": "demo",
        "kind": "analog",
        "evidence": {"9": {"file": uri, "content_hash": INPUT_HASH}},
    }
    with artifact_resolution([manifest_path]):
        report = build_tier_report(manifest)  # no repo_root: discovered per evidence
    return next(i for i in report["items"] if i["id"] == 9)


def _verdict(item):
    return item["status"], item.get("reason"), item.get("detail")


# -- the convention itself --------------------------------------------------


def test_resolution_keeps_the_label_and_records_the_materialized_file(
    broker, tmp_path, cwds, monkeypatch
):
    """``file`` stays the citation label (a JSON field); ``local_file`` is the
    verified file grading read, and the evidence dir is derived from *it*."""
    uri, manifest = _cited(broker, tmp_path, _envelope(REPO_INPUT))
    monkeypatch.chdir(cwds["unrelated"])

    with artifact_resolution([manifest]):
        resolution, reason = _resolve(uri)

        assert reason is None
        assert resolution["file"] == uri
        local = Path(resolution["local_file"])
        assert local.is_file() and local.name != uri
        assert evidence_file_of(resolution) == str(local)
        assert evidence_dir_of(resolution) == str(local.parent)
        assert find_repo_root(evidence_dir_of(resolution)) is None, (
            "the temp dir must sit outside any checkout for this suite to mean anything"
        )


def test_plain_path_and_command_sourced_evidence_are_unchanged(tmp_path):
    plain = tmp_path / "evidence.json"
    plain.write_text(json.dumps(_envelope(REPO_INPUT)))

    resolution, _ = _resolve(str(plain))

    assert resolution["file"] == resolution["local_file"] == str(plain)
    assert evidence_dir_of(resolution) == str(tmp_path)
    # Command-sourced: no file at all, so no directory (the key is present).
    assert evidence_file_of({"file": None, "local_file": None}) is None
    assert evidence_dir_of({"file": None, "local_file": None}) is None
    # A resolution that predates the key falls back to its label.
    assert evidence_file_of({"file": str(plain)}) == str(plain)


# -- site 1: the attested ``present`` re-hash (_attested_checks_refusal) ----


def test_attested_present_rehash_does_not_depend_on_the_cwd(
    broker, tmp_path, cwds, monkeypatch
):
    absolute_input = tmp_path / "elsewhere" / "design.txt"
    absolute_input.parent.mkdir()
    absolute_input.write_bytes(INPUT_BYTES)
    # An absolute input path verifies without any repo root, so grading reaches
    # the attested-check re-hash; the repo-scoped ``present`` member is what
    # needs the root, and the cwd must not be allowed to supply one.
    checks = [{"check": "present", "path": "design.txt", "content_hash": INPUT_HASH}]
    uri, manifest = _cited(broker, tmp_path, _attested(str(absolute_input), checks))

    graded = _from_each_cwd(cwds, monkeypatch, lambda: _item_nine(uri, manifest))

    assert _verdict(graded["unrelated"]) == _verdict(graded["neutral"])
    assert graded["neutral"]["status"] == "unmet"
    assert graded["neutral"]["reason"] == "unverifiable_provenance"
    # The member says why (#11247): no root, so the scope never resolved --
    # from the unrelated checkout as from the neutral dir.
    assert graded["neutral"]["detail"]["artifact_binding"]["members"] == [
        {
            "path": "design.txt",
            "content_hash": INPUT_HASH,
            "status": "unverifiable",
            "reason": "unresolvable_scope",
        }
    ]
    assert "--repo-root" in graded["neutral"]["detail"]["hint"]


# -- site 3: the ``attest: "yaml"`` re-hash (signoff_attest_canonical_yaml) --


def test_attested_yaml_rehash_does_not_depend_on_the_cwd(
    broker, tmp_path, cwds, monkeypatch
):
    absolute_input = tmp_path / "elsewhere" / "design.txt"
    absolute_input.parent.mkdir()
    absolute_input.write_bytes(INPUT_BYTES)
    checks = [
        {
            "check": "present",
            "path": "config.yml",
            "attest": "yaml",
            "content_hash": YAML_HASH,
        }
    ]
    uri, manifest = _cited(broker, tmp_path, _attested(str(absolute_input), checks))

    graded = _from_each_cwd(cwds, monkeypatch, lambda: _item_nine(uri, manifest))

    assert _verdict(graded["unrelated"]) == _verdict(graded["neutral"])
    assert graded["neutral"]["status"] == "unmet"
    assert graded["neutral"]["reason"] == "unverifiable_provenance"
    assert graded["neutral"]["detail"]["artifact_binding"]["members"] == [
        {"path": "config.yml", "content_hash": YAML_HASH, "status": "unverifiable"}
    ]


# -- site 2: the bound-artifact pin (_bound_artifact) -----------------------


def test_bound_artifact_does_not_depend_on_the_cwd(broker, tmp_path, cwds, monkeypatch):
    """Reached end to end only through an approved generator run or a geometry
    regeneration claim, so this drives the real resolver and then the real
    site: the resolution is built by ``_resolve_evidence`` from a stored
    ``artifact:`` envelope, not by hand."""
    uri, manifest = _cited(broker, tmp_path, _envelope(REPO_INPUT))

    def pin():
        with artifact_resolution([manifest]):
            resolution, reason = _resolve(uri)
            assert reason is None
            return _bound_artifact(resolution, None)

    pinned = _from_each_cwd(cwds, monkeypatch, pin)

    assert pinned["unrelated"] == pinned["neutral"]
    assert pinned["neutral"] is None  # no root can be named from the evidence


def test_bound_artifact_root_is_not_taken_from_the_cwd(
    broker, tmp_path, cwds, monkeypatch
):
    """The root derivation on its own: the bound artifact is named by an
    absolute path that happens to lie inside the unrelated checkout, so the
    candidate resolves from every cwd and only the *root* can differ. A fetched
    envelope has no checkout, hence no root; one found from the cwd would be
    the unrelated checkout's."""
    inside = cwds["unrelated"] / "design.txt"
    uri, manifest = _cited(broker, tmp_path, _envelope(str(inside)))

    def pin():
        with artifact_resolution([manifest]):
            resolution, reason = _resolve(uri)
            assert reason is None
            return _bound_artifact(resolution, None)

    pinned = _from_each_cwd(cwds, monkeypatch, pin)

    assert pinned["unrelated"] == pinned["neutral"]
    assert pinned["neutral"] is None


def test_bound_artifact_of_a_plain_path_citation_still_finds_its_own_checkout(
    tmp_path, cwds, monkeypatch
):
    """The other half of the convention: a plain-path citation *does* resolve
    its checkout from where the evidence file sits -- from every cwd."""
    unrelated = cwds["unrelated"]
    own = _git_checkout(tmp_path, "own")
    (own / "design.txt").write_bytes(INPUT_BYTES)
    _git(own, "add", "design.txt")
    _git(own, "commit", "-qm", "track the input")
    evidence = own / "evidence.json"
    evidence.write_text(json.dumps(_envelope(REPO_INPUT)))

    def pin():
        resolution, _ = _resolve(str(evidence))
        return _bound_artifact(resolution, None)

    pinned = _from_each_cwd(cwds, monkeypatch, pin)

    assert pinned["unrelated"] == pinned["neutral"] == (str(own), "design.txt")
    assert unrelated != own


def test_attested_checks_refusal_reads_the_materialized_file_directly(
    broker, tmp_path, cwds, monkeypatch
):
    """Site 1 below ``build_tier_report``: same verdict from both cwds."""
    checks = [{"check": "present", "path": "design.txt", "content_hash": INPUT_HASH}]
    uri, manifest = _cited(broker, tmp_path, _attested(REPO_INPUT, checks))

    def refuse():
        with artifact_resolution([manifest]):
            resolution, reason = _resolve(uri)
            assert reason is None
            detail: dict = {}
            return _attested_checks_refusal(resolution, None, detail), detail

    refused = _from_each_cwd(cwds, monkeypatch, refuse)

    assert refused["unrelated"] == refused["neutral"]
    assert refused["neutral"][0] == "unverifiable_provenance"
