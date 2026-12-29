"""Opt-in ``klayout`` DRC engine (issue #565): a subprocess wrapper.

Split out of :mod:`klayout_tools.drc` (issue #3704) along the seam the
module docstring there already documents: the default engine is pure
``klayout.db``, while this engine shells out to the standalone ``klayout``
application binary (``klayout -b``) to run a PDK-native DRC-DSL script
(``.lydrc``/``.drc``) instead of this package's own curated ``DrcRule``
tables. It mirrors ``lvs.py``'s ``"netgen"`` engine (issue #343) closely --
binary resolution without a ``shutil.which`` precheck, timeout handling, and
the "never trust the exit code, parse the tool's own report" discipline are
all copied from ``_run_netgen_lvs``/``_parse_netgen_report``/
``_cleanup_netgen_work_dir`` (see those functions' docstrings in ``lvs.py``).
The caller-facing writeup is ``docs/cli/drc.md``, "Engine" -> "klayout".
The public names :func:`run_drc_klayout_engine`,
:func:`load_rule_category_manifest` and ``KLAYOUT_ENGINE_DEFAULT_TIMEOUT_S``
remain importable from :mod:`klayout_tools.drc`.

This module is the verdict run (:func:`run_drc_klayout_engine`) plus the
re-exports that keep its callers and tests resolving; each subsystem it
orchestrates lives in a ``drc_klayout_*`` sibling, every one split out of
this module for the file-size ratchet (the latest being issue #8696), and
:func:`run_drc_klayout_engine`'s docstring names the owner for each.
"""

from __future__ import annotations

import os
import subprocess as subprocess
import tempfile
from typing import Any

from . import env_provenance, env_provenance_repo
from ._drc_gf180_3lm import prelude_files
from ._layout import load_layout, select_top_cells
from .coverage import coverage_rollup, rollup_status
from .drc import CODE_MULTIPLE_TOP_CELLS, SCHEMA_VERSION, DrcError
from .drc_deck_define import derive_deck, validate_deck_defines
from .drc_deck_includes import _deck_script_files as _deck_script_files
from .drc_gf180_options import gf180_effective_options
from .drc_klayout_abort import (
    _KLAYOUT_DECK_ERROR_DETAIL_MAX_LINES as _KLAYOUT_DECK_ERROR_DETAIL_MAX_LINES,
)
from .drc_klayout_abort import _klayout_deck_error_lines as _klayout_deck_error_lines
from .drc_klayout_abort import deck_abort_info
from .drc_klayout_app import (
    _klayout_environment,
    _klayout_provenance,
    _preflight_klayout_version,
    _resolve_klayout_executable,
    _warn_binary_mismatch,
)
from .drc_klayout_artifacts import check_deck_artifact_paths, retained_deck_artifacts
from .drc_klayout_assertion import _rerun_assertion_kwargs as _rerun_assertion_kwargs
from .drc_klayout_assertion import (
    _validate_expected_rule_categories,
    _validate_expected_rule_category_names,
    check_control_fired_names,
    evaluate_category_assertion,
)
from .drc_klayout_assertion import (
    load_rule_category_manifest as load_rule_category_manifest,
)
from .drc_klayout_attribution import _attribute_violations_to_instances
from .drc_klayout_coverage import (
    _klayout_engine_coverage,
    _packaged_asap7_isolation_only_rules,
    _packaged_asap7_unchecked_rules,
)
from .drc_klayout_coverage import (
    _unmodeled_rules_for_deck as _unmodeled_rules_for_deck,
)
from .drc_klayout_launch import (
    _DECK_OUTPUT_WORKDIR_PLACEHOLDER as _DECK_OUTPUT_WORKDIR_PLACEHOLDER,
)
from .drc_klayout_launch import (
    _check_klayout_run,
    _cleanup_klayout_drc_work_dir,
    _klayout_deck_output,
    deck_input,
    launch_klayout_deck,
)
from .drc_klayout_preflight import _deck_tree_identity as _deck_tree_identity
from .drc_klayout_preflight import (
    _missing_deck_globals_warning,
    _preflight_deck_host_tools,
    _with_deck_tree,
)
from .drc_klayout_preflight import _scan_deck_host_commands as _scan_deck_host_commands
from .drc_klayout_preflight import scan_deck_globals as scan_deck_globals
from .drc_klayout_rdb import _parse_klayout_rdb_report
from .drc_klayout_selection import (
    native_selection,
    selection_fields,
)
from .drc_negative_control import run_negative_control
from .pdk import PdkNotFoundError, find_pdk_for_deck
from .pdk_root_token import deck_token_root, tokenise_pdk_path

