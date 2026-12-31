"""Re-check a finished ``klt pex`` report's recorded input digests (issue
#10806).

A ``klt pex`` report is committed as the evidence of a block's post-layout
comparison, and ``klt signoff --attest 8`` requires, per cited envelope, an
``envelope_checks`` command that fails when the envelope is stale. ``klt sim
--check`` is that command for a simulation report; ``klt pex`` had none. The
digests a report records for its inputs were write-only here: the one reader
lived inside ``klt signoff``'s item-7 citation grading.
:func:`check_pex_report` is the reader half behind ``klt pex --check`` -- no
engine, PDK or network, only hashing over the files the report already names
-- built on the shared ``--check`` core in
:mod:`klayout_tools._report_verify`, as ``klt drc``/``lvs``/``extract``/``sim
--check`` are.

**What is compared.** One ``checks[]`` row per *input* identity the report
carries, each its recorded SHA-256 digest against the file re-hashed now
(digests of the run's own output netlists are not compared; ``not_checked``
names them):

- :data:`LAYOUT_FIELD` -- the layout the ``layout`` field names, hashed once
  by the ``klt extract`` run and republished as this report's ``provenance``;
- ``testbenches[i].request`` / ``.netlist`` / ``.schematic_netlist`` -- the
  ``request_sha256``/``netlist_sha256``/``schematic_netlist_sha256`` of issue
  #2875: the request JSON, the simulation body it names, and the DUT that
  body ``.include``s (the original file, also under ``--flatten-schematic``);
- :data:`REFERENCE_ROLE` -- ``reference_netlist_sha256``;
- :data:`COEFFICIENT_FILE_FIELD` -- the ``--parasitics-file`` of issue #11236,
  when the report names one under ``extraction.coefficient_file``;
- :data:`TEMPCO_FILE_FIELD` -- the ``--resistance-tempco-file`` of issue
  #12122, when the report names one.

The netlist side is enumerated by :func:`pex_schematic_inputs`, the reader
``klt signoff`` uses for the same purpose (moved here from
``signoff_pex_disclosure``, so the two verbs share one enumeration without a
``pex`` -> ``signoff`` import).

**Never a silent pass.** ``status: "match"`` needs every row to match, and a
row is a non-match when:

- the file hashes differently now (``actual`` is the new digest);
- the file is there but cannot be read (``error`` carries the ``OSError``);
- the input cannot be located: the file is gone (``input_not_found`` names
  where it was looked for), or the report redacted its path as ``scope:
  "external"`` or recorded none (``error`` says so). Nothing is accepted on
  a name or a claim;
- the report carries no digest for an input its mode should have recorded
  (``expected: null``): a report from before the layout hash or issue #2875.
  Which inputs are owed is decided by the report itself -- every
  ``testbenches[]`` entry owes all three, and ``reference_netlist`` is owed
  unless the run had none (an ``--extract-only`` run without
  ``--reference-netlist`` records it ``absent`` with a ``null`` digest);
- ``testbenches`` cannot be read: only a ``--measure-command`` or
  ``--extract-only`` report may have none, so in any other mode (a missing or
  unknown one included) an absent or empty list is a row of its own, as is, in
  every mode, a value that is not a list or an entry that is not an object;
- ``testbenches`` has lost an entry: in every mode, a list shorter than the
  run's recorded ``coverage.testbenches`` (or a recorded value that is not a
  count), or ``delta[]`` rows naming more distinct testbenches than the list
  holds, add that same row.

A ``--measure-command`` or ``--extract-only`` report has no ``testbenches[]``
and is checked on what it does record. ``not_checked`` names what a ``match``
does not cover; the codes are listed beside :data:`NESTED_INCLUDES`.

Paths resolve the way every ``--check`` reads them
(:func:`~klayout_tools._report_verify.resolve_committed_path`): a ``scope:
"repo"`` echo against the checkout containing the report, a bare string from
the working directory.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from ._digest import content_hash, sha256_file
from ._report_verify import (
    build_check_result,
    get_path,
    hash_check,
    load_committed_report,
)
from ._report_verify_hints import input_hash_check
from .pex_errors import PexError

#: ``checks[].field`` of the layout: the digest recorded under
#: ``provenance.input.content_hash`` (the ``layout`` field names the file).
LAYOUT_FIELD = "provenance.input.content_hash"

#: ``checks[].field`` of the run's reference netlist (the DUT, or the
#: ``--reference-netlist`` a ``--measure-command`` / ``--extract-only`` run
#: was given).
REFERENCE_ROLE = "reference_netlist"

#: ``checks[].field`` of the ``--parasitics-file`` (issue #11236). Unlike a
#: curated deck it is a working-tree input. Its digest is recorded as the bare
#: hex ``sha256sum`` prints, the form ``klt extract --check`` compares.
COEFFICIENT_FILE_FIELD = "extraction.coefficient_file.sha256"
TEMPCO_FILE_FIELD = "extraction.resistance_temperature.coefficient_file.sha256"

#: Per ``testbenches[]`` entry, the roles of issue #2875; ``<role>_sha256``
#: is the key each digest is recorded under and the entry's ``<role>`` field
#: the ``{path, scope}`` echo of the file it hashed.
TESTBENCH_ROLES = ("request", "netlist", "schematic_netlist")

#: ``checks[].field`` of a ``testbenches`` value that cannot be read; one bad
#: entry of a list is ``testbenches[i]``.
TESTBENCHES_FIELD = "testbenches"

#: ``measurement.mode`` (issue #2478) of a run measured by a caller's command.
COMMAND_MODE = "command"

#: ``measurement.mode`` of a run that measured nothing and may therefore
#: have been given no reference netlist at all.
EXTRACT_ONLY_MODE = "extract-only"

#: The modes whose run has no testbench, so records an empty ``testbenches``.
NO_TESTBENCH_MODES = (COMMAND_MODE, EXTRACT_ONLY_MODE)

#: ``not_checked`` codes: what a ``match`` does not cover.
#:
#: - ``nested_includes``: a file reached only through a netlist's own
#:   ``.include``/``.inc``/``.lib`` lines (a model, a corner library) is not
#:   recorded, and so is not checked;
#: - ``deck``: ``provenance.deck``/``runset`` pin the extraction method, a
#:   property of the installed ``klt`` and PDK rather than a working-tree
#:   input, and are not re-hashed here -- nor is a ``--deck-file`` runset.
#:   A ``--parasitics-file`` has its own row (:data:`COEFFICIENT_FILE_FIELD`);
#: - ``def_pins``: the ``--def-pins`` file, which decides the declared pins,
#:   is not recorded;
#: - ``extracted_netlist``: the netlist the report names in ``netlist`` is the
#:   run's output, and is not re-hashed (nor is ``extraction.netlist_sha256``,
#:   or any per-top netlist under ``tops[]``);
#: - ``device_only_netlist``: the parasitic-free netlist of
#:   ``--device-only-leg`` is an output too; listed when the report names one;
#: - ``flattened_schematic``: so is ``schematic_flatten.netlist``
#:   (``--flatten-schematic``); listed when the report records one;
#: - ``request_files``: what a testbench request names besides its
#:   ``netlist`` (the ``models.lib`` model library, for one) is not recorded,
#:   or, for a staged model, is a ``staged_model_inputs[].source_sha256`` with
#:   no path to re-hash; listed unless the mode is one that has no testbench;
#: - ``measure_command``: a ``--measure-command`` run's command is echoed in
#:   ``measurement.command``, never hashed or run.
NESTED_INCLUDES = "nested_includes"
DECK = "deck"
DEF_PINS = "def_pins"
EXTRACTED_NETLIST = "extracted_netlist"
REQUEST_FILES = "request_files"
DEVICE_ONLY_NETLIST = "device_only_netlist"
FLATTENED_SCHEMATIC = "flattened_schematic"
MEASURE_COMMAND = "measure_command"


def pex_schematic_inputs(envelope: Mapping[str, Any]) -> list[tuple[str, Any, Any]]:
    """``(role, path_value, recorded_digest)`` for every schematic-side
    content identity a ``klt pex`` envelope records (issue #2875): per
    testbench the request JSON, its simulation body and the schematic DUT,
    plus the run's ``reference_netlist``. A digest the envelope does not
    carry (every pre-#2875 envelope) yields no entry: whether that absence
    is itself a non-match is :func:`check_pex_report`'s decision, and ``klt
    signoff`` keeps its layout-only verification of a legacy envelope,
    visibly lacking this one.
    """
    found: list[tuple[str, Any, Any]] = []
    testbenches = envelope.get("testbenches")
    if isinstance(testbenches, list):
        for index, entry in enumerate(testbenches):
            if not isinstance(entry, Mapping):
                continue
            for role in TESTBENCH_ROLES:
                digest = entry.get(f"{role}_sha256")
                if isinstance(digest, str) and digest:
                    found.append(
                        (f"testbenches[{index}].{role}", entry.get(role), digest)
                    )
    digest = envelope.get("reference_netlist_sha256")
    if isinstance(digest, str) and digest:
        found.append(("reference_netlist", envelope.get("reference_netlist"), digest))
    return found


def _delta_testbenches(envelope: Mapping[str, Any]) -> int:
    """How many distinct testbenches the ``delta[]`` rows name (a
    ``--measure-command`` row's ``testbench`` is ``null``). A lower bound on
    the run's: two requests sharing a file stem are one name. All there is for
    a report without ``coverage.testbenches``."""
    delta = envelope.get("delta")
    rows = delta if isinstance(delta, list) else []
    names = (row.get("testbench") for row in rows if isinstance(row, Mapping))
    return len({name for name in names if isinstance(name, str)})


def _listed_testbenches(envelope: Mapping[str, Any]) -> int:
    testbenches = envelope.get("testbenches")
    return len(testbenches) if isinstance(testbenches, list) else 0


def _lost_testbenches(envelope: Mapping[str, Any]) -> str | None:
    """Why the report's own fields say ``testbenches`` has lost an entry, or
    ``None``. ``coverage.testbenches`` is the exact number of entries the run
    wrote, those without a ``delta[]`` row included; a report without one
    (before issue #1996) is held to the ``delta[]`` names alone."""
    listed = _listed_testbenches(envelope)
    coverage = envelope.get("coverage")
    if isinstance(coverage, Mapping) and "testbenches" in coverage:
        count = coverage["testbenches"]
        if type(count) is not int or count < 0:
            return "the report's coverage.testbenches is not a count"
        if count > listed:
            return (
                f"the report's coverage.testbenches records {count} testbench(es) "
                f"but testbenches holds {listed}"
            )
    named = _delta_testbenches(envelope)
    if named > listed:
        return (
            f"the report's delta[] rows name {named} testbench(es) but "
            f"testbenches holds {listed}"
        )
    return None


def _testbench_roles(envelope: Mapping[str, Any], mode: Any) -> list[str]:
    """``testbenches[i].<role>`` for every entry, whether or not it carries
    the digest -- the same entries :func:`pex_schematic_inputs` reads. What
    cannot be read is named itself (:data:`TESTBENCHES_FIELD`, or
    ``testbenches[i]``), so a damaged list never silently owes nothing; nor
    does one that has lost an entry (:func:`_lost_testbenches`)."""
    testbenches = envelope.get("testbenches")
    short = _lost_testbenches(envelope) is not None
    if testbenches is None or testbenches == []:
        owes_none = mode in NO_TESTBENCH_MODES and not short
        return [] if owes_none else [TESTBENCHES_FIELD]
    if not isinstance(testbenches, list):
        return [TESTBENCHES_FIELD]
    roles = [TESTBENCHES_FIELD] if short else []
    for index, entry in enumerate(testbenches):
        name = f"testbenches[{index}]"
        if isinstance(entry, Mapping):
            roles.extend(f"{name}.{role}" for role in TESTBENCH_ROLES)
        else:
            roles.append(name)
    return roles


def _records_no_reference(envelope: Mapping[str, Any]) -> bool:
    """The report says the run had no reference netlist at all."""
    value = envelope.get("reference_netlist")
    return value is None or (
        isinstance(value, Mapping) and value.get("scope") == "absent"
    )


def _owed_roles(envelope: Mapping[str, Any], mode: Any) -> list[str]:
    """Every role this report should carry a digest for: all three per
    testbench, and the reference unless an ``--extract-only`` run had none."""
    roles = _testbench_roles(envelope, mode)
    if _records_no_reference(envelope) and mode == EXTRACT_ONLY_MODE:
        return roles
    return [*roles, REFERENCE_ROLE]


def _unlocated(echoed: Any) -> str:
    """The ``error`` of a recorded digest whose input names no file here."""
    scope = echoed.get("scope") if isinstance(echoed, Mapping) else None
    named = f"records this input with scope {scope!r} and" if scope else ""
    return (
        f"the report {named} names no path to re-hash, so its recorded "
        "digest cannot be confirmed"
    )


def _input_row(
    role: str,
    echoed: Any,
    recorded: str,
    report_path: str,
    hasher: Callable[[str | None], str | None] = content_hash,
) -> dict[str, Any]:
    """One recorded identity: the file re-hashed where the report's own echo
    places it, with the shared not-found diagnostic, and an ``error`` when
    the file cannot be read or the echo names nothing to look for (a
    redacted or absent path)."""
    try:
        check = input_hash_check(
            role, recorded, echoed, report_path, hasher=hasher, override_hint=None
        )
    except OSError as exc:
        check = hash_check(role, recorded, None)
        check["error"] = f"could not read this input: {exc}"
        return check
    if check["actual"] is None and "input_not_found" not in check:
        check["error"] = _unlocated(echoed)
    return check


def _missing_row(role: str, envelope: Mapping[str, Any]) -> dict[str, Any]:
    """An owed identity the report carries no digest for, or a
    ``testbenches`` list or entry that cannot be read or has been lost."""
    check = hash_check(role, None, None)
    unreadable = role.startswith(TESTBENCHES_FIELD) and not role.endswith(
        TESTBENCH_ROLES
    )
    lost = _lost_testbenches(envelope)
    if role == TESTBENCHES_FIELD and lost is not None:
        problem = lost
    elif unreadable:
        problem = f"the report's {role} is absent, empty or malformed"
    else:
        problem = f"the report records no {role}_sha256 digest"
    check["error"] = f"{problem}, so it cannot be verified; regenerate the report"
    return check


def _layout_row(report: Mapping[str, Any], report_path: str) -> dict[str, Any]:
    recorded = get_path(report, ("provenance", "input", "content_hash"))
    if recorded is None:
        check = hash_check(LAYOUT_FIELD, None, None)
        check["error"] = (
            "the report records no provenance.input.content_hash, so the "
            "layout cannot be verified; regenerate the report"
        )
        return check
    return _input_row(LAYOUT_FIELD, report.get("layout"), recorded, report_path)


def _coefficient_file_rows(
    report: Mapping[str, Any], report_path: str
) -> list[dict[str, Any]]:
    """The :data:`COEFFICIENT_FILE_FIELD` and :data:`TEMPCO_FILE_FIELD` rows,
    each present only for a report of a run given that file: a report of a
    run without ``--parasitics-file`` / ``--resistance-tempco-file`` carries
    no such key."""
    extraction = report.get("extraction")
    if not isinstance(extraction, Mapping):
        return []
    rows: list[dict[str, Any]] = []
    for field in (COEFFICIENT_FILE_FIELD, TEMPCO_FILE_FIELD):
        keys = tuple(field.split(".")[1:-1])
        if keys[0] not in extraction:
            continue
        entry = get_path(extraction, keys)
        entry = entry if isinstance(entry, Mapping) else {}
        recorded = entry.get("sha256")
        if not isinstance(recorded, str) or not recorded:
            check = hash_check(field, None, None)
            check["error"] = (
                f"the report records no {field} digest, so it cannot be "
                "verified; regenerate the report"
            )
            rows.append(check)
            continue
        echoed = entry.get("path")
        rows.append(
            _input_row(field, echoed, recorded, report_path, hasher=sha256_file)
        )
    return rows


def check_pex_report(report_path: str) -> dict[str, Any]:
    """``klt pex --check``: re-hash a finished report's recorded inputs
    against the working tree. Raises :class:`~klayout_tools.pex_errors.PexError`
    for a missing or unparseable report; a report that records too little is
    a ``drifted`` result, never an error and never ``match``. Every input
    digest the report records is compared, even one its mode did not owe."""
    report = load_committed_report(report_path, PexError)
    mode = get_path(report, ("measurement", "mode"))
    recorded = {
        role: (echoed, digest) for role, echoed, digest in pex_schematic_inputs(report)
    }
    roles = _owed_roles(report, mode)
    if REFERENCE_ROLE in recorded and REFERENCE_ROLE not in roles:
        roles.append(REFERENCE_ROLE)
    checks = [_layout_row(report, report_path)]
    for role in roles:
        if role in recorded:
            echoed, digest = recorded[role]
            checks.append(_input_row(role, echoed, digest, report_path))
        else:
            checks.append(_missing_row(role, report))
    checks.extend(_coefficient_file_rows(report, report_path))
    result = build_check_result(report_path=report_path, checks=checks)
    not_checked = [NESTED_INCLUDES, DECK, DEF_PINS, EXTRACTED_NETLIST]
    if mode not in NO_TESTBENCH_MODES:
        not_checked.append(REQUEST_FILES)
    if report.get("device_only_netlist") is not None:
        not_checked.append(DEVICE_ONLY_NETLIST)
    if report.get("schematic_flatten") is not None:
        not_checked.append(FLATTENED_SCHEMATIC)
    if mode == COMMAND_MODE:
        not_checked.append(MEASURE_COMMAND)
    result["not_checked"] = not_checked
    return result
