"""Tests for recombining the unit slices of one ``klt sim`` request (issue
#12425): ``klt sim-merge --slices`` and :mod:`klayout_tools.sim_slice_merge`.

The slices are real :func:`klayout_tools.sim.run_sim` reports produced with
the stubbed ``ngspice`` of ``tests/helpers/sim_slices.py``; the merge itself
must never reach an engine. ``tests/test_sim_slice.py`` covers the run side.
"""

from __future__ import annotations

import copy
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from helpers.sim_slices import (
    SHARDS,
    UNITS,
    ids,
    install_engine,
    run,
    save,
    stable,
    write_request,
)
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_merge, sim_slice_merge
from klayout_tools.cli import main
from klayout_tools.sim_slice import UnitSlice

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)


@pytest.fixture
def engine(monkeypatch):
    return install_engine(monkeypatch)


@pytest.fixture
def slices(tmp_path, engine):
    """The request and its three saved shard reports, in unit order."""
    request = write_request(tmp_path)
    paths = [
        save(tmp_path, f"slice{index}.json", run(request, f"slice{index}", shard))
        for index, shard in enumerate(SHARDS)
    ]
    return request, paths


def test_reverse_order_merge_reproduces_the_full_report(tmp_path, engine, slices):
    request, paths = slices
    full = run(request, "full")
    engine.forbidden = True  # the merge runs no simulation

    merged = sim_slice_merge.merge_slices(str(request), paths[::-1])

    assert full["status"] == "fail"  # the missed sample is in the last slice
    assert full["measurements"][0]["monte_carlo"]["by_corner"][1]["n"] == 5
    for key in (
        "schema_version",
        "netlist",
        "status",
        "corner_count",
        "passed",
        "failed",
        "errored",
        "inconclusive",
        "diagnostic_counts",
        "metrics",
        "coverage",
        "measurements",
    ):
        assert merged[key] == full[key], key
    assert [stable(c) for c in merged["corners"]] == [
        stable(c) for c in full["corners"]
    ]
    assert merged.get("diagnostics") == full.get("diagnostics")
    environment = merged["environment"]
    assert "slice" not in environment
    assert environment["request_identity"] == full["environment"]["request_identity"]
    assert environment["monte_carlo"] == full["environment"]["monte_carlo"]
    assert merged["merge"]["kind"] == "unit_slices"
    assert merged["merge"]["unit_count"] == 10
    assert [shard["id"] for shard in merged["merge"]["shards"]] == ["0:4", "4:3", "7:3"]
    assert [s["shard_index"] for s in merged["merge"]["shards"]] == [0, 1, 2]


def test_input_order_does_not_change_the_merge(slices):
    request, paths = slices
    assert sim_slice_merge.merge_slices(
        str(request), paths
    ) == sim_slice_merge.merge_slices(str(request), [paths[1], paths[2], paths[0]])


def test_range_slices_of_other_sizes_merge_too(tmp_path, engine):
    """Slices need not be the balanced partition, only to tile the units."""
    request = write_request(tmp_path)
    full = run(request, "full")
    paths = [
        save(
            tmp_path,
            f"r{start}.json",
            run(request, f"r{start}", UnitSlice(units=(start, count))),
        )
        for start, count in ((0, 1), (1, 7), (8, 2))
    ]
    merged = sim_slice_merge.merge_slices(str(request), paths[::-1])
    assert merged["measurements"] == full["measurements"]
    assert ids(merged) == UNITS


def test_pdk_root_reaches_the_expansion(tmp_path, slices):
    """The request is expanded under the given root: one that is no PDK
    install is refused there, as `klt sim --pdk-root` refuses it."""
    request, paths = slices
    with pytest.raises(
        sim_merge.MergeError, match="cannot be expanded.*--pdk-root"
    ) as excinfo:
        sim_slice_merge.merge_slices(str(request), paths, pdk_root=str(tmp_path))
    assert excinfo.value.exit_code == 1


