"""``klt release check --repo/--tag`` and ``klt release publish`` (issue
#12407), against a fake ``gh`` that models one repository's release, assets
and tags over a directory (``tests/helpers/block_release_fixture.py``).
"""

from __future__ import annotations

import json

import pytest

from helpers.block_release_fixture import (
    BLOCK,
    build_block_repo,
    grade_at_t1,
    install_fake_gh,
    pack,
    rewrite_checksums,
)
from klayout_tools import release_remote
from klayout_tools.release_package import CHECKSUMS, NOTES, ReleaseError
from klayout_tools.release_remote import (
    check_release,
    gh_version,
    publish_package,
    resolve_tag,
)

REPO = "block-owner/example-block"
TAG = "v1.0.0"
OTHER_COMMIT = "f" * 40
MUTATING = ("release create", "release upload", "release edit", "release delete-asset")


@pytest.fixture
def repo(tmp_path):
    return build_block_repo(tmp_path / "repo")


@pytest.fixture
def forge(tmp_path, monkeypatch):
    return install_fake_gh(tmp_path, monkeypatch)


@pytest.fixture
def package(repo, tmp_path, monkeypatch):
    out = tmp_path / "pkg"
    assert pack(repo, out, monkeypatch)["check"]["status"] == "pass"
    return out


def _codes(report: dict) -> list[str]:
    return sorted({failure["code"] for failure in report["failures"]})


def _mutations(forge) -> list[str]:
    return [line for line in forge.log if line.startswith(MUTATING)]


def _files(package) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in package.iterdir()}


def test_a_valid_tagged_release_passes(package, forge):
    published = publish_package(str(package), REPO, TAG)
    assert published["status"] == "published" and published["replaced"] is False

    report = check_release(REPO, TAG, expect_block=BLOCK)

    assert report["status"] == "pass" and report["failures"] == []
    assert report["package"] == f"{REPO}@{TAG}"
    assert report["remote"] == {
        "repo": REPO,
        "tag": TAG,
        "url": f"https://github.example/{REPO}/releases/tag/{TAG}",
        "draft": False,
        "prerelease": True,
        "tag_commit": published["source_commit"],
        "assets": sorted(_files(package)),
        "gh_version": "2.99.0",
    }
    assert report["verified_file_count"] == len(_files(package)) - 1


def test_an_annotated_tag_is_followed_to_its_commit(package, forge):
    commit = publish_package(str(package), REPO, TAG)["source_commit"]
    forge.set_tag(TAG, commit, annotated=True)

    report = check_release(REPO, TAG)

    assert resolve_tag(REPO, TAG) == commit
    assert report["status"] == "pass" and report["remote"]["tag_commit"] == commit


def test_a_tag_on_another_commit_is_caught(package, forge):
    publish_package(str(package), REPO, TAG)
    forge.set_tag(TAG, OTHER_COMMIT, annotated=True)

    report = check_release(REPO, TAG)

    assert _codes(report) == ["tag_commit_mismatch"]
    assert OTHER_COMMIT in report["failures"][0]["message"]


def test_a_tag_that_does_not_resolve_is_caught(package, forge):
    publish_package(str(package), REPO, TAG)
    (forge.root / "tags.json").write_text(json.dumps({"refs": {}, "tags": {}}))
    assert _codes(check_release(REPO, TAG)) == ["tag_unresolved"]

    # An annotated tag whose target object is gone, or is not a commit.
    tags = {"refs": {TAG: {"type": "tag", "sha": "a" * 40}}, "tags": {}}
    (forge.root / "tags.json").write_text(json.dumps(tags))
    assert resolve_tag(REPO, TAG) is None
    tags["refs"][TAG] = {"type": "tree", "sha": "a" * 40}
    (forge.root / "tags.json").write_text(json.dumps(tags))
    assert resolve_tag(REPO, TAG) is None
    tags["refs"][TAG] = {"type": "tag", "sha": "a" * 40}
    tags["tags"]["a" * 40] = {"type": "tag", "sha": "a" * 40}
    (forge.root / "tags.json").write_text(json.dumps(tags))
    assert resolve_tag(REPO, TAG) is None


def test_a_draft_release_is_caught(package, forge):
    publish_package(str(package), REPO, TAG)
    forge.update_release(isDraft=True)

    assert _codes(check_release(REPO, TAG)) == ["release_draft"]


def test_a_non_passing_package_not_flagged_prerelease_is_caught(package, forge):
    publish_package(str(package), REPO, TAG)
    forge.update_release(isPrerelease=False)

    assert _codes(check_release(REPO, TAG)) == ["prerelease_flag_missing"]


