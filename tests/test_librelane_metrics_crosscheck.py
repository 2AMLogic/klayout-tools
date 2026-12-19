"""Cross-check the ``klt`` metric namespace against real LibreLane CI metrics.

Issue #8209, slice 3 of #8206. ``docs/design/metric-namespace.md`` and
``src/klayout_tools/metrics.py`` say the registry follows LibreLane's
METRICS2.1-style naming. This module tests that claim against files a real
LibreLane run emitted -- the pinned ``librelane-metrics`` corpus that
``scripts/fetch-librelane-corpora.sh`` caches (#8207) -- instead of against
upstream documentation. Names, units and value semantics only: these files are
run output, not layouts, so nothing here compares a number with ``klt`` output.

Gated like every corpus-backed test: ``requires_corpus("metrics")`` skips the
whole module, with a reason naming the cache path and the fetch script, when
the cache is absent (CI never fetches it), and ``corpus_root`` refuses a cache
that is not at the pin. Each test attests the pin it read through
``record_property``.

What is checked, over one pass that loads each report once:

- **Registry partition.** Of the names registered in ``metrics.py``, the ones
  that are also real LibreLane keys are exactly ``{"design__instance__count"}``
  and every other registered name is listed in ``ABSENT_BY_DESIGN`` with its
  reason. A new registration that collides with a real key, a registration
  with no entry, or an upstream rename fails here until the docs decide.
- **Doc-cited names.** Every metric name quoted in ``metric-namespace.md`` is
  either a real upstream key or declared ours in ``ABSENT_BY_DESIGN``, and
  every corner-qualified citation names a real upstream corner.
- **Unit by value type.** ``design__instance__count`` is a non-negative ``int``
  in every report; ``*_error__count`` and ``route__drc_errors`` keys are
  non-negative ``int``; the two ``__area`` keys are numbers; the two ``__bbox``
  keys are strings -- wherever present. Per-report absence is recorded, never
  asserted away: the key set is not uniform across reports.
- **Doc table.** ``docs/design/librelane-corpora.md`` carries a mapping table
  between the ``librelane-metrics-mapping`` markers, and this module's
  :func:`render_mapping_table` is the one thing that produces it (``python
  tests/test_librelane_metrics_crosscheck.py`` prints it), so it cannot drift.
"""

from __future__ import annotations

import json
import re
import sys
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import pytest

from helpers.librelane_corpus import (
    LibrelaneCorpusNotFetched,
    LibrelaneCorpusPinMismatch,
    corpus_provenance,
    corpus_root,
    load_pins,
    requires_corpus,
)
from klayout_tools._jsonnum import is_int, is_number
from klayout_tools.metrics import REGISTRY, all_metrics

REPO_ROOT = Path(__file__).resolve().parents[1]
NAMESPACE_DOC = REPO_ROOT / "docs" / "design" / "metric-namespace.md"
CORPORA_DOC = REPO_ROOT / "docs" / "design" / "librelane-corpora.md"

CORPUS = "metrics"
BEGIN_MARKER = "<!-- librelane-metrics-mapping:begin -->"
END_MARKER = "<!-- librelane-metrics-mapping:end -->"
RENDER_COMMAND = "python tests/test_librelane_metrics_crosscheck.py"

#: The one registered name that is also a real LibreLane key.
SHARED_NAME = "design__instance__count"

#: The designs whose every metrics report at the pin is read by name.
THREE_DESIGNS = ("spm", "inverter", "gcd")

#: The LibreLane names ``metric-namespace.md``'s prior-art paragraph rests on.
#: The test that derives the doc's citations checks it still finds these, so a
#: silently broken derivation cannot pass on an empty set.
KNOWN_CITATIONS = frozenset(
    {
        "design__core__area",
        "design__instance__count",
        "timing__setup__ws",
        "route__drc_errors",
        "magic__drc_error__count",
    }
)

