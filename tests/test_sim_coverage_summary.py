"""Summarised checked-work coverage for large corner grids (issue #11820).

A Monte Carlo ``klt sim`` request lists one ``coverage.checked`` identity per
sample x measurement x applied bound, so an n=1000 run of one corner with 30
two-sided measurements emits a 3 MB block. ``options.summarise_coverage``
folds those per-corner rows into one group row per ``(measurement, bound,
outcome)``. These tests pin that the block stops growing with ``n``, that the
fold loses no unit and no skip reason, and that nothing the common rollup
rule or `klt signoff` reads changes between the two forms.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_coverage_block, sim_merge
from klayout_tools.cli import main
from klayout_tools.coverage import coverage_validation_error, work_id
from klayout_tools.sim_errors import SimError

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

_MEASUREMENTS = 30
_LIMITS = {"min": 0.5, "max": 1.5}


def _specs(count: int = _MEASUREMENTS, *, limits: bool = True) -> list[dict]:
    return [
        {"name": f"m{i:02d}", **({"limits": dict(_LIMITS)} if limits else {})}
        for i in range(count)
    ]


def _corners(n: int, count: int = _MEASUREMENTS, sample=None) -> list[dict]:
    """``n`` Monte Carlo samples of one corner. ``sample(k, i)`` returns the
    status of measurement ``i`` in sample ``k`` (``"pass"`` when ``None``)."""

    def status(k: int, i: int) -> str:
        return "pass" if sample is None else sample(k, i)

    return [
        {
            "corner_id": f"tt/1.80V/27C/mc{k}",
            "status": next(
                (
                    s
                    for s in ("error", "inconclusive")
                    if any(status(k, i) == s for i in range(count))
                ),
                "pass",
            ),
            "measurements": [
                {
                    "name": f"m{i:02d}",
                    "value": None if status(k, i) in {"error", "not_reached"} else 1.0,
                    "status": status(k, i),
                    "margin": None,
                }
                for i in range(count)
            ],
            "diagnostics": [],
        }
        for k in range(n)
    ]


def _blocks(corners: list[dict], specs: list[dict] | None = None, **flags):
    """``(unsummarised, summarised)`` coverage for one report, plus the inputs
    the report's status is graded over."""
    specs = _specs() if specs is None else specs
    rollup = sim._rollup_measurements(specs, corners)
    return (
        sim._build_coverage(rollup, corners, **flags),
        sim._build_coverage(rollup, corners, summarise=True, **flags),
        rollup,
    )


def _units(records: list[dict]) -> Counter:
    totals: Counter = Counter()
    for record in records:
        totals[record["reason"]] += record.get("count", 1)
    return totals


def _normalise(block: dict) -> dict:
    """The block with the two integers whose digit count alone tracks ``n``
    blanked, so two sample counts compare byte for byte."""
    return {
        **block,
        "corners_simulated": 0,
        "summary": {**block["summary"], "checked_units": 0},
    }


def _status(corners, rollup, block) -> str:
    return sim.grade_corners(corners, rollup, block)["status"]


# --------------------------------------------------------------------------- #
# The producer
# --------------------------------------------------------------------------- #


def test_summarised_block_does_not_grow_with_the_sample_count():
    (_, small, _), (full, large, _) = _blocks(_corners(100)), _blocks(_corners(1000))
    compact = lambda block: len(json.dumps(block, separators=(",", ":")))  # noqa: E731

    assert len(json.dumps(_normalise(large))) == len(json.dumps(_normalise(small)))
    assert len(large["checked"]) == len(small["checked"]) == 2 * _MEASUREMENTS
    # 3.2 MB unsummarised (the issue's reproduction) against a few kB.
    assert compact(large) < 4096 < compact(full)
    assert large["summary"]["checked_units"] == 1000 * 2 * _MEASUREMENTS


