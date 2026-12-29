"""``klt deck`` commands: identify a built-in rule deck, and resolve one back
to the release that shipped it.

- ``resolve`` (issue #623) -- turn a pinned ``provenance.deck.content_hash``
  (or a ``(name, version)`` pair) into the klt release that shipped it, via
  the generated release-history table.
- ``hash`` (issue #1202) -- report the ``content_hash`` *this* build resolves
  for a deck, with no layout file and no check run. Answers "which deck
  revision will this build use?" before doing any work; ``resolve`` answers
  the complementary "which release shipped that revision?".
- ``info`` (issue #1209) -- report the currently-installed build's own deck
  content hash / structural device-class coverage / release status directly,
  for one deck or every registered deck, with no input layout needed.
  Complements ``hash``: ``hash`` is a single deck's identity, ``info`` adds
  device-class coverage and can report on every registered deck at once.
- ``rules`` (issue #2308) -- report the *numbers* a deck enforces: every
  registered ``DrcRule``'s id, description, and threshold (in micrometres),
  alongside the deck's own ``content_hash``, with no layout and no check
  run. ``info`` says which deck you have; ``rules`` says what it requires,
  so pre-layout arithmetic can read a constant from the installed deck
  rather than transcribing it out of a deck comment.
- ``devices`` (issue #2365) -- report the *drawn-layer predicate set* every
  device class an extraction deck declares is recognised by: its
  device-recognition marker layer plus each terminal's ``requires``/
  ``excludes`` narrowing, with layer/datatype numbers. ``info`` says which
  device classes a deck can recognise; this says what has to be **drawn**
  for one to be recognised, so a near-miss layout does not have to be
  diagnosed by reading the deck module's Python source.

- ``path`` (issue #3789) -- print the absolute path of a deck's standalone
  KLayout DRC-DSL script (today only ``asap7``), usable as
  ``klt drc --engine klayout --deck-file <path>`` from an installed package
  where the repo-relative ``src/...`` path does not exist.

- ``diff`` (issue #5680) -- compare two saved ``klt deck rules`` reports
  (or one against this build's own table, the literal ``installed``) rule
  by rule: added / removed / changed rules, rules that moved between
  ``rules`` and ``unmodeled_rules``, and deck-level changes. The offline
  answer to "which rules changed, and in which direction?" on every pin
  bump of ``provenance.deck.content_hash``.

All seven verbs emit through the shared envelope helpers in
:mod:`.output` -- see ``docs/json-contract.md``.

Exit codes:
    0 - the query succeeded (for ``diff``: the two sides are identical)
    3 - ``diff`` only: the two sides differ -- the report is still on
        stdout, following the ``klt drc`` verdict-exit precedent
    1 - failed to run (invalid query, a query that matched no known release,
        or an unknown deck name) -- returned by ``emit_error`` as
        ``output.ERROR_EXIT_CODE``
(2 is reserved for argparse usage errors, as with every other ``klt``
subcommand.)
"""

from __future__ import annotations

import argparse
import json

from .._provenance import UnknownProvenanceDeckError, deck_identity, sha256_file
from ..deck_diff import INSTALLED, DeckDiffError, compare_deck_rules
from ..decks import deck_names
from ..decks.history import (
    DeckHistoryError,
    deck_devices,
    deck_info,
    deck_rules,
    resolve_deck,
)
from .output import emit_error, emit_success

#: ``deck diff``'s verdict exit: the comparison ran and the two sides
#: differ. The report is still on stdout -- the same 0/3 split ``klt drc``
#: uses for clean/violations (docs/json-contract.md, "Exit codes").
EXIT_DIFFERENT = 3


def run_resolve(args: argparse.Namespace) -> int:
    try:
        report = resolve_deck(
            content_hash=args.content_hash, deck=args.deck, version=args.version
        )
    except DeckHistoryError as exc:
        return emit_error("deck resolve", str(exc), args.format)

    emit_success(report, args.format, _print_resolve_text)
    return 0


def run_hash(args: argparse.Namespace) -> int:
    try:
        block = deck_identity(args.deck)
    except UnknownProvenanceDeckError as exc:
        return emit_error("deck hash", str(exc), args.format)

    if block["content_hash"] is None:
        return emit_error(
            "deck hash",
            f"deck '{args.deck}' is registered but its source file could not "
            "be read, so no content hash can be computed",
            args.format,
        )

    # Flat payload, mirroring `deck resolve`'s shape: `deck`/`content_hash`
    # are named exactly as the provenance block names them, so a consumer
    # comparing against a committed report's `provenance.deck` is comparing
    # like with like.
    payload = {
        "schema_version": 1,
        "deck": block["name"],
        "content_hash": block["content_hash"],
        "released": block["released"],
    }
    emit_success(payload, args.format, _print_hash_text)
    return 0


