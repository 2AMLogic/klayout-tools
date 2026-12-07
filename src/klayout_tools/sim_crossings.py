"""Threshold-crossing time series for ``klt sim`` (issue #2868).

A ``measurements[]`` entry declared with ``crossings`` returns the **whole
ordered list** of times a transient signal crosses a level -- the edge list a
cycle-by-cycle period, jitter or lock/slip reduction consumes -- from one
declaration, instead of one ``.meas ... when v(x)=<thr> rise=<k>`` card per
edge::

    {"name": "t_ro1",
     "crossings": {"signal": "v(ro1)", "level": 0.9, "edge": "rise",
                   "from": "10n", "max": 200}}

How it is computed, and why there
---------------------------------
The series is extracted **inside the corner run**, in Python, from a small
per-measurement ASCII rawfile the generated ``.control`` block writes right
after the analysis (``let __klt_xing_<k> = <signal>`` /
``write <corner_dir>/crossings_<k>.raw __klt_xing_<k>`` -- the plot's scale
vector, ``time``, comes along automatically; a bracketed node such as ``Q[0]``
is quoted on that ``let``, ``v("Q[0]")``, because ngspice would otherwise read
``v(Q[0])`` as the vector ``Q`` indexed -- issue #9210, :func:`_let_rhs`). So:

- only the reduced array crosses an off-host boundary: a ``remote``/``batch``
  worker runs the same corner code, and its report carries the series inline,
  with ``options.keep_artifacts: false`` and no waveform artifact at all;
- the rawfile lives in the corner's own working directory only until its
  series is extracted (issue #8412), whatever ``options.keep_artifacts`` is,
  so a kept corner carries no whole-waveform dump per ``crossings`` entry. A
  rawfile whose extraction failed stays, as the evidence behind that
  measurement's diagnostic.

Crossing times are **linearly interpolated** between the two samples that
bracket the level -- nearest-sample extraction would report the simulator's
timestep as jitter (issue #56's argument, absorbed here). Optional reductions
over the series (``crossings.reduce``: period, cycle-to-cycle, TIE, pulse
width) live in :mod:`klayout_tools.sim_crossings_reduce` (issues #56, #9115).

Response shape (additive, no ``schema_version`` bump)
-----------------------------------------------------
The measurement's ``value`` stays a **number**: the count of crossings found
inside the window (before the ``max`` cap) -- or, with ``crossings.value_from``
(#6913), the selected period/frequency/pulse-width reduction -- so ``limits``/
``plausible_range`` grade it like any scalar (e.g. ``limits.min: 40`` =
"at least 40 edges"), the Monte Carlo statistics and coverage layers need no
change, and an unaware consumer of ``value`` keeps reading a number. The
series rides a new sibling ``crossings`` object on that
``corners[].measurements[]`` entry only, present only when the series was
extracted -- the same "new optional member, absent when not applicable" rule
``docs/json-contract.md`` records for additive fields.
"""

from __future__ import annotations

import contextlib
import math
import os
import re
from dataclasses import dataclass, field
from typing import Any

from . import sim_crossings_dc, sim_measurement_kind, sim_supply_relative, sim_window
from ._jsonnum import is_finite_number, is_int
from .sim_crossings_reduce import (
    _interpolate,
    graded_value_from,
    reduce_series,
    validate_pulse_width_edge,
    validate_reduce,
    validate_value_from,
)
from .sim_errors import SimError

#: The ``crossings.edge`` values: a rising crossing, a falling one, or both.
CROSSING_EDGES = ("rise", "fall", "either")

#: ``crossings.max`` when the request omits it, and the largest value it may
#: take -- both bound the response size per measurement per corner.
DEFAULT_MAX_CROSSINGS = 1000
MAX_CROSSINGS_CAP = 100_000

#: Keys a ``crossings`` object may carry. Anything else is refused by name
#: (a typo'd ``form``/``tmax`` must not silently widen the window).
_ALLOWED_KEYS = frozenset(
    {"signal", "level", "edge", "from", "to", "max", "reduce", "value_from"}
)

#: Prefix of the ngspice vector each crossings measurement is bound to in the
#: generated deck -- never a caller-visible name.
_VECTOR_PREFIX = "__klt_xing_"


def is_crossings(spec: dict[str, Any]) -> bool:
    """Whether a ``measurements[]`` entry is declared with ``crossings``."""
    return sim_measurement_kind.declares(spec, "crossings")