def test_grid_statistic_is_refit_over_all_rows(tmp_path, monkeypatch):
    """A probit sigma needs each corner's whole population: the first shard
    holds four of a corner's five samples, which saturate on their own."""

    def decide(cmd, *args, **kwargs):
        deck = Path(cmd[cmd.index("-b") + 1]).read_text(encoding="utf-8")
        sample = int(re.search(r"^\.param mc_sample_index=(\d+)", deck, re.M).group(1))
        with open(cmd[cmd.index("-o") + 1], "w", encoding="utf-8") as handle:
            handle.write(
                "  Measurements for Transient Analysis\n\n"
                f"lo                  =  {float(sample < 1):.6e}\n"
                f"hi                  =  {float(sample < 4):.6e}\n"
            )
        return fake_completed("** ngspice-99\n")

    monkeypatch.setattr(sim.subprocess, "run", decide)
    request = write_request(
        tmp_path,
        measurements=[
            {"name": name, "spice": f".meas tran {name} FIND v(out) AT=1u"}
            for name in ("lo", "hi")
        ],
        monte_carlo={
            "n": 5,
            "seed": 37,
            "vary": "mismatch",
            "probit_sigma": {
                "name": "noise_sigma",
                "sources": [
                    {"measurement": "lo", "stimulus": -1},
                    {"measurement": "hi", "stimulus": 1},
                ],
                "unit": "mV",
                "limits": {"max": 2.5},
                "grid": "worst",
                "spec_row": "noise",
            },
        },
    )
    full = run(request, "full")
    reports = [run(request, f"slice{i}", shard) for i, shard in enumerate(SHARDS)]
    paths = [save(tmp_path, f"slice{i}.json", r) for i, r in enumerate(reports)]

    merged = sim_slice_merge.merge_slices(str(request), paths[::-1])

    sigma = full["measurements"][-1]
    assert (sigma["statistic"], sigma["status"]) == ("probit_sigma", "pass")
    assert sigma["value"] == pytest.approx(1.188, abs=1e-3)
    assert reports[0]["measurements"][-1]["status"] == "inconclusive"
    for key in ("status", "measurements", "coverage", "metrics"):
        assert merged[key] == full[key], key


def test_slice_merger_imports_without_runners():
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import klayout_tools.sim_slice_merge; "
            "assert not {'klayout_tools.sim', 'klayout_tools.sim_batch', "
            "'klayout_tools.sim_remote'}.intersection(sys.modules)",
        ],
        check=True,
        timeout=30,
    )


def test_a_unit_that_errored_is_merged_as_it_ran(tmp_path, engine):
    """A slice that exits 3 or 4 still saved its rows; the merge carries them
    and grades the set as the unsliced run does."""
    engine.mute = 1  # tt/novdd/27C/mc1 reports no measurement
    request = write_request(tmp_path)
    full = run(request, "full")
    reports = [run(request, f"e{index}", shard) for index, shard in enumerate(SHARDS)]
    paths = [save(tmp_path, f"e{i}.json", report) for i, report in enumerate(reports)]
    merged = sim_slice_merge.merge_slices(str(request), paths[::-1])
    assert [r["status"] for r in reports] == ["error", "pass", "fail"]
    assert (full["status"], full["errored"], full["failed"]) == ("error", 1, 1)
    counters = ("passed", "failed", "errored", "inconclusive", "diagnostic_counts")
    for key in ("status", *counters, "measurements", "coverage", "metrics"):
        assert merged[key] == full[key], key
    assert [stable(c) for c in merged["corners"]] == [
        stable(c) for c in full["corners"]
    ]


def test_plain_corner_grid_slices_merge_too(tmp_path, engine):
    """Units are corners when the request draws no samples."""
    grid = {"process": ["tt"], "temperature_c": [-40, 27, 85, 125]}
    request = write_request(tmp_path, monte_carlo=None, corners=grid)
    full = run(request, "full")
    paths = [
        save(tmp_path, f"c{start}.json", run(request, f"c{start}", selection))
        for start, selection in (
            (0, UnitSlice(units=(0, 1))),
            (1, UnitSlice(units=(1, 3))),
        )
    ]
    merged = sim_slice_merge.merge_slices(str(request), paths[::-1])
    assert ids(merged) == ids(full) == [f"tt/novdd/{t}C" for t in (-40, 27, 85, 125)]
    for key in ("status", "measurements", "coverage", "metrics"):
        assert merged[key] == full[key], key
    other = write_request(tmp_path, "shorter.json", monte_carlo=None)
    with pytest.raises(sim_merge.MergeError, match="another expansion"):
        sim_slice_merge.merge_slices(str(other), paths)


def test_report_level_fields_are_joined_once(tmp_path, slices):
    request, paths = slices
    advisory = {"severity": "warning", "code": "bin_range", "message": "m"}
    stale = {"severity": "warning", "code": "mc_no_spread", "message": "one slice"}
    edited = []
    for index, path in enumerate(paths):
        report = json.loads(Path(path).read_text())
        report["diagnostics"] = [advisory, *([stale] if index == 0 else [])]
        report["plots"] = [{"corner_id": ids(report)[0], "signal": "out", "path": "p"}]
        report.pop("provenance", None)
        edited.append(save(tmp_path, f"edited{index}.json", report))

    merged = sim_slice_merge.merge_slices(str(request), edited[::-1])

    # Each slice's advisory once; the grid-judged one is judged again, not kept.
    assert merged["diagnostics"] == [advisory]
    assert [plot["corner_id"] for plot in merged["plots"]] == [
        UNITS[0],
        UNITS[4],
        UNITS[7],
    ]
    assert "provenance" not in merged