def test_summarised_checked_rows_are_one_group_per_measurement_and_bound():
    (_, block, _) = _blocks(_corners(4))
    assert block["checked"] == sorted(
        work_id("limit_group", f"m{i:02d}", key)
        for i in range(_MEASUREMENTS)
        for key in _LIMITS
    )
    assert block["skipped"] == block["inapplicable"] == []
    assert block["summary"] == {
        "checked_units": 4 * 2 * _MEASUREMENTS,
        "skipped_units": 0,
        "inapplicable_units": 0,
    }


def test_summary_totals_and_skip_reasons_equal_the_unsummarised_report():
    # Sample 7k errors m00, 11k is implausible on m01, 13k did not reach m02.
    def sample(k: int, i: int) -> str:
        if k % 7 == 0 and i == 0:
            return "error"
        if k % 11 == 0 and i == 1:
            return "inconclusive"
        if k % 13 == 0 and i == 2:
            return "not_reached"
        return "pass"

    full, block, _ = _blocks(_corners(1000, sample=sample))

    assert block["summary"] == {
        "checked_units": len(full["checked"]),
        "skipped_units": len(full["skipped"]),
        "inapplicable_units": len(full["inapplicable"]),
    }
    assert block["summary"]["skipped_units"] == 622
    assert (
        _units(block["skipped"])
        == _units(full["skipped"])
        == Counter(
            {
                "unavailable_measurement": 286,
                "implausible_solution": 182,
                "not_reached": 154,
            }
        )
    )
    # One counted record per (bound, reason); the reason ends the identity.
    assert block["skipped"] == sorted(
        (
            {
                "id": work_id("limit_group", name, key, reason),
                "reason": reason,
                "count": count // 2,
            }
            for name, reason, count in (
                ("m00", "unavailable_measurement", 286),
                ("m01", "implausible_solution", 182),
                ("m02", "not_reached", 154),
            )
            for key in _LIMITS
        ),
        key=lambda r: r["id"],
    )
    # The 461 samples that did check m00's bounds still count as checked.
    assert work_id("limit_group", "m00", "max") in block["checked"]
    assert coverage_validation_error(block) is None


@pytest.mark.parametrize(
    "sample, status, nothing_checked",
    [
        (None, "pass", False),
        (lambda k, i: "error", "error", True),
        (
            lambda k, i: "not_reached" if k % 3 == 0 and i == 0 else "pass",
            "pass_partial",
            False,
        ),
    ],
    ids=["all-checked", "all-errored", "partly-skipped"],
)
def test_summary_keeps_status_exit_and_nothing_checked(sample, status, nothing_checked):
    corners = _corners(60, sample=sample)
    full, block, rollup = _blocks(corners)

    assert _status(corners, rollup, full) == _status(corners, rollup, block) == status
    assert block["nothing_checked"] is full["nothing_checked"] is nothing_checked
    assert block["nothing_checked_reasons"] == full["nothing_checked_reasons"]
    for key in (
        "known",
        "unknown",
        "corners_simulated",
        "measurements_declared",
        "measurements_with_limits",
        "unrecognized_limit_keys",
    ):
        assert block[key] == full[key], key
    # `error` is exit 4 either way: the samples that were not checked stay
    # visible as counted skips rather than vanishing into a group.
    assert _units(block["skipped"]) == _units(full["skipped"])


def test_summarised_characterisation_folds_observations_and_inapplicable_limits():
    corners = _corners(300)
    for corner in corners:
        for measurement in corner["measurements"]:
            measurement["status"] = "pass"
    full, block, _ = _blocks(corners, _specs(limits=False))

    assert coverage_validation_error(block) is None
    assert (
        block["summary"]
        == {"checked_units": 9000, "skipped_units": 0, "inapplicable_units": 9000}
        == {
            "checked_units": len(full["checked"]),
            "skipped_units": len(full["skipped"]),
            "inapplicable_units": len(full["inapplicable"]),
        }
    )
    assert block["checked"] == [
        work_id("measurement_group", f"m{i:02d}") + "/observation"
        for i in range(_MEASUREMENTS)
    ]
    assert [(r["id"], r["count"]) for r in block["inapplicable"]][:1] == [
        (
            work_id("measurement_group", "m00", "characterization_without_limits")
            + "/limits",
            300,
        )
    ]


