"""Shared resolution of the fetched LibreLane corpora cache (issue #8207).

``scripts/fetch-librelane-corpora.sh`` fetches the LibreLane public test
corpora at pinned commits into the gitignored ``.cache/librelane-corpora/``.
This module is the test suite's one way to find that cache and to skip
cleanly when it is absent -- the same real-input-gated shape as the
real-binary oracle tests (``helpers/tool_probes.py``, ``tests/README.md``):
absence is a skip with a specific reason, never a failure, so a host without
the cache (CI does not fetch the corpora) stays green.

The pins come from the one file the script reads too,
``scripts/librelane-corpora-pins.env``, parsed here with the same rules, so
a test and the fetch cannot disagree about what "pinned" means.

Typical use::

    from helpers.librelane_corpus import (
        corpus_provenance, corpus_root, requires_corpus)

    @requires_corpus("step-unit-tests")
    def test_something(record_property):
        root = corpus_root("step-unit-tests")
        record_property(
            "librelane_corpus",
            json.dumps(corpus_provenance("step-unit-tests"), sort_keys=True))
        ...

"At the pin" means BOTH the cache's ``.fetched-commit`` marker and its
checkout's real ``HEAD`` (``git rev-parse HEAD``, read from the cache's own
``.git``) equal the pin -- the same test the script applies. The marker is
untracked, so it survives a ``git checkout`` inside the cache that moves the
tree: trusting it alone would hand out files from another commit under the
pinned commit's provenance.

Resolution order for the cache root -- the first candidate at the pin wins:

1. ``$KLT_LIBRELANE_CORPORA_DIR`` (resolved to an absolute path; the same
   variable the fetch script honours),
2. ``<checkout>/.cache/librelane-corpora`` in the active checkout (``repo``,
   this repo by default),
3. that directory in the checkout this worktree hangs off: a Loom worktree
   under ``.loom/worktrees/`` shares the main checkout's gitignored cache.

A cache that is not at the pin -- a marker for another commit, a checkout
whose HEAD moved under an intact marker, or a HEAD that cannot be read (no
``.git``, or no git on PATH) -- is never used, and never skipped over
silently: ``resolve_corpus`` reports ``status="mismatch"``, the skip gate does
not skip, and ``corpus_root`` / ``corpus_provenance`` raise -- so a stale
cache fails the test with the remedy in the message instead of testing
unpinned data. ``corpus_provenance`` given a ``Corpus`` saved earlier checks
that object's path again at the call, so resolving once and attesting per
test is safe: a cache that moved in between raises. Not detected: uncommitted
edits to the working tree under an at-pin HEAD (``--force`` refetches), and
a cache that moves after a call has returned.
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from helpers.ihp_sg13g2_root import _shared_checkout

#: This checkout's root (``tests/helpers/`` is two levels down).
REPO_ROOT = Path(__file__).resolve().parents[2]

#: The one place the pins live; ``scripts/fetch-librelane-corpora.sh`` reads it too.
PIN_FILE = REPO_ROOT / "scripts" / "librelane-corpora-pins.env"

#: Cache location relative to a checkout root (gitignored).
CACHE_DIR = Path(".cache/librelane-corpora")

#: Written by the fetch script into each corpus directory with its verified HEAD.
MARKER = ".fetched-commit"

#: Cache-root override; the fetch script honours the same variable.
OVERRIDE = "KLT_LIBRELANE_CORPORA_DIR"

FETCH_SCRIPT = "scripts/fetch-librelane-corpora.sh"

OK = "ok"
ABSENT = "absent"
MISMATCH = "mismatch"

#: ``LIBRELANE_<corpus dir, uppercased, '-' -> '_'>_<FIELD>``, as the script's
#: ``validate_pins`` accepts it.
_KEY = re.compile(r"^LIBRELANE_([A-Z0-9_]+)_(URL|COMMIT|BRANCH)$")
_COMMIT = re.compile(r"[0-9a-f]{40}")
_URL = re.compile(r"(?:https|file)://")


class PinFileError(ValueError):
    """The pin file is missing or malformed (the fetch script fails on it too)."""


class LibrelaneCorpusNotFetched(RuntimeError):
    """No cache records the corpus at its pin: run the fetch script."""


class LibrelaneCorpusPinMismatch(RuntimeError):
    """A cache records a commit other than the pin: re-run the fetch script."""


@dataclass(frozen=True)
class CorpusPin:
    """One corpus's pinned source: its cache directory name, URL and commit."""

    name: str
    url: str
    commit: str
    branch: str | None = None


@dataclass(frozen=True)
class Corpus:
    """What this host holds for one corpus.

    ``status`` is ``ok`` (the cache at ``path`` is at the pin: its marker
    and its checkout's HEAD both equal the pinned commit), ``absent`` (no
    candidate has a marker; ``path`` is where the fetch would put it) or
    ``mismatch`` (``path`` has a marker but is not at the pin).
    ``fetched_commit`` is what the marker records; ``head_commit`` is what the
    checkout's real HEAD is, or ``None`` when it cannot be read.

    Every field is a snapshot of the cache when ``resolve_corpus`` read it;
    the cache can move afterwards. ``corpus_provenance`` therefore re-checks
    ``path`` against ``pin`` instead of believing a saved ``status``.
    """

    name: str
    pin: CorpusPin
    path: Path
    status: str
    fetched_commit: str | None
    head_commit: str | None = None