_SIM_REASON = "`klt sim`'s own name: no key in the pinned reports starts with `sim__`."
_EXTRACT_REASON = (
    "`klt extract`'s own name: no key in the pinned reports starts with `extract__`."
)

#: Every registered name LibreLane does not emit, with the reason. Listed one
#: by one on purpose -- a grouped ``sim__*`` entry would let a new ``sim__``
#: registration through without a decision -- and asserted to equal
#: ``registered - real`` exactly.
ABSENT_BY_DESIGN: dict[str, str] = {
    "design__cell__count": (
        "`klt`'s own name: no key in the pinned reports counts cell definitions."
    ),
    "design__layer__count": (
        "`klt`'s own name: no key in the pinned reports counts layers."
    ),
    "drc__error__count": (
        "Follows the `magic__drc_error__count` / `klayout__drc_error__count` "
        "family shape rather than being adopted: upstream reports DRC per "
        "engine and routing violations as `route__drc_errors`, never as one "
        "total."
    ),
    "sim__corner__count": _SIM_REASON,
    "sim__corner__passed_count": _SIM_REASON,
    "sim__corner__failed_count": _SIM_REASON,
    "sim__corner__errored_count": _SIM_REASON,
    "sim__corner__inconclusive_count": _SIM_REASON,
    "extract__device__count": _EXTRACT_REASON,
    "extract__net__count": _EXTRACT_REASON,
    "extract__pin__count": _EXTRACT_REASON,
    "extract__resistor__count": _EXTRACT_REASON,
    "extract__capacitor__count": _EXTRACT_REASON,
    "extract__coupling__capacitor__count": _EXTRACT_REASON,
    "extract__inductor__count": _EXTRACT_REASON,
    "extract__resistance__ohm": _EXTRACT_REASON,
    "extract__capacitance__ff": _EXTRACT_REASON,
    "extract__coupling__capacitance__ff": _EXTRACT_REASON,
    "extract__inductance__nh": _EXTRACT_REASON,
}

_UNLISTED = "**not listed**: add it to ABSENT_BY_DESIGN, or remove the registration"
_COUNT_KEY = re.compile(r"(?:_error__count|route__drc_errors)(?:__iter:\d+)?$")
_AREA_KEYS = frozenset({"design__core__area", "design__die__area"})
_BBOX_KEYS = frozenset({"design__core__bbox", "design__die__bbox"})


def _nonnegative_int(value: object) -> bool:
    return is_int(value) and value >= 0


@dataclass(frozen=True)
class TypeRule:
    """A unit, checked by value type: ``covers`` selects the upstream keys the
    rule is about and ``holds`` is what every present value must satisfy.
    ``everywhere`` marks a key every report must carry; for the others a
    per-report absence is recorded, never asserted away."""

    description: str
    covers: Callable[[str], bool]
    holds: Callable[[object], bool]
    everywhere: bool = False


#: The shared name must be in every report; the rest hold wherever present.
SHARED_RULE = TypeRule(
    "non-negative `int`", lambda key: key == SHARED_NAME, _nonnegative_int, True
)
TYPE_RULES: tuple[TypeRule, ...] = (
    SHARED_RULE,
    TypeRule(
        "non-negative `int`",
        lambda key: _COUNT_KEY.search(key) is not None,
        _nonnegative_int,
    ),
    TypeRule("number", _AREA_KEYS.__contains__, is_number),
    TypeRule("`str`", _BBOX_KEYS.__contains__, lambda value: isinstance(value, str)),
    TypeRule("number", lambda key: key == "timing__setup__ws", is_number),
)

_BACKTICKED = re.compile(r"`([^`]+)`")
_SEGMENT = r"[a-z0-9]+(?:_[a-z0-9]+)*"
#: Two or more ``__``-separated segments, optionally one trailing
#: ``__<kind>:<value>`` qualifier (``timing__setup__ws__corner:nom_ss_100C_1v60``).
_CITED_NAME = re.compile(rf"{_SEGMENT}(?:__{_SEGMENT})+(?:__[a-z]+:[A-Za-z0-9_]+)?")


