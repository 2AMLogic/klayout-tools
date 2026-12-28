"""``helpers/librelane_corpus.py``: cache resolution + skip gate (issue #8207).

Offline only. A cache is a real git checkout of a local two-commit upstream
(``helpers/librelane_corpus_fixtures.py``), never a marker file alone: the
divergence tests move the checkout's ``HEAD`` and leave the marker intact,
which is how a cache goes stale in practice. The script's own end-to-end
tests are in ``test_fetch_librelane_corpora_script.py``.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest

from helpers import librelane_corpus as lc
from helpers.librelane_corpus_fixtures import (
    MALFORMED_PINS,
    git,
    make_upstream,
    seed_cache,
)

PIN_FILE = (
    Path(__file__).resolve().parent.parent / "scripts" / "librelane-corpora-pins.env"
)

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="requires git")


@pytest.fixture(autouse=True)
def clear_host_override(monkeypatch):
    monkeypatch.delenv("KLT_LIBRELANE_CORPORA_DIR", raising=False)


@pytest.fixture
def upstream(tmp_path):
    return make_upstream(tmp_path / "upstream")


@pytest.fixture
def pins(upstream):
    """Pins over the local upstream: every corpus is pinned to its commit A."""
    return {
        name: lc.CorpusPin(name, upstream.url, upstream.sha_a, branch="main")
        for name in ("metrics", "step-unit-tests")
    }


# --- the pin file -----------------------------------------------------------


def test_the_real_pin_file_pins_the_three_corpora():
    pins = lc.load_pins(PIN_FILE)
    assert sorted(pins) == ["ci-designs", "metrics", "step-unit-tests"]
    for pin in pins.values():
        assert re.fullmatch(r"[0-9a-f]{40}", pin.commit)
        assert pin.url.startswith("https://github.com/librelane/")
    assert pins["ci-designs"].branch == "main"
    assert pins["step-unit-tests"].branch == "main"
    # The metrics branch name carries the LibreLane commit it measures.
    assert pins["metrics"].branch == "commit-00eebe1f84ea88507acb9ff83c8431fb5e89689c"
    assert pins["metrics"].commit == "008fcd759bfc2e633c3b9c6ba76b0836b649b268"


def test_parse_pins_tolerates_comments_blanks_and_crlf():
    text = (
        "# a comment = with an equals sign\r\n"
        "\r\n"
        "\t\r\n"
        "LIBRELANE_TOY_URL=https://example.invalid/toy.git\r\n"
        "LIBRELANE_TOY_COMMIT=" + "ab" * 20 + "\r\n"
    )
    assert lc.parse_pins(text) == {
        "toy": lc.CorpusPin(
            name="toy", url="https://example.invalid/toy.git", commit="ab" * 20
        )
    }


@pytest.mark.parametrize("text", MALFORMED_PINS)
def test_parse_pins_rejects_malformed_input(text):
    with pytest.raises(lc.PinFileError):
        lc.parse_pins(text)


def test_load_pins_reports_a_missing_file(tmp_path):
    with pytest.raises(lc.PinFileError, match="nope.env"):
        lc.load_pins(tmp_path / "nope.env")


# --- resolution: absent / present / stale -----------------------------------


def test_absent_cache_skips_with_a_specific_reason(tmp_path, pins):
    mark = lc.requires_corpus("metrics", repo=tmp_path, pins=pins)
    assert mark.kwargs["condition"] is True
    reason = mark.kwargs["reason"]
    assert "metrics" in reason
    assert str(tmp_path / lc.CACHE_DIR / "metrics") in reason
    assert "scripts/fetch-librelane-corpora.sh" in reason
    with pytest.raises(
        lc.LibrelaneCorpusNotFetched, match="fetch-librelane-corpora.sh"
    ):
        lc.corpus_root("metrics", repo=tmp_path, pins=pins)


def test_a_directory_without_a_marker_counts_as_absent(tmp_path, pins):
    (tmp_path / lc.CACHE_DIR / "metrics").mkdir(parents=True)
    corpus = lc.resolve_corpus("metrics", repo=tmp_path, pins=pins)
    assert corpus.status == "absent"
    assert corpus.fetched_commit is None


def test_present_cache_resolves_and_does_not_skip(tmp_path, upstream, pins):
    seeded = seed_cache(upstream, tmp_path, "metrics")
    assert lc.corpus_root("metrics", repo=tmp_path, pins=pins) == seeded
    assert (
        lc.requires_corpus("metrics", repo=tmp_path, pins=pins).kwargs["condition"]
        is False
    )
    corpus = lc.resolve_corpus("metrics", repo=tmp_path, pins=pins)
    assert (corpus.status, corpus.head_commit) == ("ok", upstream.sha_a)
    expected = {
        "corpus": "metrics",
        "url": upstream.url,
        "commit": upstream.sha_a,
        "branch": "main",
        "path": str(seeded),
    }
    assert lc.corpus_provenance(corpus) == expected
    assert lc.corpus_provenance("metrics", repo=tmp_path, pins=pins) == expected


def test_a_cache_at_another_commit_is_reported_and_never_tested(
    tmp_path, upstream, pins
):
    seed_cache(upstream, tmp_path, "metrics", at=upstream.sha_b)  # honest, but not A
    corpus = lc.resolve_corpus("metrics", repo=tmp_path, pins=pins)
    assert (corpus.status, corpus.fetched_commit) == ("mismatch", upstream.sha_b)
    # Not a skip: a silent skip would hide the stale pin; the path accessor
    # refuses instead, so a test that reaches it fails with the remedy.
    assert (
        lc.requires_corpus("metrics", repo=tmp_path, pins=pins).kwargs["condition"]
        is False
    )
    with pytest.raises(lc.LibrelaneCorpusPinMismatch) as excinfo:
        lc.corpus_root("metrics", repo=tmp_path, pins=pins)
    message = str(excinfo.value)
    assert upstream.sha_a in message and upstream.sha_b in message
    assert "fetch-librelane-corpora.sh" in message


def test_an_unknown_corpus_name_is_rejected(tmp_path, pins):
    with pytest.raises(KeyError, match="nope"):
        lc.resolve_corpus("nope", repo=tmp_path, pins=pins)


# --- the checkout's real HEAD, not the marker, decides ----------------------


def test_a_moved_head_with_an_intact_marker_is_a_mismatch(tmp_path, upstream, pins):
    cache = seed_cache(upstream, tmp_path, "metrics")
    held = lc.resolve_corpus("metrics", repo=tmp_path, pins=pins)  # saved before
    assert held.status == "ok"
    assert lc.corpus_provenance(held)["commit"] == upstream.sha_a
    git(cache, "checkout", "-q", "--detach", upstream.sha_b)  # the tree moves ...
    assert (cache / lc.MARKER).read_text(encoding="utf-8").strip() == upstream.sha_a
    assert (cache / "f.txt").read_text(
        encoding="utf-8"
    ) == "b\n"  # ... the marker doesn't
    corpus = lc.resolve_corpus("metrics", repo=tmp_path, pins=pins)
    assert corpus.status == "mismatch"
    assert (corpus.fetched_commit, corpus.head_commit) == (
        upstream.sha_a,
        upstream.sha_b,
    )
    assert (
        lc.requires_corpus("metrics", repo=tmp_path, pins=pins).kwargs["condition"]
        is False
    )
    # Neither accessor hands out data under the pinned commit's name -- not
    # for an object resolved after the move, nor for the one saved before it.
    for call in (
        lambda: lc.corpus_root("metrics", repo=tmp_path, pins=pins),
        lambda: lc.corpus_provenance("metrics", repo=tmp_path, pins=pins),
        lambda: lc.corpus_provenance(corpus),
        lambda: lc.corpus_provenance(held),
    ):
        with pytest.raises(lc.LibrelaneCorpusPinMismatch) as excinfo:
            call()
        message = str(excinfo.value)
        assert upstream.sha_b in message and upstream.sha_a in message
        assert "marker" in message and "fetch-librelane-corpora.sh" in message


@pytest.mark.parametrize("move", ["head", "marker", "removed"])
def test_a_saved_corpus_is_reverified_against_its_own_path(
    tmp_path, upstream, pins, move
):
    # ``status`` on a saved object is a snapshot of resolution time; the
    # provenance block must reflect the cache as it is at the call.
    cache = seed_cache(upstream, tmp_path, "metrics")
    held = lc.resolve_corpus("metrics", repo=tmp_path, pins=pins)
    assert held.status == "ok"
    expected = lc.corpus_provenance("metrics", repo=tmp_path, pins=pins)
    assert lc.corpus_provenance(held) == expected

    if move == "head":
        git(cache, "checkout", "-q", "--detach", upstream.sha_b)
        error, message = lc.LibrelaneCorpusPinMismatch, "checkout is at"
    elif move == "marker":
        (cache / lc.MARKER).write_text(upstream.sha_b + "\n", encoding="utf-8")
        error, message = lc.LibrelaneCorpusPinMismatch, "marker records"
    else:
        shutil.rmtree(cache)
        error, message = lc.LibrelaneCorpusNotFetched, "is not fetched"
    assert held.status == "ok"  # the saved snapshot is unchanged ...
    with pytest.raises(error, match=message):
        lc.corpus_provenance(held)  # ... and not believed

    if move == "head":  # the check follows the disk, so recovery is seen too
        git(cache, "checkout", "-q", "--detach", upstream.sha_a)
        assert lc.corpus_provenance(held) == expected
    elif move == "marker":
        (cache / lc.MARKER).write_text(upstream.sha_a + "\n", encoding="utf-8")
        assert lc.corpus_provenance(held) == expected


def test_a_saved_corpus_keeps_its_own_candidate_when_it_moves(
    tmp_path, upstream, pins, monkeypatch
):
    # Re-resolving would silently switch to the other, still-pinned cache and
    # attest *its* path; the object names a path, and that path is judged.
    shared = seed_cache(upstream, tmp_path / "shared", "metrics")
    other = seed_cache(upstream, tmp_path / "checkout", "metrics")
    monkeypatch.setenv("KLT_LIBRELANE_CORPORA_DIR", str(shared.parent))
    held = lc.resolve_corpus("metrics", repo=tmp_path / "checkout", pins=pins)
    assert held.path == shared
    git(shared, "checkout", "-q", "--detach", upstream.sha_b)
    with pytest.raises(lc.LibrelaneCorpusPinMismatch):
        lc.corpus_provenance(held)
    # A fresh resolution falls through to the correct cache, as before.
    fresh = lc.resolve_corpus("metrics", repo=tmp_path / "checkout", pins=pins)
    assert fresh.path == other
    assert lc.corpus_provenance(fresh)["path"] == str(other)


def test_a_marker_that_disagrees_with_head_is_a_mismatch_even_at_the_pin(
    tmp_path, upstream, pins
):
    seed_cache(upstream, tmp_path, "metrics", marker="0" * 40)  # HEAD is the pin
    corpus = lc.resolve_corpus("metrics", repo=tmp_path, pins=pins)
    assert (corpus.status, corpus.head_commit) == ("mismatch", upstream.sha_a)
    with pytest.raises(
        lc.LibrelaneCorpusPinMismatch, match="marker records " + "0" * 40
    ):
        lc.corpus_root("metrics", repo=tmp_path, pins=pins)


def test_a_marker_without_a_checkout_is_not_trusted(tmp_path, upstream, pins):
    corpus = tmp_path / lc.CACHE_DIR / "metrics"
    corpus.mkdir(parents=True)
    (corpus / lc.MARKER).write_text(upstream.sha_a + "\n", encoding="utf-8")
    resolved = lc.resolve_corpus("metrics", repo=tmp_path, pins=pins)
    assert (resolved.status, resolved.head_commit) == ("mismatch", None)
    with pytest.raises(lc.LibrelaneCorpusPinMismatch, match="HEAD cannot be read"):
        lc.corpus_root("metrics", repo=tmp_path, pins=pins)


def test_the_enclosing_checkouts_head_is_never_mistaken_for_the_cache_s(tmp_path):
    # The cache lives inside the checkout, so asking git about the cache
    # directory without naming its .git would report the CHECKOUT's HEAD.
    repo = tmp_path / "checkout"
    repo.mkdir()
    git(repo, "init", "-q")
    git(repo, "commit", "-q", "--allow-empty", "--no-verify", "-m", "init")
    outer = git(repo, "rev-parse", "HEAD")
    pins = {"metrics": lc.CorpusPin("metrics", "file:///unused", outer)}
    cache = repo / lc.CACHE_DIR / "metrics"
    cache.mkdir(parents=True)
    (cache / lc.MARKER).write_text(outer + "\n", encoding="utf-8")
    corpus = lc.resolve_corpus("metrics", repo=repo, pins=pins)
    assert (corpus.status, corpus.head_commit) == ("mismatch", None)


def test_a_cache_cannot_be_verified_without_git(tmp_path, upstream, pins, monkeypatch):
    seeded = seed_cache(upstream, tmp_path, "metrics")
    monkeypatch.setenv("PATH", "")
    corpus = lc.resolve_corpus("metrics", repo=tmp_path, pins=pins)
    assert (corpus.status, corpus.head_commit, corpus.path) == (
        "mismatch",
        None,
        seeded,
    )
    with pytest.raises(lc.LibrelaneCorpusPinMismatch, match="git is not on PATH"):
        lc.corpus_root("metrics", repo=tmp_path, pins=pins)
    assert (
        lc.resolve_corpus("step-unit-tests", repo=tmp_path, pins=pins).status
        == "absent"
    )


# --- resolution: where the cache is looked up -------------------------------


@pytest.fixture
def main_checkout(tmp_path):
    main_repo = tmp_path / "main"
    main_repo.mkdir()
    git(main_repo, "init", "-q")
    git(main_repo, "commit", "-q", "--allow-empty", "--no-verify", "-m", "init")
    return main_repo


def test_the_override_wins_and_a_relative_one_resolves_from_the_cwd(
    tmp_path, upstream, monkeypatch, pins
):
    seed_cache(upstream, tmp_path / "checkout", "metrics", at=upstream.sha_b)
    override = seed_cache(upstream, tmp_path / "shared", "metrics")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("KLT_LIBRELANE_CORPORA_DIR", "shared/.cache/librelane-corpora")
    corpus = lc.resolve_corpus("metrics", repo=tmp_path / "checkout", pins=pins)
    assert corpus.status == "ok"
    assert corpus.path == override


@pytest.mark.parametrize("how", ["other-commit", "moved-head"])
def test_a_stale_override_falls_through_to_the_checkout_cache(
    tmp_path, upstream, monkeypatch, pins, how
):
    if how == "other-commit":
        stale = seed_cache(upstream, tmp_path / "shared", "metrics", at=upstream.sha_b)
    else:  # the marker still says A, but the tree under it is B
        stale = seed_cache(upstream, tmp_path / "shared", "metrics")
        git(stale, "checkout", "-q", "--detach", upstream.sha_b)
    monkeypatch.setenv("KLT_LIBRELANE_CORPORA_DIR", str(stale.parent))
    # Nothing else: the stale override is what gets reported.
    only = lc.resolve_corpus("metrics", repo=tmp_path / "checkout", pins=pins)
    assert (only.status, only.path) == ("mismatch", stale)

    local = seed_cache(upstream, tmp_path / "checkout", "metrics")
    corpus = lc.resolve_corpus("metrics", repo=tmp_path / "checkout", pins=pins)
    assert (corpus.status, corpus.path) == ("ok", local)


def test_the_checkouts_own_cache_wins_over_the_shared_one(
    main_checkout, upstream, pins
):
    repo = main_checkout / ".loom/worktrees/worker"
    git(main_checkout, "worktree", "add", "-q", "--detach", str(repo))
    seed_cache(upstream, main_checkout, "metrics", at=upstream.sha_b)
    local = seed_cache(upstream, repo, "metrics")
    assert lc.corpus_root("metrics", repo=repo, pins=pins) == local


def test_a_loom_worktree_shares_the_main_checkouts_cache(main_checkout, upstream, pins):
    repo = main_checkout / ".loom/worktrees/repo/pr-8207"
    git(main_checkout, "worktree", "add", "-q", "--detach", str(repo))
    shared = seed_cache(upstream, main_checkout, "step-unit-tests")
    assert lc.corpus_root("step-unit-tests", repo=repo, pins=pins) == shared


def test_a_stale_worktree_cache_falls_back_to_the_shared_one(
    main_checkout, upstream, pins
):
    repo = main_checkout / ".loom/worktrees/worker"
    git(main_checkout, "worktree", "add", "-q", "--detach", str(repo))
    moved = seed_cache(upstream, repo, "metrics")
    git(moved, "checkout", "-q", "--detach", upstream.sha_b)
    shared = seed_cache(upstream, main_checkout, "metrics")
    assert lc.corpus_root("metrics", repo=repo, pins=pins) == shared