def test_a_modified_published_asset_is_caught(package, forge):
    publish_package(str(package), REPO, TAG)
    with open(forge.root / "assets" / "layout.oas", "ab") as handle:
        handle.write(b"\0")

    report = check_release(REPO, TAG)

    assert "hash_mismatch" in _codes(report)


def test_a_release_for_another_block_is_caught(package, forge):
    publish_package(str(package), REPO, TAG)

    assert _codes(check_release(REPO, TAG, expect_block="other")) == ["block_mismatch"]
    assert _codes(check_release(REPO, TAG, expect_pdk="sky130A")) == ["pdk_mismatch"]


def test_a_release_with_no_assets_fails_on_every_required_file(package, forge):
    commit = json.loads((package / "provenance.json").read_text())["source"]["commit"]
    forge.seed_release(TAG, commit, {})

    report = check_release(REPO, TAG)

    assert report["status"] == "fail" and "file_missing" in _codes(report)
    assert report["source_commit"] is None and "tag_commit_mismatch" in _codes(report)


def test_no_such_release_and_gh_failures_are_errors(package, forge, monkeypatch):
    with pytest.raises(ReleaseError, match=f"no release for tag '{TAG}'"):
        check_release(REPO, TAG)

    monkeypatch.setenv("GH_FAKE_FAIL", "release view")
    with pytest.raises(ReleaseError, match="HTTP 403: Resource not accessible"):
        check_release(REPO, TAG)
    with pytest.raises(ReleaseError, match=r"gh release view v1.0.0 \.\.\.` failed"):
        publish_package(str(package), REPO, TAG)


def test_gh_version_is_what_gh_prints_or_unknown(forge, monkeypatch):
    assert gh_version() == "2.99.0"
    monkeypatch.setenv("GH_FAKE_VERSION", "unexpected banner")
    assert gh_version() is None
    monkeypatch.setenv("PATH", str(forge.root))
    assert gh_version() is None
    with pytest.raises(ReleaseError, match="could not run gh"):
        resolve_tag(REPO, TAG)


def test_publishing_to_an_existing_tag_is_refused_and_leaves_it_intact(package, forge):
    commit = json.loads((package / "provenance.json").read_text())["source"]["commit"]
    existing = {"layout.oas": b"the earlier release's layout", "old.txt": b"keep me"}
    forge.seed_release(TAG, commit, existing)
    before = forge.release

    report = publish_package(str(package), REPO, TAG)

    assert report["status"] == "refused" and report["reason"] == "release_exists"
    assert "--replace-existing" in report["message"]
    assert report["existing_assets"] == sorted(existing)
    assert forge.assets == existing and forge.release == before
    assert _mutations(forge) == []


def test_replacing_an_existing_release_is_explicit_and_complete(package, forge):
    commit = json.loads((package / "provenance.json").read_text())["source"]["commit"]
    forge.seed_release(TAG, commit, {"layout.oas": b"stale", "old.txt": b"stale"})

    report = publish_package(str(package), REPO, TAG, replace_existing=True)

    assert report["status"] == "published" and report["replaced"] is True
    assert forge.assets == _files(package)
    assert forge.release["notes"] == (package / NOTES).read_text()
    assert forge.release["isPrerelease"] is True
    assert f"release delete-asset {TAG} old.txt --repo {REPO} --yes" in forge.log
    assert check_release(REPO, TAG)["status"] == "pass"


def test_two_writers_cannot_promote_each_others_drafts(
    repo, tmp_path, monkeypatch, forge
):
    """Pause A after its draft download, then attempt B on the very same tag."""
    grade_at_t1(monkeypatch, repo)
    first, second = tmp_path / "pass", tmp_path / "pre"
    commit = pack(repo, first, monkeypatch)["source"]["commit"]
    # Same commit and filenames, different bytes and a lower supported status.
    (repo / "examples/signoff/README.md").write_text("local edit")
    assert pack(repo, second, monkeypatch)["release_status"] == "prerelease"
    assert _files(first).keys() == _files(second).keys()
    forge.seed_release(TAG, commit, {})
    real = release_remote._require_contents
    attempts = []

    def compete(*args):
        real(*args)
        if not attempts:
            attempts.append(True)
            assert forge.release["isDraft"]
            with pytest.raises(ReleaseError, match="already exists"):
                publish_package(str(second), REPO, TAG, replace_existing=True)
            assert forge.assets == _files(first)

    monkeypatch.setattr(release_remote, "_require_contents", compete)
    report = publish_package(str(first), REPO, TAG, replace_existing=True)
    assert attempts and report["prerelease"] is False
    assert forge.assets == _files(first)
    assert check_release(REPO, TAG)["status"] == "pass"
    assert not list(forge.root.glob("lock-*"))


