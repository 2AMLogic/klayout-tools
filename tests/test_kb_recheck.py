"""Test opt-in SPICE rechecks of the circuit-design knowledge base."""

import json
import os
import subprocess
import sys
from pathlib import Path

from klayout_tools import kb, kb_recheck
from klayout_tools.cli import main
from klayout_tools.sim_errors import SimError
from test_kb_cmd import _make_kb, _valid_entry


def test_default_validation_keeps_sim_unloaded(tmp_path):
    root = _make_kb(tmp_path, {"entry-a": _valid_entry("entry-a")})
    src = Path(__file__).resolve().parents[1] / "src"
    subprocess.run(
        [
            sys.executable,
            "-c",
            "from pathlib import Path\n"
            "import sys\n"
            "from klayout_tools import kb\n"
            "assert 'klayout_tools.sim' not in sys.modules\n"
            "assert 'klayout_tools.kb_recheck' not in sys.modules\n"
            "assert kb.validate_entries(root=Path(sys.argv[1]))['valid']\n"
            "assert 'klayout_tools.sim' not in sys.modules\n"
            "assert 'klayout_tools.kb_recheck' not in sys.modules\n",
            str(root),
        ],
        env={**os.environ, "PYTHONPATH": str(src)},
        check=True,
    )


def _fake_sim_report(measurements: dict[str, float]) -> dict:
    """Minimal stand-in for a `run_sim` report -- just the fields
    `_sim_candidate_values` reads: one corner carrying each measurement's
    raw value, plus the same value as that measurement's rolled-up
    `worst_case` (a single-corner sweep's rollup equals its own corner)."""
    return {
        "corners": [
            {
                "corner_id": "tt/1.8V/27C",
                "measurements": [
                    {"name": name, "value": value}
                    for name, value in measurements.items()
                ],
            }
        ],
        "measurements": [
            {"name": name, "worst_case": {"value": value}}
            for name, value in measurements.items()
        ],
    }


def _entry_with_one_figure(
    testbench: str, *, name: str = "av_db", value: float = 55.0
) -> dict:
    return _valid_entry(
        "entry-a",
        measured={
            "pdk": "sky130",
            "corner": "tt, 1.8V, 27C",
            "figures": [
                {"name": name, "value": value, "unit": "dB", "testbench": testbench}
            ],
        },
    )


def _write_testbench(tmp_path: Path) -> str:
    rel_path = "examples/entry-a/request.json"
    path = tmp_path / rel_path
    path.parent.mkdir(parents=True)
    path.write_text("{}")
    return rel_path


def test_recheck_measured_off_by_default_never_runs_sim(tmp_path, monkeypatch):
    rel_path = _write_testbench(tmp_path)
    root = _make_kb(tmp_path, {"entry-a": _entry_with_one_figure(rel_path)})

    def _boom(*_args, **_kwargs):
        raise AssertionError("run_sim must not run without --recheck-measured")

    monkeypatch.setattr(kb_recheck, "run_sim", _boom)

    report = kb.validate_entries(root=root)

    assert report["valid"] is True


def test_recheck_measured_passes_when_value_matches_fresh_sim(tmp_path, monkeypatch):
    rel_path = _write_testbench(tmp_path)
    root = _make_kb(tmp_path, {"entry-a": _entry_with_one_figure(rel_path, value=55.0)})
    monkeypatch.setattr(
        kb_recheck, "run_sim", lambda *a, **k: _fake_sim_report({"av_db": 55.0})
    )

    report = kb.validate_entries(root=root, recheck_measured=True)

    assert report["valid"] is True


def test_recheck_measured_tolerates_small_relative_difference(tmp_path, monkeypatch):
    rel_path = _write_testbench(tmp_path)
    root = _make_kb(tmp_path, {"entry-a": _entry_with_one_figure(rel_path, value=55.0)})
    # 0.5% off -- within the 1% default tolerance.
    monkeypatch.setattr(
        kb_recheck, "run_sim", lambda *a, **k: _fake_sim_report({"av_db": 55.25})
    )

    report = kb.validate_entries(root=root, recheck_measured=True)

    assert report["valid"] is True


def test_recheck_measured_fails_when_value_drifted(tmp_path, monkeypatch):
    rel_path = _write_testbench(tmp_path)
    root = _make_kb(tmp_path, {"entry-a": _entry_with_one_figure(rel_path, value=55.0)})
    monkeypatch.setattr(
        kb_recheck, "run_sim", lambda *a, **k: _fake_sim_report({"av_db": 40.0})
    )

    report = kb.validate_entries(root=root, recheck_measured=True)

    assert report["valid"] is False
    (result,) = report["entries"]
    assert any(
        "measured/figures/0/av_db" in error and "drifted" in error
        for error in result["errors"]
    ), result["errors"]


