"""The per-run declaration marker must not reach a dump's digest (issue #11935).

Newer Yosys writes an RTLIL string table that still lists an attribute after it
is unset. The Yosys that CI pins does not, so these tests add the name to the
dumps themselves.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from klayout_tools import equiv, equiv_opaque
from klayout_tools.equiv_opaque_check import opaque_check
from klayout_tools.equiv_yosys import _YosysRunResult
from test_equiv_opaque_cut import _request, needs_yosys
from test_equiv_opaque_walk import _TOP, _declared, _design, _write_deps

_MARKER_RE = re.compile(r"klt_declared_blackbox_[0-9a-f]{32}")
_FIXED = f"klt_declared_blackbox_{'0' * 32}"


def _string_table_run(work_dir: Path):
    """A Yosys run whose RTLIL dumps name the marker the script reserved."""

    def run(script_path, timeout_s, yosys_binary, deps):
        _write_deps(deps, script_path)
        script = Path(script_path).read_text(encoding="utf-8")
        marker = _MARKER_RE.search(script).group()
        for label in ("gold", "gate"):
            (work_dir / f"equiv_opaque_{label}.json").write_text(
                json.dumps(_design(t=_TOP)), encoding="utf-8"
            )
            (work_dir / f"equiv_opaque_{label}.il").write_text(
                f'root 1069 "{marker}"\n', encoding="utf-8"
            )
        return _YosysRunResult(False, 0, "", "", 0.1)

    return run


def test_equal_inputs_hash_equally_when_the_dump_names_the_marker(tmp_path):
    side = _declared("t", "/a.v")
    stops = []
    for attempt in ("first", "second"):
        work_dir = tmp_path / attempt
        work_dir.mkdir()
        run = _string_table_run(work_dir)
        stops.append(
            opaque_check(side, side, str(work_dir), 5.0, "yosys", run_yosys=run)
        )

    first, second = stops
    assert first.design_hash() is not None
    assert first.design_hash() == second.design_hash()
    # The proof reads these dumps, so the per-run name must not reach it.
    dumped = Path(first.designs["gold"]).read_text(encoding="utf-8")
    assert dumped == f'root 1069 "{_FIXED}"\n'


@needs_yosys
def test_the_planner_dumps_do_not_keep_the_marker(tmp_path, monkeypatch):
    """The cut's proof takes its design names from the content of these dumps."""
    run_plan, read_interfaces = equiv_opaque._run_plan, equiv_opaque._read_interfaces
    seen = []

    def name_the_marker(lines, name, work_dir, budget, binary):
        run_plan(lines, name, work_dir, budget, binary)
        if name != equiv_opaque._PLAN_NAME:
            return
        marker = _MARKER_RE.search("".join(lines)).group()
        for label in ("gold", "gate"):
            dump = Path(work_dir) / f"{name}_{label}.il"
            dump.write_text(dump.read_text() + f"# {marker}\n")

    def inspect_dumps(paths, *args):
        seen.extend(Path(il).read_text().splitlines()[-1] for _, il in paths.values())
        return read_interfaces(paths, *args)

    monkeypatch.setattr(equiv_opaque, "_run_plan", name_the_marker)
    monkeypatch.setattr(equiv_opaque, "_read_interfaces", inspect_dumps)
    report = equiv.run_equiv(_request(tmp_path, opaque_cut="u_sram"))

    assert report["status"] == "equivalent"
    assert seen == [f"# {_FIXED}"] * 2
