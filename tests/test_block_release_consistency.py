"""The package cannot say more than its evidence does (issue #12407): what
the signoff report grades, what the packaged reports record and what is
published are one set of facts, and a private report stays private.
"""

from __future__ import annotations

import json
import shutil

import pytest

from helpers.block_release_fixture import (
    EXAMPLE,
    build_block_repo,
    commit,
    edit_json,
    grade_at_t1,
    install_fake_gh,
    pack,
    rewrite_checksums,
    sha256,
)
from klayout_tools import release_remote
from klayout_tools.release_check import check_package
from klayout_tools.release_package import NOTES, SIGNOFF_REPORT, ReleaseError
from klayout_tools.release_remote import publish_package

OTHER = "sha256:" + "5" * 64


@pytest.fixture
def repo(tmp_path):
    return build_block_repo(tmp_path / "repo")


@pytest.fixture
def package(repo, tmp_path, monkeypatch):
    """A package graded at T1, so a met row's own rules apply."""
    grade_at_t1(monkeypatch, repo)
    out = tmp_path / "pkg"
    report = pack(repo, out, monkeypatch)
    assert report["check"]["status"] == "pass"
    assert report["release_status"] == "release"
    return out


def _codes(package) -> list[str]:
    return sorted({f["code"] for f in check_package(str(package))["failures"]})


@pytest.mark.parametrize("opt_in", [True, "yes"])
def test_a_block_that_redacts_coverage_names_is_not_packed(
    repo, tmp_path, monkeypatch, opt_in
):
    edit_json(
        repo / EXAMPLE / "manifest.json",
        lambda m: m.update(redact_coverage_names=opt_in),
    )
    commit(repo, "keep coverage names private")
    out = tmp_path / "pkg"
    with pytest.raises(ReleaseError, match="keeps coverage names private"):
        pack(repo, out, monkeypatch)
    assert not out.exists()


@pytest.mark.parametrize("where", ["manifest", "report"])
def test_a_package_that_discloses_private_names_is_not_published(
    package, tmp_path, monkeypatch, where
):
    """The marker is only in the DRC report, as the redaction intends."""
    marker = "PRIVATE.RULE.1"
    edit_json(package / "drc.json", lambda r: r.update(rules_skipped=[marker]))
    if where == "manifest":
        edit_json(
            package / "signoff-manifest.json",
            lambda m: m.update(redact_coverage_names=True),
        )
    else:
        edit_json(
            package / SIGNOFF_REPORT,
            lambda r: r["items"][2]["citation"].update(coverage={"redacted": True}),
        )
    rewrite_checksums(package)
    assert _codes(package) == ["evidence_private"]
    forge = install_fake_gh(tmp_path, monkeypatch)
    assert publish_package(str(package), "owner/block", "v1")["status"] == "refused"
    assert forge.release is None and forge.assets == {}


def _crosscheck(repo) -> None:
    """Cite the example DRC report as both sides of a two-engine run."""
    path = repo / EXAMPLE / "drc.json"
    drc = json.loads(path.read_text())
    native = json.loads(path.read_text())
    native.setdefault("coverage", {})["rules_skipped"] = ["native.only"]
    both = {
        "mode": "crosscheck",
        "status": drc["status"],
        "comparison": {"state": "agree_clean"},
        "reports": {"curated": drc, "native": native},
    }
    path.write_text(json.dumps(both))
    commit(repo, "cross-check")


def test_both_engines_are_bound_to_the_stream_and_disclosed(
    repo, tmp_path, monkeypatch
):
    _crosscheck(repo)
    out = tmp_path / "pkg"
    assert pack(repo, out, monkeypatch)["check"]["status"] == "pass"
    notes = (out / NOTES).read_text()
    assert "The curated engine, status `clean`" in notes
    assert "The native engine, status `clean`" in notes and "`native.only`" in notes

    for native in ({"provenance": {"input": {"content_hash": OTHER}}}, "broken"):
        edit_json(out / "drc.json", lambda r, n=native: r["reports"].update(native=n))
        rewrite_checksums(out)
        failure = check_package(str(out))["failures"][0]
        assert failure["file"] == "drc.json"
        assert "(native engine)" in failure["message"]
    assert _codes(out) == ["binding_unverifiable", "signoff_citation_mismatch"]