def test_recheck_measured_reports_corner_diagnostics_when_run_yields_no_values(
    tmp_path, monkeypatch
):
    """`run_sim` does not raise for a corner that times out or whose `.meas`
    statements produce nothing -- it returns `status: "error"` with the
    reason in `corners[].diagnostics`. The recheck error must quote that
    reason, or a nightly failure reads as "no values" and the operator has to
    re-run the testbench by hand to learn the request's own
    `options.timeout_s` was too small (exactly what
    `examples/kb/pfd-charge-pump-tri-state/request.json` did)."""
    rel_path = _write_testbench(tmp_path)
    root = _make_kb(tmp_path, {"entry-a": _entry_with_one_figure(rel_path)})
    errored_report = {
        "status": "error",
        "corners": [
            {
                "corner_id": "tt/1.8V/27C",
                "measurements": [{"name": "av_db", "value": None}],
                "diagnostics": [
                    {
                        "severity": "error",
                        "code": "timeout",
                        "message": "ngspice did not complete within 60s, killed",
                    },
                    {
                        "severity": "error",
                        "code": "measurement",
                        "message": "measurement 'av_db' produced no value",
                    },
                ],
            }
        ],
        "measurements": [{"name": "av_db", "worst_case": {"value": None}}],
    }
    monkeypatch.setattr(kb_recheck, "run_sim", lambda *a, **k: errored_report)

    report = kb.validate_entries(root=root, recheck_measured=True)

    assert report["valid"] is False
    (result,) = report["entries"]
    (error,) = [e for e in result["errors"] if "produced no measurement" in e]
    assert "timeout: ngspice did not complete within 60s" in error, error


def test_sim_error_diagnostics_dedupes_and_caps_the_message_list():
    report = {
        "corners": [
            {
                "diagnostics": [
                    {
                        "severity": "warning",
                        "code": "convergence",
                        "message": "retried",
                    },
                    {"severity": "error", "code": "measurement", "message": "a"},
                    {"severity": "error", "code": "measurement", "message": "a"},
                    {"severity": "error", "code": "measurement", "message": "b"},
                    {"severity": "error", "code": "measurement", "message": "c"},
                    {"severity": "error", "code": "measurement", "message": "d"},
                ]
            }
        ]
    }

    summary = kb_recheck._sim_error_diagnostics(report)

    # Warnings excluded, the duplicate 'a' collapsed, the 4th of 4 rolled up.
    assert summary == ("measurement: a; measurement: b; measurement: c (+1 more)")


def test_recheck_measured_no_values_without_diagnostics_omits_detail(
    tmp_path, monkeypatch
):
    rel_path = _write_testbench(tmp_path)
    root = _make_kb(tmp_path, {"entry-a": _entry_with_one_figure(rel_path)})
    monkeypatch.setattr(kb_recheck, "run_sim", lambda *a, **k: _fake_sim_report({}))

    report = kb.validate_entries(root=root, recheck_measured=True)

    assert report["valid"] is False
    (result,) = report["entries"]
    (error,) = [e for e in result["errors"] if "produced no measurement" in e]
    assert error.endswith("to recheck this figure against"), error


def test_recheck_measured_matches_via_reciprocal_duality(tmp_path, monkeypatch):
    """A `freq_hz` figure recorded alongside a `period_s` one (see
    `kb/entries/rc-relaxation-oscillator.json`) is the *reciprocal* of a raw
    measurement, not a distinct one -- `_sim_candidate_values` must still
    recheck it without drift."""
    rel_path = _write_testbench(tmp_path)
    root = _make_kb(
        tmp_path,
        {"entry-a": _entry_with_one_figure(rel_path, name="freq_hz", value=2.0)},
    )
    monkeypatch.setattr(
        kb_recheck, "run_sim", lambda *a, **k: _fake_sim_report({"period": 0.5})
    )

    report = kb.validate_entries(root=root, recheck_measured=True)

    assert report["valid"] is True