def crossings_measurements(
    measurements_spec: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """The ``crossings`` entries, in declaration order -- which is also the
    order their deck lines and rawfiles are numbered in."""
    return [spec for spec in measurements_spec if is_crossings(spec)]


# --------------------------------------------------------------------------- #
# Request validation
# --------------------------------------------------------------------------- #


def validate_crossings_spec(name: Any, body: Any) -> None:
    """Validate one ``measurements[].crossings`` object, raising
    :class:`~klayout_tools.sim.SimError` with a corrective message."""
    sim_measurement_kind.validate_form_object(
        name,
        body,
        form="crossings",
        allowed_keys=_ALLOWED_KEYS,
        example='{"signal": "v(out)", "level": 0.9, "edge": "rise"}',
    )
    _validate_signal(name, body.get("signal"))
    _validate_crossings_level(name, body.get("level"))
    edge = body.get("edge", "rise")
    if edge not in CROSSING_EDGES:
        raise SimError(
            f"measurement '{name}': crossings.edge must be one of "
            f"{list(CROSSING_EDGES)} (got {edge!r})"
        )
    _validate_max(name, body.get("max"))
    validate_reduce(name, body.get("reduce"))
    validate_value_from(name, body.get("value_from"))
    validate_pulse_width_edge(name, body, edge)
    start = sim_window.window_bound(name, body, "from", form="crossings", axis="axis")
    stop = sim_window.window_bound(name, body, "to", form="crossings", axis="axis")
    if start is not None and stop is not None and stop < start:
        raise SimError(
            f"measurement '{name}': crossings.to ({stop!r}) is before "
            f"crossings.from ({start!r})"
        )


def _validate_signal(name: Any, signal: Any) -> None:
    if not isinstance(signal, str) or not signal.strip():
        raise SimError(
            f"measurement '{name}': crossings.signal is required -- a "
            'single-line ngspice vector expression such as "v(out)" or '
            '"v(outp) - v(outn)"'
        )
    if "\n" in signal or "\r" in signal:
        raise SimError(
            f"measurement '{name}': crossings.signal must be a single line "
            "(it is spliced into one `let` command of the generated "
            ".control block)"
        )


def _validate_level(name: Any, level: Any) -> None:
    if not is_finite_number(level):
        raise SimError(
            f"measurement '{name}': crossings.level is required and must be "
            f"a finite number in the signal's own unit (got {level!r})"
        )


def _validate_sampled_offset(name: Any, level: dict[str, Any]) -> None:
    where = f"measurement '{name}': crossings.level"
    keys = set(level)
    if keys not in (sim_crossings_dc.OFFSET_KEYS, sim_crossings_dc.FRACTION_KEYS):
        raise SimError(
            f"{where} sampled form takes exactly the keys "
            '"sample_at" and "offset", e.g. {"sample_at": "50n", '
            '"offset": -0.9} (or, on a dc sweep, "sample_at" and '
            f'"fraction") (got keys {sorted(level)})'
        )
    at = sim_window.window_bound(
        name,
        level,
        "sample_at",
        form="crossings",
        field="level.sample_at",
        axis="axis",
    )
    if at is None:
        raise SimError(
            f"{where}.sample_at is required -- the abscissa the signal is "
            "sampled at, e.g. "
            '{"sample_at": "50n", "offset": -0.9} ({"sample_at": 1.0, '
            '"fraction": 0.99} on a dc sweep)'
        )
    if "fraction" in level:
        sim_crossings_dc.validate_fraction(name, level)
        return
    offset = level["offset"]
    if not is_finite_number(offset):
        raise SimError(
            f"{where}.offset must be a finite number in the signal's own "
            f"unit (got {offset!r})"
        )


def _validate_crossings_level(name: Any, level: Any) -> None:
    """``crossings.level``: a finite number, a ``{sample_at, offset}``
    sampled-offset level (issue #4813), or (issue #3918) a
    ``{frac_of, fraction}`` fraction of a ``corners.supply_v`` key resolved per
    corner. Whether the key exists is checked once the corners are known."""
    if sim_crossings_dc.is_sampled_offset(level):
        _validate_sampled_offset(name, level)
        return
    if not sim_supply_relative.is_supply_relative(level):
        _validate_level(name, level)
        return
    try:
        sim_supply_relative.validate(level, f"measurement '{name}': crossings.level")
    except sim_supply_relative.SupplyRelativeError as exc:
        raise SimError(str(exc)) from exc


def validate_supply_relative_levels(
    measurements_spec: list[dict[str, Any]], supply_maps: list[dict[str, Any]]
) -> None:
    """Refuse, before any run, a supply-relative ``crossings.level`` whose
    ``frac_of`` key one of the corners' ``supply_v`` maps does not carry."""
    for spec in crossings_measurements(measurements_spec):
        level = spec["crossings"].get("level")
        if sim_crossings_dc.is_sampled_offset(
            level
        ) or not sim_supply_relative.is_supply_relative(level):
            continue
        for supply_v in supply_maps:
            try:
                sim_supply_relative.resolve(
                    level, f"measurement '{spec['name']}': crossings.level", supply_v
                )
            except sim_supply_relative.SupplyRelativeError as exc:
                raise SimError(str(exc)) from exc


def _validate_max(name: Any, value: Any) -> None:
    if value is None:
        return
    if not is_int(value) or not 1 <= value <= MAX_CROSSINGS_CAP:
        raise SimError(
            f"measurement '{name}': crossings.max must be an integer in "
            f"[1, {MAX_CROSSINGS_CAP}] (got {value!r}); omit it for the "
            f"default of {DEFAULT_MAX_CROSSINGS}"
        )


def validate_crossings_context(
    measurements_spec: list[dict[str, Any]], analysis: dict[str, Any]
) -> None:
    """A crossings series is a transient-time quantity (or, issue #5703, a
    dc-sweep abscissa): refuse it for any other ``analysis.kind`` up front, by
    name."""
    declared = crossings_measurements(measurements_spec)
    if not declared:
        return
    kind = str(analysis.get("kind", "")).lower()
    if sim_crossings_dc.is_dc(kind):
        sim_crossings_dc.validate_dc_context(declared, analysis)
        return
    if kind != "tran":
        raise SimError(
            f"measurement '{declared[0]['name']}' declares 'crossings', which "
            "returns threshold-crossing *times* (tran) or sweep abscissae (dc) "
            f'and so requires analysis.kind "tran" or "dc" (got '
            f"{analysis.get('kind')!r})"
        )
    sim_crossings_dc.validate_tran_only_levels(declared, kind)


# --------------------------------------------------------------------------- #
# Deck emission
# --------------------------------------------------------------------------- #


#: Prefix of the rawfile each crossings measurement writes per corner.
_RAWFILE_PREFIX = "crossings"


def rawfile_path(corner_dir: str, index: int) -> str:
    """Where crossings measurement number ``index`` writes its rawfile."""
    return sim_measurement_kind.rawfile_path(corner_dir, _RAWFILE_PREFIX, index)


#: One voltage reference in a ``crossings.signal`` text, as
#: :func:`_let_rhs` requotes it: ``v`` with one of ngspice's derivative
#: suffixes (``vdb(out)``, ``vm(a,b)``), its opening parenthesis, the node
#: arguments, and the closing parenthesis. The voltage branch of the token
#: shape :data:`klayout_tools.sim_form_signals.SAVE_TOKEN_RE` uses when it
#: scans the same text for the ``save`` card; a vector index after the
#: closing parenthesis (``v(out)[2]``) lies outside the match. Voltages
#: only: a bracketed branch name has no ``i(...)`` spelling that a ``let``
#: resolves.
_VOLTAGE_REF_RE = re.compile(r"(\bv[a-z]{0,2}\()([^()]*)(\))", re.IGNORECASE)

#: What may already wrap a node argument. Wrapped is wrapped: never a second
#: pair, whatever the quote character.
_QUOTE_CHARS = "\"'"


def _quote_bracketed_nodes(args: str) -> str:
    """The comma-separated node arguments of one ``v(...)`` reference, each
    stripped, with every bracket-bearing name that is not already wrapped in
    quotes (``Q[0]`` -> ``"Q[0]"``); the others as they are."""
    quoted = []
    for arg in args.split(","):
        arg = arg.strip()
        if ("[" in arg or "]" in arg) and not (
            len(arg) >= 2 and arg[0] == arg[-1] and arg[0] in _QUOTE_CHARS
        ):
            arg = f'"{arg}"'
        quoted.append(arg)
    return ",".join(quoted)


def _requote(match: re.Match[str]) -> str:
    args = _quote_bracketed_nodes(match.group(2))
    if args == match.group(2):
        return match.group(0)
    return f"{match.group(1)}{args}{match.group(3)}"


def _let_rhs(signal: str) -> str:
    """``crossings.signal`` as the right-hand side of the generated ``let``
    (issue #9210).

    A node name may carry brackets -- ``Q[0]`` from a bus-indexed schematic
    -- and ``.meas tran q0 FIND v(Q[0])`` accepts it. The control language
    does not: on a ``let`` RHS ngspice parses ``v(Q[0])`` as the vector ``Q``
    indexed by ``[0]``, so the assignment fails and no rawfile is written.
    Inside double quotes the name resolves: ``v("Q[0]")``. Every node argument
    of each ``v(...)`` reference that carries a bracket is quoted that way,
    wherever it sits in the expression. Everything else -- ordinary names,
    arithmetic around the reference, a differential pair's other node, a
    vector index after the closing parenthesis -- is left exactly as written,
    and a signal without a bracketed voltage node comes back unchanged (deck
    byte-identical).

    The quoting is for this ``let`` only. The ``save`` card and the
    diagnostics read the request's own spelling: ``sim._required_save_vectors``
    keeps ``v(q[0])``, which ``save`` takes unquoted.
    """
    return _VOLTAGE_REF_RE.sub(_requote, signal)


def control_lines(
    measurements_spec: list[dict[str, Any]], corner_dir: str
) -> list[str]:
    """The ``.control`` lines that dump each crossings signal to its own
    ASCII rawfile, run after the analysis. One file per measurement, so a
    signal that does not resolve costs only its own measurement. Empty when
    no crossings entry is declared (deck byte-identical to before)."""
    lines: list[str] = []
    for index, spec in enumerate(crossings_measurements(measurements_spec)):
        vector = f"{_VECTOR_PREFIX}{index}"
        lines.append(f"let {vector} = {_let_rhs(spec['crossings']['signal'])}")
        lines.append(f"write {rawfile_path(corner_dir, index)} {vector}")
    return lines


# --------------------------------------------------------------------------- #
# Extraction
# --------------------------------------------------------------------------- #


@dataclass
class CrossingsOutcome:
    """One crossings measurement's extracted series, or why there is none."""

    times: list[float] = field(default_factory=list)
    edges: list[str] = field(default_factory=list)
    total: int = 0
    truncated: bool = False
    error: str | None = None
    #: The threshold in volts, set only when ``level`` was supply-relative.
    resolved_level: float | None = None
    #: ``crossings.reduce`` results, set only when requested.
    reductions: dict[str, Any] | None = None
    #: Graded value chosen by ``crossings.value_from`` (#6913); None = default.
    selected_value: float | None = None
    #: True for a dc sweep (issue #5703): ``times`` then holds sweep
    #: abscissae and the graded value is the first one, not the count.
    sweep_axis: bool = False

    def graded_value(self) -> float:
        """Count (tran), first abscissa (dc), or a ``value_from`` reduction."""
        if self.selected_value is not None:
            return self.selected_value
        return self.times[0] if self.sweep_axis else self.total

    @property
    def value(self) -> float:
        """:meth:`graded_value`, read-only, for the shared scalar builder (#8825)."""
        return self.graded_value()

    def report(self) -> dict[str, Any]:
        """The response's ``crossings`` object for this measurement."""
        out: dict[str, Any] = {
            "times": list(self.times),
            "edges": list(self.edges),
            "truncated": self.truncated,
        }
        if self.sweep_axis:
            # Sweep abscissae are not times: name them, keep the count.
            out = {
                "abscissae": out["times"],
                "edges": out["edges"],
                "count": self.total,
                "truncated": self.truncated,
            }
        if self.resolved_level is not None:
            out["level"] = self.resolved_level
        if self.reductions is not None:
            out["reductions"] = self.reductions
        return out


def find_crossings(
    scale: list[float],
    values: list[float],
    level: float,
    *,
    edge: str = "rise",
    start: float | None = None,
    stop: float | None = None,
    max_count: int = DEFAULT_MAX_CROSSINGS,
) -> CrossingsOutcome:
    """Every crossing of ``level`` by ``values`` over ``scale``, linearly
    interpolated, in scale order.

    A rising crossing is a segment with ``y0 < level <= y1`` and a falling
    one ``y0 > level >= y1``: a sample landing exactly on the level is
    counted once (on the segment that arrives at it), and a signal that
    merely starts above (or below) the level contributes no crossing at the
    first sample. A crossing is kept when ``start <= t <= stop`` (either
    bound optional). ``total`` counts every kept crossing; only the first
    ``max_count`` are returned, with ``truncated`` set when that dropped
    some."""
    outcome = CrossingsOutcome()
    for index in range(1, min(len(scale), len(values))):
        direction = _segment_direction(values[index - 1], values[index], level)
        if direction is None or (edge != "either" and direction != edge):
            continue
        time = _interpolate(scale, values, index, level)
        if (start is not None and time < start) or (stop is not None and time > stop):
            continue
        outcome.total += 1
        if len(outcome.times) < max_count:
            outcome.times.append(time)
            outcome.edges.append(direction)
    outcome.truncated = outcome.total > len(outcome.times)
    return outcome


def _segment_direction(y0: float, y1: float, level: float) -> str | None:
    if not (math.isfinite(y0) and math.isfinite(y1)):
        return None
    if y0 < level <= y1:
        return "rise"
    if y0 > level >= y1:
        return "fall"
    return None


def extract_corner_crossings(
    measurements_spec: list[dict[str, Any]],
    corner_dir: str,
    supply_v: dict[str, Any] | None = None,
    kind: Any = "tran",
) -> dict[int, CrossingsOutcome]:
    """``{position in measurements_spec: outcome}`` for every crossings entry
    of one finished corner (``supply_v``: its supply map, which a
    supply-relative ``level`` is resolved against), read from the rawfiles
    :func:`control_lines` asked ngspice to write. Never raises: an unreadable
    or missing rawfile becomes that measurement's own ``error``. An extracted
    rawfile is removed (issue #8412); one whose extraction failed stays."""

    def extract(spec: dict[str, Any], raw_path: str) -> CrossingsOutcome:
        outcome = _extract_one(spec, raw_path, supply_v, kind)
        if outcome.error is None:
            # The series is in hand; a failed unlink is never the measurement's
            # business (read-only corner directory, file already gone).
            with contextlib.suppress(OSError):
                os.remove(raw_path)
        return outcome

    return sim_measurement_kind.extract_indexed(
        measurements_spec,
        corner_dir,
        prefix=_RAWFILE_PREFIX,
        predicate=is_crossings,
        extractor=extract,
    )


def _extract_one(
    spec: dict[str, Any],
    raw_path: str,
    supply_v: dict[str, Any] | None = None,
    kind: Any = "tran",
) -> CrossingsOutcome:
    body = spec["crossings"]
    signal = body["signal"]
    columns, error = sim_measurement_kind.read_real_columns(
        raw_path,
        name=spec["name"],
        columns=2,
        missing_error=(
            f"measurement '{spec['name']}' produced no crossings series: "
            f"its signal ({signal!r}) did not resolve against this "
            "transient's saved vectors (no rawfile was written) -- check "
            "the node/branch name"
        ),
        empty_error=(
            f"measurement '{spec['name']}' produced no crossings series: "
            f"its signal ({signal!r}) yielded no samples"
        ),
        rawfile_label="crossings rawfile",
    )
    if columns is None:
        return CrossingsOutcome(error=error)
    scale, values = columns
    name = spec["name"]
    sweep = sim_crossings_dc.is_dc(kind)
    resolved_level, error = sim_crossings_dc.resolve_level(
        name, body, scale, values, supply_v, sweep
    )
    if error is not None:
        return CrossingsOutcome(error=error)
    level = resolved_level if resolved_level is not None else float(body["level"])
    outcome = find_crossings(
        scale,
        values,
        level,
        edge=body.get("edge", "rise"),
        start=sim_window.window_bound(name, body, "from", form="crossings"),
        stop=sim_window.window_bound(name, body, "to", form="crossings"),
        max_count=body.get("max") or DEFAULT_MAX_CROSSINGS,
    )
    outcome.resolved_level = resolved_level
    if sweep:
        outcome.sweep_axis = True
        if not outcome.times:
            return CrossingsOutcome(
                error=sim_crossings_dc.no_crossing_message(
                    name,
                    resolved_level if resolved_level is not None else body["level"],
                    body.get("edge", "rise"),
                )
            )
    value_from = body.get("value_from")
    outcome.reductions, error = reduce_series(
        name, body, times=outcome.times, scale=scale, values=values, level=level
    )
    if error is not None:
        return CrossingsOutcome(error=error)
    if value_from is not None:
        selected, reason = graded_value_from(name, outcome.reductions, value_from)
        if reason is not None:
            return CrossingsOutcome(error=reason)
        outcome.selected_value = selected
    return outcome
