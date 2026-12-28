"""A citation's ``exit_status`` (issue #11672).

``klt signoff`` observes exactly one exit code: the subprocess's, for a
command-backed evidence entry. A file-backed citation reads a report off
disk, and until issue #11672 its ``exit_status`` was inferred ``0`` on the
premise that a readable, non-error envelope implies the producing command
exited zero. That premise is false for every verb that writes a *success*
envelope on a non-zero exit. ``klt erc`` exits ``3`` on ``violations`` and
``4`` on ``not_checked`` -- every ``--pdk``-less run, every
``--findings-only`` run -- and ``klt drc`` and ``klt lvs`` do the same. T1
item 11 grades its ``erc`` part on the supply rules it names rather than on
that verdict, so a ``not_checked`` or ``violations`` ERC report is a routine
*met* citation, and its record of record stated ``exit_status: 0`` beside its
own ``check_status: "not_checked"``.

:func:`cited_exit_status` is the one derivation every citation surface reads
-- a ``met`` item's ``citation``, item 11's ``parts[]``, an unmet item's
``detail.cited_evidence`` and the ``cite:`` text line, all built by
``signoff._citation``: the observed code for a command-backed entry, and for
a file-backed one the exit code the producing verb's own contract
(``docs/cli/<verb>.md``, "Exit codes") assigns to the envelope's ``status``.
That is the same statement ``klt <verb>`` itself derives from that status,
so it is exact for any report the verb wrote. For every other kind the
long-standing ``0`` stands: exact for each passing status, which every verb
exits ``0`` on and which are the only statuses cited on a ``met`` item
outside :data:`EXIT_CODE_BY_KIND`, and deliberately left alone on a refused
item's ``detail.cited_evidence`` echo (issue #11672's acceptance criteria
scope the change to the three kinds below).

``--check`` (:mod:`.signoff_fleet_check`) drops the field from file-backed
citations on both sides before comparing (:func:`without_file_backed_exit_status`):
it is a function of ``kind`` and ``check_status``, which stay compared, so
comparing it can only restate a difference already named -- or, for a record
committed before #11672, invent one out of the old inferred ``0``. An
observed code is still compared, so a command-backed citation whose run
began exiting differently still reads ``drifted``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

#: ``status`` -> the exit code ``klt <verb>`` returns for it, for the kinds
#: whose non-passing verdicts ride a success envelope. The ``erc`` and ``lvs``
#: rows mirror ``cli/erc_cmd.py``'s ``_EXIT_CODE_BY_STATUS`` and
#: ``cli/lvs_cmd.py``'s ``_EXIT_BY_STATUS``; the ``drc`` row is the common
#: rollup table (:data:`klayout_tools.coverage.ROLLUP_TABLE`) rendered in
#: ``klt drc``'s vocabulary, which is also how a ``--engine both`` envelope's
#: top-level verdict and exit code are both derived, so a cross-check
#: projection reads the same here. ``tests/test_signoff_exit_status.py`` holds
#: each row to its verb, so the two cannot drift.
EXIT_CODE_BY_KIND: dict[str, dict[str, int]] = {
    "erc": {"clean": 0, "clean_partial": 0, "violations": 3, "not_checked": 4},
    "drc": {
        "clean": 0,
        "clean_partial": 0,
        "violations": 3,
        "error": 4,
        "malformed_coverage": 4,
        "coverage_unknown": 4,
        "not_checked": 4,
    },
    "lvs": {"match": 0, "mismatch": 3, "inconclusive": 4},
}

#: What a file-backed citation's ``exit_status`` is when
#: :data:`EXIT_CODE_BY_KIND` names neither its kind nor its status: the value
#: every file-backed citation carried before issue #11672. No `klt` verb emits
#: such a status on a report, so nothing true is being claimed either way.
UNMAPPED_EXIT_STATUS = 0


def cited_exit_status(resolution: Mapping[str, Any]) -> int:
    """The ``exit_status`` one citation renders, from its resolved evidence.

    ``resolution["exit_status"]`` is the observed return code for a
    command-backed entry and ``None`` for a file-backed one
    (:func:`klayout_tools.signoff._resolve_evidence`); ``None`` selects the
    derivation, never a code -- an observed ``0`` is quoted as it was seen,
    whatever the envelope's ``status``.
    """
    observed = resolution["exit_status"]
    if observed is not None:
        return observed
    status = resolution["envelope"].get("status")
    if not isinstance(status, str):
        return UNMAPPED_EXIT_STATUS
    return EXIT_CODE_BY_KIND.get(resolution["kind"], {}).get(
        status, UNMAPPED_EXIT_STATUS
    )


def without_file_backed_exit_status(report: Mapping[str, Any]) -> dict[str, Any]:
    """``report`` with ``exit_status`` dropped from every file-backed citation.

    ``--check``'s comparison view of a tier or fleet report (issue #11672);
    the report itself is never mutated and the embedded ``fresh`` copy is
    left whole. A citation is recognised by shape -- a ``command`` key that is
    ``None`` beside an ``exit_status`` -- so ``citation``, item 11's
    ``parts[]``, the grouped ``citations[]`` and ``detail.cited_evidence`` are
    all covered with no path list to keep in step. A command-backed citation
    carries its command string and is returned untouched.
    """
    return _stripped(report)


def _stripped(value: Any) -> Any:
    if isinstance(value, list):
        return [_stripped(item) for item in value]
    if not isinstance(value, dict):
        return value
    if "exit_status" in value and "command" in value and value["command"] is None:
        value = {key: item for key, item in value.items() if key != "exit_status"}
    return {key: _stripped(item) for key, item in value.items()}
