"""``helpers/librelane_corpus.py``: cache resolution + skip gate (issue #8207).

Offline only: the cache is laid down as a marker file under ``tmp_path``,
never fetched. Proves the skip path, the resolved-path path and the
pin-mismatch report, that the real pin file is read the same way by the
helper and by ``scripts/fetch-librelane-corpora.sh``, and -- against a
local ``file://`` repository -- the script's own fetch, idempotent re-run,
pin-move refetch and fail-closed paths.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from helpers import librelane_corpus as lc

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts" / "fetch-librelane-corpora.sh"
PIN_FILE = REPO / "scripts" / "librelane-corpora-pins.env"


@pytest.fixture(autouse=True)
def clear_host_override(monkeypatch):
    monkeypatch.delenv("KLT_LIBRELANE_CORPORA_DIR", raising=False)


@pytest.fixture
def pins():
    return lc.load_pins(PIN_FILE)


def _seed(root: Path, name: str, commit: str) -> Path:
    """Lay down a corpus cache at ``root`` whose marker records ``commit``."""
    corpus = root / lc.CACHE_DIR / name
    corpus.mkdir(parents=True)
    (corpus / lc.MARKER).write_text(commit + "\n", encoding="utf-8")
    return corpus


# --- the pin file -----------------------------------------------------------


def test_the_real_pin_file_pins_the_three_corpora(pins):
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


@pytest.mark.parametrize(
    "text",
    [
        "LIBRELANE_TOY_URL=https://example.invalid/toy.git\n",  # no commit
        "LIBRELANE_TOY_COMMIT=" + "ab" * 20 + "\n",  # no url
        "LIBRELANE_TOY_URL=https://example.invalid/toy.git\nLIBRELANE_TOY_COMMIT=abc\n",
        "LIBRELANE_TOY_URL=https://example.invalid/toy.git\nLIBRELANE_TOY_COMMIT="
        + "AB" * 20
        + "\n",
        "LIBRELANE_TOY_URL=git@example.invalid:toy.git\nLIBRELANE_TOY_COMMIT="
        + "ab" * 20
        + "\n",
        "LIBRELANE_TOY_URL=\nLIBRELANE_TOY_COMMIT=" + "ab" * 20 + "\n",
        "LIBRELANE_TOY_URL=https://example.invalid/toy.git\nLIBRELANE_TOY_URL=https://x.invalid/\n"
        "LIBRELANE_TOY_COMMIT=" + "ab" * 20 + "\n",
        "LIBRELANE_TOY_URL=https://example.invalid/toy.git\nLIBRELANE_TOY_COMMIT="
        + "ab" * 20
        + "\n"
        "LIBRELANE_TOY_LICENCE=MIT\n",
        "LIBRELANE_TOY_URL=https://example.invalid/toy.git\nLIBRELANE_TOY_COMMIT="
        + "ab" * 20
        + "\n"
        " TOY_BRANCH=main\n",
    ],
)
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


def test_present_cache_resolves_and_does_not_skip(tmp_path, pins):
    seeded = _seed(tmp_path, "metrics", pins["metrics"].commit)
    assert lc.corpus_root("metrics", repo=tmp_path, pins=pins) == seeded
    assert (
        lc.requires_corpus("metrics", repo=tmp_path, pins=pins).kwargs["condition"]
        is False
    )
    corpus = lc.resolve_corpus("metrics", repo=tmp_path, pins=pins)
    assert corpus.status == "ok"
    assert lc.corpus_provenance(corpus) == {
        "corpus": "metrics",
        "url": pins["metrics"].url,
        "commit": pins["metrics"].commit,
        "branch": pins["metrics"].branch,
        "path": str(seeded),
    }


def test_a_stale_cache_is_reported_and_never_tested(tmp_path, pins):
    _seed(tmp_path, "metrics", "0" * 40)
    corpus = lc.resolve_corpus("metrics", repo=tmp_path, pins=pins)
    assert corpus.status == "mismatch"
    assert corpus.fetched_commit == "0" * 40
    # Not a skip: a silent skip would hide the stale pin; the path accessor
    # refuses instead, so a test that reaches it fails with the remedy.
    assert (
        lc.requires_corpus("metrics", repo=tmp_path, pins=pins).kwargs["condition"]
        is False
    )
    with pytest.raises(lc.LibrelaneCorpusPinMismatch) as excinfo:
        lc.corpus_root("metrics", repo=tmp_path, pins=pins)
    message = str(excinfo.value)
    assert "0" * 40 in message
    assert pins["metrics"].commit in message
    assert "fetch-librelane-corpora.sh" in message


def test_an_unknown_corpus_name_is_rejected(tmp_path, pins):
    with pytest.raises(KeyError, match="nope"):
        lc.resolve_corpus("nope", repo=tmp_path, pins=pins)


# --- resolution: where the cache is looked up -------------------------------


def _git(cwd: Path, *args: str) -> str:
    identity = ["-c", "user.name=klt", "-c", "user.email=klt@example.invalid"]
    r = subprocess.run(
        ["git", *identity, *args], cwd=cwd, check=True, capture_output=True, text=True
    )
    return r.stdout.strip()


@pytest.fixture
def main_checkout(tmp_path):
    if shutil.which("git") is None:
        pytest.skip("requires git")
    main_repo = tmp_path / "main"
    main_repo.mkdir()
    _git(main_repo, "init", "-q")
    _git(main_repo, "commit", "-q", "--allow-empty", "--no-verify", "-m", "init")
    return main_repo


def test_the_override_wins_and_a_relative_one_resolves_from_the_cwd(
    tmp_path, monkeypatch, pins
):
    _seed(tmp_path / "checkout", "metrics", "0" * 40)
    override = _seed(tmp_path / "shared", "metrics", pins["metrics"].commit)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("KLT_LIBRELANE_CORPORA_DIR", "shared/.cache/librelane-corpora")
    corpus = lc.resolve_corpus("metrics", repo=tmp_path / "checkout", pins=pins)
    assert corpus.status == "ok"
    assert corpus.path == override


def test_a_stale_override_falls_through_to_the_checkout_cache(
    tmp_path, monkeypatch, pins
):
    stale = _seed(tmp_path / "shared", "metrics", "0" * 40)
    monkeypatch.setenv("KLT_LIBRELANE_CORPORA_DIR", str(stale.parent))
    # Nothing else: the stale override is what gets reported.
    only = lc.resolve_corpus("metrics", repo=tmp_path / "checkout", pins=pins)
    assert only.status == "mismatch"
    assert only.path == stale

    local = _seed(tmp_path / "checkout", "metrics", pins["metrics"].commit)
    corpus = lc.resolve_corpus("metrics", repo=tmp_path / "checkout", pins=pins)
    assert corpus.status == "ok"
    assert corpus.path == local


def test_the_checkouts_own_cache_wins_over_the_shared_one(main_checkout, pins):
    repo = main_checkout / ".loom/worktrees/worker"
    _git(main_checkout, "worktree", "add", "-q", "--detach", str(repo))
    _seed(main_checkout, "metrics", "0" * 40)
    local = _seed(repo, "metrics", pins["metrics"].commit)
    assert lc.corpus_root("metrics", repo=repo, pins=pins) == local


def test_a_loom_worktree_shares_the_main_checkouts_cache(main_checkout, pins):
    repo = main_checkout / ".loom/worktrees/repo/pr-8207"
    _git(main_checkout, "worktree", "add", "-q", "--detach", str(repo))
    shared = _seed(main_checkout, "step-unit-tests", pins["step-unit-tests"].commit)
    assert lc.corpus_root("step-unit-tests", repo=repo, pins=pins) == shared


def test_a_stale_worktree_cache_falls_back_to_the_shared_one(main_checkout, pins):
    repo = main_checkout / ".loom/worktrees/worker"
    _git(main_checkout, "worktree", "add", "-q", "--detach", str(repo))
    _seed(repo, "metrics", "0" * 40)
    shared = _seed(main_checkout, "metrics", pins["metrics"].commit)
    assert lc.corpus_root("metrics", repo=repo, pins=pins) == shared


def test_without_git_only_the_checkout_cache_is_seen(tmp_path, monkeypatch, pins):
    repo = tmp_path / "checkout"
    monkeypatch.setenv("PATH", "")
    assert lc.resolve_corpus("metrics", repo=repo, pins=pins).status == "absent"
    local = _seed(repo, "metrics", pins["metrics"].commit)
    assert lc.corpus_root("metrics", repo=repo, pins=pins) == local


# --- the script reads the same pins -----------------------------------------


def test_check_reports_the_helper_s_pins_and_fetches_nothing(tmp_path, pins):
    env = {**os.environ, "KLT_LIBRELANE_CORPORA_DIR": str(tmp_path / "cache")}
    r = subprocess.run(
        ["bash", str(SCRIPT), "--check"], env=env, capture_output=True, text=True
    )
    assert r.returncode == 1, r.stderr
    assert r.stderr == ""
    reported = dict(line.split(": ", 1) for line in r.stdout.splitlines())
    assert reported == {
        name: f"missing (pinned {pin.commit})" for name, pin in pins.items()
    }
    assert not (tmp_path / "cache").exists()


# --- the script, end to end against a local file:// repository --------------


@pytest.fixture
def toy(tmp_path):
    """A checkout-shaped tmp tree holding a copy of the script, a pin file
    beside it and a two-commit local ``file://`` repository to fetch from."""
    if shutil.which("git") is None or shutil.which("bash") is None:
        pytest.skip("requires git and bash")
    src = tmp_path / "upstream"
    src.mkdir()
    _git(src, "init", "-q")
    (src / "f.txt").write_text("a\n", encoding="utf-8")
    _git(src, "add", "-A")
    _git(src, "commit", "-q", "-m", "a")
    sha_a = _git(src, "rev-parse", "HEAD")
    (src / "f.txt").write_text("b\n", encoding="utf-8")
    _git(src, "add", "-A")
    _git(src, "commit", "-q", "-m", "b")
    sha_b = _git(src, "rev-parse", "HEAD")

    checkout = tmp_path / "checkout"
    scripts = checkout / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy(SCRIPT, scripts / "fetch-librelane-corpora.sh")
    pin = scripts / "librelane-corpora-pins.env"
    cache = checkout / ".cache" / "librelane-corpora"

    def write_pin(commit: str, url: str = f"file://{src}") -> None:
        pin.write_text(
            f"LIBRELANE_TOY_URL={url}\nLIBRELANE_TOY_COMMIT={commit}\n",
            encoding="utf-8",
        )

    def run(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(scripts / "fetch-librelane-corpora.sh"), *args],
            capture_output=True,
            text=True,
        )

    write_pin(sha_a)
    return SimpleNamespace(
        src=src, sha_a=sha_a, sha_b=sha_b, cache=cache, run=run, write_pin=write_pin
    )