# `X as X` re-exports keep `klayout_tools.drc_klayout_engine.<name>` resolving
# for names defined here before the issue #8696 split. `drc.py` relies on
# `load_rule_category_manifest` and `_rerun_assertion_kwargs`, `pdk_decks.py`
# on `scan_deck_globals`, `drc_report_check.py` on `_deck_tree_identity`, and
# the tests read the rest off the module or monkeypatch `engine_module.<name>`
# -- so the verdict run below calls `_check_klayout_run`, `launch_klayout_deck`
# and `_preflight_klayout_version` as bare names, resolved through *this*
# module's globals. `subprocess` is imported only as that monkeypatch target
# (`engine_module.subprocess.run`); this module no longer calls it.

#: Default `klayout -b -r ...` wall-clock budget -- the same idiom as
#: `lvs.py`'s `_NETGEN_DEFAULT_TIMEOUT_S`, but scoped to a single DRC deck
#: run rather than a netlist compare. Overridable via `klt drc`'s
#: `--timeout-s` flag.
KLAYOUT_ENGINE_DEFAULT_TIMEOUT_S = 300.0


def _resolve_provenance_pdk(
    pdk_variant: str | None, pdk_root: str | None, deck_name: str | None = None
) -> dict[str, Any] | None:
    """The :func:`klayout_tools.pdk.find_pdk` record for ``provenance.pdk``
    when ``--pdk``/``--pdk-root`` was given, else ``None``. A missing PDK
    raises :class:`DrcError`."""
    if pdk_variant is None and pdk_root is None:
        return None
    try:
        return find_pdk_for_deck(deck_name, variant=pdk_variant, root=pdk_root)
    except PdkNotFoundError as exc:
        raise DrcError(str(exc)) from exc