@dataclass(frozen=True)
class Survey:
    """One pass over the pinned reports: every report's metrics keyed by file
    name, the union of their keys, and per key the number of reports carrying
    it. Nothing here assumes a uniform key set across reports."""

    reports: dict[str, dict[str, object]]
    union: frozenset[str]
    presence: dict[str, int]

    @property
    def total(self) -> int:
        return len(self.reports)

    def files_with(self, key: str) -> frozenset[str]:
        return frozenset(name for name, report in self.reports.items() if key in report)

    def values(self, key: str) -> list[object]:
        return [report[key] for report in self.reports.values() if key in report]


def load_reports(root: Path) -> dict[str, dict[str, object]]:
    """Every ``*.metrics.json`` directly under ``root``, each parsed once,
    keyed by file name in sorted order. Each must be a JSON object."""
    reports: dict[str, dict[str, object]] = {}
    for path in sorted(root.glob("*.metrics.json")):
        report = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(report, dict):
            raise ValueError(f"{path.name}: expected a JSON object of metrics")
        reports[path.name] = report
    return reports


def survey_reports(reports: dict[str, dict[str, object]]) -> Survey:
    """The :class:`Survey` of ``reports``: the union of their keys and, per
    key, how many reports carry it."""
    presence: Counter[str] = Counter(
        key for report in reports.values() for key in report
    )
    return Survey(reports, frozenset(presence), dict(presence))


def cited_metric_names(doc_text: str) -> frozenset[str]:
    """Every backticked metric name quoted in ``doc_text`` -- a
    ``segment__segment`` name, with or without a ``__kind:value`` qualifier --
    so the doc itself, not a hand list, says which upstream names are claimed.
    Globs (``sim__*``), field names (``violation_count``) and grammar sketches
    (``a__b__c...``) do not match."""
    return frozenset(
        token for token in _BACKTICKED.findall(doc_text) if _CITED_NAME.fullmatch(token)
    )


def type_offenses(survey: Survey) -> list[str]:
    """``"<report>: <key> ..."`` for every present value that fails its rule
    and every report missing a key marked ``everywhere``; empty when all hold."""
    offenses: list[str] = []
    for rule in TYPE_RULES:
        for key in sorted(key for key in survey.union if rule.covers(key)):
            for name, report in survey.reports.items():
                if key not in report:
                    if rule.everywhere:
                        offenses.append(f"{name}: lacks {key}")
                elif not rule.holds(report[key]):
                    offenses.append(
                        f"{name}: {key}={report[key]!r} is not {rule.description}"
                    )
    return offenses


def _base(key: str) -> str:
    """``key`` without a trailing ``__<kind>:<value>`` qualifier
    (``route__drc_errors__iter:3`` -> ``route__drc_errors``)."""
    head, sep, tail = key.rpartition("__")
    return head if sep and ":" in tail else key


def _by_prefix(keys: frozenset[str] | set[str]) -> dict[str, int]:
    return dict(Counter(key.split("__", 1)[0] for key in keys))


def _checked_keys(survey: Survey) -> list[tuple[str, str]]:
    """``(key, unit)`` for every key the where-present rules cover, a
    qualifier-folded key named once, sorted by key. The shared name has its
    own table."""
    described: dict[str, str] = {}
    for rule in TYPE_RULES[1:]:
        for key in survey.union:
            if rule.covers(key):
                described.setdefault(_base(key), rule.description)
    return sorted(described.items())