def _marker(toy, name="toy") -> str:
    return (toy.cache / name / ".fetched-commit").read_text(encoding="utf-8").strip()


def test_script_fetches_the_pinned_commit_and_re_runs_as_a_no_op(toy):
    first = toy.run()
    assert first.returncode == 0, first.stderr
    dest = toy.cache / "toy"
    assert _marker(toy) == toy.sha_a
    assert (dest / "f.txt").read_text(encoding="utf-8") == "a\n"
    assert f"toy: {dest} @ {toy.sha_a}" in first.stdout
    assert toy.sha_b not in first.stdout

    # The source is gone: a second run can only succeed by not fetching.
    shutil.rmtree(toy.src)
    again = toy.run()
    assert again.returncode == 0, again.stderr
    assert f"toy: {dest} @ {toy.sha_a} (already present" in again.stdout
    check = toy.run("--check")
    assert check.returncode == 0, check.stderr
    assert f"toy: present @ {toy.sha_a}" in check.stdout


def test_script_refetches_when_the_pin_moves(toy):
    assert toy.run().returncode == 0
    toy.write_pin(toy.sha_b)
    moved = toy.run()
    assert moved.returncode == 0, moved.stderr
    assert _marker(toy) == toy.sha_b
    assert (toy.cache / "toy" / "f.txt").read_text(encoding="utf-8") == "b\n"
    assert f"toy: {toy.cache / 'toy'} @ {toy.sha_b}" in moved.stdout
    # --check names the stale cache instead of testing it silently.
    (toy.cache / "toy" / ".fetched-commit").write_text(
        toy.sha_a + "\n", encoding="utf-8"
    )
    check = toy.run("--check")
    assert check.returncode == 1
    assert f"toy: stale @ {toy.sha_a} (pinned {toy.sha_b})" in check.stdout


