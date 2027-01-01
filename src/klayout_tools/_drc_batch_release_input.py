"""A release layout named by URL and SHA-256 for ``klt drc --backend batch``
(issue #12363).

A layout above the source-tree cap cannot travel in ``tree.tar.gz``. The
opt-in instead gives the layout as an ``http(s)`` URL pinned by
``expect_input_hash``: the job command fetches it into the job's scratch
directory, compares the SHA-256 of the exact bytes fetched (a gzip wrapper
included) and only then starts ``klt drc`` on that file. Like the deck-pin
checks (:mod:`._drc_batch_deck_pin`) these are shell steps the submitting
client generates, so the runner's ``klt`` needs no support of its own: its
``request.json`` names an ordinary file and carries no new field.
"""

from __future__ import annotations

import json
import os
import re
import shlex
from collections.abc import Mapping
from typing import Any, NamedTuple
from urllib.parse import urlsplit

from . import _batch_tree, sim_batch
from ._batch_tree import BATCH_REQUEST_FILENAME
from ._drc_batch_job import DrcBatchError
from .deck_hash_assertion import EXPECTED_FORM

#: The request field (``--expect-input-hash``) holding the layout's pin.
PIN_FIELD = "expect_input_hash"

#: The scratch directory, under the runner's unpacked tree, the layout lands in.
STAGE_DIR = ".klt-release-input"

FETCH_FAILED_CODE = "batch_input_fetch_failed"
DIGEST_MISMATCH_CODE = "batch_input_digest_mismatch"

_SCHEME = re.compile(r"https?://", re.IGNORECASE)
#: Printable ASCII with no space: what an already-encoded URL consists of.
_URL_CHARS = re.compile(r"[\x21-\x7e]+")
#: Where an error message takes a value only the runner's shell knows. It
#: holds spaces, so no accepted URL can contain it.
_VALUE = "@ shell value @"


def is_reference(value: object) -> bool:
    """Whether a layout value is a URL reference rather than a path."""
    return isinstance(value, str) and _SCHEME.match(value) is not None


class ReleaseInput(NamedTuple):
    """A validated layout reference: the URL and its ``sha256:<64 hex>`` pin."""

    url: str
    content_hash: str

    @property
    def staged_path(self) -> str:
        """The tree-relative file the runner fetches to. The URL's own file
        name is kept (made safe), so its format suffixes survive."""
        name = urlsplit(self.url).path.rsplit("/", 1)[-1]
        name = re.sub(r"[^A-Za-z0-9._-]", "_", name).lstrip(".-")[-200:]
        return f"{STAGE_DIR}/{name or 'layout'}"

    def fetch_script(self, budget_s: int) -> str:
        """The job command's fetch-and-verify step, run from the unpacked
        tree (ends in ``"; "``). A failure writes a ``klt drc`` error envelope
        to ``report.json`` and exits 1, so ``klt drc`` never starts. The fetch
        spends from ``budget_s``; what is left is in ``$kt`` for ``klt drc``."""
        dest = shlex.quote(self.staged_path)
        pin = self.content_hash.removeprefix("sha256:")
        fetch_failed = _fail(
            FETCH_FAILED_CODE,
            f"could not fetch the release layout {self.url} (curl exit {_VALUE}, "
            f"HTTP status {_VALUE}; exit 124 means --batch-timeout-s expired) "
            "-- DRC was not run",
            '"$frc"',
            '"${fhs:-none}"',
        )
        mismatch = _fail(
            DIGEST_MISMATCH_CODE,
            f"release layout digest mismatch for {self.url}: expected "
            f"{self.content_hash} but the fetched bytes are sha256:{_VALUE} "
            "-- DRC was not run",
            '"$fgot"',
        )
        return (
            f"mkdir -p {STAGE_DIR}; frc=0; ft=$SECONDS; "
            f"fhs=$(timeout --kill-after=30 {budget_s} curl --globoff --fail "
            "--silent --show-error --location --proto '=http,https' "
            "--proto-redir '=http,https' --connect-timeout 30 --speed-limit 1 "
            f"--speed-time 120 --retry 2 --output {dest} "
            f"--write-out '%{{http_code}}' {shlex.quote(self.url)}) || frc=$?; "
            f'if [ "$frc" -ne 0 ]; then {fetch_failed}; fi; '
            f"fgot=$(sha256sum < {dest} | cut -d' ' -f1); "
            f'if [ "$fgot" != {pin} ]; then rm -f {dest}; {mismatch}; fi; '
            f"kt=$(( {budget_s} - (SECONDS - ft) )); "
            '[ "$kt" -ge 1 ] || kt=1; '
        )