@pytest.mark.parametrize("change", ["asset", "body"])
def test_the_public_bytes_are_read_again_after_draft_promotion(
    package, forge, monkeypatch, change
):
    forge.seed_release(TAG, OTHER_COMMIT, {}, draft=True)
    real = release_remote._gh

    def alter_published(*args, **kwargs):
        result = real(*args, **kwargs)
        if "--draft=false" in args:
            if change == "asset":
                (forge.root / "assets" / NOTES).write_text("different public bytes")
            else:
                forge.update_release(notes="another release's notes")
        return result

    monkeypatch.setattr(release_remote, "_gh", alter_published)
    with pytest.raises(ReleaseError, match=NOTES):
        publish_package(str(package), REPO, TAG, replace_existing=True)
    assert not list(forge.root.glob("lock-*"))


def test_a_release_created_during_lock_acquisition_is_left_alone(
    package, forge, monkeypatch
):
    real = release_remote._gh

    def competing_create(*args, **kwargs):
        if "POST" in args:
            forge.seed_release(TAG, OTHER_COMMIT, {"other": b"earlier upload"})
        return real(*args, **kwargs)

    monkeypatch.setattr(release_remote, "_gh", competing_create)
    with pytest.raises(ReleaseError, match="changed before publication"):
        publish_package(str(package), REPO, TAG)
    assert _mutations(forge) == []
    assert not list(forge.root.glob("lock-*"))
    assert forge.assets == {"other": b"earlier upload"}


@pytest.mark.parametrize(
    "step",
    [
        "release edit --draft=true",
        "release delete-asset",
        "release upload",
        "release edit --draft=false",
    ],
)
def test_a_failed_replacement_never_leaves_new_assets_on_a_public_release(
    package, forge, monkeypatch, step
):
    commit = json.loads((package / "provenance.json").read_text())["source"]["commit"]
    existing = {"layout.oas": b"the earlier release's layout", "old.txt": b"old"}
    forge.seed_release(TAG, commit, existing)
    before = forge.release
    monkeypatch.setenv("GH_FAKE_FAIL", step)

    with pytest.raises(ReleaseError, match="HTTP 403"):
        publish_package(str(package), REPO, TAG, replace_existing=True)

    if step == "release edit --draft=true":
        assert forge.assets == existing and forge.release == before
    else:
        assert forge.release["isDraft"] is True
        assert forge.release["isPrerelease"] is True

    # The same command picks the withdrawn draft up again.
    monkeypatch.delenv("GH_FAKE_FAIL")
    publish_package(str(package), REPO, TAG, replace_existing=True)
    assert forge.assets == _files(package)
    assert check_release(REPO, TAG)["status"] == "pass"


def test_assets_are_untouched_when_a_release_cannot_be_withdrawn(
    package, forge, monkeypatch
):
    commit = json.loads((package / "provenance.json").read_text())["source"]["commit"]
    forge.seed_release(TAG, commit, {"old.txt": b"old"})
    monkeypatch.setenv("GH_FAKE_IGNORE_DRAFT", "1")

    with pytest.raises(ReleaseError, match="withdrawn for v1.0.0 is not what was"):
        publish_package(str(package), REPO, TAG, replace_existing=True)

    assert forge.assets == {"old.txt": b"old"}


@pytest.mark.parametrize("replace", [False, True])
def test_a_tag_that_leads_to_no_commit_is_refused_before_any_write(
    package, forge, replace
):
    commit = json.loads((package / "provenance.json").read_text())["source"]["commit"]
    if replace:
        forge.seed_release(TAG, commit, {"old.txt": b"old"})
    tags = {"refs": {TAG: {"type": "tree", "sha": "a" * 40}}, "tags": {}}
    (forge.root / "tags.json").write_text(json.dumps(tags))

    report = publish_package(str(package), REPO, TAG, replace_existing=replace)

    assert report["status"] == "refused" and report["reason"] == "tag_unresolved"
    assert _mutations(forge) == []


def test_replacing_an_untagged_draft_overrides_its_old_target(package, forge):
    forge.seed_release(TAG, OTHER_COMMIT, {}, draft=True)
    assert resolve_tag(REPO, TAG) is None

    report = publish_package(str(package), REPO, TAG, replace_existing=True)

    assert report["status"] == "published" and report["replaced"] is True
    assert resolve_tag(REPO, TAG) == report["source_commit"] != OTHER_COMMIT
    assert check_release(REPO, TAG)["status"] == "pass"