def run_path(args: argparse.Namespace) -> int:
    # Only decks that ship a standalone DRC-DSL script have a path to report;
    # the Python rule-table decks (sky130, ...) are not files `--deck-file`
    # can consume. Lazy import: asap7_rules is cheap but only this verb needs it.
    from ..decks.asap7_rules import DECK_PATH

    standalone = {"asap7": DECK_PATH}
    if args.deck not in standalone:
        if args.deck in deck_names():
            return emit_error(
                "deck path",
                f"deck '{args.deck}' is a Python rule table, not a standalone "
                "deck file; no path to report "
                f"(decks with a standalone script: {', '.join(sorted(standalone))})",
                args.format,
            )
        return emit_error(
            "deck path",
            f"unknown deck '{args.deck}' (known decks: {', '.join(deck_names())})",
            args.format,
        )

    path = standalone[args.deck]
    digest = sha256_file(str(path))
    if digest is None:
        return emit_error(
            "deck path",
            f"deck '{args.deck}' script is missing from this install: {path}",
            args.format,
        )
    payload = {
        "schema_version": 1,
        "deck": args.deck,
        "path": str(path.resolve()),
        "content_hash": f"sha256:{digest}",
    }
    emit_success(payload, args.format, _print_path_text)
    return 0


def _print_path_text(report: dict) -> None:
    # Bare path on stdout so `$(klt deck path --deck asap7)` just works.
    print(report["path"])


def _print_hash_text(report: dict) -> None:
    print(f"deck: {report['deck']}")
    print(f"content_hash: {report['content_hash']}")
    print(f"released: {_released_text(report['released'])}")


def _released_text(released: bool | None) -> str:
    """Render the tri-state ``released`` signal for humans -- ``unknown`` is
    deliberately distinct from ``no`` (see ``docs/json-contract.md``)."""
    if released is None:
        return "unknown"
    return "yes" if released else "no"


def _print_resolve_text(report: dict) -> None:
    print(f"deck: {report['deck']}")
    print(f"content_hash: {report['content_hash']}")
    print(f"git_tag: {report['git_tag']}")
    print(f"git_commit: {report['git_commit']}")
    print(f"package_version: {report['package_version']}")


def run_info(args: argparse.Namespace) -> int:
    try:
        report = deck_info(name=args.deck)
    except DeckHistoryError as exc:
        return emit_error("deck info", str(exc), args.format)

    emit_success(report, args.format, _print_info_text)
    return 0


def run_rules(args: argparse.Namespace) -> int:
    try:
        report = deck_rules(name=args.deck, rule_id=args.rule)
    except DeckHistoryError as exc:
        return emit_error("deck rules", str(exc), args.format)

    emit_success(report, args.format, _print_rules_text)
    return 0


def run_devices(args: argparse.Namespace) -> int:
    try:
        report = deck_devices(name=args.deck, device_class=args.device_class)
    except DeckHistoryError as exc:
        return emit_error("deck devices", str(exc), args.format)

    emit_success(report, args.format, _print_devices_text)
    return 0


def run_diff(args: argparse.Namespace) -> int:
    try:
        # An `installed` side needs a deck name: --deck when given, else the
        # other side's own deck field, so the common one-install check
        # (`--from saved.json --to installed`) needs no flag at all.
        deck = args.deck
        if deck is None and INSTALLED in (args.from_side, args.to_side):
            file_spec = args.to_side if args.from_side == INSTALLED else args.from_side
            if file_spec != INSTALLED:
                deck = _deck_name_of_file(file_spec)
        from_report = _load_diff_side(args.from_side, deck, "--from")
        to_report = _load_diff_side(args.to_side, deck, "--to")
        report = compare_deck_rules(from_report, to_report)
    except (DeckDiffError, DeckHistoryError) as exc:
        return emit_error("deck diff", str(exc), args.format)

    emit_success(report, args.format, _print_diff_text)
    return 0 if report["status"] == "identical" else EXIT_DIFFERENT


