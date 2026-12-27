"""The runner-side deck-pin check of a batch DRC job (issue #11120).

The pin (``expect_deck_hash``) travels in ``request.json``, where the runner's
``klt drc`` asserts it against its report -- that is, after the whole run.
This step of the job command asks the runner's ``klt`` for the same hash
first, so a runner carrying other deck bytes fails before any rule runs. The
submitting client generates it and it needs only ``klt deck hash``, so it
takes no rebuilt runner image. The post-run assertion stays: a hash that
cannot be read here skips this check, never the pin.
"""

from __future__ import annotations

import json
import shlex
from collections.abc import Mapping
from typing import Any

from . import sim_batch

#: Stands for the runner's hash, which only the runner's shell knows.
_OBSERVED = "@OBSERVED@"


def preflight_script(request: Mapping[str, Any]) -> str:
    """The job command's deck check for ``request`` (ends in ``"; "``), or
    ``""`` when there is nothing to check: no pin, no deck, or an engine other
    than the curated one. A mismatch writes a ``klt drc`` error envelope to
    ``report.json``, where the client looks for the runner's error, and exits
    1 as ``klt drc`` itself does."""
    deck = request.get("deck")
    expected = request.get("expect_deck_hash")
    if request.get("engine") not in (None, "curated") or not (deck and expected):
        return ""
    message = (
        f"deck-hash assertion failed: expected {expected} but the runner's "
        f"content hash for deck {deck!r} is {_OBSERVED} -- DRC was not run. "
        "Identify that revision with `klt deck resolve --content-hash <hash>`"
    )
    envelope = json.dumps(
        {"schema_version": 1, "error": {"command": "drc", "message": message}}
    )
    # Split so the shell passes the hash as data, never as a printf format.
    head, _, tail = envelope.rpartition(_OBSERVED)
    report = f'"$EDA_OUTPUT_DIR/{sim_batch.BATCH_REPORT_FILENAME}"'
    hash_field = r's/.*"content_hash": *"\(sha256:[0-9a-f]\{64\}\)".*/\1/p'
    return (
        "dh=; "
        f"if dj=$(klt deck hash --deck {shlex.quote(deck)} --format json "
        "2>/dev/null); then "
        f"dh=$(printf '%s\\n' \"$dj\" | sed -n {shlex.quote(hash_field)}); fi; "
        f'if [ -n "$dh" ] && [ "$dh" != {shlex.quote(expected)} ]; then '
        f"printf '%s%s%s\\n' {shlex.quote(head)} \"$dh\" {shlex.quote(tail)} "
        f">{report}; "
        'echo "deck-hash assertion failed: the runner deck hash is $dh" >&2; '
        "exit 1; fi; "
    )
