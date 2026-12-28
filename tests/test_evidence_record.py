"""`klt evidence record` / `klayout_tools.evidence_record` (issue #4044)."""

from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from klayout_tools import evidence_record as er
from klayout_tools.cli import main
from test_sim import _stub_subprocess_run_with_waveform
from test_sim_merge import _plan, _write_grid_request
from test_sim_portable_paths import _PASSING_LOG

NOW = datetime(2026, 10, 22, 18, 30, 5, tzinfo=timezone.utc)


def _git(root, *args):
    subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "t")
    (root / "sim").mkdir()
    (root / "sim" / "req.json").write_text('{"corners": {}}\n')
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "-m", "init")
    return root


def _report(root, *, with_artifacts=True):
    art = root.parent / "arts"
    art.mkdir(exist_ok=True)
    corner = {"corner_id": "tt_1v8_27", "measurements": [], "artifacts": {}}
    if with_artifacts:
        (art / "corner.cir").write_text("* deck\n")
        corner["artifacts"] = {
            "log": str(art / "ngspice.log"),
            "deck": str(art / "corner.cir"),
        }
        (art / "ngspice.log").write_text("log\n")
    report = {
        "schema_version": 1,
        "provenance": {
            "pdk": {"name": "sky130A"},
            "deck": {"name": "d", "content_hash": "sha256:abc"},
        },
        "corner_count": 1,
        "corners": [corner],
    }
    path = root.parent / "report.json"
    path.write_text(json.dumps(report))
    return path, report


def _write(repo, report_path, **kw):
    return er.write_record(
        str(report_path),
        str(repo / "sim" / "req.json"),
        block="b",
        scope="s",
        root=str(repo),
        now=NOW,
        **kw,
    )


def test_record_minted_with_expected_shape(repo):
    report_path, report = _report(repo)
    summary = _write(repo, report_path)
    assert er.RECORD_ID_PATTERN.match(summary["record_id"])
    assert summary["record_id"].startswith("20261022-183005-")
    record = json.loads((repo / summary["record_path"]).read_text())
    assert er.validate_record_shape(record) == []
    assert record["result"] == report
    assert record["pdk_pin"] == {
        "name": "sky130A",
        "expected_deck_content_hash": "sha256:abc",
    }
    assert record["git"]["dirty_inputs"] is False
    assert record["artifacts"]["netlist_snapshot"]["status"] == "present"
    sidecar = repo / "evidence/sim/b/s" / f"{summary['record_id']}.d/tt_1v8_27"
    assert (sidecar / "corner.cir").read_text() == "* deck\n"
    assert (sidecar / "log").read_text() == "log\n"


def test_second_identical_call_refuses_to_overwrite(repo):
    report_path, _ = _report(repo)
    _write(repo, report_path)
    with pytest.raises(er.EvidenceRecordError) as exc:
        _write(repo, report_path)
    assert exc.value.code == er.CODE_EXISTS


def test_dirty_request_sets_dirty_inputs(repo):
    report_path, _ = _report(repo)
    (repo / "sim" / "req.json").write_text('{"changed": 1}\n')
    summary = _write(repo, report_path)
    assert summary["dirty_inputs"] is True


def test_non_git_root_is_an_error(tmp_path):
    root = tmp_path / "plain"
    (root / "sim").mkdir(parents=True)
    (root / "sim" / "req.json").write_text("{}")
    report_path, _ = _report(root)
    with pytest.raises(er.EvidenceRecordError) as exc:
        er.write_record(
            str(report_path),
            str(root / "sim" / "req.json"),
            block="b",
            scope="s",
            root=str(root),
        )
    assert exc.value.code == er.CODE_NOT_GIT


def test_missing_deck_artifact_reported_explicitly(repo):
    report_path, _ = _report(repo, with_artifacts=False)
    summary = _write(repo, report_path)
    assert summary["netlist_snapshot"] == "unavailable"
    record = json.loads((repo / summary["record_path"]).read_text())
    assert "keep_artifacts" in record["artifacts"]["netlist_snapshot"]["reason"]