def _deck_name_of_file(spec: str) -> str:
    """The deck name a saved report carries, so an ``installed`` side can
    be resolved without a ``--deck`` flag."""
    try:
        with open(spec, encoding="utf-8") as handle:
            report = json.load(handle)
    except OSError as exc:
        raise DeckDiffError(f"cannot read saved report {spec!r}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise DeckDiffError(f"saved report {spec!r} is not valid JSON: {exc}") from exc
    deck = report.get("deck") if isinstance(report, dict) else None
    if not isinstance(deck, str) or not deck:
        raise DeckDiffError(
            f"saved report {spec!r} carries no deck name, so the "
            f"'{INSTALLED}' side cannot be resolved; pass --deck <name>"
        )
    return deck


def _load_diff_side(spec: str, deck: str | None, side: str) -> dict:
    """Resolve one ``--from``/``--to`` side: the literal ``installed``
    resolves to this build's own ``deck_rules()`` table (named by ``deck``,
    falling back to the other side's deck name so the common one-install
    check needs no flag); anything else is a path to a saved
    ``klt deck rules`` report. Raises :class:`DeckDiffError` for an
    unreadable/invalid path or an unresolvable ``installed`` side."""
    if spec == INSTALLED:
        if deck is None:
            raise DeckDiffError(
                f"{side} is '{INSTALLED}' but no deck name is known: pass "
                "--deck <name> (the other side is not a saved report to "
                "take the deck name from)"
            )
        return deck_rules(name=deck)
    try:
        with open(spec, encoding="utf-8") as handle:
            report = json.load(handle)
    except OSError as exc:
        raise DeckDiffError(f"cannot read {side} report {spec!r}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise DeckDiffError(f"{side} report {spec!r} is not valid JSON: {exc}") from exc
    return report


def _print_diff_text(report: dict) -> None:
    ident = report["identity"]
    from_side, to_side = ident["from"], ident["to"]
    print(f"deck: {from_side['deck']}")
    print(f"from: {from_side['content_hash']} (schema {from_side['schema_version']})")
    print(f"to:   {to_side['content_hash']} (schema {to_side['schema_version']})")
    if ident["same_revision"]:
        print("same revision: content_hash is identical on both sides")
    summary = report["summary"]
    if summary["identical"]:
        print("no differences")
        return
    print(
        f"different: {summary['added']} added, {summary['removed']} removed, "
        f"{summary['changed']} changed, {summary['enforcement_changed']} "
        f"enforcement, {summary['deck_level_changed']} deck-level, "
        f"{summary['not_comparable']} not comparable "
        f"(enforced: {summary['rules_enforced']['from']} -> "
        f"{summary['rules_enforced']['to']})"
    )
    if report["added"]:
        print(f"added ({len(report['added'])}): {', '.join(report['added'])}")
    if report["removed"]:
        print(f"removed ({len(report['removed'])}): {', '.join(report['removed'])}")
    _print_changed_rules(report["changed"])
    _print_enforcement_and_deck_level(report)
    _print_not_comparable(report)


def _print_changed_rules(changed: list) -> None:
    """The ``changed`` section: one line per rule, then one indented line
    per moved field."""
    for entry in changed:
        print(f"changed: {entry['id']}")
        for field, move in entry["fields"].items():
            print(
                f"  {field}: {_diff_value(move['from'])} -> {_diff_value(move['to'])}"
            )


def _print_enforcement_and_deck_level(report: dict) -> None:
    """The enforcement-move section (rules that moved between ``rules`` and
    ``unmodeled_rules``) and the deck-level field moves."""
    for entry in report["enforcement_changed"]:
        print(f"enforcement changed: {entry['id']} {entry['from']} -> {entry['to']}")
    for field, move in report["deck_level_changed"].items():
        print(
            f"deck-level: {field}: {_diff_value(move['from'])}"
            f" -> {_diff_value(move['to'])}"
        )


def _print_not_comparable(report: dict) -> None:
    """The not-comparable section: envelope fields the other side's schema
    predates, then per-rule fields."""
    not_comparable = report["not_comparable"]
    if not_comparable["envelope_fields"]:
        print(
            f"not comparable (envelope): {', '.join(not_comparable['envelope_fields'])}"
        )
    for entry in not_comparable["rule_fields"]:
        print(f"not comparable: {entry['id']} field {entry['field']}")


def _diff_value(value) -> str:
    """One side of a from/to rendering: scalars inline, containers as JSON."""
    if isinstance(value, (str, int, float, bool)) or value is None:
        return repr(value)
    return json.dumps(value, sort_keys=True)


def _layer_text(entry: dict | None) -> str:
    """One layer as ``"Pplus (31/0)"`` -- the deck's published name plus the
    raw GDS pair, or just the pair when the deck publishes no name for it.
    Never drops the numbers: they are what a caller draws against."""
    if entry is None:
        return "none"
    pair = f"{entry['layer']}/{entry['datatype']}"
    name = entry.get("name")
    return f"{name} ({pair})" if name else pair


def _expression_text(node: dict) -> str:
    """A derived ``marker_expression`` (issue #2860) as infix text, each
    named node prefixed by its name, e.g. ``npn_mk = (1/0 & pwell = (2/0 -
    3/0))``."""
    joiner = " & " if node["op"] == "and" else " - "
    parts = [
        _expression_text(operand) if "op" in operand else _layer_text(operand)
        for operand in node["operands"]
    ]
    body = f"({joiner.join(parts)})"
    return f"{node['name']} = {body}" if node.get("name") else body


def _layers_text(entries: list) -> str:
    return ", ".join(_layer_text(entry) for entry in entries) if entries else "none"


def _print_devices_text(report: dict) -> None:
    print(f"deck: {report['deck']}")
    print(f"content_hash: {report['content_hash']}")
    print(f"device_classes: {len(report['device_classes'])}")
    for entry in report["device_classes"]:
        gating = []
        if entry["marker_gated"]:
            gating.append("marker-gated")
        if entry["predicate_gated"]:
            gating.append("predicate-gated")
        print()
        print(f"{entry['name']} ({entry['kind']})")
        print(f"  gating: {', '.join(gating) if gating else 'drawn geometry only'}")
        if entry.get("marker_expression") is not None:
            print(f"  marker: {_expression_text(entry['marker_expression'])}")
        else:
            print(f"  marker: {_layer_text(entry['marker'])}")
        if "marker_text" in entry:
            print(f"  marker text: {entry['marker_text']} (case-insensitive)")
        for terminal in entry["terminals"]:
            print(f"  terminal {terminal['name']}:")
            print(f"    layer: {_layer_text(terminal['layer'])}")
            print(f"    requires: {_layers_text(terminal['requires'])}")
            print(f"    excludes: {_layers_text(terminal['excludes'])}")
            relation = terminal.get("relation")
            if relation is not None:
                via = " (via extents)" if relation["extents"] else ""
                print(f"    relation: {relation['op']} {relation['source']}{via}")
        for flavour in entry.get("flavours", []):
            print(f"  flavour {flavour['flavour']}: {_layer_text(flavour['marker'])}")
        print(f"  required_layers: {_layers_text(entry['required_layers'])}")
        print(f"  excluded_layers: {_layers_text(entry['excluded_layers'])}")
        print(f"  provenance: {_provenance_text(entry['provenance'])}")


def _print_rules_text(report: dict) -> None:
    print(f"deck: {report['deck']}")
    print(f"content_hash: {report['content_hash']}")
    print(f"nominal_dbu_um: {report['nominal_dbu_um']}")
    print(f"rules: {len(report['rules'])}")
    for rule in report["rules"]:
        print()
        print(f"{rule['id']} ({rule['check']})")
        print(f"  description: {rule['description']}")
        if rule["value_um"] is not None:
            print(f"  value_um: {rule['value_um']}")
        for key, value in rule["limits"].items():
            print(f"  {key}: {value}")
        print(f"  layers: {', '.join(rule['layers'])}")
        if rule["scope"]:
            print(f"  scope: {rule['scope']}")
        print(f"  provenance: {_provenance_text(rule['provenance'])}")
    _print_unmodeled(report["unmodeled_rules"], indent="")


def _print_unmodeled(unmodeled: list, indent: str) -> None:
    if unmodeled:
        print()
        print(
            f"{indent}NOT ENFORCED by this deck: {len(unmodeled)} rule(s) -- "
            f"{', '.join(unmodeled)}"
        )


def _provenance_text(provenance: dict | None) -> str:
    """One-line rendering of a rule's upstream citation -- ``none`` when the
    rule carries no structured provenance (its inline comment in the deck
    module remains the only record), deliberately distinct from a rule that
    cites a source but pins no commit."""
    if provenance is None:
        return "none"
    commit = provenance["commit"]
    pinned = f" @ {commit}" if commit else ""
    return (
        f"{provenance['source_repo']}:{provenance['source_path']} "
        f"rule {provenance['rule_id']}{pinned}"
    )


def _print_info_text(report: dict) -> None:
    for entry in report["decks"]:
        print(f"deck: {entry['deck']}")
        if "curated_drc" in entry["provides"] and entry.get("drc_deck") is None:
            # The named hash pins the primary module and its declared rule sources.
            print(
                "  deck content_hash (extraction + curated DRC rule table): "
                f"{entry['content_hash']}"
            )
        else:
            print(f"  extraction deck content_hash: {entry['content_hash']}")
        print(f"  device_classes: {', '.join(entry['device_classes'])}")
        _print_info_artifact(entry, indent="  ")
        if entry["enforced_rule_count"] is not None:
            print(f"  enforced_rules: {entry['enforced_rule_count']}")
        unmodeled = entry.get("unmodeled_rules") or []
        if unmodeled:
            print(
                f"  NOT ENFORCED by this deck: {len(unmodeled)} rule(s) -- "
                f"{', '.join(unmodeled)}"
            )
        drc_deck = entry.get("drc_deck")
        if drc_deck is not None:
            print(f"  drc deck content_hash: {drc_deck['content_hash']}")
            _print_info_artifact(drc_deck, indent="  drc deck ")


def _print_info_artifact(artifact: dict, *, indent: str) -> None:
    print(f"{indent}released: {artifact['released']}")
    release = artifact["release"]
    if release is not None:
        print(
            f"{indent}release: {release['package_version']} "
            f"({release['git_tag']}, {release['git_commit']})"
        )
