"""Say, before the build, that Icarus Verilog's ``$sdf_annotate`` will be slow
(issue #12559).

Icarus 13.0 resolves every instance name in an ``INTERCONNECT`` endpoint by a
linear search: ``get_port_handle`` (``vpi/sys_sdf.c``) calls
``vpi_handle_by_name`` once per path component, and vvp's ``find_name``
(``vvp/vpi_priv.cc``) walks the scope's objects, comparing each name until it
reaches the one asked for. The child instances are in byte order of their
names, which is the order the compiler writes them in. A lookup therefore
costs one comparison per sibling instance that sorts at or before its target,
whether or not the SDF names those siblings. In a flat post-route netlist
every cell is a sibling of every other, so the annotation time grows with the
square of the netlist, and Icarus prints nothing while it runs.

:func:`estimate_annotation_cost` counts those comparisons from the files
``$sdf_annotate`` will read and the sources the build will compile.
:func:`warn_slow_annotation` prints one stderr line when the count passes
:data:`SLOW_ANNOTATION_COMPARISONS`. The line is written at once, never
deferred to the report, because a caller that stops a run during annotation
gets no report.

The count is of instances only. Measured, a net that a cell output drives
costs nothing, but one a continuous assignment drives is compared on every
lookup; a routed netlist has few of those and the estimate leaves them out.
Measurements, and the script that repeats them:
docs/cli/functional-verification.md, "Runtime of a large annotated run".
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from ._broken_pipe import print_best_effort
from ._text import read_text
from .functional_verification_sdf import (
    _read_verilog_source_texts,
    _sdf_split_unescaped,
)
from .functional_verification_sdf_instance import _parse_gate_level_declaration
from .functional_verification_sdf_module_index import _ModuleSources
from .functional_verification_sdf_rename import _sdf_divider
from .sdf_syntax import interconnect_endpoints

#: Name comparisons above which the line is printed. At the measured rates
#: this is about one to four minutes of annotation in each simulator process.
SLOW_ANNOTATION_COMPARISONS = 1_000_000_000

#: Seconds per comparison on Icarus 13.0, for the seconds in the line. The low
#: end is about what ``scripts/measure_sdf_annotate_scaling.py`` measured for
#: scopes of 5,000 to 40,000 instances (about 45 to 65 ns, with the load on the
#: host). The rate rises with the size of the scope: 125 ns was measured at
#: 131,000 instances. The high end is twice that, an allowance for longer
#: names and larger cell models, not a measurement.
COMPARISON_SECONDS = (50e-9, 250e-9)

#: ``module -> {instance name: (1-based position in byte order, its module)}``
_Children = Callable[[str], dict[str, tuple[int, str]]]


@dataclass(frozen=True)
class AnnotationCost:
    """What one simulator process does for its ``$sdf_annotate`` calls."""

    interconnect_entries: int
    comparisons: int

    @property
    def seconds(self) -> tuple[float, float]:
        """The estimated annotation time at each :data:`COMPARISON_SECONDS` rate."""
        low, high = COMPARISON_SECONDS
        return self.comparisons * low, self.comparisons * high


def _children_of(source_texts: list[str]) -> _Children:
    """Each module's child instances in the order vvp searches them, read
    once per module. A module outside the gate-level grammar has none."""
    sources = _ModuleSources(source_texts)
    known: dict[str, dict[str, tuple[int, str]]] = {}

    def children(module: str) -> dict[str, tuple[int, str]]:
        if module not in known:
            declaration = sources.declaration(module)
            parsed = declaration and _parse_gate_level_declaration(declaration, module)
            cells = {
                str(instance["name"]): str(instance["cell"])
                for instance in (parsed["instances"] if parsed else [])
            }
            # ``str`` order is byte order for UTF-8, which is what strcmp sees.
            known[module] = {
                name: (position, cells[name])
                for position, name in enumerate(sorted(cells), start=1)
            }
        return known[module]

    return children


def _walk(path: list[str], module: str, children: _Children) -> tuple[int, str]:
    """Comparisons to resolve the instance ``path`` from ``module``, and the
    module reached. Stops at a name the sources do not declare."""
    comparisons = 0
    for name in path:
        found = children(module).get(name)
        if found is None:
            break
        position, module = found
        comparisons += position
    return comparisons, module


def estimate_annotation_cost(
    sdf_paths: list[str], source_paths: list[str], scope_module: str
) -> AnnotationCost | None:
    """Count the ``INTERCONNECT`` entries of ``sdf_paths`` and the name
    comparisons Icarus makes to resolve their endpoints below ``scope_module``.
    The entries are the ones the report's ``interconnect_delays`` counts.

    Only instance names are searched for: a port, the last component of an
    endpoint, is matched against its own cell's ports. ``None`` when a file
    cannot be read.
    """
    children = _children_of(_read_verilog_source_texts(source_paths))
    entries = comparisons = 0
    for path in sdf_paths:
        text = read_text(path)
        if text is None:
            return None
        divider = _sdf_divider(text)
        for cell_instance, endpoints in interconnect_endpoints(text):
            entries += 1
            if endpoints is None:
                continue
            # Icarus resolves the CELL's own instance once, not per entry.
            cell_path = _sdf_split_unescaped(cell_instance, divider)
            _, cell_module = _walk(cell_path, scope_module, children)
            for endpoint in endpoints:
                instances = _sdf_split_unescaped(endpoint, divider)[:-1]
                comparisons += _walk(instances, cell_module, children)[0]
    return AnnotationCost(entries, comparisons)


def _duration(seconds: float) -> str:
    if seconds < 120:
        return f"{seconds:.0f} s"
    if seconds < 7200:
        return f"{seconds / 60:.0f} min"
    return f"{seconds / 3600:.1f} h"


def warn_slow_annotation(
    sdf_paths: list[str], source_paths: list[str], scope_module: str
) -> AnnotationCost | None:
    """Print the slow-annotation line when the estimate passes the bound.

    The line never fails or delays the run: one stderr cannot take is dropped.
    """
    cost = estimate_annotation_cost(sdf_paths, source_paths, scope_module)
    if cost is not None and cost.comparisons > SLOW_ANNOTATION_COMPARISONS:
        low, high = cost.seconds
        print_best_effort(
            "klt functional-verification: warning: options.sdf: Icarus Verilog "
            f"will resolve the {cost.interconnect_entries} INTERCONNECT entries "
            f"of this SDF with about {cost.comparisons:.1e} instance-name "
            f"comparisons, an estimated {_duration(low)} to {_duration(high)} of "
            "$sdf_annotate in each simulator process. It prints nothing "
            "meanwhile, and no test starts until it ends. The time grows with "
            "the number of instances in one scope: see 'Runtime of a large "
            "annotated run' in docs/cli/functional-verification.md"
        )
    return cost