def _fail(code: str, message: str, *values: str) -> str:
    """Shell that writes a ``klt drc`` error envelope to ``report.json``, with
    each :data:`_VALUE` in ``message`` replaced by the matching shell word in
    ``values``, then exits 1."""
    envelope = json.dumps(
        {
            "schema_version": 1,
            "error": {"command": "drc", "code": code, "message": message},
        }
    )
    head, *rest = envelope.split(_VALUE)
    words = [shlex.quote(head)]
    for value, text in zip(values, rest, strict=True):
        words += [value, shlex.quote(text)]
    report = f'"$EDA_OUTPUT_DIR/{sim_batch.BATCH_REPORT_FILENAME}"'
    return (
        f"printf '%s' {' '.join(words)} >{report}; cat {report} >&2; echo >&2; exit 1"
    )


def from_request(request: Mapping[str, Any]) -> ReleaseInput | None:
    """The layout reference ``request`` uses, or ``None`` for a path. Refuses,
    before anything is uploaded, a reference without a well-formed pin and a
    pin without a reference."""
    url, pin = request.get("file"), request.get(PIN_FIELD)
    if not is_reference(url):
        if pin is not None:
            raise DrcBatchError(
                "--expect-input-hash applies only to a layout given as an "
                "http(s) URL; a tracked layout is uploaded as is"
            )
        return None
    assert isinstance(url, str)
    if not _is_plain_url(url):
        raise DrcBatchError(
            "a layout URL must be http(s)://host/path, percent-encoded, with "
            "no user info, query or fragment (the URL is recorded in the job "
            "and the report, so it must carry no credential)"
        )
    if request.get("engine") != "klayout":
        raise DrcBatchError("a layout URL requires --engine klayout")
    if not isinstance(pin, str) or not EXPECTED_FORM.fullmatch(pin):
        raise DrcBatchError(
            "a layout URL requires --expect-input-hash sha256:<64 hex>, the "
            f"digest of the exact downloaded bytes (got {pin!r})"
        )
    return ReleaseInput(url, pin)


def _is_plain_url(url: str) -> bool:
    """An encoded URL naming a host and a path, with nothing else: no user
    info, query or fragment (each a place for a credential)."""
    if not _URL_CHARS.fullmatch(url) or "?" in url or "#" in url:
        return False
    try:
        parts = urlsplit(url)
    except ValueError:  # a malformed bracketed host
        return False
    return bool(parts.hostname) and "@" not in parts.netloc


def resolve_layout(
    request: Mapping[str, Any], base_dir: str
) -> tuple[ReleaseInput | None, str, str]:
    """``(reference, anchor, what)``: the request's layout reference, if any,
    and the local file whose checkout is the default batch root. That file is
    the layout itself, which must exist; a referenced layout has none, so the
    tracked ``deck_file`` anchors the tree, else the working directory."""
    layout = request.get("file")
    if not isinstance(layout, str) or not layout:
        raise DrcBatchError("--backend batch requires an input layout file")
    reference = from_request(request)
    if reference is None:
        layout = _batch_tree.request_path(layout, base_dir)
        _batch_tree.require_layout(layout, DrcBatchError)
        return None, layout, "layout"
    deck = request.get("deck_file")
    if deck:
        deck_path = _batch_tree.request_path(deck, base_dir)
        if os.path.isfile(deck_path):
            return reference, deck_path, "deck file"
    return (
        reference,
        os.path.join(base_dir, BATCH_REQUEST_FILENAME),
        "working directory",
    )


def runner_request(
    reference: ReleaseInput | None, request: dict[str, Any]
) -> dict[str, Any]:
    """``request`` as the runner executes it: the staged file in place of the
    URL, and no pin, which the job command has already checked."""
    if reference is None:
        return request
    body = {key: value for key, value in request.items() if key != PIN_FIELD}
    return {**body, "file": reference.staged_path}


def record(
    reference: ReleaseInput | None,
    report: Mapping[str, Any],
    remote: dict[str, Any],
    job_id: str,
) -> None:
    """Add ``environment.remote.release_input`` to a referenced run, after
    confirming the report's own input digest is the pinned one."""
    if reference is None:
        return
    provenance = report.get("provenance")
    block = provenance.get("input") if isinstance(provenance, dict) else None
    observed = block.get("content_hash") if isinstance(block, dict) else None
    if observed != reference.content_hash:
        raise DrcBatchError(
            f"batch job {job_id}: the report records input digest {observed}, "
            f"not the pinned {reference.content_hash} (no local fallback: DRC "
            "was not run on this host)",
            code=DIGEST_MISMATCH_CODE,
            job_id=job_id,
        )
    remote["release_input"] = {"url": reference.url, "content_hash": observed}