@pytest.mark.parametrize("observed", [None, OTHER_COMMIT])
@pytest.mark.parametrize("replace", [False, True])
def test_publish_checks_the_final_tag_even_after_a_successful_upload(
    package, forge, monkeypatch, observed, replace
):
    if replace:
        forge.seed_release(TAG, OTHER_COMMIT, {}, draft=True)
    found = iter([(False, None), (False, None), (observed is not None, observed)])
    monkeypatch.setattr(
        "klayout_tools.release_remote.look_up_tag", lambda repo, tag: next(found)
    )

    with pytest.raises(ReleaseError, match="tag.*commit"):
        publish_package(str(package), REPO, TAG, replace_existing=replace)

    assert forge.assets == _files(package)


def test_a_non_passing_package_publishes_flagged_as_a_prerelease(package, forge):
    report = publish_package(str(package), REPO, TAG)

    assert report["release_status"] == "prerelease" and report["prerelease"] is True
    created = next(line for line in forge.log if line.startswith("release create"))
    assert " --prerelease " in created
    assert f"--target {report['source_commit']}" in created
    assert forge.release["isPrerelease"] is True and forge.release["isDraft"] is False
    assert forge.release["title"] == f"{BLOCK} {TAG}"
    assert forge.release["notes"] == (package / NOTES).read_text()
    assert forge.assets == _files(package)
    assert report["assets"] == sorted(_files(package))


def test_a_passing_package_publishes_as_a_full_release(
    repo, tmp_path, monkeypatch, forge
):
    grade_at_t1(monkeypatch, repo)
    out = tmp_path / "t1"
    assert pack(repo, out, monkeypatch)["release_status"] == "release"

    report = publish_package(str(out), REPO, TAG)

    assert report["status"] == "published" and report["prerelease"] is False
    created = next(line for line in forge.log if line.startswith("release create"))
    assert "--prerelease" not in created
    assert forge.release["isPrerelease"] is False
    remote = check_release(REPO, TAG, expect_block=BLOCK)
    assert remote["status"] == "pass" and remote["release_status"] == "release"
    assert remote["remote"]["prerelease"] is False


def test_a_package_that_fails_its_check_is_not_published(package, forge):
    (package / "drc.json").write_text("{}")
    rewrite_checksums(package)

    report = publish_package(str(package), REPO, TAG)

    assert report["status"] == "refused"
    assert report["reason"] == "package_check_failed" and report["failures"]
    assert report["existing_assets"] is None
    assert forge.release is None and _mutations(forge) == []


def test_a_tag_already_on_another_commit_is_refused(package, forge):
    forge.set_tag(TAG, OTHER_COMMIT)

    report = publish_package(str(package), REPO, TAG)

    assert report["status"] == "refused" and report["reason"] == "tag_commit_mismatch"
    assert OTHER_COMMIT in report["message"]
    assert forge.release is None and _mutations(forge) == []


@pytest.mark.parametrize("flaw", ["GH_FAKE_DRAFT", "GH_FAKE_DROP_PRERELEASE"])
def test_a_release_that_is_not_what_was_asked_for_is_an_error(
    package, forge, monkeypatch, flaw
):
    monkeypatch.setenv(flaw, "1")

    with pytest.raises(ReleaseError, match="is not what was asked for"):
        publish_package(str(package), REPO, TAG)


def test_a_failed_upload_keeps_the_tool_error(package, forge, monkeypatch):
    monkeypatch.setenv("GH_FAKE_FAIL", "release create")

    with pytest.raises(ReleaseError, match="exit 1.*HTTP 403"):
        publish_package(str(package), REPO, TAG)
    assert (package / CHECKSUMS).is_file() and forge.release is None


def test_output_from_gh_that_is_not_what_was_asked_for_is_an_error(
    package, forge, monkeypatch
):
    publish_package(str(package), REPO, TAG)
    (forge.root / "tags.json").write_text(json.dumps({"refs": {TAG: "not an object"}}))
    assert resolve_tag(REPO, TAG) is None

    monkeypatch.setenv("GH_FAKE_VIEW_OUTPUT", '["not", "a", "release"]')
    with pytest.raises(ReleaseError, match="no release object"):
        check_release(REPO, TAG)
    monkeypatch.setenv("GH_FAKE_VIEW_OUTPUT", "<html>not json</html>")
    with pytest.raises(ReleaseError, match="gh returned no JSON for release"):
        check_release(REPO, TAG)
