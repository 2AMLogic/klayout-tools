"""Technology-LEF rules OpenROAD skips (issue #10982).

OpenROAD does not implement every rule a technology LEF can state. For a
``PROPERTY LEF58_*`` layer rule it does not support, or whose value it cannot
parse, the LEF reader says so and carries on. Three disclosures, captured on
OpenROAD ``26Q3-1510-g6cb3f2b704`` with invented LEFs and wrapped here::

    [WARNING ODB-0254] unsupported LEF58_SPACING property for layer metA
        :"SPACING 0.09 SAMEMASK ; "
    [INFO ODB-0388] unsupported LEF58_CORNERLENGTH property for layer metA
        :"CORNERLENGTH 0.05 ;"
    [WARNING ODB-0279] parse mismatch in layer property LEF58_MINSTEP for
        layer metA : "MINSTEP notanumber ;"

``read_lef`` succeeds and exits ``0``, so a block can be placed and routed
without a rule its own LEF states -- before issue #10982, while the response
said ``status: "ok"``.

Lines are matched by their shape, not by a code list: OpenROAD numbers the
``unsupported`` message per property (``ODB-0254`` for ``LEF58_SPACING``,
``ODB-0256`` for ``LEF58_SPACINGTABLE``, ``ODB-0388`` for the rest, at
``INFO`` level), so a fixed list of codes would miss every property it had
not yet been seen with. Both ``WARNING`` and ``INFO`` lines are read, on
either stream, and the code found on the line is reported. Only ``LEF58_*``
properties are rules: any other layer property is a user property, which
OpenROAD's ``unsupported`` wording covers as well.

This module is the single scan point:

- :func:`lef_rule_skip_records` builds one record per skipped rule from a
  session's streams;
- :func:`merge_lef_rule_skip_records` accumulates them across the stage
  loop, deduplicated by ``(layer, property, code)``;
- :func:`after_stage` and :func:`resumed` are the stage loop's two
  entry points (a live session's output; a ``--resume``d stage's retained
  ``openroad-logs``), and refuse the run for
  ``request.fail_on_skipped_lef_rule``, whose request validation
  (:func:`validate_fail_on_skipped_lef_rule`) lives here too;
- :func:`lef_rule_coverage` builds the response's ``lef_rule_coverage``
  block through :func:`klayout_tools.coverage.build_check_coverage`;
- :func:`lef_rule_status` derives ``status`` from that block with the
  common rollup rule: a run with a skipped rule is ``ok_partial`` (exit
  ``0``, never the unconditional success word) and a run without one keeps
  ``ok``;
- :func:`aggregate_status`, :func:`failed_corners` and
  :func:`successful_units` carry that vocabulary through a
  ``pdk.rebuild_corners`` aggregate, where a partial unit is not a failure.

Only the skips are known. OpenROAD does not list the rules it enforced, and
a value it silently ignores produces no line at all (``LEF58_WIDTH
"NOTLEF"`` on the build above), so ``checked`` names what ``klt`` itself
checked -- each stage's engine output, scanned for these disclosures -- and
the scope is ``lef_rule_skips``. ``full`` on it means no rule was disclosed
as skipped; it never asserts that every rule in the LEF was enforced.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Protocol, TypedDict

from .coverage import build_check_coverage, coverage_rollup, rollup_status, work_id
from .place_and_route_base import PlaceAndRouteError
from .place_and_route_warnings import engine_log_texts

#: The three ``status`` tokens ``klt place-and-route`` reports, and the two
#: that exit ``0``. ``ok_partial`` is what :func:`coverage_rollup` maps its
#: ``partial`` row onto for this verb -- the token `klt signoff` already
#: recognizes as a partial result.
STATUS_OK = "ok"
STATUS_OK_PARTIAL = "ok_partial"
STATUS_FAILED = "failed"
SUCCESS_STATUSES = (STATUS_OK, STATUS_OK_PARTIAL)

#: ``lef_rule_coverage.scope``: the rules the engine disclosed skipping.
LEF_RULE_COVERAGE_SCOPE = "lef_rule_skips"

#: ``skipped[].reason`` by :data:`LefRuleSkip.kind`.
KIND_UNSUPPORTED = "unsupported"
KIND_PARSE_MISMATCH = "parse_mismatch"
REASON_BY_KIND = {
    KIND_UNSUPPORTED: "engine_unsupported_rule",
    KIND_PARSE_MISMATCH: "engine_rule_parse_mismatch",
}

#: ``error.code`` of the refusal ``request.fail_on_skipped_lef_rule`` turns
#: a skipped rule into.
LEF_RULE_SKIPPED_CODE = "lef_rule_skipped"

#: Rules named verbatim in the ``warnings`` string and the refusal message;
#: the response's ``lef_rule_coverage.skipped_rules`` always lists them all.
NAMED_RULE_LIMIT = 5

_LEF_RULE_SKIP_RE = re.compile(
    r"\[(?P<level>WARNING|INFO) (?P<code>ODB-\d+)\] "
    r"(?:unsupported (?P<unsupported>LEF58_\S+) property"
    r"|parse mismatch in layer property (?P<mismatch>LEF58_\S+))"
    r" for layer (?P<layer>\S+)\s*:"
)


class LefRuleSkip(TypedDict):
    """One technology-LEF rule the engine disclosed skipping."""

    layer: str
    property: str
    code: str
    kind: str
    level: str
    message: str


def parse_lef_rule_skip(line: str) -> LefRuleSkip | None:
    """The record for one engine line that discloses a skipped ``LEF58_*``
    layer rule, or ``None`` for every other line. ``level`` is how OpenROAD
    itself graded the disclosure (``"warning"`` or ``"info"``); either way
    the rule was not applied."""
    match = _LEF_RULE_SKIP_RE.search(line)
    if match is None:
        return None
    unsupported = match["unsupported"]
    return {
        "layer": match["layer"],
        "property": unsupported or match["mismatch"],
        "code": match["code"],
        "kind": KIND_UNSUPPORTED if unsupported else KIND_PARSE_MISMATCH,
        "level": match["level"].lower(),
        "message": line.strip(),
    }


def lef_rule_id(record: LefRuleSkip) -> str:
    """The rule's coverage identity: ``lef_rule:[layer, property, code]``."""
    return work_id("lef_rule", record["layer"], record["property"], record["code"])


