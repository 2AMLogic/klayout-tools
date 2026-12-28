"""The runner-side deck-pin checks of a batch DRC job (issues #11120, #11421).

The pin (``expect_deck_hash``) travels in ``request.json``, where the runner's
``klt drc`` asserts it against its report -- that is, after the whole run.
These steps of the job command ask the runner's ``klt`` for the same hash
first, so a runner that would run other deck bytes fails before any rule
does. The submitting client generates them and they need only what a
runner's ``klt`` has, so they take no rebuilt runner image. The post-run
assertion stays: a hash that cannot be read here skips the check, never the
pin.

* :func:`preflight_script` -- the curated engine, before the tree is
  unpacked: ``klt deck hash --deck <name>``, which every klt with batch DRC
  answers.
* :func:`in_tree_script` -- the ``klayout`` engine, from the unpacked tree's
  root (an explicit ``deck_file`` is a tracked file in it): ``klt drc
  request.json --print-deck-hash``, which resolves the deck exactly as the
  run would. A klt that predates the flag rejects the command, so the check
  skips itself there and the post-run assertion is what refuses.
"""

from __future__ import annotations

import json
import shlex
from collections.abc import Mapping
from typing import Any

from . import sim_batch

#: Stands for the runner's hash, which only the runner's shell knows.
_OBSERVED = "@OBSERVED@"

_HASH_FIELD = r's/.*"content_hash": *"\(sha256:[0-9a-f]\{64\}\)".*/\1/p'


def preflight_script(request: Mapping[str, Any]) -> str:
    """The job command's curated-engine deck check for ``request`` (ends in
    ``"; "``), or ``""`` when there is nothing to check: no pin, no deck, or
    an engine other than the curated one (``klayout`` is
    :func:`in_tree_script`; ``both`` takes no pin)."""
    deck = request.get("deck")
    expected = request.get("expect_deck_hash")
    if request.get("engine") not in (None, "curated") or not (deck and expected):
        return ""
    return _compare_script(
        expected,
        f"deck-hash assertion failed: expected {expected} but the runner's "
        f"content hash for deck {deck!r} is {_OBSERVED} -- DRC was not run. "
        "Identify that revision with `klt deck resolve --content-hash <hash>`",
        f"klt deck hash --deck {shlex.quote(deck)} --format json",
    )


def in_tree_script(request: Mapping[str, Any], request_file: str) -> str:
    """The job command's ``klayout``-engine deck check for ``request``, run
    from the unpacked tree's root (ends in ``"; "``), or ``""`` when there is
    no pin or the engine is not ``klayout``. The runner's ``klt drc
    --print-deck-hash`` names the deck the run itself would resolve."""
    expected = request.get("expect_deck_hash")
    if request.get("engine") != "klayout" or not expected:
        return ""
    return _compare_script(
        expected,
        f"deck-hash assertion failed: expected {expected} but the runner's "
        f"klt resolves content hash {_OBSERVED} for this request -- DRC was "
        "not run. Identify that revision with `klt deck resolve --content-hash "
        "<hash>`",
        f"klt drc {shlex.quote(request_file)} --print-deck-hash --format json",
    )


def _compare_script(expected: Any, message: str, observe: str) -> str:
    """Shell that reads the runner's hash with ``observe`` (a ``klt ...``
    command printing ``content_hash``) and, when it differs from ``expected``,
    writes a ``klt drc`` error envelope to ``report.json`` -- where the
    client looks for the runner's error -- echoes a note and exits 1 as
    ``klt drc`` itself does. An unreadable hash skips the check."""
    envelope = json.dumps(
        {"schema_version": 1, "error": {"command": "drc", "message": message}}
    )
    # Split so the shell passes the hash as data, never a printf format.
    head, _, tail = envelope.rpartition(_OBSERVED)
    report = f'"$EDA_OUTPUT_DIR/{sim_batch.BATCH_REPORT_FILENAME}"'
    return (
        "dh=; "
        f"if dj=$({observe} 2>/dev/null); then "
        f"dh=$(printf '%s\\n' \"$dj\" | sed -n {shlex.quote(_HASH_FIELD)}); fi; "
        f'if [ -n "$dh" ] && [ "$dh" != {shlex.quote(expected)} ]; then '
        f"printf '%s%s%s\\n' {shlex.quote(head)} \"$dh\" {shlex.quote(tail)} "
        f">{report}; "
        'echo "deck-hash assertion failed: the runner deck hash is $dh" >&2; '
        "exit 1; fi; "
    )
