"""Shared loader, manifest fixtures and the live tests' transient-visibility
retry for ingest-canary tests."""

import importlib.util
import json
import re
import sys
from collections.abc import Callable
from pathlib import Path

SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"

# Backoff between the visibility reads of the live tests (issues #9723,
# #10272): the fast pair before the second and third read, then 5 s and 15 s
# before the fourth and fifth. One entry per read but the last.
VISIBILITY_RETRY_DELAYS_S = (0.25, 0.5, 5, 15)

# How `gh api` ends a failure whose response body carried a message.
_TRANSIENT_VISIBILITY_RE = re.compile(r"\(HTTP 50[34]\)\s*$")

# The stderr `gh api` printed for the exit-1 failure a `Tests (Python 3.12)`
# leg of the live GF180 ingest recorded (issue #9728): a JSON decoder's
# complaint about the response body, not a `(HTTP nnn)` line.
_GH_DECODE_FAILURE_STDERR = "invalid character 'o' in literal null (expecting 'u')"


def _load_ingest_canary():
    spec = importlib.util.spec_from_file_location(
        "ingest_canary", SCRIPTS_DIR / "ingest-canary.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["ingest_canary"] = module
    spec.loader.exec_module(module)
    return module


ic = _load_ingest_canary()

# The release-asset helpers (`scripts/_canary_release.py`) are the module the
# ingest's two forge reads live in; tests monkeypatch them there. Loading
# `ingest_canary` above put `scripts/` on `sys.path`.
cr = importlib.import_module("_canary_release")


def _write_manifest(tmp_path, entries):
    path = tmp_path / "canaries.json"
    path.write_text(json.dumps(entries))
    return path


def _entry(name, ref=None):
    return {"repo": f"2AMLogic/{name}", "slug": name, "pdk": "sky130", "ref": ref}


def _is_transient_visibility_error(exc: Exception, repo: str) -> bool:
    """Whether a failed visibility read of `repo` is worth reading again:
    `gh api`'s `(HTTP 503)` / `(HTTP 504)`, or -- and only -- the recorded
    decoder diagnostic from an exit-1 read of `repo` itself."""
    message = str(exc)
    if _TRANSIENT_VISIBILITY_RE.search(message):
        return True
    return message == (
        f"could not determine visibility of {repo} via `gh api` "
        f"(exit 1): {_GH_DECODE_FAILURE_STDERR}"
    )


def retry_transient_visibility(
    probe: Callable[[str], str],
) -> Callable[[str], str]:
    """A `probe(repo)` lookalike that re-reads a transiently refused visibility.

    GitHub's REST API now and then answers `gh api` with a 503 or a 504
    (issue #9723: two CI runs in one day), and `repo_visibility` makes that a
    hard `IngestError` -- right for the production gate, which fails closed on
    anything it cannot confirm. A test that only needs the answer wraps the
    probe in this: up to five reads, sleeping `VISIBILITY_RETRY_DELAYS_S`
    between them, for as long as the failure is the CLI's `(HTTP 503)` /
    `(HTTP 504)` diagnostic, or its exit-1 decoder failure carrying exactly
    the diagnostic one CI leg recorded (issue #9728) for the repository being
    read. The two fast delays cover a momentary refusal; the two long ones
    (issue #10272) an outage that outlives all three fast reads. Any other
    `IngestError` (no login, a rejected token, a 404, no output, a look-alike
    decoder message) propagates from its first read, and so does the last one
    when every read was refused.
    """

    def repo_visibility(repo: str) -> str:
        for delay in VISIBILITY_RETRY_DELAYS_S:
            try:
                return probe(repo)
            except ic.IngestError as exc:
                if not _is_transient_visibility_error(exc, repo):
                    raise
            ic._sleep(delay)
        return probe(repo)

    return repo_visibility