def render_mapping_table(survey: Survey, *, commit: str) -> str:
    """The ``librelane-metrics-mapping`` block of ``librelane-corpora.md``,
    from ``survey`` and the pinned ``commit``: the mapped key with its
    presence, the mapped keys absent by design with their reasons, the
    unmapped upstream keys by prefix, and the upstream keys whose value type
    is asserted, with their presence."""
    registered = {metric.name for metric in all_metrics()}
    unmapped = survey.union - registered
    total = survey.total
    rows = [
        f"| `{SHARED_NAME}` | {survey.presence.get(SHARED_NAME, 0)} / {total} | "
        f"{SHARED_RULE.description} |"
    ]
    lines = [
        f"Generated from the pinned `metrics` cache (`{commit[:12]}`; {total} "
        f"reports, {len(survey.union)} distinct keys) by `{RENDER_COMMAND}`, "
        "whose test module asserts this block equals that render. Regenerate "
        "it after a pin bump; do not edit it.",
        "",
        "**Mapped: a `klt` registry name that is also a real LibreLane key**",
        "",
        "| `klt` registry name | Reports with the key | Value type |",
        "| --- | --- | --- |",
        *rows,
        "",
        "Adopted by name, unit and `sum` aggregator; the scope differs. "
        "LibreLane counts the design's top-level placed instances, `klt` sums "
        "the placement records of every cell definition in the layout stream "
        '(see `metric-namespace.md`, "Cross-checked against real LibreLane '
        'output").',
        "",
        "**Mapped, but absent from the real reports by design**",
        "",
        "| `klt` registry name | Reason |",
        "| --- | --- |",
        *(
            f"| `{name}` | {ABSENT_BY_DESIGN.get(name, _UNLISTED)} |"
            for name in sorted(registered - {SHARED_NAME})
        ),
        "",
        f"**Unmapped: the {len(unmapped)} LibreLane keys with no `klt` registry "
        "name, by prefix**",
        "",
        "| Prefix | Keys |",
        "| --- | --- |",
        *(
            f"| `{prefix}` | {count} |"
            for prefix, count in sorted(
                _by_prefix(unmapped).items(), key=lambda item: (-item[1], item[0])
            )
        ),
        "",
        f"**Checked upstream keys: presence out of {total} reports, and the "
        "value type asserted wherever present**",
        "",
        "| LibreLane key | Reports with the key | Value type |",
        "| --- | --- | --- |",
        *(
            f"| `{key}` | {survey.presence.get(key, 0)} / {total} | {unit} |"
            for key, unit in _checked_keys(survey)
        ),
    ]
    return "\n".join(lines)


pytestmark = requires_corpus(CORPUS)


@pytest.fixture(autouse=True)
def attest_corpus(record_property):
    record_property(
        "librelane_corpus", json.dumps(corpus_provenance(CORPUS), sort_keys=True)
    )


@pytest.fixture(scope="module")
def survey() -> Survey:
    return survey_reports(load_reports(corpus_root(CORPUS)))


def test_registry_names_partition_exactly_against_the_real_keys(survey):
    registered = {metric.name for metric in all_metrics()}
    assert registered & survey.union == {SHARED_NAME}, (
        "a registered name other than design__instance__count is a real "
        "LibreLane key, or the shared name is gone upstream: decide what the "
        "docs say about it (metric-namespace.md, ABSENT_BY_DESIGN here)"
    )
    assert registered - survey.union == set(ABSENT_BY_DESIGN), (
        "the registry and ABSENT_BY_DESIGN disagree: a new registration needs "
        "an entry with its reason, a removed one its entry deleted"
    )
    assert all(ABSENT_BY_DESIGN.values()), "an ABSENT_BY_DESIGN reason is empty"
    domain = REGISTRY[SHARED_NAME]
    rejected = [
        (value, domain.invalid_value_reason(value))
        for value in survey.values(SHARED_NAME)
        if domain.invalid_value_reason(value)
    ]
    assert rejected == [], "the registered domain rejects real upstream values"


