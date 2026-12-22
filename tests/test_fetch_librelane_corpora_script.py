"""``scripts/fetch-librelane-corpora.sh`` end to end (issue #8207).

Offline: the script fetches from a local ``file://`` repository under
``tmp_path`` (two commits, ``helpers/librelane_corpus_fixtures.py``). It
covers the fetch, the idempotent re-run, the pin-move refetch, ``--force``,
the fail-closed paths and -- the regression this file exists for -- a cache
whose checkout ``HEAD`` moved while the untracked marker stayed put, which the
script must report ``stale`` and refetch rather than trust. The same pin
file must also mean the same thing to the script and to the Python helper
(``test_librelane_corpus_helper.py`` covers the helper's side).
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from helpers import librelane_corpus as lc
from helpers.librelane_corpus_fixtures import MALFORMED_PINS, git, make_upstream

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "scripts" / "fetch-librelane-corpora.sh"

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None or shutil.which("bash") is None,
    reason="requires git and bash",
)


@pytest.fixture(autouse=True)
def clear_host_override(monkeypatch):
    monkeypatch.delenv("KLT_LIBRELANE_CORPORA_DIR", raising=False)


@pytest.fixture
def toy(tmp_path):
    """A checkout-shaped tmp tree holding a copy of the script, a pin file
    beside it (pinned to commit A) and the local upstream to fetch from."""
    up = make_upstream(tmp_path / "upstream")
    checkout = tmp_path / "checkout"
    scripts = checkout / "scripts"
    scripts.mkdir(parents=True)
    shutil.copy(SCRIPT, scripts / "fetch-librelane-corpora.sh")
    pin = scripts / "librelane-corpora-pins.env"

    def write_pin(commit: str, url: str = up.url) -> None:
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

    write_pin(up.sha_a)
    return SimpleNamespace(
        src=up.path,
        sha_a=up.sha_a,
        sha_b=up.sha_b,
        cache=checkout / ".cache" / "librelane-corpora",
        pin=pin,
        run=run,
        write_pin=write_pin,
    )


def _marker(toy, name="toy") -> str:
    return (toy.cache / name / ".fetched-commit").read_text(encoding="utf-8").strip()


def _head(toy, name="toy") -> str:
    return git(toy.cache / name, "rev-parse", "HEAD")


def _f(toy) -> str:
    return (toy.cache / "toy" / "f.txt").read_text(encoding="utf-8")


# --- the script reads the same pins -----------------------------------------


def test_check_reports_the_helper_s_pins_and_fetches_nothing(tmp_path):
    pins = lc.load_pins(REPO / "scripts" / "librelane-corpora-pins.env")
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


@pytest.mark.parametrize("text", [*MALFORMED_PINS, ""])
def test_script_rejects_every_pin_file_parse_pins_rejects(toy, text):
    # Any fetch would fail (the source is gone), so the error must be the pin's.
    shutil.rmtree(toy.src)
    toy.pin.write_text(text, encoding="utf-8")
    for args in ([], ["--check"]):
        r = toy.run(*args)
        assert r.returncode == 1, (text, args, r.stdout)
        assert "error:" in r.stderr and "librelane-corpora-pins.env" in r.stderr, (
            r.stderr
        )
        assert "failed to fetch" not in r.stderr
        assert not toy.cache.exists()


def test_script_tolerates_what_parse_pins_tolerates(toy):
    text = (
        "# a comment = with an equals sign\r\n"
        "\r\n"
        "\t\r\n"
        f"LIBRELANE_TOY_URL=file://{toy.src}\r\n"
        f"LIBRELANE_TOY_COMMIT={toy.sha_a}\r\n"
        "LIBRELANE_TOY_BRANCH=main\r\n"
    )
    assert lc.parse_pins(text)["toy"].commit == toy.sha_a
    toy.pin.write_text(text, encoding="utf-8")
    r = toy.run("--check")
    assert (r.returncode, r.stderr) == (1, "")
    assert r.stdout == f"toy: missing (pinned {toy.sha_a})\n"


# --- fetch, re-run, pin move, --force ---------------------------------------


def test_script_fetches_the_pinned_commit_and_re_runs_as_a_no_op(toy):
    first = toy.run()
    assert first.returncode == 0, first.stderr
    dest = toy.cache / "toy"
    assert _marker(toy) == toy.sha_a == _head(toy)
    assert _f(toy) == "a\n"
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
    # --check names the cache that is genuinely at the old pin, fetching nothing.
    check = toy.run("--check")
    assert check.returncode == 1
    assert f"toy: stale @ {toy.sha_a} (pinned {toy.sha_b})" in check.stdout
    assert _f(toy) == "a\n"
    moved = toy.run()
    assert moved.returncode == 0, moved.stderr
    assert _marker(toy) == toy.sha_b == _head(toy)
    assert _f(toy) == "b\n"
    assert f"toy: {toy.cache / 'toy'} @ {toy.sha_b}" in moved.stdout


def test_script_force_refetches_an_unchanged_pin(toy):
    assert toy.run().returncode == 0
    forced = toy.run("--force")
    assert forced.returncode == 0, forced.stderr
    assert f"toy: {toy.cache / 'toy'} @ {toy.sha_a}" in forced.stdout
    assert "already present" not in forced.stdout


# --- the checkout's real HEAD, not the marker, decides ----------------------


def test_a_moved_head_with_an_intact_marker_is_stale_and_refetched(toy):
    assert toy.run().returncode == 0
    cache = toy.cache / "toy"
    git(cache, "fetch", "-q", "--depth", "1", f"file://{toy.src}", toy.sha_b)
    git(cache, "checkout", "-q", "--detach", toy.sha_b)  # the tree moves ...
    assert _marker(toy) == toy.sha_a and _f(toy) == "b\n"  # ... the marker doesn't

    check = toy.run("--check")
    assert check.returncode == 1, check.stdout
    assert check.stdout == (
        f"toy: stale @ {toy.sha_b} (pinned {toy.sha_a}; marker records {toy.sha_a})\n"
    )
    # A plain run neither reports "already present" nor leaves the wrong tree.
    plain = toy.run()
    assert plain.returncode == 0, plain.stderr
    assert "already present" not in plain.stdout
    assert (
        f"present at {toy.sha_b} (marker records {toy.sha_a}); refetching"
        in plain.stdout
    )
    assert _f(toy) == "a\n" and _head(toy) == toy.sha_a == _marker(toy)
    assert toy.run("--check").returncode == 0


def test_a_marker_that_disagrees_with_an_at_pin_head_is_stale(toy):
    assert toy.run().returncode == 0
    (toy.cache / "toy" / ".fetched-commit").write_text(
        "0" * 40 + "\n", encoding="utf-8"
    )
    check = toy.run("--check")
    assert check.returncode == 1
    assert (
        f"stale @ {toy.sha_a} (pinned {toy.sha_a}; marker records {'0' * 40})"
        in check.stdout
    )


def test_a_marker_without_a_checkout_is_stale_and_refetched(toy):
    assert toy.run().returncode == 0
    shutil.rmtree(toy.cache / "toy" / ".git")
    check = toy.run("--check")
    assert check.returncode == 1
    assert (
        f"toy: stale @ unknown (pinned {toy.sha_a}; marker records {toy.sha_a})"
        in check.stdout
    )
    assert toy.run().returncode == 0
    assert _head(toy) == toy.sha_a
    assert toy.run("--check").returncode == 0


def test_the_enclosing_checkouts_head_is_never_mistaken_for_the_cache_s(toy):
    # The cache sits inside the checkout: without --git-dir, git run in the
    # cache directory would walk up and report the CHECKOUT's HEAD.
    checkout = toy.cache.parent.parent
    git(checkout, "init", "-q")
    git(checkout, "commit", "-q", "--allow-empty", "--no-verify", "-m", "outer")
    toy.write_pin(git(checkout, "rev-parse", "HEAD"))
    corpus = toy.cache / "toy"
    corpus.mkdir(parents=True)
    (corpus / ".fetched-commit").write_text(git(checkout, "rev-parse", "HEAD") + "\n")
    check = toy.run("--check")
    assert check.returncode == 1
    assert "stale @ unknown" in check.stdout


# --- failure and usage paths ------------------------------------------------


def test_script_fails_closed_when_the_fetch_cannot_complete(toy):
    toy.write_pin(toy.sha_a, url="file:///nonexistent-8207/upstream.git")
    r = toy.run()
    assert r.returncode == 1
    assert "error: failed to fetch" in r.stderr
    assert not (toy.cache / "toy").exists()
    assert list(toy.cache.glob(".tmp-*")) == []


def test_a_failed_refetch_leaves_the_existing_cache_alone(toy):
    assert toy.run().returncode == 0
    toy.write_pin(toy.sha_a, url="file:///nonexistent-8207/upstream.git")
    r = toy.run("--force")
    assert r.returncode == 1 and "error: failed to fetch" in r.stderr
    assert _head(toy) == toy.sha_a == _marker(toy)
    assert list(toy.cache.glob(".tmp-*")) == []


def test_script_rejects_unknown_arguments(toy):
    r = toy.run("--nonsense")
    assert r.returncode == 2
    assert "unknown argument" in r.stderr
    assert not toy.cache.exists()