def test_script_force_refetches_an_unchanged_pin(toy):
    assert toy.run().returncode == 0
    forced = toy.run("--force")
    assert forced.returncode == 0, forced.stderr
    assert f"toy: {toy.cache / 'toy'} @ {toy.sha_a}" in forced.stdout
    assert "already present" not in forced.stdout


def test_script_fails_closed_when_the_fetch_cannot_complete(toy):
    toy.write_pin(toy.sha_a, url="file:///nonexistent-8207/upstream.git")
    r = toy.run()
    assert r.returncode == 1
    assert "error: failed to fetch" in r.stderr
    assert not (toy.cache / "toy").exists()
    assert list(toy.cache.glob(".tmp-*")) == []


def test_script_refuses_a_bad_pin_before_any_fetch(toy):
    shutil.rmtree(toy.src)  # any fetch would fail: the error must be the pin's
    pin = toy.cache.parent.parent / "scripts" / "librelane-corpora-pins.env"
    for text in (
        f"LIBRELANE_TOY_URL=file://{toy.src}\nLIBRELANE_TOY_COMMIT=abc\n",
        f"LIBRELANE_TOY_URL=file://{toy.src}\nLIBRELANE_TOY_COMMIT={toy.sha_a}\n"
        "LIBRELANE_TOY_LICENCE=MIT\n",
        f"LIBRELANE_TOY_COMMIT={toy.sha_a}\n",
        "",
    ):
        pin.write_text(text, encoding="utf-8")
        r = toy.run()
        assert r.returncode == 1, text
        assert "error:" in r.stderr and "librelane-corpora-pins.env" in r.stderr, (
            r.stderr
        )
        assert "failed to fetch" not in r.stderr
        assert not (toy.cache / "toy").exists()


def test_script_rejects_unknown_arguments(toy):
    r = toy.run("--nonsense")
    assert r.returncode == 2
    assert "unknown argument" in r.stderr
    assert not toy.cache.exists()