def skipped_lef_rules(records: Iterable[LefRuleSkip]) -> list[LefRuleSkip]:
    """``records`` deduplicated by identity and sorted by it, so
    ``lef_rule_coverage.skipped_rules[i]`` always describes
    ``lef_rule_coverage.skipped[i]``."""
    by_id: dict[str, LefRuleSkip] = {}
    for record in records:
        by_id.setdefault(lef_rule_id(record), record)
    return [by_id[identity] for identity in sorted(by_id)]


def merge_lef_rule_skip_records(
    accumulated: Sequence[LefRuleSkip] | None, *streams: str
) -> list[LefRuleSkip]:
    """``accumulated`` (a previous return value, or ``None`` to start)
    extended by the records of these streams, each rule kept once however
    many sessions repeat its disclosure."""
    records = list(accumulated or [])
    seen = {lef_rule_id(record) for record in records}
    for stream in streams:
        for line in stream.splitlines():
            record = parse_lef_rule_skip(line)
            if record is not None and lef_rule_id(record) not in seen:
                seen.add(lef_rule_id(record))
                records.append(record)
    return records


def lef_rule_skip_records(*streams: str) -> list[LefRuleSkip]:
    """The deduplicated records across the given streams."""
    return merge_lef_rule_skip_records(None, *streams)


def lef_rule_coverage(
    stages: Iterable[Mapping[str, Any]], records: Iterable[LefRuleSkip]
) -> dict[str, Any]:
    """The response's ``lef_rule_coverage`` block for the run's ``stages``
    entries and ``records``: a version 1 checked-work block for the
    ``lef_rule_skips`` scope, plus ``scope`` and the ``skipped_rules`` detail
    list.

    ``checked`` holds one ``lef_rule_skip_scan`` identity per stage whose
    engine output was scanned; ``skipped`` one ``lef_rule`` record per rule
    the engine disclosed skipping, so the block reads ``partial`` with a
    skipped rule and ``full`` without one.
    """
    rules = skipped_lef_rules(records)
    return {
        "scope": LEF_RULE_COVERAGE_SCOPE,
        **build_check_coverage(
            checked=[work_id("lef_rule_skip_scan", s["name"]) for s in stages],
            skipped=[
                {"id": lef_rule_id(rule), "reason": REASON_BY_KIND[rule["kind"]]}
                for rule in rules
            ],
        ),
        "skipped_rules": list(rules),
    }


def lef_rule_status(block: Mapping[str, Any], *, failed: bool) -> str:
    """The top-level ``status`` for one run's ``lef_rule_coverage`` block:
    the common rollup's own row in this verb's vocabulary -- ``failed``
    when the run failed, ``ok_partial`` when a rule was skipped, ``ok``
    otherwise."""
    rollup = coverage_rollup({"coverage": block}, failed=failed)
    return rollup_status(
        rollup,
        success=STATUS_OK,
        partial=STATUS_OK_PARTIAL,
        failure=STATUS_FAILED,
    )


def aggregate_status(statuses: Iterable[str]) -> str:
    """The ``pdk.rebuild_corners`` ``status`` of its units': ``failed`` if
    any unit did not succeed, else ``ok_partial`` if any was partial, else
    ``ok``."""
    seen = set(statuses)
    if not seen <= set(SUCCESS_STATUSES):
        return STATUS_FAILED
    return STATUS_OK_PARTIAL if STATUS_OK_PARTIAL in seen else STATUS_OK