def test_grid_wide_rows_pass_through_the_summary_unchanged():
    # The empty-matrix skip is grid-wide: no count is added, nothing is folded.
    (full, block, _) = _blocks([], [{"name": "v", "limits": {"max": 1}}])
    assert (
        block["skipped"]
        == full["skipped"]
        == [{"id": "simulation:corner_matrix", "reason": "empty_corner_matrix"}]
    )
    assert block["nothing_checked"] is True
    assert block["summary"] == {
        "checked_units": 0,
        "skipped_units": 1,
        "inapplicable_units": 0,
    }

    # A capture-only run's per-corner captures fold into one group.
    corners = [
        {"corner_id": f"c{k}", "status": "pass", "measurements": [], "diagnostics": []}
        for k in range(5)
    ]
    (full, block, _) = _blocks(corners, [], capture_only=True)
    assert block["checked"] == ["corner_group:[]/waveform_capture"]
    assert block["capture_only"] is True
    assert block["summary"]["checked_units"] == len(full["checked"]) == 5
    assert coverage_validation_error(block) is None


def test_without_the_option_the_block_is_unchanged():
    corners = _corners(3)
    rollup = sim._rollup_measurements(_specs(), corners)
    default = sim._build_coverage(rollup, corners)
    explicit = sim._build_coverage(rollup, corners, summarise=False)

    assert default == explicit
    assert "summary" not in default
    assert default["checked"] == sorted(
        work_id("limit", k, f"tt/1.80V/27C/mc{k}", f"m{i:02d}", key)
        for k in range(3)
        for i in range(_MEASUREMENTS)
        for key in _LIMITS
    )


# --------------------------------------------------------------------------- #
# The request option, end to end
# --------------------------------------------------------------------------- #


def _mc_request(tmp_path: Path, n: int, **options) -> Path:
    (tmp_path / "body.spice").write_text(
        ".param vdd=1.0\nVdd vdd 0 DC {vdd}\nR1 vdd out 1k\nC1 out 0 1n\n"
    )
    path = tmp_path / "request.json"
    path.write_text(
        json.dumps(
            {
                "netlist": "body.spice",
                "analysis": {"kind": "op", "args": ""},
                "monte_carlo": {"n": n, "seed": 7, "vary": "mismatch"},
                "measurements": [
                    {
                        "name": "vout_op",
                        "expr": "v(out)",
                        "unit": "V",
                        "limits": {"max": 2.0},
                    }
                ],
                "options": options,
            }
        )
    )
    return path


def _stub_op(monkeypatch) -> None:
    real_run = sim.subprocess.run

    def fake_run(cmd, capture_output, text, timeout, cwd=None, env=None):
        if "--version" in cmd:
            return fake_completed("ngspice-99 : stub banner\n")
        if "-o" not in cmd:  # provenance probes and the like run for real
            return real_run(
                cmd,
                cwd=cwd,
                env=env,
                capture_output=capture_output,
                text=text,
                timeout=timeout,
            )
        with open(cmd[cmd.index("-o") + 1], "w", encoding="utf-8") as handle:
            handle.write("No. of Data Rows : 1\nvout_op = 1.000000e+00\n")
        return fake_completed("** ngspice-99\n")

    monkeypatch.setattr(sim.subprocess, "run", fake_run)


@pytest.mark.parametrize("summarise", [False, True])
def test_run_sim_option_selects_the_block_form(tmp_path, monkeypatch, summarise):
    _stub_op(monkeypatch)
    report = sim.run_sim(str(_mc_request(tmp_path, 5, summarise_coverage=summarise)))
    block = report["coverage"]

    assert report["status"] == "pass"
    assert ("summary" in block) is summarise
    if summarise:
        assert block["checked"] == ['limit_group:["vout_op","max"]']
        assert block["summary"]["checked_units"] == 5
    else:
        assert block["checked"] == sorted(
            work_id("limit", k, c["corner_id"], "vout_op", "max")
            for k, c in enumerate(report["corners"])
        )
    # The option is not echoed anywhere else: `coverage.summary` is the record.
    assert "summarise_coverage" not in json.dumps(report["environment"])