def test_supersedes_missing_file_errors(repo):
    report_path, _ = _report(repo)
    with pytest.raises(er.EvidenceRecordError):
        _write(repo, report_path, supersedes=["evidence/nope.json"])


def test_wrapper_leak_is_refused(repo):
    report_path, _ = _report(repo)
    with pytest.raises(er.EvidenceRecordError) as exc:
        _write(repo, report_path, subset_reason="ran in /home/someone/work")
    assert exc.value.code == er.CODE_LEAK
    assert not (repo / "evidence").exists() or not list(
        (repo / "evidence").rglob("*.json")
    )


def test_cli_json_envelope_and_exists_error(repo, capsys):
    report_path, _ = _report(repo)
    argv = [
        "evidence",
        "record",
        str(report_path),
        "--request",
        str(repo / "sim" / "req.json"),
        "--block",
        "b",
        "--scope",
        "s",
        "--root",
        str(repo),
        "--format",
        "json",
    ]
    assert main(argv) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["schema_version"] == 1 and out["status"] == "recorded"
    assert (repo / out["record_path"]).is_file()


def test_validate_record_shape_flags_problems():
    assert er.validate_record_shape([]) == ["record must be a JSON object"]
    assert any("missing field" in p for p in er.validate_record_shape({}))


def _portable_report(repo, *, outdir):
    """A ``klt sim --portable-paths`` report (#10968): artifact paths
    relative to the ``outdir`` the report names, beside the files themselves
    under ``<repo>/.klt/sim``."""
    corner_dir = repo / ".klt" / "sim" / "tt_1v8_27"
    corner_dir.mkdir(parents=True)
    (corner_dir / "corner.cir").write_text("* deck\n")
    (corner_dir / "log").write_text("log\n")
    path, report = _report(repo)
    report["outdir"] = outdir
    report["corners"][0]["artifacts"] = {
        "deck": "tt_1v8_27/corner.cir",
        "log": "tt_1v8_27/log",
    }
    path.write_text(json.dumps(report))
    return path


def test_record_snapshots_a_portable_report_by_its_outdir(repo):
    report_path = _portable_report(repo, outdir={"path": ".klt/sim", "scope": "repo"})

    summary = _write(repo, report_path)

    assert summary["netlist_snapshot"] == "present"
    sidecar = repo / "evidence/sim/b/s" / f"{summary['record_id']}.d/tt_1v8_27"
    assert (sidecar / "corner.cir").read_text() == "* deck\n"
    assert (sidecar / "log").read_text() == "log\n"