def _named(rules: Sequence[LefRuleSkip]) -> str:
    named = "; ".join(
        f"{rule['layer']} {rule['property']} [{rule['code']}]"
        for rule in rules[:NAMED_RULE_LIMIT]
    )
    if len(rules) > NAMED_RULE_LIMIT:
        named += f"; and {len(rules) - NAMED_RULE_LIMIT} more"
    return named


def lef_rule_warning(records: Sequence[LefRuleSkip]) -> str | None:
    """One human string for ``klt place-and-route``'s top-level ``warnings``
    array, or ``None`` when no rule was skipped."""
    rules = skipped_lef_rules(records)
    if not rules:
        return None
    plural = "" if len(rules) == 1 else "s"
    return (
        f"OpenROAD skipped {len(rules)} technology LEF rule{plural} it does not "
        f"support or could not parse ({_named(rules)}), so this run placed and "
        "routed the block without them; status is ok_partial -- see "
        "lef_rule_coverage.skipped_rules"
    )


def lef_rule_response_warnings(records: Sequence[LefRuleSkip]) -> list[str]:
    """The zero-or-one-element ``warnings`` slice for ``records`` -- ``[]``
    when no rule was skipped, so a clean run's ``warnings`` is unchanged."""
    message = lef_rule_warning(records)
    return [message] if message is not None else []


def refuse_skipped_lef_rules(records: Iterable[LefRuleSkip], *, stage: str) -> None:
    """Raise :class:`PlaceAndRouteError` naming each skipped rule when there
    is one; do nothing otherwise."""
    rules = skipped_lef_rules(records)
    if not rules:
        return
    plural = "" if len(rules) == 1 else "s"
    raise PlaceAndRouteError(
        f"openroad skipped {len(rules)} technology LEF rule{plural} at the "
        f"'{stage}' stage ({_named(rules)}): the block would be placed and "
        "routed without a rule its LEF states "
        "(request.fail_on_skipped_lef_rule is true)",
        code=LEF_RULE_SKIPPED_CODE,
        details={"stage": stage, "lef_rule_skips": rules},
    )


class _StageOutput(Protocol):
    """What :func:`after_stage` reads off a completed engine session (an
    ``_openroad_engine.OpenRoadResult``)."""

    @property
    def stdout(self) -> str | None: ...

    @property
    def stderr(self) -> str | None: ...


def _collect(
    records: Sequence[LefRuleSkip] | None,
    stage: str,
    streams: Sequence[str],
    fail_on_skip: bool,
) -> list[LefRuleSkip]:
    merged = merge_lef_rule_skip_records(records, *streams)
    if fail_on_skip:
        refuse_skipped_lef_rules(merged, stage=stage)
    return merged


def after_stage(
    records: Sequence[LefRuleSkip] | None,
    stage: str,
    completed: _StageOutput,
    fail_on_skip: bool,
) -> list[LefRuleSkip]:
    """``records`` extended by one live stage's own session output, refusing
    the run first when ``fail_on_skip`` is set and a rule was skipped."""
    return _collect(
        records,
        stage,
        [completed.stdout or "", completed.stderr or ""],
        fail_on_skip,
    )


def resumed(
    records: Sequence[LefRuleSkip] | None,
    stage: str,
    engine_logs: Sequence[dict[str, Any]],
    output_dir: str,
    fail_on_skip: bool,
) -> list[LefRuleSkip]:
    """:func:`after_stage` for a ``--resume``d stage, whose engine session
    never ran in this process: its disclosures survive only in the retained
    ``openroad-logs`` of ``engine_logs`` under ``output_dir``."""
    return _collect(
        records, stage, engine_log_texts(list(engine_logs), output_dir), fail_on_skip
    )


def validate_fail_on_skipped_lef_rule(value: Any) -> bool:
    """Optional ``request.fail_on_skipped_lef_rule`` (issue #10982):
    ``false`` when omitted or ``None``, ``true``/``false`` as given, and a
    request error for anything else."""
    if value is None:
        return False
    if not isinstance(value, bool):
        raise PlaceAndRouteError("request.fail_on_skipped_lef_rule must be a boolean")
    return value


def failed_corners(corner_runs: Iterable[Mapping[str, Any]]) -> list[str]:
    """The ``pdk.rebuild_corners`` units that did not succeed -- a partial
    unit is not a failure."""
    return [
        run["corner"] for run in corner_runs if run["status"] not in SUCCESS_STATUSES
    ]


def successful_units(
    corner_runs: Iterable[Mapping[str, Any]],
) -> list[Mapping[str, Any]]:
    """The ``pdk.rebuild_corners`` units that succeeded, in request order."""
    return [run for run in corner_runs if run["status"] in SUCCESS_STATUSES]
