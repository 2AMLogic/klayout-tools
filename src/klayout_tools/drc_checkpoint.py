"""Durable per-rule checkpoint of a curated ``klt drc`` run (issue #9786).

The curated engine assembles its report only after the whole rule loop, so a
batch run that is stopped part-way -- the runner's ``timeout`` or the fleet
watchdog -- leaves an empty ``report.json`` and the caller loses the findings
of every rule that *did* finish. This module is the runner half of the
recovery: :func:`klayout_tools.drc_rule_progress.run_rules` appends one
record per rule to the file named by :data:`CHECKPOINT_ENV`, and
:func:`read_partial` is the caller half, turning that file back into a
readable partial artifact.

The file is NDJSON, one record per line, written append-only so a kill at any
instant loses at most the line in flight:

* a header (``{"checkpoint": "klt.drc.checkpoint/1", ...}``): the deck, its
  content hash, ``top``/``tile`` and the ``order`` rules are dispatched in;
* ``{"start": <rule id>}`` before each rule, so the rule a kill interrupted is
  known exactly (a ``start`` with no ``done``);
* ``{"done": <rule id>, "checked": ..., "skipped": ..., "violations": [...]}``
  after it, flushed and ``fsync``-ed, carrying only that rule's findings.

Nothing is read from or written to the checkpoint by a default run:
:data:`CHECKPOINT_ENV` is set only by the batch job command
(:mod:`klayout_tools.drc_batch`), so a local run's behaviour, report and
stdout are byte-identical. A checkpoint that cannot be written (a full disk, a
bad path) is dropped with one stderr line and never fails the DRC run.
"""

from __future__ import annotations

import contextlib
import contextvars
import copy
import json
import os
import re
import sys
from collections.abc import Iterator
from typing import IO, TYPE_CHECKING, Any

from .decks import deck_content_hash

if TYPE_CHECKING:
    from .drc import _DrcSetup, _DrcState

#: The batch job command exports this: the checkpoint file's path.
CHECKPOINT_ENV = "KLT_DRC_CHECKPOINT"
#: The checkpoint's name inside the job's ``$EDA_OUTPUT_DIR`` (collected back).
CHECKPOINT_FILENAME = "drc-checkpoint.ndjson"
CHECKPOINT_SCHEMA = "klt.drc.checkpoint/1"
PARTIAL_SCHEMA = "klt.drc.partial/1"

#: The first klt release whose runner writes the checkpoint (#9786 landed
#: after 0.10.0 and first shipped in 0.10.3). The *runner* writes it, so a
#: batch image pinned below this release leaves none, whatever the client's
#: version: the runner-version gate compares major.minor only.
CHECKPOINT_MIN_RELEASE = (0, 10, 3)

_RELEASE = re.compile(r"\s*(\d+)\.(\d+)\.(\d+)")


def runner_predates(version: object) -> bool:
    """Whether a runner's klt ``version`` names a release older than
    :data:`CHECKPOINT_MIN_RELEASE` -- one that writes no checkpoint. ``False``
    for anything that does not start ``major.minor.patch``."""
    match = _RELEASE.match(version) if isinstance(version, str) else None
    if match is None:
        return False
    release = tuple(int(part) for part in match.groups())
    return release < CHECKPOINT_MIN_RELEASE


def predates_note(version: object) -> str:
    """Why a stopped run left nothing to recover: the runner image is too old."""
    first = ".".join(str(part) for part in CHECKPOINT_MIN_RELEASE)
    return (
        f"the batch runner (klt {version}) predates the per-rule checkpoint "
        f"(klt {first}); update the runner image"
    )


#: Set while a run that is *not* the one under check is in flight: the
#: negative control (:mod:`klayout_tools.drc_negative_control`) runs the same
#: deck first and must not overwrite the real run's checkpoint.
_SUPPRESSED: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "klt_drc_checkpoint_suppressed", default=False
)


@contextlib.contextmanager
def suppressed() -> Iterator[None]:
    """Disable checkpointing for the runs inside the block."""
    token = _SUPPRESSED.set(True)
    try:
        yield
    finally:
        _SUPPRESSED.reset(token)


class Checkpoint:
    """The runner's append-only writer. Every method is a no-op on a disabled
    checkpoint (:func:`begin` found no path, or a write failed once)."""

    def __init__(self, handle: IO[str] | None = None) -> None:
        self._handle = handle
        self._mark = 0

    def start(self, rule_id: str, state: _DrcState) -> None:
        """``rule_id`` is about to run; remember where its findings begin."""
        self._mark = len(state.violations)
        self._append({"start": rule_id}, durable=False)

    def done(self, rule_id: str, setup: _DrcSetup, state: _DrcState) -> None:
        """``rule_id`` finished: record its outcome and its findings."""
        if self._handle is None:
            return
        found = state.violations[self._mark :]
        if setup.tile_windows:
            found = _tile_restricted(found, setup)
        self._append(
            {
                "done": rule_id,
                "checked": rule_id in state.rules_checked,
                "skipped": rule_id in state.rules_skipped,
                "violations": found,
            },
            durable=True,
        )

    def close(self) -> None:
        handle, self._handle = self._handle, None
        if handle is not None:
            with contextlib.suppress(OSError):
                handle.close()

    def _append(self, record: dict[str, Any], *, durable: bool) -> None:
        if self._handle is None:
            return
        try:
            self._handle.write(
                json.dumps(record, sort_keys=True, separators=(",", ":"))
            )
            self._handle.write("\n")
            self._handle.flush()
            if durable:
                os.fsync(self._handle.fileno())
        except (OSError, ValueError, TypeError) as exc:
            _note(f"drc: checkpoint disabled after a write failure: {exc}")
            self.close()