def test_merged_report_matches_the_published_schema(slices):
    jsonschema = pytest.importorskip("jsonschema")
    request, paths = slices
    schema = Path(__file__).parent.parent / "docs/schemas/sim-merge-report.schema.json"
    jsonschema.validate(
        sim_slice_merge.merge_slices(str(request), paths),
        json.loads(schema.read_text()),
    )


def _refused(request, paths, code, exit_code, match=None):
    with pytest.raises(sim_merge.MergeError, match=match) as excinfo:
        sim_slice_merge.merge_slices(str(request), paths)
    assert excinfo.value.code == code
    assert excinfo.value.exit_code == exit_code


def test_missing_slice_is_refused(slices):
    request, paths = slices
    _refused(request, [paths[0], paths[2]], "missing_shard", 5, "units 4 to 6")
    _refused(request, paths[:2], "missing_shard", 5, "units 7 to 9")
    _refused(request, paths[1:], "missing_shard", 5, "units 0 to 3")


def test_duplicate_slice_is_refused(tmp_path, slices):
    request, paths = slices
    again = save(tmp_path, "again.json", json.loads(Path(paths[1]).read_text()))
    _refused(request, [*paths, again], "duplicate_shard", 6, "second report")


def test_overlapping_slice_is_refused(tmp_path, engine, slices):
    request, paths = slices
    wide = save(tmp_path, "wide.json", run(request, "wide", UnitSlice(units=(2, 4))))
    _refused(request, [*paths, wide], "overlapping_slices", 11, "overlap")
    # An overlap is not cover: the units past it are still missing.
    _refused(request, [paths[0], wide], "overlapping_slices", 11, "units 6 to 9")
    # A slice wholly inside another is named against the one that holds it.
    inner = save(tmp_path, "inner.json", run(request, "inner", UnitSlice(units=(1, 2))))
    message = r"inner\.json: units 1 to 2 overlap \S*slice0\.json \(units 0 to 3\)$"
    _refused(request, [*paths, inner], "overlapping_slices", 11, message)


def test_slice_of_another_seed_is_refused(tmp_path, engine, slices):
    request, paths = slices
    reseeded = write_request(
        tmp_path,
        "reseeded.json",
        monte_carlo={"n": 5, "seed": 7, "vary": "mismatch", "k_sigma": 3},
    )
    foreign = save(tmp_path, "foreign.json", run(reseeded, "foreign", SHARDS[1]))
    _refused(
        request, [paths[0], foreign, paths[2]], "request_mismatch", 9, "another request"
    )


@pytest.mark.parametrize("index", [0, 1])
def test_slice_of_another_grid_with_the_same_identity_is_refused(
    tmp_path, engine, slices, index
):
    """85 C -> 95 C keeps ``request_identity`` (it leaves the corner grid out);
    the first slice's rows are even the same units. The expansion differs."""
    request, paths = slices
    regridded = write_request(
        tmp_path,
        "regridded.json",
        corners={"process": ["tt"], "temperature_c": [27, 95]},
    )
    report = run(regridded, "regridded", SHARDS[index])
    ours = json.loads(Path(paths[index]).read_text())
    assert (
        report["environment"]["request_identity"]
        == (ours["environment"]["request_identity"])
    )
    assert (ids(report) == ids(ours)) is (index == 0)

    mixed = list(paths)
    mixed[index] = save(tmp_path, "regridded-slice.json", report)
    _refused(request, mixed, "corner_mismatch", 8, "another expansion")


def test_rows_that_are_not_the_requests_units_are_refused(tmp_path, slices):
    request, paths = slices
    report = json.loads(Path(paths[1]).read_text())

    reseeded = copy.deepcopy(report)
    reseeded["corners"][0]["monte_carlo"]["seed"] += 1
    path = save(tmp_path, "reseeded-row.json", reseeded)
    _refused(request, [paths[0], path, paths[2]], "corner_mismatch", 8, "unit 4")

    short = copy.deepcopy(report)
    short["corners"].pop()
    path = save(tmp_path, "short.json", short)
    _refused(request, [paths[0], path, paths[2]], "corner_mismatch", 8, "2 row")


def test_slices_that_simulated_different_netlists_are_refused(tmp_path, slices):
    request, paths = slices
    report = json.loads(Path(paths[2]).read_text())
    report["environment"]["netlist_sha256"] = "0" * 64
    other = save(tmp_path, "other-netlist.json", report)
    _refused(
        request,
        [paths[0], paths[1], other],
        "inconsistent_shards",
        10,
        "netlist digest",
    )
    report = json.loads(Path(paths[2]).read_text())
    report["coverage"]["capture_only"] = True
    other = save(tmp_path, "capture-only.json", report)
    _refused(request, [*paths[:2], other], "inconsistent_shards", 10, "capture_only")