@pytest.mark.usefixtures("bare_name_ngspice_resolution")
@pytest.mark.parametrize(
    "shared", [False, True], ids=["separate-outdirs", "same-outdir"]
)
def test_merge_preserves_each_shards_kept_artifacts_and_plots(
    repo, capsys, monkeypatch, shared
):
    monkeypatch.chdir(repo)
    _stub_subprocess_run_with_waveform(
        monkeypatch, points=[(0.0, 1.0), (1e-9, 1.0)], log_text=_PASSING_LOG
    )
    reports = {}
    saved = []
    originals = {}
    for shard in ("tt", "ss"):
        request = _write_grid_request(repo, f"{shard}.json", [shard])
        path = f"{shard}.report.json"
        assert (
            main(
                [
                    "sim",
                    str(request),
                    "--backend",
                    "local",
                    "--portable-paths",
                    "-o",
                    "runs" if shared else f"runs/{shard}",
                    "--plot",
                    f"plots/{shard}",
                    "--report-out",
                    path,
                    "--format",
                    "json",
                ]
            )
            == 0
        )
        report = json.loads(capsys.readouterr().out)
        reports[shard] = report
        saved.append(path)
        base = repo / report["outdir"]["path"]
        for corner in report["corners"]:
            art = corner["artifacts"]
            originals[corner["corner_id"]] = {
                "deck": base / art["deck"],
                "log": base / art["log"],
                "plot": base / art["plots"][0]["path"],
            }

    assert (
        main(["sim-merge", _plan(repo, reports), *reversed(saved), "--format", "json"])
        == 0
    )
    merged_path = repo / "merged.json"
    merged_path.write_text(capsys.readouterr().out)
    merged = json.loads(merged_path.read_text())
    assert merged["outdir"] == {"scope": "repo", "path": "runs" if shared else "."}
    base = repo / merged["outdir"]["path"]
    for corner in merged["corners"]:
        links = originals[corner["corner_id"]]
        for key in ("deck", "log"):
            assert (base / corner["artifacts"][key]).samefile(links[key])
        assert (base / corner["artifacts"]["plots"][0]["path"]).samefile(links["plot"])
    for plot in merged["plots"]:
        assert (base / plot["path"]).samefile(originals[plot["corner_id"]]["plot"])

    summary = _write(repo, merged_path)
    assert summary["netlist_snapshot"] == "present"
    record_path = repo / summary["record_path"]
    artifacts = json.loads(record_path.read_text())["artifacts"]
    assert artifacts["logs"]["status"] == "present"
    assert len(artifacts["corners"]) == len(originals)
    for entry in artifacts["corners"]:
        for key in ("deck", "log"):
            assert (record_path.parent / entry[key]).read_bytes() == originals[
                entry["corner_id"]
            ][key].read_bytes()


def test_record_says_why_a_portable_report_with_an_unnamed_outdir_cannot_be_snapshotted(
    repo,
):
    report_path = _portable_report(repo, outdir={"path": None, "scope": "external"})

    summary = _write(repo, report_path)

    assert summary["netlist_snapshot"] == "unavailable"
    record = json.loads((repo / summary["record_path"]).read_text())
    reason = record["artifacts"]["netlist_snapshot"]["reason"]
    assert "external" in reason and "inside the checkout" in reason
    assert record["artifacts"]["logs"]["status"] == "unavailable"


def test_mixed_merge_keeps_withheld_and_legacy_bases_separate(
    repo, capsys, monkeypatch
):
    # The external shard's relative strings also exist under the named shard.
    # Guessing its base would silently snapshot the wrong deck and log.
    named = {"path": "runs/named", "scope": "repo"}
    external = {"path": None, "scope": "external"}
    monkeypatch.chdir(repo)
    base = repo / named["path"]
    base.mkdir(parents=True)
    for name in ("corner.cir", "log", "plot.svg"):
        (base / name).write_text(name)

    reports = {}
    paths = []
    _, template = _report(repo, with_artifacts=False)
    for shard, outdir in [("named", named), ("hidden", external), ("legacy", None)]:
        directory = base.relative_to(repo) if shard == "legacy" else Path(".")
        report = {
            **template,
            "corners": [
                {
                    "corner_id": shard,
                    "status": "pass",
                    "measurements": [],
                    "diagnostics": [],
                    "artifacts": {
                        "deck": str(directory / "corner.cir"),
                        "log": str(directory / "log"),
                    },
                }
            ],
            "plots": [{"corner_id": shard, "path": str(directory / "plot.svg")}],
        }
        if outdir is not None:
            report["outdir"] = outdir
        reports[shard] = report
        saved = repo / f"{shard}.json"
        saved.write_text(json.dumps(report))
        paths.append(str(saved))

    # No measurements were checked, so the merged report exits 4.
    assert main(["sim-merge", _plan(repo, reports), *paths, "--format", "json"]) == 4
    merged_path = repo / "merged.json"
    merged_path.write_text(capsys.readouterr().out)
    merged = json.loads(merged_path.read_text())
    assert "outdir" not in merged
    for entries in (merged["corners"], merged["plots"]):
        assert [e.get("outdir") for e in entries] == [named, external, None]

    summary = _write(repo, merged_path)
    record = json.loads((repo / summary["record_path"]).read_text())
    artifacts = record["artifacts"]
    assert summary["netlist_snapshot"] == "unavailable"
    assert "external" in artifacts["netlist_snapshot"]["reason"]
    for entry in artifacts["corners"]:
        assert (entry["deck"] is None) == (entry["corner_id"] == "hidden")
        assert (entry["log"] is None) == (entry["corner_id"] == "hidden")


