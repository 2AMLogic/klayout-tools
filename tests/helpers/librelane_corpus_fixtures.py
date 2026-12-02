"""Fixtures for the LibreLane corpora tests (issue #8207).

A local two-commit git repository stands in for upstream, and a cache is
built as a *real checkout* of it -- never as a marker file alone. A
marker-only cache is the fixture shape that hid the moved-HEAD defect: both
readers once decided "at the pin?" from the untracked ``.fetched-commit``
marker without consulting the checkout, and every test manufactured its
stale case by editing that same marker, so the suite could only re-confirm
the comparison it was built from. The divergence tests move the checkout's
``HEAD`` with git and leave the marker alone.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

from helpers import librelane_corpus as lc

_IDENTITY = ["-c", "user.name=klt", "-c", "user.email=klt@example.invalid"]

#: One well-formed corpus group, the base the malformed inputs below perturb.
_TOY_URL = "LIBRELANE_TOY_URL=https://example.invalid/toy.git\n"
_TOY_COMMIT = "LIBRELANE_TOY_COMMIT=" + "ab" * 20 + "\n"

#: Pin-file texts each malformed on its own. Both readers -- the script's
#: ``validate_pins`` and ``lc.parse_pins`` -- must reject every one of them
#: (the parity tests run the list through each).
MALFORMED_PINS = [
    _TOY_URL,  # no commit
    _TOY_COMMIT,  # no url
    _TOY_URL + "LIBRELANE_TOY_COMMIT=abc\n",
    _TOY_URL + "LIBRELANE_TOY_COMMIT=" + "AB" * 20 + "\n",
    "LIBRELANE_TOY_URL=git@example.invalid:toy.git\n" + _TOY_COMMIT,
    "LIBRELANE_TOY_URL=http://example.invalid/toy.git\n" + _TOY_COMMIT,  # plain http
    "LIBRELANE_TOY_URL=\n" + _TOY_COMMIT,
    _TOY_URL + "LIBRELANE_TOY_URL=https://x.invalid/\n" + _TOY_COMMIT,
    _TOY_URL + _TOY_COMMIT + "LIBRELANE_TOY_LICENCE=MIT\n",
    _TOY_URL + _TOY_COMMIT + " TOY_BRANCH=main\n",
    # A second group that is incomplete next to a complete one: the corpus
    # list must come from every recognised key, not only the _URL keys.
    _TOY_URL + _TOY_COMMIT + "LIBRELANE_OTHER_COMMIT=" + "cd" * 20 + "\n",
    _TOY_URL + _TOY_COMMIT + "LIBRELANE_OTHER_URL=https://example.invalid/o.git\n",
    _TOY_URL + _TOY_COMMIT + "LIBRELANE_OTHER_BRANCH=main\n",
]


def git(cwd: Path, *args: str) -> str:
    """Run git in ``cwd`` (a fixed identity, no hooks) and return its stdout."""
    r = subprocess.run(
        ["git", *_IDENTITY, *args], cwd=cwd, check=True, capture_output=True, text=True
    )
    return r.stdout.strip()


def make_upstream(path: Path) -> SimpleNamespace:
    """A local repository with two commits: ``f.txt`` is ``a`` at ``sha_a``
    and ``b`` at ``sha_b``."""
    path.mkdir(parents=True)
    git(path, "init", "-q")
    shas = []
    for text in ("a\n", "b\n"):
        (path / "f.txt").write_text(text, encoding="utf-8")
        git(path, "add", "-A")
        git(path, "commit", "-q", "--no-verify", "-m", text.strip())
        shas.append(git(path, "rev-parse", "HEAD"))
    return SimpleNamespace(
        path=path, url=f"file://{path}", sha_a=shas[0], sha_b=shas[1]
    )


def seed_cache(
    upstream: SimpleNamespace,
    root: Path,
    name: str,
    *,
    at: str | None = None,
    marker: str | None = None,
) -> Path:
    """Lay down ``<root>/.cache/librelane-corpora/<name>`` as a real detached
    checkout of ``upstream`` at ``at`` (default: ``sha_a``) whose marker
    records ``marker`` (default: ``at``)."""
    at = at or upstream.sha_a
    corpus = root / lc.CACHE_DIR / name
    corpus.parent.mkdir(parents=True, exist_ok=True)
    git(corpus.parent, "clone", "-q", "--no-checkout", str(upstream.path), name)
    git(corpus, "checkout", "-q", "--detach", at)
    (corpus / lc.MARKER).write_text((marker or at) + "\n", encoding="utf-8")
    return corpus