def parse_pins(text: str, *, source: str = "<pins>") -> dict[str, CorpusPin]:
    """Parse the pin file's text under the script's ``validate_pins`` rules:
    ``KEY=VALUE`` lines, ``#`` comments, blank and CRLF-terminated lines
    tolerated; an unknown key, a duplicate, an empty value, a non-URL, a
    corpus without ``_COMMIT`` or a malformed commit is an error."""
    fields: dict[str, dict[str, str]] = {}
    seen: set[str] = set()
    for raw in text.splitlines():
        key, sep, value = raw.rstrip("\r").partition("=")
        if not key.strip() or key.startswith("#"):
            continue
        match = _KEY.fullmatch(key)
        if not sep or match is None:
            raise PinFileError(f"{source}: unknown key {key!r}")
        if not value:
            raise PinFileError(f"{source}: empty value for {key}")
        if key in seen:
            raise PinFileError(f"{source}: duplicate key {key}")
        seen.add(key)
        name = match[1].lower().replace("_", "-")
        fields.setdefault(name, {})[match[2]] = value
    pins: dict[str, CorpusPin] = {}
    for name, field in fields.items():
        url, commit = field.get("URL", ""), field.get("COMMIT", "")
        if not url or not commit:
            raise PinFileError(f"{source}: corpus {name!r} needs _URL and _COMMIT")
        if not _URL.match(url):
            raise PinFileError(
                f"{source}: {name} _URL must be an https:// or file:// URL"
            )
        if not _COMMIT.fullmatch(commit):
            raise PinFileError(f"{source}: {name} _COMMIT must be 40 lower-case hex")
        pins[name] = CorpusPin(name, url, commit, field.get("BRANCH"))
    return pins


def load_pins(pin_file: Path | None = None) -> dict[str, CorpusPin]:
    """The pinned corpora, from the repo's pin file unless ``pin_file`` says
    otherwise, keyed by cache directory name."""
    path = PIN_FILE if pin_file is None else Path(pin_file)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise PinFileError(
            f"{path}: cannot read the pin file ({exc.strerror})"
        ) from exc
    return parse_pins(text, source=str(path))


def _cache_roots(repo: Path) -> list[Path]:
    """Cache roots that may hold a corpus directory, most specific first."""
    override = os.environ.get(OVERRIDE)
    repo = repo.resolve()
    roots = [Path(override).resolve()] if override else []
    roots.append(repo / CACHE_DIR)
    shared = _shared_checkout(repo)
    if shared is not None and shared != repo:
        roots.append(shared / CACHE_DIR)
    return roots


def _recorded(corpus_dir: Path) -> str | None:
    """The commit a corpus directory's marker records (its first line, CR and
    LF stripped exactly as the script's ``marker_commit`` reads it)."""
    try:
        with (corpus_dir / MARKER).open(encoding="utf-8") as handle:
            return handle.readline().rstrip("\r\n") or None
    except OSError:
        return None


