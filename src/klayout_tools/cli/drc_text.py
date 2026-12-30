"""Text renderers for ``klt drc`` (split out of :mod:`.drc_cmd`, issue #4950,
to keep that module under its file-size ceiling). Pure formatting: each
function prints one section of the human-readable report."""

from ..coverage_work import coverage_work_count
from ..drc import SKIP_REASON_NOT_SELECTED
from ..env_provenance import render_path_field


def _print_coverage_gaps(coverage: dict) -> None:
    """The text form's "here is what was not looked at" lines.

    Two different gaps, both of which a bare ``status:`` line would hide:

    - **Skipped requested rules** (issue #2110): the common block's
      ``skipped`` list -- rules the deck asked for that did not run and could
      have found something. This is exactly what makes a run
      ``clean_partial``, so the text form names the rules rather than letting
      a partial run read as an unqualified pass. Rules with nothing
      applicable to check land in ``inapplicable`` instead and are
      deliberately *not* printed here: they are not a gap (see
      ``docs/cli/drc.md``).
    - **Unchecked stream layers** (issue #189): geometry drawn on layers no
      active rule references at all.
    """
    # Issue #2768: rules deliberately left out of a `--rules` subset are
    # summarised by `_print_rule_selection` instead of listed one per line.
    skipped_requested = [
        record
        for record in coverage.get("skipped") or []
        if record.get("reason") != SKIP_REASON_NOT_SELECTED
    ]
    if skipped_requested:
        skipped_count = sum(map(coverage_work_count, skipped_requested))
        print(f"skipped requested rules: {skipped_count}")
        for record in skipped_requested:
            line = f"  {record['id']}: {record['reason']}"
            # A record may name what is still needed (issue #10032's
            # unmodeled families): print it, so the line stays actionable.
            line += "".join(f"\n    missing: {m}" for m in record.get("missing") or [])
            print(line)

    for warning in coverage.get("implant_warnings", []):
        print(f"warning: {warning['cell']}: {warning['description']}")
    unchecked_layers = coverage["layers_in_stream_without_rules"]
    if unchecked_layers:
        print(f"unchecked layers in stream: {len(unchecked_layers)}")

    # Issue #3796: deck-static foundry rules this deck knowingly omits, so a
    # text-mode "clean" is not read as full runset coverage.
    unmodeled = coverage.get("unmodeled_rules") or []
    if unmodeled:
        print(
            f"warning: {len(unmodeled)} foundry rule(s) not enforced by this "
            f"deck: {_abbreviate(unmodeled)} (see coverage.unmodeled_rules)"
        )
    # Issue #10737: a deck whose list is partial says so, so the list above
    # is not read as every rule the deck leaves out.
    if coverage.get("unmodeled_rules_partial"):
        print(
            "warning: this list of unenforced rules is partial: other rule "
            "ids this deck does not check are not listed "
            "(see coverage.unmodeled_rules_partial)"
        )
    # Issue #8663: the abbreviated list above can elide a whole family of
    # checks, so each deck-declared note states that family in words. A family
    # without a published id (issue #10385) is named by its note alone.
    for note in coverage.get("unmodeled_notes") or []:
        listed = ", ".join(note["rules"])
        ids = f"rules: {listed}" if listed else "no rule id is published"
        print(f"warning: {note['description']} ({ids}; see coverage.unmodeled_notes)")
    unbound = coverage.get("unbound_variant_rules") or []
    for description in dict.fromkeys(record["description"] for record in unbound):
        rules = [
            record["rule"] for record in unbound if record["description"] == description
        ]
        print(
            f"warning: {description} "
            f"(rules: {', '.join(rules)}; see coverage.unbound_variant_rules)"
        )


def _print_coverage_assertion(assertion: dict | None) -> None:
    """One line summarizing a caller-vouched rule-category assertion
    (issues #2697/#2806), plus the missing/unexpected names of an
    unsatisfied set assertion (only reachable via --allow-deck-errors; a
    strict mismatch is an error, not a report) and the names a passed
    negative control proved (issue #8979)."""
    if not assertion:
        return
    verdict = "satisfied" if assertion.get("satisfied") else "not satisfied"
    if "expected_names" in assertion:
        print(
            f"rule-category set assertion: {verdict} "
            f"({len(assertion['expected_names'])} expected, "
            f"{len(assertion['observed_names'])} declared)"
        )
        for label in ("missing", "unexpected"):
            for name in assertion.get(f"{label}_names") or []:
                print(f"  {label}: {name}")
        for name in assertion.get("proven_by_negative_control") or []:
            print(f"  proven by negative control: {name}")
    else:
        print(
            f"rule-category count assertion: {verdict} "
            f"({assertion.get('expected')} expected, "
            f"{assertion.get('observed')} declared)"
        )
    if "omitted_decks" in assertion:  # issue #8338
        omitted = assertion["omitted_decks"]
        print("  omitted decks: " + (", ".join(omitted) if omitted else "unknown"))
    if assertion.get("unsatisfied_reason"):
        print(f"  reason: {assertion['unsatisfied_reason']}")


