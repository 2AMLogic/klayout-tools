"""Verdicts and seed pairing of ``klt sim-replay`` (issue #11154).

Most cases run over small hand-written reports. The last section drives the
real :func:`klayout_tools.sim.run_sim` with a stubbed ``ngspice`` (no binary
required), so the reader stays tied to the report ``klt sim`` actually writes.
Input validation, selection and tolerances are in
``test_sim_replay_inputs.py``.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from pathlib import Path

import pytest

from helpers.sim_replay_reports import (
    BASE,
    compare,
    error_of,
    report,
    run_cli,
    sample,
    two_samples,
    vout_edit,
    write,
)
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools.sim_replay import SimReplayError, compare_replay

# --------------------------------------------------------------------------- #
# Verdicts
# --------------------------------------------------------------------------- #


def test_identical_reports_pass_and_record_both_hashes(tmp_path, capsys):
    code, out, err = run_cli(
        tmp_path, capsys, two_samples(), two_samples(), "--tolerance", "0"
    )

    assert (code, err) == (0, "")
    payload = json.loads(out)
    assert payload["schema_version"] == 1
    assert payload["status"] == "pass"
    assert payload["sample_count"] == 2
    assert payload["compared_count"] == 4
    assert payload["difference_count"] == 0
    assert payload["not_compared_count"] == 0
    assert payload["differences"] == payload["not_compared"] == []
    assert [m["name"] for m in payload["measurements"]] == ["vout", "iq"]
    for label in ("a", "b"):
        raw = (tmp_path / f"{label}.json").read_bytes()
        source = payload["reports"][label]
        assert source["content_hash"] == "sha256:" + hashlib.sha256(raw).hexdigest()
        assert set(source["path"]) == {"path", "scope"}


def test_a_difference_within_tolerance_passes(tmp_path):
    result = compare(
        tmp_path, two_samples(), two_samples(vout=(1.0, 1.1005)), tolerance=1e-3
    )

    assert result["status"] == "pass"
    assert result["measurements"][0]["max_abs_difference"] == pytest.approx(5e-4)


def test_a_difference_above_tolerance_fails_and_names_the_pair(tmp_path, capsys):
    code, out, _ = run_cli(
        tmp_path,
        capsys,
        two_samples(),
        two_samples(vout=(1.0, 1.35)),
        "--tolerance",
        "0.001",
    )

    assert code == 3
    payload = json.loads(out)
    assert payload["status"] == "fail"
    (difference,) = payload["differences"]
    assert difference == {
        "measurement": "vout",
        "corner_id": f"{BASE}/mc1",
        "sample_index": 1,
        "value_a": 1.1,
        "value_b": 1.35,
        "abs_difference": pytest.approx(0.25),
        "tolerance": 0.001,
    }
    assert [m["status"] for m in payload["measurements"]] == ["fail", "pass"]


def test_zero_tolerance_is_exact_equality(tmp_path):
    nudged = math.nextafter(1.1, 2.0)

    result = compare(tmp_path, two_samples(), two_samples(vout=(1.0, nudged)))

    assert result["status"] == "fail"
    assert result["differences"][0]["value_b"] == nudged


def test_a_per_measurement_tolerance_applies_only_to_that_measurement(tmp_path, capsys):
    a = two_samples()
    b = two_samples(vout=(1.0, 1.2), iq=(2e-6, 4e-6))

    code, out, _ = run_cli(
        tmp_path,
        capsys,
        a,
        b,
        "--tolerance",
        "0",
        "--measurement-tolerance",
        "vout=0.5",
    )

    assert code == 3
    payload = json.loads(out)
    assert {m["name"]: m["tolerance"] for m in payload["measurements"]} == {
        "vout": 0.5,
        "iq": 0.0,
    }
    assert [d["measurement"] for d in payload["differences"]] == ["iq"]


def test_per_measurement_tolerances_alone_are_enough(tmp_path):
    result = compare(
        tmp_path,
        two_samples(),
        two_samples(),
        tolerance=None,
        measurement_tolerances={"vout": 0.0, "iq": 1e-9},
    )

    assert result["status"] == "pass"


def test_a_difference_that_overflows_still_fails(tmp_path):
    a = report(sample(0, {"x": 1e308}))
    b = report(sample(0, {"x": -1e308}))

    result = compare(tmp_path, a, b, tolerance=1e300)

    assert result["status"] == "fail"
    assert result["differences"][0]["abs_difference"] is None
    assert result["measurements"][0]["max_abs_difference"] is None


def test_a_value_that_failed_its_limits_is_still_compared(tmp_path):
    a = two_samples()
    a["corners"][0]["status"] = "fail"
    a["corners"][0]["measurements"][0]["status"] = "fail"

    result = compare(tmp_path, a, two_samples())

    assert result["status"] == "pass"
    assert result["compared_count"] == 4


# --------------------------------------------------------------------------- #
# Pairs that cannot be compared never count toward pass
# --------------------------------------------------------------------------- #


def _corner_status(status):
    def edit(report):
        # The measurements still read `pass` with a value.
        report["corners"][1]["status"] = status

    return edit


@pytest.mark.parametrize("side", ["a", "b"])
@pytest.mark.parametrize(
    ("edit", "reason", "gaps"),
    [
        (_corner_status("error"), "corner status 'error'", 2),
        (_corner_status("inconclusive"), "corner status 'inconclusive'", 2),
        (vout_edit(status="error"), "measurement status 'error'", 1),
        (vout_edit(status="inconclusive"), "measurement status 'inconclusive'", 1),
        (vout_edit(status="not_reached", value=None), "status 'not_reached'", 1),
        (vout_edit(status="absent", value=None), "status 'absent'", 1),
        (vout_edit(value=None), "no finite value", 1),
        (vout_edit(value=float("nan")), "no finite value", 1),
    ],
)
def test_an_uncomparable_sample_is_inconclusive(tmp_path, side, edit, reason, gaps):
    reports = {"a": two_samples(), "b": two_samples()}
    edit(reports[side])

    result = compare(tmp_path, reports["a"], reports["b"])

    assert result["status"] == "inconclusive"
    assert result["not_compared_count"] == gaps
    assert result["compared_count"] == 4 - gaps
    first = result["not_compared"][0]
    assert first["corner_id"] == f"{BASE}/mc1"
    assert first["sample_index"] == 1
    assert reason in first["reason"]
    assert f"report {side.upper()}" in first["reason"]


def test_inconclusive_exits_4(tmp_path, capsys):
    b = two_samples()
    b["corners"][0]["status"] = "error"

    code, out, _ = run_cli(tmp_path, capsys, two_samples(), b, "--tolerance", "0")

    assert code == 4
    assert json.loads(out)["status"] == "inconclusive"


def test_a_difference_outranks_an_uncomparable_sample(tmp_path):
    b = two_samples(vout=(1.5, 1.1))
    b["corners"][1]["status"] = "error"

    result = compare(tmp_path, two_samples(), b)

    assert result["status"] == "fail"
    assert result["not_compared_count"] == 2


def test_a_measurement_one_sample_never_reported_is_inconclusive(tmp_path):
    b = two_samples()
    del b["corners"][0]["measurements"][1]

    result = compare(tmp_path, two_samples(), b)

    assert result["status"] == "inconclusive"
    assert result["not_compared"][0]["reason"] == (
        "not reported by this sample in report B"
    )


def test_a_comparison_that_compared_nothing_is_not_pass(tmp_path):
    empty = report(sample(0, {}), sample(1, {}))

    result = compare(tmp_path, empty, empty)

    assert result["compared_count"] == 0
    assert result["status"] == "inconclusive"


# --------------------------------------------------------------------------- #
# The seed list
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("key", ["seed", "process_seed", "mismatch_seed"])
def test_a_different_seed_names_the_first_mismatch(tmp_path, capsys, key):
    b = two_samples()
    for corner in b["corners"]:
        corner["monte_carlo"][key] += 7

    code, out, err = run_cli(tmp_path, capsys, two_samples(), b, "--tolerance", "0")

    assert (code, out) == (1, "")
    message = json.loads(err)["error"]["message"]
    assert f"sample '{BASE}/mc0' monte_carlo.{key}" in message
    assert "mc1" not in message


@pytest.mark.parametrize("key", ["seed", "process_seed", "mismatch_seed"])
def test_an_incomplete_seed_record_is_an_error(tmp_path, key):
    a = two_samples()
    del a["corners"][1]["monte_carlo"][key]

    message = error_of(tmp_path, a, a)

    assert "incomplete seed list" in message
    assert f"{BASE}/mc1" in message


def test_a_missing_sample_is_an_error_not_a_subset_comparison(tmp_path):
    b = report(sample(0, {"vout": 1.0, "iq": 2e-6}), n=2)

    message = error_of(tmp_path, two_samples(), b)

    assert f"report B: incomplete seed list: sample '{BASE}/mc1'" in message


def test_reports_truncated_the_same_way_are_still_an_error(tmp_path):
    truncated = report(sample(0, {"vout": 1.0}), n=2)

    message = error_of(tmp_path, truncated, truncated)

    assert f"'{BASE}/mc1' is missing" in message


@pytest.mark.parametrize("longer", ["a", "b"])
def test_a_different_draw_count_is_an_error(tmp_path, longer):
    reports = {"a": two_samples(), "b": two_samples()}
    reports[longer] = report(*(sample(i, {"vout": 1.0, "iq": 2e-6}) for i in range(3)))

    message = error_of(tmp_path, reports["a"], reports["b"])

    assert f"sample '{BASE}/mc2' is in report {longer.upper()}" in message


def test_a_corner_only_one_report_ran_is_an_error(tmp_path):
    a = report(sample(0, {"vout": 1.0}), n=1)
    b = report(
        sample(0, {"vout": 1.0}),
        sample(0, {"vout": 1.0}, base="ss/1.800V/27C"),
        n=1,
    )

    message = error_of(tmp_path, a, b)

    assert "'ss/1.800V/27C/mc0' is in report B but not in report A" in message


def test_a_sample_beyond_the_draw_count_is_an_error(tmp_path):
    a = two_samples()
    a["environment"]["monte_carlo"]["n"] = 1

    assert "sample index 1" in error_of(tmp_path, a, a)


def test_a_corner_count_that_disagrees_is_an_error(tmp_path):
    a = two_samples()
    a["corner_count"] = 3

    assert "corner_count is 3" in error_of(tmp_path, a, a)


# --------------------------------------------------------------------------- #
# Against the report `klt sim` writes
# --------------------------------------------------------------------------- #


@pytest.fixture
def seeded_ngspice(monkeypatch):
    """A stub engine whose measurement is a function of the deck's seed."""

    def fake_run(cmd, capture_output, text, timeout, cwd=None):
        deck = Path(cmd[cmd.index("-b") + 1]).read_text(encoding="utf-8")
        seed = int(re.search(r"seed=(\d+)", deck).group(1))
        Path(cmd[cmd.index("-o") + 1]).write_text(
            "  Measurements for Transient Analysis\n\n"
            f"vout                =  {1.0 + (seed % 997) / 1e4:.5e}\n",
            encoding="utf-8",
        )
        return fake_completed("** ngspice-99\n")

    monkeypatch.setattr(sim.subprocess, "run", fake_run)