def begin(rules: list[Any], setup: _DrcSetup) -> Checkpoint:
    """The checkpoint for the run about to dispatch ``rules``: live when
    :data:`CHECKPOINT_ENV` names a path (and no negative control is running),
    else a disabled one."""
    path = os.environ.get(CHECKPOINT_ENV)
    if not path or _SUPPRESSED.get():
        return Checkpoint()
    try:
        handle = open(path, "w", encoding="utf-8")
    except OSError as exc:
        _note(f"drc: checkpoint disabled, cannot open {path}: {exc}")
        return Checkpoint()
    checkpoint = Checkpoint(handle)
    checkpoint._append(
        {
            "checkpoint": CHECKPOINT_SCHEMA,
            "deck": setup.deck_name,
            "deck_content_hash": deck_content_hash(setup.deck_name),
            "top": setup.top,
            "tile": None if setup.tile is None else list(setup.tile),
            "order": [rule.id for rule in rules],
            "not_selected": sorted(setup.omitted_ids),
        },
        durable=True,
    )
    return checkpoint


def _note(message: str) -> None:
    try:
        print(message, file=sys.stderr, flush=True)
    except (OSError, ValueError):
        pass  # a closed stderr must never fail a DRC run


def _tile_restricted(
    found: list[dict[str, Any]], setup: _DrcSetup
) -> list[dict[str, Any]]:
    """One rule's findings as the final report will carry them under
    ``--tile``: the neighbour-only markers dropped, the rest relabelled. Done
    on a copy -- the real list is restricted once, in report assembly."""
    from .drc import _DrcState, _restrict_to_tile_centre

    scratch = _DrcState(violations=copy.deepcopy(found))
    _restrict_to_tile_centre(scratch, setup)
    return scratch.violations


# --------------------------------------------------------------------------- #
# Caller side: checkpoint -> partial artifact
# --------------------------------------------------------------------------- #


def _read_records(path: str) -> list[dict[str, Any]] | None:
    """The checkpoint's records up to the first torn line, or ``None`` when
    the file is missing or is not a checkpoint of this schema."""
    try:
        with open(path, encoding="utf-8") as handle:
            lines = handle.read().splitlines()
    except (OSError, ValueError):
        return None
    records: list[dict[str, Any]] = []
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            break  # the kill landed mid-write; nothing after it is trustworthy
        if not isinstance(record, dict):
            break
        records.append(record)
    if not records or records[0].get("checkpoint") != CHECKPOINT_SCHEMA:
        return None
    return records


def _violation_key(violation: dict[str, Any]) -> tuple[Any, ...]:
    """The report's own ordering (``drc._assemble_report``)."""
    bbox = violation["bbox"]
    return (
        violation["rule"],
        violation["cell"],
        bbox["left"],
        bbox["bottom"],
        bbox["right"],
        bbox["top"],
    )


def read_partial(
    path: str, *, request: dict[str, Any], job_id: str
) -> dict[str, Any] | None:
    """The partial artifact (``klt.drc.partial/1``) for the checkpoint at
    ``path``, or ``None`` when no rule had completed -- there is nothing to
    recover, and the caller keeps the plain timeout error.

    ``rules`` separates what ``completed`` (checked against geometry),
    ``skipped`` (evaluated, but an input layer was absent -- the report's
    ``coverage.rules_skipped``), is ``pending`` (not finished, deck order; the
    rule a kill interrupted, ``interrupted``, is its first) and was
    ``not_selected`` by ``--rules``. ``violations`` are the completed rules'
    findings, before waivers and ``max_violations``. ``continuation.rules``
    is the list to pass to ``--rules`` on the same layout, top and deck.
    """
    records = _read_records(path)
    if records is None:
        return None
    header, events = records[0], records[1:]
    order = header.get("order")
    if not isinstance(order, list):
        return None
    done: dict[str, dict[str, Any]] = {}
    last_started = None
    for event in events:
        if "start" in event:
            last_started = event["start"]
        elif "done" in event and isinstance(event.get("violations"), list):
            done[event["done"]] = event
    if not done:
        return None
    violations = sorted(
        (
            v
            for rule_id in order
            if rule_id in done
            for v in done[rule_id]["violations"]
        ),
        key=_violation_key,
    )
    counts: dict[str, int] = {}
    for violation in violations:
        counts[violation["rule"]] = counts.get(violation["rule"], 0) + 1
    pending = [rule_id for rule_id in order if rule_id not in done]
    return {
        "schema": PARTIAL_SCHEMA,
        "schema_version": 1,
        "status": "partial",
        "job_id": job_id,
        "request": request,
        "deck": header.get("deck"),
        "deck_content_hash": header.get("deck_content_hash"),
        "top": header.get("top"),
        "tile": header.get("tile"),
        "rules": {
            "completed": [r for r in order if done.get(r, {}).get("checked")],
            "skipped": [r for r in order if done.get(r, {}).get("skipped")],
            "pending": pending,
            "interrupted": last_started if last_started in pending else None,
            "not_selected": list(header.get("not_selected") or []),
        },
        "violation_count": len(violations),
        "rule_counts": dict(sorted(counts.items())),
        "violations": violations,
        "continuation": {"rules": pending},
    }
