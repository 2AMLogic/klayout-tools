"""Shared request, stub engine and report helpers for the unit-slice tests
(issue #12425): ``tests/test_sim_slice.py`` and ``tests/test_sim_slice_merge.py``.

The stub ``ngspice`` reads each deck's seed, sample index and temperature, so a
unit's value is a function of the unit: a slice that ran a unit under other
seeds, or a merge that pooled the wrong samples, shows up as a different number.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_merge, sim_slice_merge
from klayout_tools.sim_slice import UnitSlice

#: The ten units of :func:`write_request`, in request order.
UNITS = [f"tt/novdd/{t}C/mc{k}" for t in (27, 85) for k in range(5)]
#: The middle shard of three (4/3/3): zero-based start 4, count 3.
MIDDLE = ["tt/novdd/27C/mc4", "tt/novdd/85C/mc0", "tt/novdd/85C/mc1"]
SHARDS = [UnitSlice(shard=(index, 3)) for index in range(3)]


def _card(deck: str, pattern: str) -> int:
    """The integer a deck card carries, ``-1`` for a deck without the card (a
    plain corner grid has no seed or sample index)."""
    found = re.search(pattern, deck, re.M)
    return int(found.group(1)) if found else -1


class Engine:
    """The stub ``ngspice``: records every deck it is handed."""

    def __init__(self) -> None:
        self.decks: list[str] = []
        self.forbidden = False
        #: The 27 C sample index whose run yields no measurement (an errored unit).
        self.mute: int | None = None

    def run(self, cmd, *args, **kwargs):
        assert not self.forbidden, f"an engine ran: {cmd}"
        deck = Path(cmd[cmd.index("-b") + 1]).read_text(encoding="utf-8")
        self.decks.append(deck)
        seed = _card(deck, r"^\.options seed=(\d+)")
        sample = _card(deck, r"^\.param mc_sample_index=(\d+)")
        hot = re.search(r"^\.temp 85\b", deck, re.M) is not None
        # One hot sample misses `limits.min`; the rest spread with the seed.
        value = 0.5 if hot and sample == 3 else 0.9 + (seed % 1000) * 1e-5
        line = "" if not hot and sample == self.mute else f"vout  =  {value:.6e}\n"
        with open(cmd[cmd.index("-o") + 1], "w", encoding="utf-8") as handle:
            handle.write("  Measurements for Transient Analysis\n\n" + line)
        return fake_completed("** ngspice-99\n")


def install_engine(monkeypatch) -> Engine:
    stub = Engine()
    monkeypatch.setattr(sim.subprocess, "run", stub.run)
    return stub


def write_request(tmp_path: Path, name: str = "request.json", **changes) -> Path:
    (tmp_path / "body.spice").write_text(
        ".param vdd=1.0\nVdd vdd 0 DC {vdd}\nR1 vdd out 1k\nC1 out 0 1n\n"
    )
    (tmp_path / "corner.lib").write_text(".lib tt\n.param corner_scale=1.0\n.endl tt\n")
    request = {
        "netlist": "body.spice",
        "models": {"lib": "corner.lib"},
        "corners": {"process": ["tt"], "temperature_c": [27, 85]},
        "monte_carlo": {"n": 5, "seed": 20260801, "vary": "mismatch", "k_sigma": 3},
        "analysis": {"kind": "tran", "args": "1n 1u"},
        "measurements": [
            {
                "name": "vout",
                "unit": "V",
                "spice": ".meas tran vout FIND v(out) AT=1u",
                "limits": {"min": 0.75, "max": 1.05},
            }
        ],
    }
    request.update(changes)
    path = tmp_path / name
    path.write_text(json.dumps(request))
    return path


def run(request: Path, name: str, selection=None, backend: str = "local", **kwargs):
    return sim.run_sim(
        str(request),
        backend=backend,
        artifacts_dir=str(request.parent / name),
        unit_slice=selection,
        **kwargs,
    )


def save(tmp_path: Path, name: str, report: dict) -> str:
    path = tmp_path / name
    path.write_text(json.dumps(report))
    return str(path)


def ids(report: dict) -> list[str]:
    return [corner["corner_id"] for corner in report["corners"]]


def stable(corner: dict) -> dict:
    """The fields of a row that do not depend on when or where it ran."""
    keys = ("corner_id", "process", "status", "monte_carlo", "measurements")
    return {key: corner[key] for key in (*keys, "diagnostics")}


def refused(request, paths, code, exit_code, match=None):
    """The merge of ``paths`` is refused with this code and exit code."""
    with pytest.raises(sim_merge.MergeError, match=match) as excinfo:
        sim_slice_merge.merge_slices(str(request), paths)
    assert excinfo.value.code == code
    assert excinfo.value.exit_code == exit_code