def test_absent_by_design_reasons_are_true_at_the_pin(survey):
    union = survey.union
    assert not any("layer" in key for key in union)
    assert not any("cell__count" in key for key in union)
    assert not any(key.startswith(("sim__", "extract__")) for key in union)
    assert {
        "magic__drc_error__count",
        "klayout__drc_error__count",
        "route__drc_errors",
    } <= union


def test_every_metric_name_cited_in_the_namespace_doc_is_accounted_for(survey):
    cited = cited_metric_names(NAMESPACE_DOC.read_text(encoding="utf-8"))
    assert KNOWN_CITATIONS <= cited, "the doc no longer cites a prior-art name"
    unexplained = sorted(cited - survey.union - set(ABSENT_BY_DESIGN))
    assert unexplained == [], (
        "quoted in metric-namespace.md but neither a real LibreLane key nor "
        "declared ours in ABSENT_BY_DESIGN"
    )
    corners = {name for name in cited if "__corner:" in name}
    assert corners, "the doc quotes no corner-qualified name"
    assert corners <= survey.union, (
        "a quoted corner qualifier is not a real upstream corner"
    )


def test_value_types_match_the_declared_units(survey, record_property):
    presence = {
        key: survey.presence.get(key, 0)
        for rule in TYPE_RULES
        for key in sorted(survey.union)
        if rule.covers(key)
    }
    record_property("librelane_metrics_presence", json.dumps(presence, sort_keys=True))
    assert type_offenses(survey) == []


def test_three_designs_are_read_from_the_pin(survey, record_property):
    files = {
        design: sorted(
            name for name in survey.reports if name.endswith(f"-{design}.metrics.json")
        )
        for design in THREE_DESIGNS
    }
    record_property(
        "librelane_metrics_three_designs",
        json.dumps(
            {
                design: {name: survey.reports[name].get(SHARED_NAME) for name in names}
                for design, names in files.items()
            },
            sort_keys=True,
        ),
    )
    for design, names in files.items():
        assert names, f"no metrics report for {design!r} at the pin"
        for name in names:
            assert _nonnegative_int(survey.reports[name].get(SHARED_NAME)), name


def test_per_report_absence_is_recorded_not_asserted_away(survey, record_property):
    magic, klayout = "magic__drc_error__count", "klayout__drc_error__count"
    magic_only = sorted(survey.files_with(magic) - survey.files_with(klayout))
    without_core_area = sorted(
        set(survey.reports) - survey.files_with("design__core__area")
    )
    record_property(
        "librelane_metrics_presence_edges",
        json.dumps(
            {
                "magic_without_klayout": magic_only,
                "without_core_area": without_core_area,
            },
            sort_keys=True,
        ),
    )
    assert magic_only, "at the pin, some reports carry the Magic DRC count alone"
    assert without_core_area, "at the pin, some reports lack design__core__area"


def test_corpora_doc_mapping_block_equals_its_render(survey):
    doc = CORPORA_DOC.read_text(encoding="utf-8")
    assert doc.count(BEGIN_MARKER) == 1 and doc.count(END_MARKER) == 1
    block = doc.split(BEGIN_MARKER)[1].split(END_MARKER)[0]
    expected = render_mapping_table(survey, commit=load_pins()[CORPUS].commit)
    assert block.strip() == expected.strip(), (
        "docs/design/librelane-corpora.md's mapping block differs from the "
        f"render of the pinned cache: run `{RENDER_COMMAND}` and paste its "
        "output over the block between the markers"
    )


def main() -> int:
    """Print the mapping block, markers included, for the fetched cache; or
    the remedy when the cache is absent or not at the pin."""
    try:
        root = corpus_root(CORPUS)
    except (LibrelaneCorpusNotFetched, LibrelaneCorpusPinMismatch) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    survey = survey_reports(load_reports(root))
    print(BEGIN_MARKER)
    print(render_mapping_table(survey, commit=load_pins()[CORPUS].commit))
    print(END_MARKER)
    return 0


if __name__ == "__main__":
    sys.exit(main())