@pytest.mark.parametrize("engine", [None, "curated", "native"])
@pytest.mark.parametrize("change", ["deck", "coverage"])
def test_each_drc_disclosure_is_bound_even_if_the_layout_and_status_match(
    repo, tmp_path, monkeypatch, engine, change
):
    if engine:
        _crosscheck(repo)
    out = tmp_path / "pkg"
    assert pack(repo, out, monkeypatch)["check"]["status"] == "pass"

    def change_report(document):
        report = document["reports"][engine] if engine else document
        if change == "deck":
            report["provenance"]["deck"]["content_hash"] = OTHER
        else:
            report["coverage"]["rules_skipped"] = ["another.rule"]

    edit_json(out / "drc.json", change_report)
    rewrite_checksums(out)
    assert _codes(out) == ["signoff_citation_mismatch"]


def test_a_met_coverage_declaration_must_still_describe_the_report(
    repo, tmp_path, monkeypatch
):
    coverage = json.loads((repo / EXAMPLE / "drc.json").read_text())["coverage"]
    fields = ("rules_skipped", "layers_in_stream_without_rules", "deck_scope")

    def require_disclosure(manifest):
        manifest["require_coverage_disclosure"] = True
        manifest["evidence"]["3"]["coverage_disclosed"] = {
            f: coverage[f] for f in fields
        }

    edit_json(repo / EXAMPLE / "manifest.json", require_disclosure)
    commit(repo, "require disclosure of coverage gaps")
    out = tmp_path / "pkg"
    assert pack(repo, out, monkeypatch)["check"]["status"] == "pass"
    edit_json(
        out / "signoff-manifest.json",
        lambda m: m["evidence"]["3"]["coverage_disclosed"].update(rules_skipped=[]),
    )
    rewrite_checksums(out)
    assert _codes(out) == ["signoff_citation_mismatch"]


def test_a_met_item_11_must_cite_an_lvs_report(package):
    edit_json(package / SIGNOFF_REPORT, lambda r: r["items"][10].update(citation=None))
    rewrite_checksums(package)
    failures = check_package(str(package))["failures"]
    assert [f["code"] for f in failures] == ["binding_unverifiable"]
    assert "T1 item 11 is met but cites no lvs report" in failures[0]["message"]


def test_the_graded_reference_must_be_the_one_lvs_compared(package):
    def regrade(report):
        drift = report["items"][3]["citation"]["reference_drift"]
        assert drift["cited_reference_sha256"]
        drift["cited_reference_sha256"] = "5" * 64

    edit_json(package / SIGNOFF_REPORT, regrade)
    rewrite_checksums(package)
    assert _codes(package) == ["signoff_citation_mismatch"]


@pytest.mark.parametrize("block", [{"status": "mismatch"}, "broken"])
def test_a_met_lvs_row_needs_a_report_that_passes_signoffs_rule(package, block):
    edit_json(package / "lvs.json", lambda r: r.update(power_connectivity=block))
    rewrite_checksums(package)
    failures = check_package(str(package))["failures"]
    assert {f["code"] for f in failures} == {"signoff_citation_mismatch"}
    assert [f["message"].split(" is met")[0] for f in failures] == [
        "T1 item 4",
        "T1 item 11",
    ]