def _print_rule_selection(selection: dict | None) -> None:
    """One line stating a ``--rules`` subset (issue #2768), so the text form
    never renders a partial run as an unqualified full-deck result."""
    if not selection:
        return
    selected = selection.get("selected") or []
    omitted = selection.get("omitted") or []
    total = selection.get("deck_rule_count", len(selected) + len(omitted))
    kind = "partial run" if omitted else "full deck"
    print(
        f"rule selection: {len(selected)} of {total} rules "
        f"({len(omitted)} omitted; {kind}) -- "
        f"selectors: {_abbreviate(selection.get('selectors') or [])}"
    )


def _abbreviate(items: list[str], limit: int = 8) -> str:
    """Comma-join ``items``, eliding past ``limit`` (text form only)."""
    if len(items) <= limit:
        return ", ".join(items)
    return ", ".join(items[:limit]) + f", ... ({len(items) - limit} more)"


def _print_rule_list(listing: dict) -> None:
    print(f"deck: {listing['deck']}")
    print(f"engine: {listing['engine']}")
    print(f"rules: {listing['rule_count']}")
    print()
    for rule in listing["rules"]:
        layers = rule["layer"]
        if rule.get("other_layer"):
            layers += f" vs {rule['other_layer']}"
        scope = f"  [{rule['scope']}]" if rule.get("scope") else ""
        print(f"{rule['id']}  {rule['check']}  {layers}{scope}  {rule['description']}")


def _print_deck_execution(execution: dict | None) -> None:
    """The ASAP7 deck's execution mode (issue #12088), only when a mode other
    than flat was asked for, so a default run's text is unchanged."""
    if not execution or execution["requested_mode"] == "flat":
        return
    detail = execution.get("fallback_reason")
    if execution["mode"] == "hierarchical":
        detail = f"{len(execution['flat_rules'])} rules evaluated flat"
    suffix = f" ({detail})" if detail else ""
    print(f"execution mode: {execution['mode']}{suffix}")


def _print_text(report: dict) -> None:
    # `file` is the `{path, scope}` object (issue #2659) -- rendered via the
    # same courtesy helper `klt sim`/`klt pex` use, never the absolute path.
    print(f"file: {render_path_field(report['file'])}")
    print(f"deck: {report['deck']}")
    if "engine" in report:
        print(f"engine: {report['engine']}")
    print(f"dbu_um: {report['dbu_um']}")
    print(f"status: {report['status']}")
    # Issue #1941: a run that tolerated deck errors via --allow-deck-errors
    # ran only part of its deck -- say so, so the text form never renders a
    # partial run as an unqualified "clean".
    deck_errors = report.get("engine_deck_errors")
    if deck_errors is not None:
        print(
            "deck errors tolerated (--allow-deck-errors): klayout exit "
            f"status {deck_errors['exit_status']}, "
            f"{len(deck_errors['error_lines'])} ERROR line(s)"
        )
        for line in deck_errors["error_lines"]:
            print(f"  {line}")
    _print_deck_execution(report.get("deck_execution"))
    print(f"violations: {report['violation_count']}")
    if "waived_count" in report:
        print(f"waived: {report['waived_count']}")
        for waiver in report["unused_waivers"]:
            print(f"  unused waiver: {waiver['cell']} / {waiver['rule']}")
    _print_rule_selection(report.get("rule_selection"))
    _print_coverage_assertion(report.get("coverage_assertion"))
    _print_coverage_gaps(report["coverage"])

    rule_counts = report["rule_counts"]
    if rule_counts:
        print()
        print("rule_counts:")
        for rule_id in sorted(rule_counts):
            print(f"  {rule_id}: {rule_counts[rule_id]}")

    violations = report["violations"]
    if not violations:
        return

    print()
    for entry in violations:
        bbox = entry["bbox"]
        print(
            f"{entry['rule']}  {entry['cell']}  {entry['layer']}  "
            f"({bbox['left']},{bbox['bottom']})-({bbox['right']},{bbox['top']})  "
            f"{entry['description']}"
        )


def _print_crosscheck_text(report: dict) -> None:
    comparison = report["comparison"]
    print(f"file: {report['file']}")
    print(f"status: {report['status']}")
    print(f"comparison: {comparison['state']}")
    # Issue #5720: which not_comparable cause applies; absent on other states.
    if comparison.get("reason"):
        print(f"  reason: {comparison['reason']}")
    error = comparison.get("error")
    if error:
        print(f"  native run did not complete: {error['message']}")
    for engine in ("curated", "native"):
        sub = report["reports"][engine]
        if sub is None:
            print(f"{engine}: not run")
        else:
            print(f"{engine}: {sub['status']} ({sub['violation_count']} violations)")
    for group in comparison["groups"]:
        print(f"  group {group['id']}: {group['state']}")
    unmapped = comparison["unmapped"]
    for engine in ("curated", "native"):
        if unmapped[engine]:
            print(f"unmapped {engine} rules: {len(unmapped[engine])}")
    for entry in comparison.get("native_fired", []):
        print(f"  {entry['id']}: markers={entry['markers']} curated={entry['curated']}")
