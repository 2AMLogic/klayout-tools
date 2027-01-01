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
from ._jsonnum import is_int, is_number
from .sim_measurement_grading import (
    _ABSENT_STATUS,
    _INCONCLUSIVE_STATUS,
    NOT_REACHED_STATUS,
)
from .sim_merge import MergeError
from .sim_terminal_voltage import CHECK_KEY

_ROW_STATUSES = frozenset({"pass", "fail", "error", _INCONCLUSIVE_STATUS})
_MEASUREMENT_STATUSES = _ROW_STATUSES | {_ABSENT_STATUS, NOT_REACHED_STATUS}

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
        if self.value is not None and not is_number(self.value):
            raise self.refuse("a number or null")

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


def _check_measurement(entry: _Field) -> None:
    entry.of(dict).at("name").of(str)
    entry.at("status").one_of(_MEASUREMENT_STATUSES)
    entry.at("value").number_or_null()
    entry.at("margin").number_or_null()


def _check_terminal_voltage(block: _Field) -> None:
    for reason in block.of(dict).at("reasons").items():
        reason.of(str)
    for device in block.at("devices").items():
        pairs = device.of(dict).at("pairs").of(dict)
        for name in pairs.value:
            pairs.at(name).of(dict).at("status").of(str)
    block.at("simulation_status").of(str)


def _check_row(row: _Field) -> None:
    row.at("status").one_of(_ROW_STATUSES)
    for process in row.given("process"):
        process.of(str)
    for rails in row.given("supply_v"):
        rails.of(dict)
    for entry in row.at("measurements").items():
        _check_measurement(entry)
    for entry in row.at("diagnostics").items():
        entry.of(dict).at("code").of(str)
        entry.at("severity").of(str)
    for block in row.given("monte_carlo"):
        block.of(dict)
    for block in row.given(CHECK_KEY):
        _check_terminal_voltage(block)


def _check_objects(holder: _Field, keys: tuple[str, ...]) -> None:
    """Each of ``keys`` that is given is an array of objects."""
    for block in (found for key in keys for found in holder.given(key)):
        for entry in block.items():
            entry.of(dict)


def _check(path: str, report: dict[str, Any]) -> None:
    """Refuse a report whose shape the merge cannot read."""
    top = _Field(path, "", report)
    for row in top.at("corners").items():
        _check_row(row)
    _check_objects(top, ("diagnostics", "plots"))
    for block in top.given("coverage") + top.given("provenance"):
        block.of(dict)
    environment = top.at("environment")
    _check_objects(environment, ("corner_section_libs", "netlist_closure"))
    for block in environment.given("netlist_overrides"):
        for entry in block.of(dict).at("subckt").items():
            entry.of(dict).at("name").of(str)
            entry.at("replacement_sha256").of(str)


def load(path: str) -> Slice:
    """The slice report at ``path``; :class:`MergeError` when it is not one."""
    report = sim_merge._load_json(path, "report")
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