def _head(corpus_dir: Path) -> str | None:
    """The commit the cache checkout's HEAD really is at, or ``None`` when it
    cannot be read (no ``.git``, not a repository, git missing or failing).

    ``--git-dir`` names the repository outright, as the script's
    ``head_commit`` does: git run *in* the cache directory would otherwise
    walk up -- the cache lives inside the enclosing checkout -- and report
    that repository's HEAD, and an inherited ``GIT_DIR`` would be followed.
    """
    git_dir = corpus_dir / ".git"
    if not git_dir.is_dir():
        return None
    try:
        out = subprocess.run(
            ["git", "--git-dir", str(git_dir), "rev-parse", "--verify", "--quiet"]
            + ["HEAD^{commit}"],
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return out or None


def _inspect(name: str, pin: CorpusPin, path: Path) -> Corpus:
    """Judge the one cache directory ``path`` against ``pin`` *now*: read its
    marker and its checkout's real HEAD. ``ABSENT`` when it records nothing,
    ``OK`` when marker and HEAD both equal the pin, ``MISMATCH`` otherwise.

    The one place cache state is decided: ``resolve_corpus`` applies it to
    each candidate, and ``corpus_provenance`` re-applies it to the path a
    caller's ``Corpus`` names, so a saved object is never trusted over the
    disk."""
    recorded = _recorded(path)
    if recorded is None:
        return Corpus(name, pin, path, ABSENT, None)
    head = _head(path)
    at_pin = recorded == pin.commit and head == pin.commit
    return Corpus(name, pin, path, OK if at_pin else MISMATCH, recorded, head)


def resolve_corpus(
    name: str, *, repo: Path | None = None, pins: dict[str, CorpusPin] | None = None
) -> Corpus:
    """Find the cache for corpus ``name`` on this host (see the module
    docstring for the resolution order). ``pins`` defaults to the repo's pin
    file; the environment is read at call time so ``monkeypatch.setenv`` works."""
    table = load_pins() if pins is None else pins
    try:
        pin = table[name]
    except KeyError:
        raise KeyError(
            f"unknown LibreLane corpus {name!r}; pinned corpora: {sorted(table)}"
        ) from None
    base = REPO_ROOT if repo is None else Path(repo)
    candidates = [root / name for root in _cache_roots(base)]
    first_mismatch: Corpus | None = None
    for path in candidates:
        found = _inspect(name, pin, path)
        if found.status == OK:
            return found
        if found.status == MISMATCH and first_mismatch is None:
            first_mismatch = found
        # ABSENT: nothing recorded here, so not a candidate at all
    if first_mismatch is not None:
        return first_mismatch
    return Corpus(name, pin, candidates[0], ABSENT, None)


def _absent_reason(corpus: Corpus) -> str:
    return (
        f"LibreLane corpus '{corpus.name}' is not fetched (expected {corpus.path}); "
        f"run {FETCH_SCRIPT}"
    )


def _mismatch_reason(corpus: Corpus) -> str:
    head, marker = corpus.head_commit, corpus.fetched_commit
    if head is None:
        state = (
            f"its checkout HEAD cannot be read (no usable git repository at "
            f"{corpus.path / '.git'}, or git is not on PATH) and its marker "
            f"records {marker}"
        )
    elif head != marker:
        state = f"its checkout is at {head} but its marker records {marker}"
    else:
        state = f"it is at commit {head}"
    return (
        f"LibreLane corpus '{corpus.name}' cache at {corpus.path}: {state}, but "
        f"the pin is {corpus.pin.commit}: re-run {FETCH_SCRIPT} "
        f"(not testing unpinned data)"
    )


def _require_at_pin(corpus: Corpus) -> Corpus:
    """``corpus`` itself when it is at the pin; otherwise raise
    ``LibrelaneCorpusNotFetched`` (absent) or ``LibrelaneCorpusPinMismatch``."""
    if corpus.status == MISMATCH:
        raise LibrelaneCorpusPinMismatch(_mismatch_reason(corpus))
    if corpus.status == ABSENT:
        raise LibrelaneCorpusNotFetched(_absent_reason(corpus))
    return corpus


def corpus_root(
    name: str, *, repo: Path | None = None, pins: dict[str, CorpusPin] | None = None
) -> Path:
    """The fetched corpus's directory. Raises ``LibrelaneCorpusNotFetched``
    when it is absent and ``LibrelaneCorpusPinMismatch`` when a cache is not at
    the pin (marker or real HEAD differs) -- never hands out unpinned data."""
    return _require_at_pin(resolve_corpus(name, repo=repo, pins=pins)).path


def requires_corpus(
    name: str, *, repo: Path | None = None, pins: dict[str, CorpusPin] | None = None
) -> pytest.MarkDecorator:
    """``pytest.mark.skipif``-style gate for a test that reads corpus ``name``.

    Skips, with a reason naming the expected cache path and the fetch script,
    when the corpus is absent. A cache at the wrong commit is *not* skipped:
    the test runs and ``corpus_root`` refuses, so a stale pin surfaces as a
    failure rather than as a quietly missing test.
    """
    corpus = resolve_corpus(name, repo=repo, pins=pins)
    if corpus.status == ABSENT:
        return pytest.mark.skipif(condition=True, reason=_absent_reason(corpus))
    return pytest.mark.skipif(
        condition=False,
        reason=f"LibreLane corpus '{name}' is fetched at {corpus.path}",
    )


def corpus_provenance(
    corpus: Corpus | str,
    *,
    repo: Path | None = None,
    pins: dict[str, CorpusPin] | None = None,
) -> dict[str, str | None]:
    """The provenance block a corpus-backed test reports (for example through
    ``record_property``): the corpus, its URL, the pinned commit its cache
    was verified at (marker and real HEAD both), the upstream ref recorded
    for it, and the path. Raises like ``corpus_root`` for a cache that is not
    at the pin: the block never attests a commit the data is not at.

    Given a name, it resolves the cache now. Given a ``Corpus`` the caller
    saved earlier, it does *not* trust that object's ``status`` -- a snapshot
    from resolution time -- but re-reads the marker and real HEAD of
    ``corpus.path`` against ``corpus.pin`` at this call (``repo`` and ``pins``
    are not consulted). It keeps the candidate the object names rather than
    re-resolving, which could silently pick a different root; so a held
    object whose cache moved raises, and attests again once that cache is
    back at the pin. The check is made at the call: files read after it
    can still change."""
    if isinstance(corpus, Corpus):
        corpus = _inspect(corpus.name, corpus.pin, corpus.path)
    else:
        corpus = resolve_corpus(corpus, repo=repo, pins=pins)
    corpus = _require_at_pin(corpus)
    return {
        "corpus": corpus.name,
        "url": corpus.pin.url,
        "commit": corpus.pin.commit,
        "branch": corpus.pin.branch,
        "path": str(corpus.path),
    }