def test_option_is_a_boolean_and_absent_means_off(tmp_path, monkeypatch, capsys):
    _stub_op(monkeypatch)
    request = _mc_request(tmp_path, 2, summarise_coverage="yes")
    with pytest.raises(SimError, match="options.summarise_coverage must be a boolean"):
        sim.run_sim(str(request))
    assert main(["sim", str(request), "--format", "json"]) == 1
    assert "summarise_coverage" in capsys.readouterr().err

    off = sim.run_sim(str(_mc_request(tmp_path, 2, summarise_coverage=False)))
    assert "summary" not in off["coverage"]
    assert sim_coverage_block.summarise_coverage_requested({}) is False


# --------------------------------------------------------------------------- #
# `klt sim-merge` accepts the form
# --------------------------------------------------------------------------- #


def _shard(tmp_path: Path, name: str, processes: list[str], summarise: bool) -> dict:
    specs = [{"name": "vout", "limits": {"min": 0.95, "max": 1.2}}]
    values = {"tt": (1.0, "pass"), "ss": (0.9, "fail")}
    corners = [
        {
            "corner_id": f"{p}/{t}C",
            "status": values[p][1],
            "measurements": [
                {
                    "name": "vout",
                    "value": values[p][0],
                    "status": values[p][1],
                    "margin": None,
                }
            ],
            "diagnostics": [],
        }
        for p in processes
        for t in (-40, 125)
    ]
    rollup = sim._rollup_measurements(specs, corners)
    return {
        "schema_version": 1,
        "netlist": "body.spice",
        "environment": {},
        "corners": corners,
        "measurements": rollup,
        "coverage": sim._build_coverage(rollup, corners, summarise=summarise),
    }


def _merge(tmp_path: Path, shards: dict[str, dict]) -> dict:
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "shards": [
                    {"id": k, "corners": [c["corner_id"] for c in r["corners"]]}
                    for k, r in shards.items()
                ],
            }
        )
    )
    paths = []
    for k, r in shards.items():
        (tmp_path / f"{k}.report").write_text(json.dumps(r))
        paths.append(str(tmp_path / f"{k}.report"))
    return sim_merge.merge_reports(str(manifest), paths)


def test_merge_keeps_the_summarised_form_when_every_shard_has_it(tmp_path):
    merged = _merge(
        tmp_path,
        {
            "tt": _shard(tmp_path, "tt", ["tt"], True),
            "ss": _shard(tmp_path, "ss", ["ss"], True),
        },
    )
    assert "summary" in merged["coverage"]
    assert merged["coverage"]["checked"] == sorted(
        work_id("limit_group", "vout", key) for key in ("min", "max")
    )
    assert merged["coverage"]["summary"]["checked_units"] == 8
    assert merged["status"] == "fail"


def test_merge_of_a_mixed_set_falls_back_to_per_corner_rows(tmp_path):
    merged = _merge(
        tmp_path,
        {
            "tt": _shard(tmp_path, "tt", ["tt"], True),
            "ss": _shard(tmp_path, "ss", ["ss"], False),
        },
    )
    assert "summary" not in merged["coverage"]
    assert len(merged["coverage"]["checked"]) == 8
    assert merged["coverage"]["checked"] == sorted(
        work_id("limit", k, c["corner_id"], "vout", key)
        for k, c in enumerate(merged["corners"])
        for key in ("min", "max")
    )


def test_fold_leaves_a_grid_wide_identity_alone():
    assert (
        sim_coverage_block._group_id("simulation:corner_matrix", "x")
        == "simulation:corner_matrix"
    )
    assert sim_coverage_block._group_id(
        work_id("grid_limit", "sigma", "max"), "x"
    ) == work_id("grid_limit", "sigma", "max")
    # A name or corner id containing the separators survives the round trip.
    assert sim_coverage_block._group_id(
        work_id("limit", 3, "a/b]/c", "v[1]:x", "max")
    ) == work_id("limit_group", "v[1]:x", "max")