def test_recheck_measured_reports_sim_failure(tmp_path, monkeypatch):
    rel_path = _write_testbench(tmp_path)
    root = _make_kb(tmp_path, {"entry-a": _entry_with_one_figure(rel_path)})

    def _raise(*_args, **_kwargs):
        raise SimError("ngspice exited nonzero")

    monkeypatch.setattr(kb_recheck, "run_sim", _raise)

    report = kb.validate_entries(root=root, recheck_measured=True)

    assert report["valid"] is False
    (result,) = report["entries"]
    assert any(
        "failed to reproduce this testbench" in error for error in result["errors"]
    ), result["errors"]


def test_recheck_measured_skips_when_testbench_path_already_missing(
    tmp_path, monkeypatch
):
    """A missing/absolute/escaping testbench path is already reported by the
    plain path-existence check -- `--recheck-measured` must not also try
    (and fail) to run it."""
    root = _make_kb(
        tmp_path,
        {"entry-a": _entry_with_one_figure("examples/entry-a/does-not-exist.json")},
    )

    def _boom(*_args, **_kwargs):
        raise AssertionError("run_sim must not run for a missing testbench path")

    monkeypatch.setattr(kb_recheck, "run_sim", _boom)

    report = kb.validate_entries(root=root, recheck_measured=True)

    assert report["valid"] is False
    (result,) = report["entries"]
    assert any("does not exist" in error for error in result["errors"])


def test_recheck_measured_caches_one_sim_run_per_testbench(tmp_path, monkeypatch):
    rel_path = _write_testbench(tmp_path)
    entry = _valid_entry(
        "entry-a",
        measured={
            "pdk": "sky130",
            "corner": "tt, 1.8V, 27C",
            "figures": [
                {
                    "name": "period_s",
                    "value": 0.5,
                    "unit": "s",
                    "testbench": rel_path,
                },
                {
                    "name": "freq_hz",
                    "value": 2.0,
                    "unit": "Hz",
                    "testbench": rel_path,
                },
            ],
        },
    )
    root = _make_kb(tmp_path, {"entry-a": entry})

    calls = []

    def _fake_run_sim(*args, **kwargs):
        calls.append((args, kwargs))
        return _fake_sim_report({"period": 0.5})

    monkeypatch.setattr(kb_recheck, "run_sim", _fake_run_sim)

    report = kb.validate_entries(root=root, recheck_measured=True)

    assert report["valid"] is True
    assert len(calls) == 1


def test_recheck_measured_caches_sim_error_across_entries(tmp_path, monkeypatch):
    rel_path = _write_testbench(tmp_path)
    first = _entry_with_one_figure(rel_path)
    second = {**first, "id": "entry-b"}
    root = _make_kb(tmp_path, {"entry-a": first, "entry-b": second})
    calls = []

    def failed_run(path):
        calls.append(path)
        raise SimError("testbench failed")

    monkeypatch.setattr(kb_recheck, "run_sim", failed_run)
    report = kb.validate_entries(root=root, recheck_measured=True)

    assert calls == [str(tmp_path / rel_path)]
    expected = (
        f"measured/figures/0/av_db: klt sim {rel_path} failed to reproduce "
        "this testbench: testbench failed"
    )
    assert [entry["errors"] for entry in report["entries"]] == [[expected], [expected]]


def test_cli_validate_recheck_measured_flag_reruns_testbench(
    tmp_path, monkeypatch, capsys
):
    rel_path = _write_testbench(tmp_path)
    root = _make_kb(tmp_path, {"entry-a": _entry_with_one_figure(rel_path)})
    monkeypatch.setattr(kb, "DEFAULT_KB_ROOT", root)
    monkeypatch.setattr(
        kb_recheck, "run_sim", lambda *a, **k: _fake_sim_report({"av_db": 10.0})
    )

    exit_code = main(["kb", "validate", "--recheck-measured", "--format", "json"])

    assert exit_code != 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["valid"] is False
    (result,) = payload["entries"]
    assert any("drifted" in error for error in result["errors"])


def test_cli_validate_without_recheck_measured_flag_never_runs_sim(
    tmp_path, monkeypatch, capsys
):
    rel_path = _write_testbench(tmp_path)
    root = _make_kb(tmp_path, {"entry-a": _entry_with_one_figure(rel_path)})
    monkeypatch.setattr(kb, "DEFAULT_KB_ROOT", root)

    def _boom(*_args, **_kwargs):
        raise AssertionError("run_sim must not run without --recheck-measured")

    monkeypatch.setattr(kb_recheck, "run_sim", _boom)

    exit_code = main(["kb", "validate", "--format", "json"])

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["valid"] is True
