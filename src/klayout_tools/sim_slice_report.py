"""Read one saved unit-slice report for ``klt sim-merge --slices`` (#12425).

The merge recomputes every figure from the saved rows with the helpers a run
uses on the rows it has just built, and those take the row shape for granted.
A report that was cut short, edited or written by something else is turned away
here instead, as a :class:`~klayout_tools.sim_merge.MergeError` naming the file
and the field. A verdict outside the known set is refused too: nothing would
count it, so the merged counters would be short a unit without saying so.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from . import sim_merge, sim_slice
from ._jsonnum import is_finite_number, is_int
from .sim_measurement_grading import (
    _ABSENT_STATUS,
    _INCONCLUSIVE_STATUS,
    NOT_REACHED_STATUS,
)
from .sim_merge import MergeError
from .sim_terminal_voltage import CHECK_KEY
from .sim_transfer_meas import MARGIN_METRICS

_ROW_STATUSES = frozenset({"pass", "fail", "error", _INCONCLUSIVE_STATUS})

_KINDS: dict[type, str] = {dict: "an object", list: "an array", str: "a string"}


@dataclass(frozen=True)
class Slice:
    """One slice report: its rows are units ``offset`` to ``last``."""

    path: str
    report: dict[str, Any]
    offset: int
    count: int
    block: dict[str, Any]

    @property
    def last(self) -> int:
        return self.offset + self.count - 1

    @property
    def environment(self) -> dict[str, Any]:
        return self.report["environment"]

    def units(self) -> str:
        return f"units {self.offset} to {self.last}"


@dataclass(frozen=True)
class _Field:
    """A value in the report at ``path``, with the name an error gives it."""

    path: str
    name: str
    value: Any

    def refuse(self, expected: str) -> MergeError:
        shown = repr(self.value)
        shown = shown if len(shown) <= 60 else shown[:57] + "..."
        return MergeError(f"{self.path}: {self.name} must be {expected} (got {shown})")

    def of(self, kind: type) -> _Field:
        if not isinstance(self.value, kind):
            raise self.refuse(_KINDS[kind])
        return self

    def one_of(self, allowed: frozenset[str]) -> None:
        if not isinstance(self.value, str) or self.value not in allowed:
            raise self.refuse("one of " + ", ".join(sorted(allowed)))

    def number_or_null(self) -> None:
        if self.value is not None and not is_finite_number(self.value):
            raise self.refuse("a finite number or null")

    def _member(self, key: str) -> _Field:
        return _Field(self.path, f"{self.name}.{key}".lstrip("."), self.value.get(key))

    def at(self, key: str) -> _Field:
        """The member the report has to carry."""
        found = self._member(key)
        if key not in self.value:
            raise MergeError(f"{self.path}: {found.name} is missing")
        return found

    def given(self, key: str) -> list[_Field]:
        """The member, for a field the report may leave out or set to null."""
        found = self._member(key)
        return [] if found.value is None else [found]

    def items(self) -> list[_Field]:
        return [
            _Field(self.path, f"{self.name}[{index}]", value)
            for index, value in enumerate(self.of(list).value)
        ]


def _check_value(entry: _Field, spec: dict[str, Any]) -> None:
    """Graded measurements need a value, except for a vacuously satisfied
    margin on a clean band without a crossing (transfer and Tian)."""
    status = entry.at("status")
    allowed = _ROW_STATUSES
    if spec.get("optional"):
        allowed = allowed | {_ABSENT_STATUS}
    if spec.get("on_unreached") == "null":
        allowed = allowed | {NOT_REACHED_STATUS}
    status.one_of(allowed)
    reading = entry.at("value")
    reading.number_or_null()
    entry.at("margin").number_or_null()
    if (
        status.value in (_ABSENT_STATUS, NOT_REACHED_STATUS)
        and reading.value is not None
    ):
        raise reading.refuse(f"null for {status.value}")
    if reading.value is None and status.value in ("pass", "fail"):
        form = spec.get("transfer") or spec.get("tian") or {}
        if status.value != "pass" or form.get("metric") not in MARGIN_METRICS:
            raise reading.refuse("a finite number for a graded result")


def _check_measurements(entries: _Field, specs: dict[str, dict[str, Any]]) -> None:
    """A missing or repeated result must not silently change a population.
    Even an unrun corner carries an error entry for each measurement."""
    remaining = specs.copy()
    for entry in entries.items():
        name = entry.of(dict).at("name").of(str)
        spec = remaining.pop(name.value, None)
        if spec is None:
            raise name.refuse("a declared measurement occurring once")
        _check_value(entry, spec)
    if remaining:
        raise entries.refuse(f"complete (missing {sorted(remaining)})")


def _check_sample(block: _Field) -> None:
    # True and 1.0 compare equal to 1, but only 1 spells the /mc1 suffix
    # that determines the sample's population in the per-corner rollup.
    block.of(dict)
    for key in ("sample_index", "seed", "process_seed", "mismatch_seed"):
        field = block.at(key)
        if not is_int(field.value):
            raise field.refuse("an integer")


def _check_terminal_voltage(block: _Field) -> None:
    for reason in block.of(dict).at("reasons").items():
        reason.of(str)
    for device in block.at("devices").items():
        pairs = device.of(dict).at("pairs").of(dict)
        for name in pairs.value:
            pairs.at(name).of(dict).at("status").of(str)
    block.at("simulation_status").of(str)


def _check_row(row: _Field, specs: dict[str, dict[str, Any]]) -> None:
    row.at("status").one_of(_ROW_STATUSES)
    for process in row.given("process"):
        process.of(str)
    for rails in row.given("supply_v"):
        rails.of(dict)
    if "params" in row.value:
        row.at("params").of(dict)
    _check_measurements(row.at("measurements"), specs)
    for entry in row.at("diagnostics").items():
        entry.of(dict).at("code").of(str)
        entry.at("severity").of(str)
    for block in row.given("monte_carlo"):
        _check_sample(block)
    for block in row.given(CHECK_KEY):
        _check_terminal_voltage(block)


def _check_objects(holder: _Field, keys: tuple[str, ...]) -> None:
    """Each of ``keys`` that is given is an array of objects."""
    for block in (found for key in keys for found in holder.given(key)):
        for entry in block.items():
            entry.of(dict)


def check_rows(part: Slice, measurements: list[dict[str, Any]]) -> None:
    """Validate against the request only after its identity has matched."""
    specs = {spec["name"]: spec for spec in measurements}
    top = _Field(part.path, "", part.report)
    for row in top.at("corners").items():
        _check_row(row, specs)


def _check(path: str, report: dict[str, Any]) -> None:
    """Refuse a report whose shape the merge cannot read."""
    top = _Field(path, "", report)
    _check_objects(top, ("diagnostics", "plots"))
    for block in top.given("coverage") + top.given("provenance"):
        block.of(dict)
    environment = top.at("environment")
    environment.at(sim_slice.ENVIRONMENT_KEY).at("netlist_closure_sha256").of(str)
    _check_objects(environment, ("corner_section_libs", "netlist_closure"))
    for block in environment.given("netlist_overrides"):
        for entry in block.of(dict).at("subckt").items():
            entry.of(dict).at("name").of(str)
            entry.at("replacement_sha256").of(str)


def load(path: str) -> Slice:
    """The slice report at ``path``; :class:`MergeError` when it is not one."""
    report = sim_merge._load_json(path, "report")
    if "reassess" in report:
        raise MergeError(
            f"{path}: reassessed grades cannot be merged as original slice "
            "results. Supply the report saved by `klt sim`."
        )
    if report.get("mode") in ("decks", "commands"):
        raise MergeError(f"{path}: deck-list and command-list reports have no units")
    corners = report.get("corners")
    if not isinstance(corners, list) or not all(
        isinstance(c, dict) and isinstance(c.get("corner_id"), str) for c in corners
    ):
        raise MergeError(f"{path}: not a klt sim report (no corners[] list)")
    for environment in _Field(path, "", report).given("environment"):
        environment.of(dict)
    block = (report.get("environment") or {}).get(sim_slice.ENVIRONMENT_KEY)
    if not isinstance(block, dict):
        raise MergeError(
            f"{path}: not a unit slice -- the report records no "
            f"environment.{sim_slice.ENVIRONMENT_KEY}. Only reports of `klt sim "
            "--shard`/`--units` runs of one request recombine; independent "
            "runs each draw their own sample sequence"
        )
    offset, count, total = (block.get(key) for key in ("offset", "count", "total"))
    if (
        not (is_int(offset) and is_int(count) and is_int(total))
        or offset < 0
        or count < 1
        or offset + count > total
        or not isinstance(block.get("expansion_sha256"), str)
        or not isinstance(block.get("grading"), dict)
    ):
        raise MergeError(
            f"{path}: environment.{sim_slice.ENVIRONMENT_KEY} is not a valid "
            "slice record (offset, count, total, expansion_sha256, grading)"
        )
    _check(path, report)
    return Slice(path, report, offset, count, block)
