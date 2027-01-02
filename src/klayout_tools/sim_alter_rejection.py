"""ngspice's run-time rejection of an ``alter``/``alterparam`` ``klt sim``
wrote into a corner deck (issues #3035, #12014).

Both commands only *log* their refusal and carry on, and ``ngspice -b`` exits
``0``: every later solve runs at the netlist's own value while the
measurements read like a healthy run. Neither line matches a
``_DIAGNOSTIC_PATTERNS`` entry, so each gets its own read-back here and turns
into an ``error`` diagnostic on the corner -- a solve that never saw the
requested value can then never grade ``pass``. Both are the run-time half of
a pre-dispatch check that defers over an ``.include``/``.lib`` closure this
host cannot fully read (:mod:`klayout_tools.sim_supply_targets`,
:mod:`klayout_tools.sim_alter_scan`).

- ``alterparam`` (issue #3035): ``Error: parameter 'bogus' not found,`` /
  ``command 'alterparam' skipped`` for a ``corners.params`` name no top-level
  ``.param`` declares. Attributed per corner by its ``params`` axis; the
  message is unambiguous, so no cross-check is needed.
- ``alter`` (issue #12014): ``Error: no such device or model name r2`` when
  the ``alter`` addresses no device ngspice has. The observed case is a
  resistor whose value expression reads a node (``R2 out 0 r='1k +
  0*v(in)'``): ngspice turns it into a behavioural source, which ``alter``
  cannot address. A hierarchical ``corners.supply_v`` key (``x1.vdd``) is
  refused the same way, and never up front. This text also comes from
  commands that are not ``alter``\\ s -- ``print @nosuch[i]`` logs ``no such
  device or model name nosuch`` -- and ``klt`` issues such readbacks itself
  (the ``--op-lint`` probe deck), so a free-floating match would fail healthy
  runs. A rejection is therefore attributed by name: it counts only when the
  name ngspice reports is one of the ``alter`` targets of the corner deck's
  own ``.control`` block, which ``klt`` generated (the netlist body is
  ``.include``\\ d, never inlined, so every ``alter`` there is one ``klt``
  wrote).

``Error: no such parameter <p>.`` is not attributed: the line names the
parameter and not the device, and no ``alter`` form ``klt`` writes earns it
(``.ac`` is refused up front for anything but a V/I source, and
``@<src>[pwl]`` only for a source declared ``pwl``).
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .sim import CornerPoint

#: ngspice's reply to an ``alterparam`` whose target is not a ``.param`` it
#: knows: ``Error: parameter 'bogus' not found,`` / ``command 'alterparam'
#: skipped`` -- printed, but the run continues and exits 0 (issue #3035).
_ALTERPARAM_FAILURE_RE = re.compile(
    r"parameter '(?P<name>[^']+)' not found|command 'alterparam' skipped",
    re.IGNORECASE,
)

#: The ``.control`` ... ``.endc`` block of a generated deck.
_CONTROL_BLOCK_RE = re.compile(
    r"^\.control\b.*?^\.endc\b", re.IGNORECASE | re.MULTILINE | re.DOTALL
)

#: An ``alter`` command and its target: ``alter R2=3000``, ``alter VDM ac =
#: 1`` and ``alter @V1[pwl] = [ ... ]`` all name ``R2``/``VDM``/``V1``.
#: ``alterparam``/``altermod`` do not match (the space after ``alter``).
_ALTER_TARGET_RE = re.compile(
    r"^[ \t]*alter[ \t]+@?[ \t]*([A-Za-z0-9_.]+)", re.IGNORECASE | re.MULTILINE
)

#: ngspice's reply when the ``alter`` names no device or model it has
#: (verified against ngspice 47; the name is reported lower-cased, dots in a
#: hierarchical name included).
_NO_DEVICE_RE = re.compile(
    r"^[ \t]*Error:[ \t]*no such device or model name[ \t]+(?P<name>\S+)[ \t]*$",
    re.IGNORECASE | re.MULTILINE,
)


def alterparam_failures(point: CornerPoint, log_text: str) -> list[dict[str, Any]]:
    """An error diagnostic when the engine refused an ``alterparam`` target,
    so a corner that simulated the nominal value can never grade ``pass``.
    A no-op for a corner with no ``params`` axis."""
    if not point.params:
        return []
    match = _ALTERPARAM_FAILURE_RE.search(log_text)
    if match is None:
        return []
    named = match.group("name")
    return [
        {
            "severity": "error",
            "code": "netlist",
            "message": (
                "corners.params could not be applied: the engine rejected "
                "`alterparam`"
                + (f" for {named!r}" if named else "")
                + " (no such top-level .param), so this corner would have "
                "simulated the netlist's own default"
            ),
        }
    ]


def deck_alter_targets(deck_text: str) -> dict[str, str]:
    """``{lower-cased name: the deck's own first spelling}`` of every
    ``alter`` target in ``deck_text``'s ``.control`` block(s)."""
    targets: dict[str, str] = {}
    for block in _CONTROL_BLOCK_RE.finditer(deck_text):
        for match in _ALTER_TARGET_RE.finditer(block.group(0)):
            targets.setdefault(match.group(1).lower(), match.group(1))
    return targets


def missing_devices(log_text: str) -> Iterator[str]:
    """Yield normalized names for comparison with known ``alter`` targets."""
    for match in _NO_DEVICE_RE.finditer(log_text):
        yield match.group("name").rstrip(".,;:").lower()


def rejected_alters(deck_text: str, log_text: str) -> list[dict[str, str]]:
    """One ``error`` diagnostic per ``alter`` target of ``deck_text`` that the
    engine reported as no device it has, in first-mention order: ``[]`` when
    the deck issues no ``alter`` or the log names none of them."""
    targets = deck_alter_targets(deck_text)
    if not targets:
        return []
    diagnostics: list[dict[str, str]] = []
    seen: set[str] = set()
    for named in missing_devices(log_text):
        spelled = targets.get(named)
        if spelled is None or spelled in seen:
            continue
        seen.add(spelled)
        diagnostics.append(
            {
                "severity": "error",
                "code": "netlist",
                "message": (
                    f"the engine rejected the `alter` of {spelled!r} this "
                    f"corner's deck issued (`no such device or model name "
                    f"{named}`) and carried on, so every solve it should have "
                    "changed ran at the netlist's own value. ngspice's `alter` "
                    "addresses no element whose value expression reads a node "
                    "voltage or current (it becomes a behavioural source), nor "
                    "a name that is only a `.param`, nor a hierarchical name: "
                    "drive the value from a `.param` and sweep that with "
                    "`corners.params`, or alter a plain top-level element"
                ),
            }
        )
    return diagnostics


def corner_diagnostics(deck_path: str, log_text: str) -> list[dict[str, str]]:
    """:func:`rejected_alters` over a written corner deck -- ``[]`` when the
    deck cannot be read (never raises: the corner's other diagnostics then
    stand on their own)."""
    try:
        with open(deck_path, encoding="utf-8", errors="replace") as handle:
            deck_text = handle.read()
    except OSError:
        return []
    return rejected_alters(deck_text, log_text)
