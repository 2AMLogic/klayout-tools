"""Shared loader, manifest fixtures and the live tests' transient-visibility
retry for ingest-canary tests."""

import importlib.util
import json
import re
import sys
from collections.abc import Callable
from pathlib import Path

SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"

# Backoff before the second and third visibility read of the live pointer
# tests (issue #9723).
VISIBILITY_RETRY_DELAYS_S = (0.25, 0.5)

# How `gh api` ends a failure whose response body carried a message.
_TRANSIENT_VISIBILITY_RE = re.compile(r"\(HTTP 50[34]\)\s*$")


def _load_ingest_canary():
    spec = importlib.util.spec_from_file_location(
        "ingest_canary", SCRIPTS_DIR / "ingest-canary.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["ingest_canary"] = module
    spec.loader.exec_module(module)
    return module


ic = _load_ingest_canary()


def _write_manifest(tmp_path, entries):
    path = tmp_path / "canaries.json"
    path.write_text(json.dumps(entries))
    return path


def _entry(name, ref=None):
    return {"repo": f"2AMLogic/{name}", "slug": name, "pdk": "sky130", "ref": ref}


def retry_transient_visibility(
    probe: Callable[[str], str],
) -> Callable[[str], str]:
    """A `probe(repo)` lookalike that re-reads a transiently refused visibility.

    GitHub's REST API now and then answers `gh api` with a 503 or a 504
    (issue #9723: two CI runs in one day), and `repo_visibility` makes that a
    hard `IngestError` -- right for the production gate, which fails closed on
    anything it cannot confirm. A test that only needs the answer wraps the
    probe in this: up to three reads, sleeping `VISIBILITY_RETRY_DELAYS_S`
    between them, for as long as the failure is the CLI's `(HTTP 503)` /
    `(HTTP 504)` diagnostic. Any other `IngestError` (no login, a rejected
    token, a 404, no output) propagates from its first read, and so does the
    last one when every read was refused.
    """

    def repo_visibility(repo: str) -> str:
        for delay in VISIBILITY_RETRY_DELAYS_S:
            try:
                return probe(repo)
            except ic.IngestError as exc:
                if not _TRANSIENT_VISIBILITY_RE.search(str(exc)):
                    raise
            ic._sleep(delay)
        return probe(repo)

    return repo_visibility
