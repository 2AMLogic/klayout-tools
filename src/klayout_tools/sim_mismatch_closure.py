"""The per-instance mismatch gate's view of a netlist's include closure
(issue #10175).

``monte_carlo.instances`` (issue #2995) selects top-level ``X`` instances, so
that a Monte Carlo spread can be attributed to one device group. A circuit
body that follows ``docs/cli/sim.md``'s "a circuit body, not a full deck"
convention keeps its DUT in a separate file and ``.include``s it, and ngspice
reads that include as plain textual inclusion: the DUT's devices *are*
top-level instances of the circuit. Reading the body file alone, the gate
saw none of them -- a request naming the DUT's devices was refused with a
glob that "matches no top-level X instance".

:func:`flatten` gives the gate the text ngspice reads. Every ``.include``/
``.inc`` that sits outside ``.subckt`` and ``.control`` blocks and names a
file this host can read is replaced, in place, by the target's own flattened
text, recursively. What stays a directive:

- an include inside a ``.subckt`` body or a ``.control`` block -- its content
  belongs to that scope, and no instance in it is top-level;
- an include the *executing host* resolves for itself (an environment
  variable, a path under the forwarded ``models.pdk_root``, or an absolute
  path under this host's ``$PDK_ROOT``) -- the same classification
  :mod:`klayout_tools.sim_staging` makes, so a PDK model library is never
  spliced into the design's netlist;
- a target that resolves to no readable file -- the engine reports it, as it
  would have without a gate;
- a file already being flattened (an include cycle).

The instance scan that follows (:func:`klayout_tools.sim_mismatch_gate.gate_netlist`)
then needs no knowledge of files: it walks one text, and its ``.subckt``
tracking spans the spliced content exactly as ngspice's does.

A directive that is kept cannot stay relative. ngspice resolves a relative
include against the working directory *first* (measured on ngspice-47: a
same-named file beside the working directory wins over the one beside the
including file), and the flattened text is written to a gated copy elsewhere,
so a relative target would silently name whatever sits beside the user's
working directory -- quite possibly the ungated original fragment. Each kept
directive is therefore pinned to the file it named, the one beside the file
that carries it.
"""

from __future__ import annotations

import os
from collections.abc import Sequence

from . import sim_staging
from .sim_mismatch_gate import GateError
from .sim_netlist_includes import (
    _NETLIST_INCLUDE_RE,
    _split_include_target,
    absolutize_relative_include,
)

_MIB = 1024 * 1024


class _Budget:
    """The files and bytes flattened so far, against the stager's own caps:
    what the gate reads is bounded by what an off-host job may ship."""

    files = 0
    bytes = 0


def flatten(netlist_path: str, *, roots: Sequence[str] = ()) -> tuple[str, list[str]]:
    """``(text, files)``: ``netlist_path`` as the gate reads it, and the
    files that text came from -- the netlist first, then each spliced file
    in first-visit order.

    ``roots`` are the executing host's own directories
    (:func:`klayout_tools.sim_staging.host_resolved_roots`). Raises
    :class:`~klayout_tools.sim_mismatch_gate.GateError` for a closure past
    the stager's file or byte cap: a gate that read part of a closure would
    report rows for that part while the rest of the design stayed
    randomised.
    """
    files: list[str] = []
    text = _flatten_file(netlist_path, tuple(roots), frozenset(), _Budget(), files)
    return text, files


def _read(path: str) -> str:
    with open(path, encoding="utf-8", errors="surrogateescape") as handle:
        return handle.read()


def _splice_target(line: str, *, origin: str, roots: Sequence[str]) -> str | None:
    """The absolute path an ``.include``/``.inc`` line on ``origin`` names and
    this host may read, or ``None`` for any other line, a directive the
    executing host resolves, or a target that is not a readable file."""
    match = _NETLIST_INCLUDE_RE.match(line)
    if match is None:
        return None
    _quote, target = _split_include_target(match)
    resolved = sim_staging.resolve_include_target(target, origin=origin, roots=roots)
    if resolved is None or not os.path.isfile(resolved):
        return None
    pdk_root = sim_staging.client_pdk_root()
    if pdk_root is not None and sim_staging._is_under(resolved, pdk_root):
        return None
    return resolved


def _flatten_file(
    path: str,
    roots: Sequence[str],
    active: frozenset[str],
    budget: _Budget,
    files: list[str],
) -> str:
    if path not in files:
        files.append(path)
    real = os.path.realpath(path)
    # Where this file's own relative includes resolve (the stager's rule).
    base = os.path.dirname(os.path.abspath(path))
    out: list[str] = []
    in_subckt = 0
    in_control = False
    for line in _read(path).split("\n"):
        low = line.strip().lower()
        if low.startswith(".control"):
            in_control = True
        elif low.startswith(".endc"):
            in_control = False
        elif low.startswith(".subckt"):
            in_subckt += 1
        elif low.startswith(".ends"):
            in_subckt = max(0, in_subckt - 1)
        target = (
            None
            if in_control or in_subckt
            else _splice_target(line, origin=path, roots=roots)
        )
        if target is None or os.path.realpath(target) in active:
            out.append(absolutize_relative_include(line, base))
            continue
        _charge(target, budget)
        out.extend(
            _flatten_file(target, roots, active | {real}, budget, files).split("\n")
        )
    return "\n".join(out)


def _charge(path: str, budget: _Budget) -> None:
    size = os.path.getsize(path)
    limit = sim_staging.MAX_STAGED_INCLUDES
    if budget.files >= limit:
        raise GateError(
            f"netlist include closure exceeds {limit} files (at '{path}') -- "
            "monte_carlo.instances reads every top-level design-owned "
            "include; reference a library tree that already exists on the "
            "executing host under the PDK root or through an environment "
            "variable (e.g. `$PDK_ROOT/...`) so it is not read"
        )
    limit = sim_staging.MAX_STAGED_BYTES
    if budget.bytes + size > limit:
        raise GateError(
            f"netlist include closure exceeds {limit // _MIB} MiB (at '{path}') "
            "-- same remedy as the file-count cap: keep a host-resident "
            "library tree under the PDK root or behind an environment "
            "variable instead of including it per design"
        )
    budget.files += 1
    budget.bytes += size
