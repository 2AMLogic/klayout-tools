"""Kept-artifact behaviour of the ``extract_indexed`` measurement forms other
than ``crossings`` (issue #8425): the ``<prefix>_<k>.raw`` a reduced value is
read from is intermediate data, so it is removed once the reduction succeeds
-- whatever ``options.keep_artifacts`` is -- and kept only when the extraction
failed, as the evidence behind that measurement's diagnostic.

Runs against a stubbed ``ngspice`` that writes every form's rawfile, so no
real simulator is needed.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import _paths as paths_module
from klayout_tools import sim, sim_measurement_kind

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: One valid declaration per form, every selector on the deck's single node.
_DECLS: dict[str, dict] = {
    "energy": {"source": "vdd", "voltage": "v(a)"},
    "stress": {"a": "a"},
    "cycle_mean": {
        "signal": "v(a)",
        "align": "v(a)",
        "level": 0.5,
        "edge": "rise",
        "cycles": 2,
    },
    "settled": {
        "clock": "v(a)",
        "level": 0.5,
        "cycles": 2,
        "mean": {"signal": "v(a)", "tol_pct": 1.0},
        "peak": {"signal": "v(a)", "tol_pct": 5.0},
    },
    "eye": {"signal": "v(a)", "ui": "10n", "uis": 4, "from": "20n"},
    "transition": {
        "signal": "v(a)",
        "edge": "rise",
        "from": "8n",
        "to": "12n",
        "start_level": {"from": "2n", "to": "8n"},
        "end_level": {"from": "12n", "to": "18n"},
    },
    "step_resolution": {"signal": "v(a)", "level": 0.5, "window": "2n"},
}
FORMS = list(_DECLS)

#: A 0/1 V square wave, 10 ns per half period, sampled every 1 ns over 200 ns.
_SCALE = [k * 1e-9 for k in range(201)]
_WAVE = [float((k // 10) % 2) for k in range(201)]


def _rawfile(rows: int = 201) -> str:
    """Time plus three copies of the square wave -- enough leading columns
    for every form (``settled`` reads the most: clock, mean, peak)."""
    lines = [
        "Title: stub",
        "Plotname: Transient Analysis",
        "Flags: real",
        "No. Variables: 4",
        f"No. Points: {rows}",
        "Variables:",
        "\t0\ttime\ttime",
        "\t1\tv(c1)\tvoltage",
        "\t2\tv(c2)\tvoltage",
        "\t3\tv(c3)\tvoltage",
        "Values:",
    ]
    for index in range(rows):
        lines.append(f" {index}\t{_SCALE[index]!r}")
        lines += [f"\t{_WAVE[index]!r}"] * 3
    return "\n".join(lines) + "\n"


_MALFORMED = "not a rawfile at all\n"
_NO_SAMPLES = _rawfile(0)


def _stub_ngspice(monkeypatch, raws: dict[str, str]) -> None:
    """Stub ``ngspice -b``: write a log and each ``{filename: text}`` sidecar
    into the corner's working directory, as the generated ``.control`` would."""
    real_which = shutil.which
    monkeypatch.setattr(
        paths_module.shutil,
        "which",
        lambda cmd, *a, **k: cmd if cmd == "ngspice" else real_which(cmd, *a, **k),
    )

    def fake_run(cmd, capture_output, text, timeout, cwd=None):
        with open(cmd[cmd.index("-o") + 1], "w", encoding="utf-8") as handle:
            handle.write("No. of Data Rows : 201\n")
        for filename, text_ in raws.items():
            with open(os.path.join(cwd, filename), "w", encoding="utf-8") as h:
                h.write(text_)
        return fake_completed("** ngspice-99\n")

    monkeypatch.setattr(sim.subprocess, "run", fake_run)


