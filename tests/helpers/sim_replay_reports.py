"""Small hand-written ``klt sim`` Monte Carlo reports for ``klt sim-replay``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.sim_replay import SimReplayError, compare_replay

BASE = "tt/1.800V/27C"


def measurement(name: str, value, status: str = "pass") -> dict:
    return {"name": name, "value": value, "unit": "V", "status": status}


def sample(index: int, values: dict, *, base: str = BASE) -> dict:
    return {
        "corner_id": f"{base}/mc{index}",
        "status": "pass",
        "monte_carlo": {
            "sample_index": index,
            "seed": 100 + index,
            "process_seed": 200 + index,
            "mismatch_seed": 300 + index,
        },
        "measurements": [measurement(name, v) for name, v in values.items()],
    }


def report(*samples: dict, n: int | None = None, names=None) -> dict:
    if names is None:
        names = list(
            dict.fromkeys(m["name"] for s in samples for m in s["measurements"])
        )
    return {
        "schema_version": 4,
        "corner_count": len(samples),
        "environment": {"monte_carlo": {"n": n or len(samples), "seed": 1}},
        "measurements": [{"name": name} for name in names],
        "corners": list(samples),
    }


def two_samples(vout=(1.0, 1.1), iq=(2e-6, 3e-6)) -> dict:
    return report(*(sample(i, {"vout": vout[i], "iq": iq[i]}) for i in range(2)))


#: ``with_init(report, ABSENT)`` leaves the report without the init block.
ABSENT = object()


def with_init(report: dict, block) -> dict:
    """``report`` with ``environment.ngspice_init`` set to ``block``."""
    if block is ABSENT:
        report["environment"].pop("ngspice_init", None)
    else:
        report["environment"]["ngspice_init"] = block
    return report


def write(tmp_path: Path, name: str, payload) -> str:
    path = tmp_path / name
    path.write_text(json.dumps(payload))
    return str(path)


def compare(tmp_path: Path, a: dict, b: dict, **kwargs) -> dict:
    kwargs.setdefault("tolerance", 0.0)
    return compare_replay(
        write(tmp_path, "a.json", a), write(tmp_path, "b.json", b), **kwargs
    )


def cli(capsys, *argv: str) -> tuple[int, str, str]:
    code = main(["sim-replay", *argv])
    out = capsys.readouterr()
    return code, out.out, out.err


def run_cli(tmp_path: Path, capsys, a: dict, b: dict, *flags: str):
    return cli(
        capsys,
        write(tmp_path, "a.json", a),
        write(tmp_path, "b.json", b),
        "--format",
        "json",
        *flags,
    )


def error_of(tmp_path: Path, a: dict, b: dict, **kwargs) -> str:
    with pytest.raises(SimReplayError) as excinfo:
        compare(tmp_path, a, b, **kwargs)
    return str(excinfo.value)


def vout_edit(**changes):
    """An edit that changes sample 1's first measurement."""

    def edit(doc):
        doc["corners"][1]["measurements"][0].update(changes)

    return edit
