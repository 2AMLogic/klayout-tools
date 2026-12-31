"""Time each ``parasitics_compute`` phase of the post-route SPEF extraction
(issue #12168; findings in docs/design/sg13g2-parasitics-compute-profile.md).

Runs ``extract_routed_spef`` -- the extraction ``request.post_route_spef``
runs after detailed route -- on a routed GDS and its DEF, and records the wall
and CPU seconds between the phase changes the heartbeat reports. CPU seconds
are the extraction thread's own, so they hold up on a loaded host::

    .venv/bin/python scripts/research/profile_parasitics_phases.py \\
        routed.gds routed.def --top mult \\
        --cell-lef <pdk>/libs.ref/sg13g2_stdcell/lef/sg13g2_stdcell.lef

Prints one JSON object on stdout; the extraction's progress goes to stderr.
``--cprofile FILE`` also writes a deterministic profile of the whole call,
which inflates the times of the Python-level loops.
"""

from __future__ import annotations

import argparse
import cProfile
import json
import os
import re
import tempfile
import time

from klayout_tools.extract_progress import StageTimer
from klayout_tools.place_and_route_spef_extract import extract_routed_spef
from klayout_tools.place_and_route_sta import _def_pin_net_names

#: ``(wall, cpu, stage, phase)`` at every stage and phase boundary.
_MARKS: list[tuple[float, float, str | None, str | None]] = []


def _mark(timer: StageTimer) -> None:
    current = timer._current
    stage, phase = (None, None) if current is None else (current[0], current[3])
    _MARKS.append((time.perf_counter(), time.thread_time(), stage, phase))


def _record_boundaries() -> None:
    for name in ("_open", "_close", "stage_phase"):
        real = getattr(StageTimer, name)

        def marked(timer, *args, _real=real, **kwargs):
            result = _real(timer, *args, **kwargs)
            _mark(timer)
            return result

        setattr(StageTimer, name, marked)


def _phase_seconds() -> list[dict]:
    """Seconds between consecutive boundaries, for ``parasitics_compute``."""
    rows: dict[str, list[float]] = {}
    for (wall, cpu, stage, phase), after in zip(_MARKS, _MARKS[1:], strict=False):
        if stage == "parasitics_compute":
            row = rows.setdefault(phase or "(before first phase)", [0.0, 0.0])
            row[0] += after[0] - wall
            row[1] += after[1] - cpu
    return [
        {"phase": name, "wall_s": round(row[0], 3), "cpu_s": round(row[1], 3)}
        for name, row in rows.items()
    ]


def _def_count(path: str, section: str) -> int | None:
    """The count the DEF's ``section`` header declares."""
    with open(path, encoding="utf-8") as stream:
        found = re.search(rf"^{section} (\d+) ;", stream.read(), flags=re.M)
    return None if found is None else int(found[1])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("gds")
    parser.add_argument("def_path", metavar="def")
    parser.add_argument("--top", required=True)
    parser.add_argument("--deck", default="sg13g2")
    parser.add_argument("--cell-lef", required=True)
    parser.add_argument("--cprofile", help="write a cProfile dump to this path")
    args = parser.parse_args()

    _record_boundaries()
    profiler = cProfile.Profile() if args.cprofile else None
    load_before = os.getloadavg()
    with tempfile.TemporaryDirectory() as scratch:
        wall, cpu = time.perf_counter(), time.thread_time()
        if profiler:
            profiler.enable()
        report = extract_routed_spef(
            args.gds,
            args.deck,
            def_path=args.def_path,
            top=args.top,
            spice_path=os.path.join(scratch, "out.spice"),
            spef_path=os.path.join(scratch, "out.spef"),
            declared_pins_of=_def_pin_net_names,
            macros=None,
            pdk_info=None,
            cell_lef=args.cell_lef,
        )
        wall, cpu = time.perf_counter() - wall, time.thread_time() - cpu
        if profiler:
            profiler.disable()
            profiler.dump_stats(args.cprofile)

    parasitics = report["parasitics"]
    print(
        json.dumps(
            {
                "host_cpus": os.cpu_count(),
                "load_average_before": [round(x, 1) for x in load_before],
                "load_average_after": [round(x, 1) for x in os.getloadavg()],
                "workload": {
                    "def_components": _def_count(args.def_path, "COMPONENTS"),
                    "def_nets": _def_count(args.def_path, "NETS"),
                    "extracted_nets": len(parasitics["nets"]),
                    "coupling_capacitors": parasitics["cc_count"],
                },
                "call": {"wall_s": round(wall, 3), "cpu_s": round(cpu, 3)},
                "stages_wall_s": report["timing"]["stages"],
                "parasitics_compute_phases": _phase_seconds(),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