def _simulate(tmp_path: Path, name: str, seed: int, ngspice_init=None) -> str:
    (tmp_path / "body.spice").write_text("Vdd out 0 DC 1\nR1 out 0 1k\n")
    request = tmp_path / f"{name}.request.json"
    request.write_text(
        json.dumps(
            {
                "netlist": "body.spice",
                "analysis": {"kind": "tran", "args": "1n 1u"},
                "monte_carlo": {"n": 3, "seed": seed, "vary": "both"},
                "options": {"ngspice_init": ngspice_init or []},
                "measurements": [
                    {
                        "name": "vout",
                        "unit": "V",
                        "spice": ".meas tran vout FIND v(out) AT=1u",
                    }
                ],
            }
        )
    )
    report = sim.run_sim(
        str(request), backend="local", artifacts_dir=str(tmp_path / name)
    )
    return write(tmp_path, f"{name}.json", report)


@pytest.mark.usefixtures("real_build_identity_git", "bare_name_ngspice_resolution")
def test_two_runs_of_one_request_replay_exactly(tmp_path, seeded_ngspice):
    result = compare_replay(
        _simulate(tmp_path, "first", 7),
        _simulate(tmp_path, "second", 7),
        tolerance=0.0,
    )

    assert result["status"] == "pass"
    assert result["sample_count"] == result["compared_count"] == 3
    assert result["init_settings"]["status"] == "match"


@pytest.mark.usefixtures("real_build_identity_git", "bare_name_ngspice_resolution")
def test_a_run_under_another_base_seed_does_not_replay(tmp_path, seeded_ngspice):
    first = _simulate(tmp_path, "first", 7)
    second = _simulate(tmp_path, "second", 8)

    with pytest.raises(SimReplayError, match="different seed list"):
        compare_replay(first, second, tolerance=1.0)


@pytest.mark.usefixtures("real_build_identity_git", "bare_name_ngspice_resolution")
def test_a_run_under_another_init_setting_does_not_replay(tmp_path, seeded_ngspice):
    first = _simulate(tmp_path, "first", 7, ["set ngbehavior=hsa"])
    second = _simulate(tmp_path, "second", 7)

    with pytest.raises(SimReplayError, match="different draws") as excinfo:
        compare_replay(first, second, tolerance=0.0)

    assert excinfo.value.code == "init_settings_differ"