def test_an_unreadable_second_extract_report_is_not_ignored(
    repo, package, tmp_path, monkeypatch
):
    (repo / EXAMPLE / "bad.json").write_text("{not json")
    reports = tuple(str(EXAMPLE / name) for name in ("extract.json", "bad.json"))
    with pytest.raises(ReleaseError, match="bad.json.*not valid JSON"):
        pack(repo, tmp_path / "bad", monkeypatch, extract_reports=reports)

    (package / "extract-2.json").write_text("{not json")
    entry = {"role": "extract_report", "file": "extract-2.json"}

    def add(provenance):
        provenance["evidence"].append(entry)
        provenance["files"].append(entry)

    edit_json(package / "provenance.json", add)
    rewrite_checksums(package)
    assert _codes(package) == ["document_invalid"]


@pytest.mark.parametrize("reason", [[], {}, 3])
def test_a_reason_that_is_not_text_is_a_coded_failure(
    repo, tmp_path, monkeypatch, reason
):
    edit_json(
        repo / EXAMPLE / "manifest.json",
        lambda m: m["evidence"]["3"].update(content_hash="sha256:" + "7" * 64),
    )
    commit(repo, "stale pin")
    out = tmp_path / "pkg"
    assert pack(repo, out, monkeypatch)["check"]["status"] == "pass"
    edit_json(out / SIGNOFF_REPORT, lambda r: r["items"][2].update(reason=reason))
    rewrite_checksums(out)
    assert _codes(out) == ["document_invalid"]


def test_the_default_netlist_is_read_at_the_citation_pointer(
    repo, tmp_path, monkeypatch
):
    path = repo / EXAMPLE / "lvs.json"
    path.write_text(json.dumps({"nested": json.loads(path.read_text())}))
    entry = {"file": str(EXAMPLE / "lvs.json"), "pointer": "/nested"}
    edit_json(
        repo / EXAMPLE / "manifest.json", lambda m: m["evidence"].update({"4": entry})
    )
    commit(repo, "nest the LVS report")
    out = tmp_path / "pkg"
    assert pack(repo, out, monkeypatch)["check"]["status"] == "pass"
    assert sha256(out / "netlist.spice") == sha256(repo / EXAMPLE / "schematic.spice")


def test_publish_uploads_the_files_it_checked(package, tmp_path, monkeypatch):
    forge = install_fake_gh(tmp_path, monkeypatch)
    checked = {path.name: path.read_bytes() for path in package.iterdir()}
    real = release_remote.view_release

    def edit_then_view(repo, tag):
        (package / "netlist.spice").write_text("* edited after the check\n")
        return real(repo, tag)

    monkeypatch.setattr(release_remote, "view_release", edit_then_view)
    assert publish_package(str(package), "owner/block", "v1")["status"] == "published"
    assert forge.assets == checked


@pytest.mark.parametrize("replace", [False, True])
def test_publish_reads_the_uploaded_bytes_back(package, tmp_path, monkeypatch, replace):
    forge = install_fake_gh(tmp_path, monkeypatch)
    if replace:
        forge.seed_release("v1", "0" * 40, {}, draft=True)
    real = release_remote._gh

    def damage_after_upload(*args, **kwargs):
        result = real(*args, **kwargs)
        if args[:2] in (("release", "create"), ("release", "upload")):
            (forge.root / "assets" / NOTES).write_text("other notes")
        return result

    monkeypatch.setattr(release_remote, "_gh", damage_after_upload)
    with pytest.raises(ReleaseError, match=f"not the package's: {NOTES}"):
        publish_package(str(package), "owner/block", "v1", replace_existing=replace)
    assert forge.release["isDraft"] is replace


def test_publish_refuses_a_directory_it_cannot_copy(package, tmp_path, monkeypatch):
    install_fake_gh(tmp_path, monkeypatch)
    with pytest.raises(ReleaseError, match="is not a directory"):
        publish_package(str(tmp_path / "absent"), "owner/block", "v1")
    (package / "nested").mkdir()
    report = publish_package(str(package), "owner/block", "v1")
    assert [f["file"] for f in report["failures"]] == ["nested"]
    shutil.rmtree(package / "nested")
    (package / "dangling").symlink_to(tmp_path / "absent")
    with pytest.raises(ReleaseError, match="could not read package"):
        publish_package(str(package), "owner/block", "v1")