def _run(
    tmp_path: Path, measurements: list[dict], *, keep: bool, label: str = ""
) -> dict:
    run_dir = tmp_path / (("kept" if keep else "discarded") + label)
    run_dir.mkdir()
    (run_dir / "body.spice").write_text(
        "Vdd a 0 PULSE(0 1 0 1p 1p 10n 20n)\nR1 a 0 1k\n"
    )
    request = {
        "netlist": "body.spice",
        "analysis": {"kind": "tran", "args": "1n 200n"},
        "measurements": measurements,
        "options": {"keep_artifacts": keep},
    }
    (run_dir / "request.json").write_text(json.dumps(request))
    return sim.run_sim(str(run_dir / "request.json"))


def _corner_dir(report: dict) -> Path:
    (corner,) = report["corners"]
    return Path(corner["artifacts"]["log"]).parent


def _comparable(report: dict) -> list:
    """Each corner's measurement values/status/diagnostics, path-free."""
    return [
        (corner["status"], corner["measurements"], corner.get("diagnostics"))
        for corner in report["corners"]
    ]


def test_every_successful_sidecar_is_removed_and_the_report_is_unchanged(
    tmp_path, monkeypatch
):
    measurements = [{"name": f"m_{form}", form: _DECLS[form]} for form in FORMS]
    _stub_ngspice(monkeypatch, {f"{form}_0.raw": _rawfile() for form in FORMS})

    kept = _run(tmp_path, measurements, keep=True)
    discarded = _run(tmp_path, measurements, keep=False)

    for measurement in kept["corners"][0]["measurements"]:
        assert measurement["status"] != "error", measurement
    corner_dir = _corner_dir(kept)
    assert corner_dir.is_dir()  # the kept corner itself survives
    assert sorted(p.name for p in corner_dir.glob("*.raw")) == []
    assert _comparable(kept) == _comparable(discarded)
    assert kept["status"] == discarded["status"]


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("bad", [None, _MALFORMED, _NO_SAMPLES])
def test_a_failed_extraction_keeps_its_sidecar(tmp_path, monkeypatch, form, bad):
    raws = {} if bad is None else {f"{form}_0.raw": bad}
    _stub_ngspice(monkeypatch, raws)

    kept = _run(tmp_path, [{"name": "m", form: _DECLS[form]}], keep=True)

    (measurement,) = kept["corners"][0]["measurements"]
    assert measurement["status"] == "error"
    present = (_corner_dir(kept) / f"{form}_0.raw").is_file()
    assert present is (bad is not None)


@pytest.mark.parametrize("form", FORMS)
def test_only_the_passing_entry_of_two_loses_its_sidecar(tmp_path, monkeypatch, form):
    _stub_ngspice(
        monkeypatch, {f"{form}_0.raw": _rawfile(), f"{form}_1.raw": _MALFORMED}
    )

    kept = _run(
        tmp_path,
        [{"name": "ok", form: _DECLS[form]}, {"name": "bad", form: _DECLS[form]}],
        keep=True,
    )

    ok, bad = kept["corners"][0]["measurements"]
    assert ok["status"] != "error" and bad["status"] == "error"
    corner_dir = _corner_dir(kept)
    assert not (corner_dir / f"{form}_0.raw").exists()
    assert (corner_dir / f"{form}_1.raw").is_file()


def test_a_refused_unlink_never_changes_the_measurement(tmp_path, monkeypatch):
    measurements = [{"name": f"m_{form}", form: _DECLS[form]} for form in FORMS]
    _stub_ngspice(monkeypatch, {f"{form}_0.raw": _rawfile() for form in FORMS})
    baseline = _run(tmp_path, measurements, keep=True)

    def refuse(path):
        raise PermissionError(13, "read-only corner directory", path)

    monkeypatch.setattr(sim_measurement_kind.os, "remove", refuse)
    refused = _run(tmp_path, measurements, keep=True, label="-refused")

    assert _comparable(refused) == _comparable(baseline)
    assert {p.name for p in _corner_dir(refused).glob("*.raw")} == {
        f"{form}_0.raw" for form in FORMS
    }


def test_discard_on_success_ignores_a_vanished_file(tmp_path):
    class Outcome:
        error = None

    wrapped = sim_measurement_kind.discard_on_success(lambda spec, path: Outcome())
    assert wrapped({}, str(tmp_path / "never_written.raw")).error is None