@pytest.mark.usefixtures("bare_name_ngspice_resolution")
def test_record_from_a_subdirectory_snapshots_the_recorded_runs_deck(
    repo, capsys, monkeypatch
):
    """The producer measures ``outdir`` from the request's checkout, so the
    reader must too -- not from ``--root``, where ``amp/amp/run`` can hold a
    different run's deck."""
    block = repo / "amp"
    block.mkdir()
    monkeypatch.chdir(block)
    _stub_subprocess_run_with_waveform(
        monkeypatch, points=[(0.0, 1.0), (1e-9, 1.0)], log_text=_PASSING_LOG
    )
    request = _write_grid_request(block, "first.json", ["tt"])
    kept = {**json.loads(request.read_text()), "options": {"keep_artifacts": True}}
    request.write_text(json.dumps(kept))
    decks = []
    for outdir, path in (("run", "first.report.json"), ("amp/run", "second.json")):
        argv = ["sim", str(request), "--backend", "local", "--portable-paths"]
        assert (
            main([*argv, "-o", outdir, "--report-out", path, "--format", "json"]) == 0
        )
        report = json.loads(capsys.readouterr().out)
        deck = block / outdir / report["corners"][0]["artifacts"]["deck"]
        deck.write_text(f"* deck of the {outdir} run\n")
        decks.append(deck)

    summary = er.write_record(
        "first.report.json",
        "first.json",
        block="amp",
        scope="typical",
        root=".",
        now=NOW,
    )

    assert summary["netlist_snapshot"] == "present"
    record_path = block / summary["record_path"]
    entry = json.loads(record_path.read_text())["artifacts"]["corners"][0]
    assert (record_path.parent / entry["deck"]).read_bytes() == decks[0].read_bytes()
    assert decks[0].read_bytes() != decks[1].read_bytes()


@pytest.mark.usefixtures("bare_name_ngspice_resolution")
def test_record_of_a_report_whose_request_had_no_checkout_snapshots_nothing(
    repo, tmp_path, capsys, monkeypatch
):
    """The output's repository is not the request's. Naming ``outdir`` under
    it let a later run at the same relative path, in a checkout around the
    request, pass for the recorded one."""
    block = tmp_path / "bare"
    block.mkdir()
    monkeypatch.chdir(block)
    _stub_subprocess_run_with_waveform(
        monkeypatch, points=[(0.0, 1.0), (1e-9, 1.0)], log_text=_PASSING_LOG
    )
    request = _write_grid_request(block, "first.json", ["tt"])
    kept = {**json.loads(request.read_text()), "options": {"keep_artifacts": True}}
    request.write_text(json.dumps(kept))
    argv = ["sim", "first.json", "--backend", "local", "--format", "json"]
    flags = ["--portable-paths", "--report-out", "first.report.json"]
    assert main([*argv, *flags, "-o", str(repo / "run")]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["outdir"] == {"path": None, "scope": "external"}

    _git(block, "init", "-q")
    _git(block, "config", "user.email", "t@example.com")
    _git(block, "config", "user.name", "t")
    _git(block, "add", "-A")
    _git(block, "commit", "-q", "-m", "init")
    assert main([*argv, "-o", "run"]) == 0

    summary = er.write_record(
        "first.report.json",
        "first.json",
        block="b",
        scope="typical",
        root=".",
        now=NOW,
    )

    assert summary["netlist_snapshot"] == "unavailable"
    record = json.loads((block / summary["record_path"]).read_text())
    assert 'scope "external"' in record["artifacts"]["netlist_snapshot"]["reason"]
    assert [c["deck"] for c in record["artifacts"]["corners"]] == [None, None]
