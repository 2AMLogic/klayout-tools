"""The ``klt signoff --attest --check`` drift result, and naming the
``attestation.checks[]`` entry each drift entry is about (issue #5460).

``klt signoff --attest ITEM --inventory INV --check COMMITTED`` diffs the
freshly re-attested envelope against the committed one through the shared
``--rerun`` machinery, so each ``drift[]`` entry's ``field`` is a dotted
*positional* pointer: ``attestation.checks.17.content_hash``. That pointer is
contract surface shared with ``klt drc``/``extract``/``lvs`` and is not
rewritten here. But on its own it identifies nothing a reader can act on --
and the index is not even stable, because file-presence checks are sorted by
path, so inventorying one new file renumbers every entry after it. Acting on
the report means opening the committed envelope and counting to entry 17.

This module supplies the additive ``drift[].check`` object that names the
check instead, which matters most where the report is the only artifact a
reader has: a CI job log, or a reviewer on a PR they did not write.

It also supplies the additive ``failed_commands`` list (issue #11262): a
failed declared command and a changed inventoried input both report
``status: "drifted"`` and exit ``3``, and only this list says which of the
two this run saw.

Split out of ``signoff_attest`` for the per-file size ratchet
(``scripts/check_file_size_baseline.py``), the same reason
``signoff_attest_text`` and ``signoff_attest_item9`` are separate modules.
It deliberately imports nothing from ``signoff_attest`` -- it reads only the
envelopes and check dicts it is handed -- so both that module and
``signoff_attest_stream`` can use it.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any

from . import signoff_attest_item9 as item9
from ._report_verify import VOLATILE_PROVENANCE_PATHS, build_rerun_result
from .signoff_attest_binding import CHECK_IDENTITY_KEYS as CHECK_IDENTITY_KEYS
from .signoff_attest_binding import check_identity
from .signoff_attest_shape import promote_committed_only_input_scalars, shape_mismatch

#: Volatile envelope paths ``--check`` excludes from drift: the producing
#: build's version strings. A `klt` upgrade that attests byte-identical
#: inputs with identical outcomes is not evidence drift.
VOLATILE_ATTESTATION_PATHS = VOLATILE_PROVENANCE_PATHS

#: The keys a ``skipped_checks[]`` entry reports for a carried command check.
#: A carried command check may disclose the item-9 ``documented_argv`` fields
#: (issue #5463), so they survive the skip-list filter too;
#: :mod:`.signoff_attest_carry` imports the tuple from here.
SKIPPED_CHECK_KEYS = (
    "role",
    "name",
    "target",
    "argv",
    "cwd",
    "passed",
    *item9.DOCUMENTED_KEYS,
)

#: The keys a ``failed_commands[]`` entry reports for a ``command`` check
#: that ran in this ``--check`` (or was served from the ledger) and did not
#: pass (issue #11262): what names it -- ``role``, then ``target`` /
#: ``name`` / ``testbench`` where the check carries one -- and the ``argv``
#: / ``cwd`` that ran, with the ``exit_status`` it returned and its
#: ``error`` token where it carries one (``timeout``, ``launch_failed``,
#: ``candidate_mismatch``).
FAILED_COMMAND_KEYS = (
    "role",
    "target",
    "name",
    "testbench",
    "argv",
    "cwd",
    "exit_status",
    "error",
)

#: A ``drift[].field`` pointer at (or into) one ``attestation.checks[]``
#: entry, capturing its index. Deliberately not anchored at the end: the
#: drifted leaf may sit further down the check
#: (``attestation.checks.17.content_hash``,
#: ``attestation.checks.3.mismatches.0.actual``). A whole-list
#: ``attestation.checks`` entry -- the length-mismatch branch of
#: ``diff_verdict_fields`` -- names no single check and does not match.
_CHECK_DRIFT_FIELD = re.compile(r"attestation\.checks\.(\d+)(?:\.|\Z)")


def annotate_check_drift(
    drift: list[dict[str, Any]], checks: Sequence[Mapping[str, Any]]
) -> None:
    """Attach an additive ``check`` identity object, in place, to every
    ``drift`` entry whose ``field`` names one entry of ``checks``.

    ``field``, ``committed`` and ``fresh`` are left exactly as
    ``diff_verdict_fields`` produced them -- the dotted positional pointer is
    shared contract surface -- so this only *adds* the
    ``role``/``path``/``target``/... that name the drifted check.

    The identity is taken from the **fresh** checks (what ``checks`` is). A
    list is only diffed index-by-index when both sides have the same length,
    so the index is in range on both; and where the committed and fresh
    checks at one index disagree about their identity, that disagreement is
    itself a ``drift`` entry carrying both values, so nothing is lost by
    taking one side.

    Entries that name no single check are left without the key: a whole-list
    ``attestation.checks`` entry (the length-mismatch branch, which is what
    an inventory that gained or lost a file still produces), ``status``, and
    anything outside ``attestation.checks``.
    """
    for entry in drift:
        matched = _CHECK_DRIFT_FIELD.match(entry["field"])
        if matched is None:
            continue
        index = int(matched.group(1))
        if index < len(checks) and "role" in checks[index]:
            entry["check"] = check_identity(checks[index])


def yaml_notes(
    committed: Mapping[str, Any], fresh: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """The informational notes for ``attest: "yaml"`` checks whose raw bytes
    drifted while the canonical hash held (issue #5862): one
    ``{check, path, note}`` per such check. ``raw_content_hash`` rides in
    the envelope *only* so this comparison is possible -- the drift diff
    excludes it (:func:`drift_result`), so the note is the one place the
    difference surfaces. Live-result only: never written into an envelope,
    which is why a note never keeps a byte-differing ``--check`` green on
    its own (``content_hash`` participates in the diff like any field)."""
    checks = (committed.get("attestation") or {}).get("checks")
    fresh_checks = (fresh.get("attestation") or {}).get("checks")
    if (
        not isinstance(checks, list)
        or not isinstance(fresh_checks, list)
        or len(checks) != len(fresh_checks)
    ):
        return []
    notes: list[dict[str, Any]] = []
    for committed_check, check in zip(checks, fresh_checks, strict=True):
        if not isinstance(committed_check, Mapping):
            continue
        if (
            check.get("attest") == "yaml"
            and check.get("content_hash") is not None
            and check.get("content_hash") == committed_check.get("content_hash")
            and check.get("raw_content_hash") != committed_check.get("raw_content_hash")
        ):
            notes.append(
                {
                    "check": check_identity(check),
                    "path": check["path"],
                    "note": (
                        "raw bytes differ; canonical yaml hash unchanged "
                        '(attest: "yaml")'
                    ),
                }
            )
    return notes


def _description_added_across_builds(
    committed: dict[str, Any], fresh: dict[str, Any]
) -> bool:
    """Recognize a missing disclosure echo when both builds bind the same inventory."""
    old = committed.get("attestation")
    new = fresh["attestation"]
    if not isinstance(old, dict) or "description" in old or "description" not in new:
        return False
    old_provenance = committed.get("provenance")
    if not isinstance(old_provenance, dict):
        return False
    provenance = fresh["provenance"]
    versions = (old_provenance.get("klt_version"), provenance.get("klt_version"))
    if versions[0] == versions[1] or not all(
        isinstance(version, str) and version and "+unknown" not in version
        for version in versions
    ):
        return False
    # Item 2 pins the stream in provenance.input and its inventory separately.
    if fresh["t1_item"] == 2:
        binding, previous = new.get("inventory"), old.get("inventory")
    else:
        binding, previous = provenance.get("input"), old_provenance.get("input")
    return (
        isinstance(binding, dict)
        and bool(binding.get("content_hash"))
        and binding == previous
    )


def drift_result(
    committed_path: str,
    committed: dict[str, Any],
    fresh: dict[str, Any],
    view: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """The ``--attest --check`` response: ``fresh`` diffed against the
    committed envelope, with ``skipped_checks``, ``failed_commands`` and
    ``fresh_status`` beside it and every check-scoped ``drift`` entry
    annotated by :func:`annotate_check_drift`.

    ``failed_commands`` (issue #11262) tells a failed declared command from
    input drift, which share ``status`` and the exit code: it lists every
    ``command`` check this run ran, or served from the ledger, and did not
    pass -- ``[]`` when none did. It is read off the fresh envelope's own
    checks, so a failed command is listed whether or not an inventoried
    input also changed in the same run. A ``local_only`` check carried from
    the committed envelope did not run here: it is reported under
    ``skipped_checks`` with its committed outcome and never under
    ``failed_commands``, as are the non-command failures (presence, pin,
    hash), which stay where they always were -- ``fresh_status`` and
    ``drift[]``.

    ``view`` (record format, issue #5945) maps ``fresh`` to the part of it
    that is committed -- the judgment envelope without its per-file checks
    -- and that is what the positional ``drift[]`` pointers index.

    For item 1, ``shape_mismatch`` also names a change in the
    ``provenance.input`` binding keys across releases (#4764), and the
    committed-only input scalars that change implies are promoted into
    ``drift`` (#6627) -- so a ``shape_mismatch`` never accompanies
    ``status: "match"``."""
    # ``skipped`` marks a local_only check this run did not execute; its
    # (carried-through) outcome is the committed one, so it is reported beside
    # the diff rather than as a difference from the committed envelope.
    skipped = []
    failed = []
    for check in fresh["attestation"]["checks"]:
        if check.pop("skipped", False):
            skipped.append(
                {key: check[key] for key in SKIPPED_CHECK_KEYS if key in check}
            )
        elif check["check"] == "command" and not check["passed"]:
            failed.append(
                {key: check[key] for key in FAILED_COMMAND_KEYS if key in check}
            )
    compared = fresh if view is None else view(fresh)
    # A yaml check's raw_content_hash is deliberately unbound (informational
    # only), so it is excluded here per call -- VOLATILE_ATTESTATION_PATHS is
    # positional and cannot express "this key under any check" -- and any
    # committed-vs-fresh difference is reported as a live note instead.
    checks = compared["attestation"]["checks"]
    exclude = VOLATILE_ATTESTATION_PATHS | {
        ("attestation", "checks", str(index), "raw_content_hash")
        for index in range(len(checks))
    }
    if fresh.get("t1_item") == 9:
        exclude |= {("provenance", "tool_pin_bump")}
    # An unknown running build can only disclose that it could not verify the
    # klt pin. Keep comparing the pin and verdict across builds.
    exclude |= {
        ("attestation", "checks", str(index), "unverifiable")
        for index, check in enumerate(checks)
        if check["check"] == "pin" and check["role"] == "tool_version"
    }
    # Ledger-sourced results are marked in the envelope without making a
    # ledger-backed run drift against a directly launched one (issue #8481);
    # likewise a resumed envelope's `carried` marks (issue #11132).
    exclude |= {
        ("attestation", "checks", str(index), field)
        for index, check in enumerate(checks)
        if check["check"] == "command"
        for field in ("ledger_sourced", "carried")
    }
    if _description_added_across_builds(committed, fresh):
        exclude |= {("attestation", "description")}
    result = build_rerun_result(
        report_path=committed_path,
        committed=committed,
        fresh=fresh,
        exclude=exclude,
        fresh_for_diff=compared,
        mode="check",
    )
    mismatch = shape_mismatch(committed, fresh)
    if mismatch is not None:
        result["shape_mismatch"] = mismatch
        promote_committed_only_input_scalars(result, committed, fresh)
    annotate_check_drift(result["drift"], checks)
    notes = yaml_notes(committed, fresh)
    if notes:
        result["notes"] = notes
    fresh_payload = result.pop("fresh")
    result["fresh_status"] = fresh_payload["status"]
    result["skipped_checks"] = skipped
    result["failed_commands"] = failed
    result["fresh"] = fresh_payload
    return result