def run_drc_klayout_engine(
    path: str,
    deck_file: str,
    top: str | None = None,
    timeout_s: float = KLAYOUT_ENGINE_DEFAULT_TIMEOUT_S,
    deck_vars: dict[str, str] | None = None,
    deck_defines: dict[str, str] | None = None,
    pdk_variant: str | None = None,
    pdk_root: str | None = None,
    allow_deck_errors: bool = False,
    allow_missing_host_tools: bool = False,
    expected_rule_categories: int | None = None,
    min_klayout_version: str | None = None,
    expected_rule_category_names: list[str] | None = None,
    negative_control: str | None = None,
    negative_control_categories: list[str] | None = None,
    deck_name: str | None = None,
    max_violations: int | None = None,
    klayout_binary: str | None = None,
    native_deck: dict | None = None,
    keep_deck_artifacts: str | None = None,
    _publish_artifacts_on_success: bool = True,
    expect_deck_hash: str | None = None,
) -> dict[str, Any]:
    """Run a PDK-native KLayout DRC-DSL rule-deck script (``deck_file``,
    typically resolved via :func:`klayout_tools.pdk.drc_deck_file` or an
    explicit ``--deck-file`` override) against the layout at ``path`` via
    ``klayout -b -r <deck_file> -rd input=<path> -rd report=<tmp>.lyrdb`` --
    opt-in alongside :func:`run_drc`'s curated, pip-only engine
    (``docs/cli/drc.md``, "Engine"). The resolved ``native_deck`` can select
    a packaged startup macro (``-rm``) ahead of the main script; the
    ``.lyrdb`` report is parsed by
    :func:`~klayout_tools.drc_klayout_rdb._parse_klayout_rdb_report`.

    ``deck_vars`` (--deck-var, #1302) appends ordered ``-rd name=value`` pairs
    after ``input`` and ``report``. Set the PDK wrapper's FEOL, BEOL or metal-stack
    globals when its deck gates rules on them. Missing toggles can leave a
    valid empty report. Self-contained decks such as sky130A need no extras.

    ``deck_defines`` (--deck-define, issue #11721) overrides constants the deck
    hard-codes rather than reads as globals (:mod:`klayout_tools.drc_deck_define`).

    ``negative_control`` (issue #3076, CLI ``--negative-control``) names a
    known-bad fixture layout that the same deck must flag: it is run first
    with identical options, and zero violations (or a missing
    ``negative_control_categories`` entry) raises :class:`DrcError` (code
    ``negative_control_failed``). The outcome is recorded under
    ``negative_control``; :mod:`klayout_tools.drc_negative_control` owns the
    fixture's ``top`` substitution (issue #8218) and its error attribution.

    Like ``lvs.py``'s ``_run_netgen_lvs``, never trust the exit code alone;
    the details live on the owning helpers:

    - :func:`~klayout_tools.drc_klayout_launch.launch_klayout_deck` starts
      the run; :func:`~klayout_tools.drc_klayout_launch._check_klayout_run`
      judges it: a missing report (or a klayout crash, issue #3811) is never
      tolerable, and a report file's *presence* is not completion either
      (issue #1941) -- an aborted deck leaves a partial report that reads
      as ``clean`` only when ``allow_deck_errors`` (CLI:
      ``--allow-deck-errors``) accepts it, recorded in ``engine_deck_errors``.
      :mod:`klayout_tools.drc_klayout_abort` owns the raised error's detail.
    - :func:`~klayout_tools.drc_klayout_preflight._preflight_deck_host_tools`
      (issue #2333) fails, before the launch, a deck that shells out to a
      host utility this machine lacks; ``allow_missing_host_tools`` (CLI:
      ``--allow-missing-host-tools``) skips that static, conservative scan.
    - :func:`~klayout_tools.drc_klayout_app._preflight_klayout_version`
      honours ``min_klayout_version`` (CLI: ``--min-klayout-version``, issue
      #2689); neither allow flag bypasses it.

    ``top`` (issue #3788) names the one top cell to check. A deck reads
    ``$input`` as a single-top layout, so with several top cells and ``top``
    given, the deck runs against a temporary stream holding only that cell's
    subtree (the input file is untouched); without ``top`` that case raises
    :class:`DrcError` (``code="multiple_top_cells"``) before KLayout is
    launched, and a single-top stream passes through unchanged. A given
    ``top`` is recorded as the report's ``top`` (issue #7000), replayed by
    ``--check --rerun``. That temporary stream is GDS2, so a database unit
    GDS2 cannot carry raises :class:`DrcError` before it is written
    (:func:`~klayout_tools.drc_klayout_launch.deck_input`, issue #10527).

    The returned dict matches :func:`run_drc`'s documented top-level shape
    (``schema_version``, ``file``, ``deck``, ``dbu_um``, ``status``,
    ``violation_count``, ``rule_counts``, ``violations``, ``coverage``,
    ``provenance``) plus the additive ``"engine": "klayout"`` and, only on a
    tolerated deck-error run, ``engine_deck_errors`` (issue #1941):
    ``{"exit_status": <int>, "error_lines": [<klayout's own ERROR lines>]}``.
    Every native report carries ``deck_output`` (scrubbed stdout, its line
    count and truncation flag); with ``keep_deck_artifacts`` it also records
    the original file and full logs under ``deck_artifacts``. ``deck`` names
    the script by path -- the ``$PDK_ROOT/<relative>`` token when it sits
    inside the resolved PDK root (issue #8493; likewise
    ``native_deck.deck_file``). A completed run must satisfy
    ``expect_deck_hash`` before it publishes retained files.

    ``coverage`` differs in kind from the curated engine's: an externally-run
    script has no declarative rule table here, so the layer-level sub-fields
    (``deck_layers``/``layers_checked``/``layers_in_stream_without_rules``/
    ``rules_skipped``/``voltage_domain_warnings``/``deck_scope``) are empty
    lists, never fabricated (``docs/cli/drc.md``, "Engine" -> "klayout").
    Why a zero-finding run without a caller-vouched assertion is
    ``coverage_unknown`` (exit 4) rather than ``clean`` is specified in
    :func:`~klayout_tools.drc_klayout_coverage._klayout_engine_coverage`
    and :func:`~klayout_tools.drc_klayout_rdb._parse_klayout_rdb_report`
    (a declared category is not proof of execution), and in the ``drc
    --engine klayout`` row of ``docs/coverage-contract.md``. A found
    violation always overrides: ``status`` is ``"violations"`` and that
    rule's id is recorded as checked.

    ``expected_rule_categories`` (CLI ``--expect-rule-categories N``, issue
    #2697) and ``expected_rule_category_names`` (CLI
    ``--expect-rule-categories-file PATH``, issue #2806) are the two opt-in,
    caller-vouched forms of that assertion: "this deck, with these inputs,
    declares exactly these RDB rule categories, and I vouch that declaring
    them means they ran". :mod:`klayout_tools.drc_klayout_assertion` owns
    them end to end -- validation, evaluation, the mismatch :class:`DrcError`
    (a same-size swap included) and the ``coverage_assertion`` record. An
    exact match marks every declared category checked, so zero findings
    derive ``status: "clean"`` (exit 0); findings still yield
    ``"violations"``; a tolerated-error run is never satisfied. Neither form
    proves rule execution independently: review the expectation for the deck
    revision, switches and inputs in use, never copy it from the accepted run.
    A deck that declares a category only when it fires declares nothing on a
    clean layout; there the set assertion accepts a ``missing`` name the same
    run's passed ``negative_control`` fired (issue #8979), records it as
    ``coverage_assertion.proven_by_negative_control`` and checks it. A
    control alone still leaves coverage unknown, and a name it fired that the
    manifest omits fails the run before ``path`` is run (issue #8982; see
    :func:`~klayout_tools.drc_klayout_assertion.check_control_fired_names`).

    Narrowed GF180 selections gate the assertion; see
    :func:`klayout_tools.drc_klayout_assertion.gate_assertion_on_selection`.

    ``pdk_variant``/``pdk_root`` (the ``--pdk``/``--pdk-root`` flags, issue
    #1901) are resolved via :func:`klayout_tools.pdk.find_pdk`, when either
    is given, purely for ``provenance.pdk`` -- in addition to the same flags
    one layer up in ``cli/drc_cmd.py`` resolving ``deck_file`` via
    :func:`klayout_tools.pdk.drc_deck_file` when ``--deck-file`` is omitted;
    omitting both leaves ``provenance.pdk`` ``None``. ``deck_name`` (issue
    #4474) constrains that resolution to the deck's PDK family and refuses a
    contradictory ``--pdk``.

    Raises :class:`DrcError` for every failure mode above, plus a missing/
    unreadable ``path`` or ``deck_file`` (checked before the subprocess is
    launched, the same fail-fast order :func:`run_drc` uses for ``path``),
    or ``pdk_variant``/``pdk_root`` given but no matching PDK found.
    """
    _validate_expected_rule_categories(expected_rule_categories)
    expected_names = _validate_expected_rule_category_names(
        expected_rule_category_names, expected_rule_categories
    )
    # Resolved only when `--pdk`/`--pdk-root` was given -- purely for
    # `provenance.pdk` (issue #1901); this engine's own rules come from
    # `deck_file`, resolved separately (possibly using the same flags, one
    # layer up in `cli/drc_cmd.py`'s `drc_deck_file` call), mirroring
    # `run_drc`'s guard so an omitted `--pdk` still yields `provenance.pdk:
    # null`. The report's deck paths tokenise against `deck_root` (#8493).
    pdk_info = _resolve_provenance_pdk(pdk_variant, pdk_root, deck_name)
    deck_root = deck_token_root(pdk_info, deck_file)

    if not os.path.isfile(deck_file):
        raise DrcError(f"deck file not found: {deck_file}")
    validate_deck_defines(deck_file, deck_defines)  # before the control runs it

    # Issue #2333: a vendor driver's host assumptions are not rule checking,
    # but they abort the deck all the same -- and the abort they produce
    # names the wrong thing. Fail before the subprocess, naming the utility.
    _preflight_deck_host_tools(deck_file, allow_missing_host_tools)

    klayout_exe, klayout_override = _resolve_klayout_executable(klayout_binary)
    klayout_app_version = _preflight_klayout_version(klayout_exe, min_klayout_version)
    environment = _klayout_environment(klayout_exe, klayout_override)

    negative_control_result = None
    if negative_control is not None:
        negative_control_result = run_negative_control(
            run_drc_klayout_engine,
            negative_control,
            top,
            negative_control_categories,
            deck_file=deck_file,
            timeout_s=timeout_s,
            deck_vars=deck_vars,
            deck_defines=deck_defines,
            pdk_variant=pdk_variant,
            pdk_root=pdk_root,
            allow_deck_errors=allow_deck_errors,
            allow_missing_host_tools=allow_missing_host_tools,
            klayout_binary=klayout_binary,
            native_deck=native_deck,
        )
        check_control_fired_names(expected_names, negative_control_result)

    # Validates `path` (missing/directory/unreadable) before the subprocess
    # is launched, the same fail-fast order `run_drc` uses -- and gives this
    # engine the input layout's own `dbu`, needed to convert the RDB report's
    # micrometre coordinates back to database units (see
    # `_parse_klayout_rdb_report`).
    layout = load_layout(path, DrcError)
    dbu = layout.dbu

    # Issue #3788: a deck reads `$input` as a single-top layout, so the
    # stream handed to it must have exactly one top cell. Resolve that before
    # launching KLayout rather than let the deck die with a generic message.
    top_cells = select_top_cells(layout, top, DrcError)
    if top is None and len(top_cells) > 1:
        names = ", ".join(sorted(cell.name for cell in top_cells))
        raise DrcError(
            f"'{path}' has {len(top_cells)} top cells ({names}); the klayout "
            "engine needs a single top cell -- pass --top to select one",
            code=CODE_MULTIPLE_TOP_CELLS,
        )

    check_deck_artifact_paths(keep_deck_artifacts, path, deck_file, negative_control)
    work_dir = tempfile.mkdtemp(prefix="klt-drc-klayout-")
    try:
        report_path = os.path.join(work_dir, "report.lyrdb")
        input_path = deck_input(work_dir, path, layout, top_cells, top)
        derived = derive_deck(deck_file, deck_defines, work_dir)
        with retained_deck_artifacts(
            keep_deck_artifacts,
            report_path,
            expect_deck_hash,
            publish_on_success=_publish_artifacts_on_success,
        ) as (raw_log_dir, fields):
            completed = launch_klayout_deck(
                klayout_exe,
                derived.path,
                input_path=input_path,
                report_path=report_path,
                prelude_files=prelude_files(native_deck),
                deck_vars=deck_vars,
                timeout_s=timeout_s,
                raw_log_dir=raw_log_dir,
            )

            selection = native_selection(
                klayout_exe, deck_file, deck_vars, completed, work_dir, timeout_s
            )
            try:
                error_lines, deck_errored = _check_klayout_run(
                    completed, report_path, allow_deck_errors=allow_deck_errors
                )
            except DrcError as exc:
                if selection is not None:
                    envelope = vars(exc)
                    details = envelope.get("details") or deck_abort_info(
                        completed.stdout, completed.stderr
                    )
                    envelope["details"] = {**details, "deck_selection": selection}
                raise

            provenance = _klayout_provenance(
                deck_file=deck_file,
                pdk=pdk_info,
                input_path=path,
                deck_vars=deck_vars,
                klayout_app_version=klayout_app_version,
                klayout_binary=klayout_binary,
            )
            _with_deck_tree(provenance, deck_file, native_deck, derived)
            if effective := gf180_effective_options(deck_file, completed.stdout):
                provenance["deck"]["options_effective"] = effective
            _warn_binary_mismatch(provenance)
            fields["provenance"] = provenance

        violations, rule_counts, rule_categories = _parse_klayout_rdb_report(
            report_path, dbu
        )
        _attribute_violations_to_instances(violations, top_cells[0])  # issue #5661
        coverage_assertion = evaluate_category_assertion(
            expected_rule_categories,
            rule_categories,
            deck_errored,
            expected_names,
            selection,
            # Issue #8979: a passed control ran the same deck with the same
            # options, so what it fired proves a finding-only rule executes.
            None
            if negative_control_result is None
            else negative_control_result["rules_found"],
        )
        deck_output = _klayout_deck_output(completed.stdout, work_dir)
    finally:
        _cleanup_klayout_drc_work_dir(work_dir)

    violations.sort(
        key=lambda v: (
            v["rule"],
            v["cell"],
            v["bbox"]["left"],
            v["bbox"]["bottom"],
            v["bbox"]["right"],
            v["bbox"]["top"],
        )
    )

    # Issue #4464: cap what is serialized, never what is counted.
    violation_count = len(violations)
    truncated = max_violations is not None and violation_count > max_violations
    if truncated:
        violations = violations[:max_violations]

    coverage = _klayout_engine_coverage(
        rule_counts,
        rule_categories,
        coverage_assertion,
        _packaged_asap7_unchecked_rules(deck_file, layout),
        _unmodeled_rules_for_deck(deck_file),
        _packaged_asap7_isolation_only_rules(deck_file, layout),
        selection,
    )
    deck_global_warnings = _missing_deck_globals_warning(deck_file, deck_vars)
    rollup = coverage_rollup({"coverage": coverage}, failed=bool(violation_count))
    return {
        "schema_version": SCHEMA_VERSION,
        # Issue #2659: same `{path, scope}` normalization the curated engine's
        # own response builder applies -- see `env_provenance.repo_relative_path`.
        "file": env_provenance.repo_relative_path(
            path, repo_root=env_provenance_repo.checkout_root_for(path)
        ),
        "deck": tokenise_pdk_path(deck_file, deck_root),
        "engine": "klayout",
        **({} if top is None else {"top": top}),  # issue #7000: replayed on --rerun
        "environment": environment,
        # Additive, and present *only* when --allow-deck-errors actually
        # tolerated a failed deck run (issue #1941) -- an ordinary run's
        # payload is unchanged, and a tolerated one is self-describing
        # rather than silently "clean".
        **(
            {
                "engine_deck_errors": {
                    "exit_status": completed.returncode,
                    "error_lines": error_lines,
                    **deck_abort_info(completed.stdout, completed.stderr, error_lines),
                    **({"deck_selection": selection} if selection else {}),
                }
            }
            if deck_errored
            else {}
        ),
        # The captured deck log is evidence only (#6613).
        "deck_output": deck_output,
        **selection_fields(selection, native_deck, deck_root),
        "dbu_um": dbu,
        "status": rollup_status(rollup, success="clean", failure="violations"),
        "violation_count": violation_count,
        "rule_counts": dict(sorted(rule_counts.items())),
        # Issue #4464: `coverage` precedes the (possibly huge) violation list
        # so an interrupted write still carries it.
        "coverage": coverage,
        **(
            {"violations_truncated": True, "violations_serialized": len(violations)}
            if truncated
            else {}
        ),
        "violations": violations,
        # Additive (issue #3816): only present when the deck reads globals a
        # caller must supply and the run supplied none. Never alters status.
        **({"warnings": deck_global_warnings} if deck_global_warnings else {}),
        **(
            {"coverage_assertion": coverage_assertion}
            if coverage_assertion is not None
            else {}
        ),
        **(
            {"negative_control": negative_control_result}
            if negative_control_result is not None
            else {}
        ),
        **fields,
    }
