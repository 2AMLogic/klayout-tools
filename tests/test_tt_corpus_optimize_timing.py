"""Worst setup slack in the tt06 sweep report and in what prepare keeps (#8182).

``prepare`` times both mapped sides after synthesis; ``report`` re-verifies
those klt sta reports from disk and admits candidate slack only for a proven
pair.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from test_tt_corpus_baseline import (
    DECK,
    OPENROAD,
    cache_project,
    sha256,
    sta_report,
)
from test_tt_corpus_optimize import make_pair, proof
from test_tt_corpus_timing import NO_CLOCK, SLOW_HZ, other_provenance, resolve

ROOT = Path(__file__).resolve().parents[1]
PINS = {
    "yosys": "Yosys 0.67",
    "klt_version": "0.9",
    "pdk": {"name": "sky130A", "version": "open_pdks 123"},
    "deck": DECK,
    "openroad": OPENROAD,
}
SYNTHESIS_PINS = {k: v for k, v in PINS.items() if k != "openroad"}
LIBERTY_PDK = {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"}


@pytest.fixture
def sweep(monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import tt_corpus_optimize

    return tt_corpus_optimize


def timed_pair(directory, macro, clock_hz=50_000_000, slacks=(17.9453, 17.3977)):
    """A mapped pair with the klt sta artifacts ``prepare`` keeps per side."""
    row = {
        **make_pair(directory, macro),
        "clock_hz": clock_hz,
        "baseline_area_um2": 15.51,
    }
    for side, slack in zip(("baseline", "candidate"), slacks, strict=True):
        if not clock_hz:
            row[f"{side}_timing_exclusion_reason"] = "no positive indexed clock_hz"
            continue
        sta_dir = directory / macro / f"{side}_sta"
        sta_dir.mkdir(parents=True)
        shutil.copyfile(directory / row[f"{side}_netlist"], sta_dir / "unconstrained.v")
        (sta_dir / "report.json").write_text(
            json.dumps(
                sta_report(
                    {"macro": macro}, row[f"{side}_sha256"], worst_slack_ns=slack
                )
            )
        )
        row[f"{side}_sta_report"] = f"{macro}/{side}_sta/report.json"
    return row


def report_pairs(sweep, tmp_path, rows, proofs, pins=PINS):
    pairs = tmp_path / "pairs.json"
    pairs.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "shuttle": "tt06",
                "pins": pins,
                "optimization": {},
                "total": len(rows),
                "designs": rows,
            }
        )
    )
    verdicts = tmp_path / "verdicts.json"
    verdicts.write_text(json.dumps({"designs": proofs}))
    output = tmp_path / "results.json"
    assert (
        sweep.main(
            [
                "report",
                "--pairs",
                str(pairs),
                "--verdicts",
                str(verdicts),
                "--output",
                str(output),
            ]
        )
        == 0
    )
    return json.loads(output.read_text())


def sta_dir(tmp_path, macro, side):
    return tmp_path / macro / f"{side}_sta"


def edit_sta_report(tmp_path, pair, side, changes):
    path = sta_dir(tmp_path, pair["macro"], side) / "report.json"
    changes = resolve(changes, pair["macro"], pair[f"{side}_sha256"])
    path.write_text(json.dumps({**json.loads(path.read_text()), **changes}))


def test_report_admits_candidate_slack_only_for_a_proven_timed_pair(sweep, tmp_path):
    proven = timed_pair(tmp_path, "proven")
    tighter = timed_pair(tmp_path, "tighter", slacks=(17.9453, -0.51326))
    unproven = timed_pair(tmp_path, "unproven", slacks=(9.0132, 8.5))
    unclocked = timed_pair(tmp_path, "unclocked", clock_hz=0)
    result = report_pairs(
        sweep,
        tmp_path,
        [proven, tighter, unproven, unclocked],
        [
            proof(proven),
            proof(tighter),
            proof(unproven, "unestablished", "proof timed out"),
            proof(unclocked),
        ],
    )
    assert (
        result["reported"],
        result["excluded"],
        result["timing_reported"],
        result["timing_excluded"],
    ) == (3, 1, 2, 2)
    rows = {row["macro"]: row for row in result["designs"]}
    first = rows["proven"]
    assert (
        first["clock_hz"],
        first["baseline_worst_slack_ns"],
        first["optimized_worst_slack_ns"],
        first["slack_delta_ns"],
    ) == (50_000_000, 17.9453, 17.3977, -0.5476)
    assert "timing_exclusion_reason" not in first
    tighter_row = rows["tighter"]
    assert (tighter_row["optimized_worst_slack_ns"], tighter_row["slack_delta_ns"]) == (
        -0.51326,
        -18.45856,
    )
    pending = rows["unproven"]
    assert (
        pending["verdict"],
        pending["baseline_count"],
        pending["baseline_area_um2"],
        pending["baseline_worst_slack_ns"],
        pending["exclusion_reason"],
    ) == ("unestablished", 100, 15.51, 9.0132, "proof timed out")
    assert not {"optimized_worst_slack_ns", "slack_delta_ns", "optimized_count"} & (
        pending.keys()
    )
    assert "verdict is unestablished" in pending["timing_exclusion_reason"]
    plain = rows["unclocked"]
    assert (
        plain["verdict"],
        plain["optimized_count"],
        plain["delta"],
        plain["area_delta_um2"],
    ) == ("equivalent", 92, -8, -4.39)
    assert not {"baseline_worst_slack_ns", "optimized_worst_slack_ns"} & plain.keys()
    assert plain["timing_exclusion_reason"] == (
        "baseline: no positive indexed clock_hz; "
        "candidate: no positive indexed clock_hz"
    )


@pytest.mark.parametrize(
    ("side", "edit", "reason"),
    [
        ("baseline", "netlist", "timing netlist changed"),
        ("candidate", "netlist", "timing netlist changed"),
        (
            "baseline",
            other_provenance(
                input={"content_hash": "sha256:" + "f" * 64, "role": "netlist"}
            ),
            "timed a different netlist",
        ),
        ("candidate", {"engine_version": "other-build"}, "different OpenROAD"),
        (
            "candidate",
            other_provenance(deck={**DECK, "content_hash": "sha256:" + "f" * 64}),
            "different Liberty",
        ),
        ("baseline", {"timing_status": "unconstrained"}, "unconstrained timing"),
        ("baseline", "remove", "No such file"),
    ],
)
def test_report_rejects_timing_evidence_that_drifted(
    sweep, tmp_path, side, edit, reason
):
    pair = timed_pair(tmp_path, "drift")
    if edit == "netlist":
        (sta_dir(tmp_path, "drift", side) / "unconstrained.v").write_text("edited")
    elif edit == "remove":
        (sta_dir(tmp_path, "drift", side) / "report.json").unlink()
    else:
        edit_sta_report(tmp_path, pair, side, edit)
    row = report_pairs(sweep, tmp_path, [pair], [proof(pair)])["designs"][0]
    assert row["verdict"] == "equivalent" and row["optimized_count"] == 92
    assert not {"optimized_worst_slack_ns", "slack_delta_ns"} & row.keys()
    assert reason in row["timing_exclusion_reason"]
    assert row["timing_exclusion_reason"].startswith(f"{side}: ")
    assert ("baseline_worst_slack_ns" in row) == (side != "baseline")


def test_report_names_missing_timing_and_requires_the_openroad_pin(sweep, tmp_path):
    timed = timed_pair(tmp_path, "timed")
    legacy = make_pair(tmp_path, "legacy")
    failed = {
        "macro": "failed",
        "commit": "b",
        "baseline_count": 100,
        "exclusion_reason": "candidate mapping failed",
    }
    rows = [timed, legacy, failed]
    proofs = [proof(timed), proof(legacy)]
    unpinned = {k: v for k, v in PINS.items() if k != "openroad"}
    result = report_pairs(sweep, tmp_path, rows, proofs, unpinned)
    assert (
        result["reported"],
        result["timing_reported"],
        result["timing_excluded"],
    ) == (
        2,
        0,
        3,
    )
    assert result["designs"][0]["timing_exclusion_reason"] == (
        "baseline: baseline pins lack an OpenROAD identity; "
        "candidate: baseline pins lack an OpenROAD identity"
    )
    result = report_pairs(sweep, tmp_path, rows, proofs)
    assert (result["reported"], result["timing_reported"]) == (2, 1)
    assert result["designs"][1]["timing_exclusion_reason"] == (
        "baseline: missing baseline timing report; "
        "candidate: missing candidate timing report"
    )
    assert not {"timing_exclusion_reason", "clock_hz"} & result["designs"][2].keys()


def prepare_fixture(sweep, tmp_path, monkeypatch, sta_failures=()):
    """Prepare two mapped designs, one at 1 kHz and one without an indexed clock."""
    designs = []
    for project in (SLOW_HZ, NO_CLOCK):
        manifest = json.loads(cache_project(tmp_path, project).read_text())
        designs.append(
            {
                **project,
                "source_sha256": manifest["artifacts"]["sources"]["sha256"],
                "license": manifest["license"],
                "instance_count": 100,
            }
        )
    designs[1]["timing_exclusion_reason"] = "no positive indexed clock_hz"
    snapshot = tmp_path / "snapshot.json"
    snapshot.write_text(
        json.dumps({"shuttle": "tt06", "pins": PINS, "total": 2, "designs": designs})
    )

    area_map = sweep.load_recipes()[0]

    def synthesize(work, top):
        candidate = (work / "area.abc").exists()
        out = work / ".klt/synthesize/run1"
        out.mkdir(parents=True)
        netlist = out / f"{top}_synth.v"
        netlist.write_text(f"// mapped {top} {candidate}\n")
        return {
            "run_id": "run1",
            "instance_count": 92 if candidate else 100,
            "area_um2": 11.25 if candidate else 15.5,
            "netlist_sha256": sha256(netlist),
            "synthesis": {"abc_script": area_map.abc_script if candidate else None},
        }

    monkeypatch.setattr(sweep.baseline, "synthesize", synthesize)
    monkeypatch.setattr(sweep.baseline, "report_pins", lambda r: SYNTHESIS_PINS)
    calls = []

    def run(command, *, cwd, **kwargs):
        assert command == [
            "klt",
            "sta",
            "request.json",
            "--pdk",
            "sky130A",
            "--format",
            "json",
        ]
        request = json.loads((cwd / "request.json").read_text())
        calls.append((cwd, request))
        if request["hdl_toplevel"] in sta_failures:
            return subprocess.CompletedProcess(
                command, 1, "", json.dumps({"error": {"message": "engine failed"}})
            )
        data = sta_report(
            {"macro": request["hdl_toplevel"]},
            sha256(cwd / "unconstrained.v"),
            worst_slack_ns=17.9453,
        )
        return subprocess.CompletedProcess(command, 0, json.dumps(data), "")

    monkeypatch.setattr(sweep.baseline.subprocess, "run", run)
    run_dir = tmp_path / "sweep"
    assert (
        sweep.main(
            [
                "prepare",
                "--baseline",
                str(snapshot),
                "--cache-dir",
                str(tmp_path),
                "--work-dir",
                str(run_dir),
            ]
        )
        == 0
    )
    return run_dir, json.loads((run_dir / "pairs.json").read_text())["designs"], calls


def test_prepare_times_each_mapped_side_without_constraining_synthesis(
    sweep, tmp_path, monkeypatch
):
    run_dir, rows, calls = prepare_fixture(sweep, tmp_path, monkeypatch)
    clocked, unclocked = rows
    assert "exclusion_reason" not in clocked and "exclusion_reason" not in unclocked
    for side in ("baseline", "candidate"):
        sta = sta_dir(run_dir, SLOW_HZ["macro"], side)
        assert (
            clocked[f"{side}_sta_report"]
            == f"{SLOW_HZ['macro']}/{side}_sta/report.json"
        )
        assert (sta / "unconstrained.v").read_bytes() == (
            run_dir / clocked[f"{side}_netlist"]
        ).read_bytes()
        assert (
            json.loads((sta / "report.json").read_text())["worst_slack_ns"] == 17.9453
        )
        synthesis = json.loads(
            (run_dir / SLOW_HZ["macro"] / side / "request.json").read_text()
        )
        assert set(synthesis) >= {"hdl_toplevel", "sources", "pdk"}
        assert "constraints" not in synthesis
        assert (
            unclocked[f"{side}_timing_exclusion_reason"]
            == "no positive indexed clock_hz"
        )
        assert f"{side}_sta_report" not in unclocked
        assert not sta_dir(run_dir, NO_CLOCK["macro"], side).exists()
    assert [
        (
            cwd.relative_to(run_dir).as_posix(),
            request["hdl_toplevel"],
            request["verilog"],
        )
        for cwd, request in calls
    ] == [
        (f"{SLOW_HZ['macro']}/{side}_sta", SLOW_HZ["macro"], "unconstrained.v")
        for side in ("baseline", "candidate")
    ]
    assert [{k: v for k, v in r.items() if k != "hdl_toplevel"} for _, r in calls] == [
        {
            "verilog": "unconstrained.v",
            "pdk": LIBERTY_PDK,
            "constraints": {"clocks": [{"port": "clk", "period_ns": 1_000_000.0}]},
        }
    ] * 2


def test_prepare_keeps_a_timing_failure_to_its_side(sweep, tmp_path, monkeypatch):
    _, rows, _ = prepare_fixture(
        sweep, tmp_path, monkeypatch, sta_failures={SLOW_HZ["macro"]}
    )
    clocked, _ = rows
    for side in ("baseline", "candidate"):
        assert (
            clocked[f"{side}_timing_exclusion_reason"]
            == "klt sta exit 1: engine failed"
        )
        assert f"{side}_sta_report" not in clocked
    assert "exclusion_reason" not in clocked
    assert {k for k in clocked if k.endswith("_netlist")} == {
        "baseline_netlist",
        "candidate_netlist",
    }