def test_independent_monte_carlo_reports_stay_ineligible(tmp_path, engine, slices):
    request, paths = slices
    whole = save(tmp_path, "whole.json", run(request, "whole"))
    with pytest.raises(sim_merge.MergeError, match="not a unit slice") as excinfo:
        sim_slice_merge.merge_slices(str(request), [whole])
    assert excinfo.value.code is None
    assert excinfo.value.exit_code == 1
    # A merged report is not a slice either: it cannot be merged again.
    merged = save(
        tmp_path, "merged.json", sim_slice_merge.merge_slices(str(request), paths)
    )
    with pytest.raises(sim_merge.MergeError, match="not a unit slice"):
        sim_slice_merge.merge_slices(str(request), [merged])
    # And the manifest merge still refuses Monte Carlo reports, sliced or not.
    manifest = save(
        tmp_path,
        "manifest.json",
        {"schema_version": 1, "shards": [{"id": "a", "corners": UNITS[:4]}]},
    )
    with pytest.raises(sim_merge.MergeError, match="Monte Carlo"):
        sim_merge.merge_reports(manifest, [paths[0]])


@pytest.mark.parametrize(
    ("block", "message"),
    [
        ({"offset": 0, "count": 4, "total": 10}, "not a valid slice record"),
        ({"offset": 8, "count": 4, "total": 10, "units_sha256": "x"}, "not a valid"),
        ({"offset": "0", "count": 4, "total": 10, "units_sha256": "x"}, "not a valid"),
    ],
)
def test_malformed_slice_record_cannot_be_merged(tmp_path, slices, block, message):
    request, paths = slices
    report = json.loads(Path(paths[0]).read_text())
    report["environment"]["slice"] = block
    with pytest.raises(sim_merge.MergeError, match=message) as excinfo:
        sim_slice_merge.merge_slices(str(request), [save(tmp_path, "bad.json", report)])
    assert excinfo.value.exit_code == 1


def test_inputs_that_are_not_sliceable_reports_cannot_be_merged(tmp_path, slices):
    request, paths = slices
    for name, payload, message in (
        ("decks.json", {"mode": "decks", "units": []}, "have no units"),
        ("other.json", {"status": "pass"}, "no corners"),
    ):
        with pytest.raises(sim_merge.MergeError, match=message):
            sim_slice_merge.merge_slices(str(request), [save(tmp_path, name, payload)])
    (tmp_path / "a.cir").write_text("* deck\n.end\n")
    decks = {"decks": [{"id": "a", "deck": "a.cir"}]}
    with pytest.raises(sim_merge.MergeError, match="cut from a corner request"):
        sim_slice_merge.merge_slices(save(tmp_path, "decks-request.json", decks), paths)
    with pytest.raises(sim_merge.MergeError, match="cannot be expanded"):
        sim_slice_merge.merge_slices(str(tmp_path / "absent.json"), paths)


# --------------------------------------------------------------------------- #
# The command line
# --------------------------------------------------------------------------- #


def test_cli_scheduler_workflow(tmp_path, engine, capsys):
    """One job per shard, then a merge of the reports each job saved."""
    request = str(write_request(tmp_path))
    run = ["sim", request, "--backend", "local", "--format", "json"]
    full_exit = main([*run, "-o", str(tmp_path / "full")])
    full = json.loads(capsys.readouterr().out)
    assert (full_exit, full["status"]) == (3, "fail")

    exits = [
        main([*run, "--shard", f"{index}/3", "-o", str(tmp_path / f"job{index}")])
        for index in range(3)
    ]
    capsys.readouterr()
    assert exits == [0, 0, 3]  # each slice grades its own units only
    reports = [str(tmp_path / f"job{index}" / "report.json") for index in (2, 1, 0)]

    engine.forbidden = True
    merge = ["sim-merge", "--slices", request, *reports]
    assert main([*merge, "--format", "json"]) == full_exit
    merged = json.loads(capsys.readouterr().out)
    assert merged["measurements"] == full["measurements"]
    assert ids(merged) == UNITS

    assert main(merge) == full_exit
    assert "3 shard(s), 10 corner(s): fail" in capsys.readouterr().out

    # A refusal is a verdict: a payload on stdout, the class in the exit code.
    assert (
        main(["sim-merge", "--slices", request, *reports[:2], "--format", "json"]) == 5
    )
    refused = json.loads(capsys.readouterr().out)
    assert refused["status"] == "refused"
    assert refused["refusal"]["code"] == "missing_shard"


def test_cli_merge_pdk_root_needs_slices(tmp_path, capsys):
    argv = ["sim-merge", "manifest.json", "a.json", "--pdk-root", str(tmp_path)]
    assert main([*argv, "--format", "json"]) == 2
    assert "--slices" in json.loads(capsys.readouterr().err)["error"]["message"]
