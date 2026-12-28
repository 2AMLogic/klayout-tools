"""Offline tests for the tt06 sky130A synthesis baseline."""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import tarfile
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
CORPUS = ROOT / "tests/corpus"
PROJECTS = json.loads((CORPUS / "tt06_sky130_sample.json").read_text())["projects"]
DECK = {"name": "sky130_fd_sc_hd__tt_025C_1v80", "content_hash": "sha256:" + "a" * 64}
LICENSE = {"spdx": "Apache-2.0", "file": "LICENSE"}
OPENROAD = "26Q3-1510-g6cb3f2b704"


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def cache_project(
    cache,
    project,
    excluded=False,
    sources=("nested/leaf.v", "top.v"),
    shuttle="tt06",
    reason="source unavailable",
    info=None,
):
    info = info or {
        "project": {"top_module": project["macro"], "source_files": list(sources)}
    }
    files = {
        "info.yaml": yaml.safe_dump(info),
        "src/nested/leaf.v": "module leaf; endmodule",
        "src/top.v": "module top; endmodule",
        "src/scaffold.v": "module top; endmodule",
    }
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as archive:
        for name, contents in files.items():
            member = tarfile.TarInfo("project-sha/" + name)
            payload = contents.encode()
            member.size = len(payload)
            archive.addfile(member, io.BytesIO(payload))
    digest = hashlib.sha256(data.getvalue()).hexdigest()
    (cache / "blobs").mkdir(exist_ok=True)
    (cache / "blobs" / digest).write_bytes(data.getvalue())
    path = cache / "manifests" / shuttle / (project["macro"] + ".json")
    path.parent.mkdir(exist_ok=True, parents=True)
    # Phase 1 manifests predate clock_hz; they carry the identity fields only.
    path.write_text(
        json.dumps(
            {
                **{key: project[key] for key in ("macro", "repo", "commit")},
                "shuttle": shuttle,
                "pdk": "sky130A",
                "license": LICENSE,
                "excluded": excluded,
                "exclusion_reason": reason if excluded else None,
                "artifacts": {"sources": {"sha256": digest}},
            }
        )
    )
    return path


def report(project, deck=DECK, count=53, area=17.25):
    return {
        "status": "ok",
        "hdl_toplevel": project["macro"],
        "instance_count": count,
        "area_um2": area,
        "instance_counts_by_type": {"leaf": 5},
        "engine_version": "0.67",
        "provenance": {
            "klt_version": "0.9",
            "deck": deck,
            "pdk": {"name": "sky130A", "version": "open_pdks 123"},
        },
    }


def sta_report(project, digest, **changes):
    """What klt sta returns for a constrained netlist under the synthesis pins."""
    return {
        "status": "ok",
        "engine": "openroad",
        "engine_version": OPENROAD,
        "hdl_toplevel": project["macro"],
        "geometry_source": "netlist_estimate",
        "worst_slack_ns": 17.9453,
        "timing_status": "constrained",
        "liberty_warnings": {"count": 0},
        "provenance": {
            "klt_version": "0.9",
            "deck": DECK,
            "pdk": {"name": "sky130A", "version": "open_pdks 123"},
            "input": {"content_hash": "sha256:" + digest, "role": "netlist"},
        },
        **changes,
    }


def run_fixture(
    cache, monkeypatch, responses, sample=None, *, sta=None, sta_requests=None
):
    """Run the baseline over mocked klt.

    ``sta`` overrides the klt sta reply per top module: ``(code, data)`` or a
    callable ``(top, digest) -> (code, data)``. ``(top, period_ns)`` pairs are
    appended to ``sta_requests``.
    """
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import tt_corpus_baseline as baseline

    monkeypatch.setattr(
        baseline, "tool_builds", lambda: {"yosys": "Yosys 0.67", "abc": "ABC 1.01"}
    )
    dirs = []
    sta_requests = [] if sta_requests is None else sta_requests

    def run(command, *, cwd, **kwargs):
        assert command == [
            "klt",
            command[1],
            "request.json",
            "--pdk",
            "sky130A",
            "--format",
            "json",
        ]
        request = json.loads((cwd / "request.json").read_text())
        top = request["hdl_toplevel"]
        if command[1] == "sta":
            assert cwd.name == "sta" and cwd.parent in dirs
            assert request["verilog"] == "unconstrained.v"
            assert request["pdk"] == {
                "cell_library": "sky130_fd_sc_hd",
                "corner": "tt_025C_1v80",
            }
            clocks = request["constraints"]["clocks"]
            assert [c["port"] for c in clocks] == ["clk"]
            sta_requests.append((top, clocks[0]["period_ns"]))
            digest = hashlib.sha256((cwd / "unconstrained.v").read_bytes()).hexdigest()
            reply = (sta or {}).get(top)
            if reply is None:
                reply = (0, sta_report({"macro": top}, digest))
            elif callable(reply):
                reply = reply(top, digest)
            code, data = reply
            if code == 1:
                return subprocess.CompletedProcess(command, code, "", json.dumps(data))
            return subprocess.CompletedProcess(command, code, json.dumps(data), "")
        assert cwd not in dirs
        dirs.append(cwd)
        assert set(request) == {"hdl_toplevel", "sources", "pdk"}
        assert request["sources"] == ["src/nested/leaf.v", "src/top.v"]
        assert all((cwd / src).is_file() for src in request["sources"])
        assert not (cwd / "src/scaffold.v").exists()
        assert request["pdk"] == {
            "cell_library": "sky130_fd_sc_hd",
            "corner": "tt_025C_1v80",
        }
        code, data = responses.pop(top)
        if code == 1:
            return subprocess.CompletedProcess(command, code, "", json.dumps(data))
        if isinstance(data, dict):
            out = cwd / ".klt/synthesize/run1"
            out.mkdir(parents=True)
            netlist = out / f"{top}_synth.v"
            netlist.write_text(f"// mapped {top}\n")
            data = {**data, "run_id": "run1", "netlist_sha256": sha256(netlist)}
        return subprocess.CompletedProcess(command, code, json.dumps(data), "")

    monkeypatch.setattr(baseline.subprocess, "run", run)
    output = cache / "baseline.json"
    arguments = ["--cache-dir", str(cache), "--output", str(output)]
    if sample is not None:
        arguments += ["--sample", str(sample)]
    assert baseline.main(arguments) == 0
    assert not responses
    return json.loads(output.read_text())


def tool_builds_fixture(monkeypatch, tmp_path, abc_banner, yosys_banner="Yosys 0.67"):
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    import tt_corpus_baseline as baseline

    yosys = tmp_path / "bin" / "yosys"
    yosys.parent.mkdir()
    yosys.touch()
    yosys.with_name("yosys-abc").write_bytes(b"not a real binary")
    monkeypatch.setattr(baseline.shutil, "which", lambda name: str(yosys))
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        banner = yosys_banner if command[0] == str(yosys) else abc_banner
        return subprocess.CompletedProcess(command, 0, f"noise\n{banner}\n", "")

    monkeypatch.setattr(baseline.subprocess, "run", run)
    resolved = yosys.resolve()
    return baseline.tool_builds, commands, resolved


@pytest.mark.parametrize(
    "code,error",
    [
        (
            1,
            {
                "schema_version": 1,
                "error": {"command": "synthesize", "message": "elaboration failed"},
            },
        ),
        (4, {"status": "inconclusive", "reason": "abc_timeout", "instance_count": 1}),
    ],
)
def test_failure_between_measurements_and_ingest_exclusion(
    tmp_path, monkeypatch, code, error
):
    a, b, c, d = PROJECTS
    for project in PROJECTS:
        cache_project(tmp_path, project, excluded=project == d)
    result = run_fixture(
        tmp_path,
        monkeypatch,
        {
            a["macro"]: (0, report(a)),
            b["macro"]: (code, error),
            c["macro"]: (3, report(c)),
        },
    )
    assert (result["total"], result["measured"], result["excluded"]) == (4, 2, 2)
    assert [{key: row[key] for key in a} for row in result["designs"]] == PROJECTS
    first, failed, later, ingest = result["designs"]
    assert (
        first["instance_count"]
        == later["instance_count"]
        == report(a)["instance_count"]
    )
    assert result["pins"]["deck"] == DECK
    assert all(row["license"] == LICENSE for row in result["designs"])
    assert (error.get("reason") or error["error"]["message"]) in failed[
        "exclusion_reason"
    ]
    assert ingest["exclusion_reason"] == "source unavailable"
    assert "instance_count" not in failed and "instance_count" not in ingest


def test_changed_liberty_missing_manifest_and_wrong_commit(tmp_path, monkeypatch):
    a, b, _, d = PROJECTS
    for project in (a, b):
        cache_project(tmp_path, project)
    cache_project(tmp_path, {**d, "commit": "b" * 40})
    result = run_fixture(
        tmp_path,
        monkeypatch,
        {
            a["macro"]: (0, report(a)),
            b["macro"]: (0, report(b, {**DECK, "content_hash": "sha256:" + "f" * 64})),
        },
    )
    assert result["pins"]["deck"] == DECK
    assert result["measured"] == 1
    for row in result["designs"][1:]:
        assert row["exclusion_reason"] and "instance_count" not in row
    assert "pin" in result["designs"][1]["exclusion_reason"].lower()
    assert result["designs"][-1]["commit"] == d["commit"]


WIDE_PROJECTS = [
    {
        "shuttle": shuttle,
        "macro": f"tt_um_{name}",
        "repo": f"https://github.com/example/{name}",
        "commit": name[0] * 40,
        "title": f"Design {name}",
        "author": f"Author {name}",
        "tiles": "1x1",
        "analog_pins": pins,
    }
    for shuttle, name, pins in [
        ("tt06", "alpha", []),
        ("tt06", "bravo", [5, 0]),
        ("tt06", "charlie", []),
        ("tt07", "delta", []),
        ("tt07", "echo", []),
        ("tt07", "foxtrot", []),
    ]
]


def test_wide_sample_reports_shuttles_distribution_and_reasons(tmp_path, monkeypatch):
    a, b, c, d, e, f = WIDE_PROJECTS
    for project in (a, b, c):
        cache_project(tmp_path, project, shuttle="tt06")
    for project in (d, e):
        cache_project(tmp_path, project, shuttle="tt07")
    cache_project(
        tmp_path, f, shuttle="tt07", excluded=True, reason="source fetch failed: 404"
    )
    sample = tmp_path / "wide.json"
    sample.write_text(
        json.dumps(
            {
                "id": "sky130-wide",
                "shuttles": ["tt06", "tt07"],
                "projects": WIDE_PROJECTS,
            }
        )
    )
    result = run_fixture(
        tmp_path,
        monkeypatch,
        {
            a["macro"]: (0, report(a, count=10, area=100.0)),
            c["macro"]: (1, {"error": {"message": "syntax error"}}),
            d["macro"]: (0, report(d, count=30, area=300.0)),
            e["macro"]: (0, report(e, count=20, area=200.0)),
        },
        sample=sample,
    )
    assert (result["total"], result["measured"], result["excluded"]) == (6, 3, 3)
    assert result["shuttles"] == ["tt06", "tt07"] and "shuttle" not in result
    assert result["distribution"] == {
        "instance_count": {
            "n": 3,
            "min": 10,
            "q1": 15.0,
            "median": 20.0,
            "q3": 25.0,
            "max": 30,
        },
        "area_um2": {
            "n": 3,
            "min": 100.0,
            "q1": 150.0,
            "median": 200.0,
            "q3": 250.0,
            "max": 300.0,
        },
    }
    assert result["exclusions_by_reason"] == {
        "analog pins declared": 1,
        "pinned archive unavailable": 1,
        "synthesis failed": 1,
    }
    assert [(row["shuttle"], row["author"]) for row in result["designs"]] == [
        (project["shuttle"], project["author"]) for project in WIDE_PROJECTS
    ]
    rows = {row["macro"]: row for row in result["designs"]}
    assert rows[a["macro"]]["license"] == LICENSE
    assert rows[a["macro"]]["tiles"] == "1x1"
    assert rows[b["macro"]]["exclusion_reason"] == "analog pins declared: [5, 0]"
    assert (
        rows[b["macro"]]["license"] == LICENSE
        and "instance_count" not in rows[b["macro"]]
    )
    assert "syntax error" in rows[c["macro"]]["exclusion_reason"]
    assert rows[f["macro"]]["license"] == LICENSE  # carried from the manifest
    assert "source_sha256" not in rows[f["macro"]]
    assert rows[f["macro"]]["exclusion_reason"] == "source fetch failed: 404"


def test_write_request_names_a_missing_source_and_a_missing_top(tmp_path, monkeypatch):
    a, b, _, _ = PROJECTS
    cache_project(tmp_path, a, sources=("absent.v", "top.v"))
    cache_project(tmp_path, b, info={"project": {"source_files": ["top.v"]}})
    result = run_fixture(tmp_path, monkeypatch, {})
    reasons = {row["macro"]: row["exclusion_reason"] for row in result["designs"]}
    assert reasons[a["macro"]] == "declared source missing from archive: src/absent.v"
    assert reasons[b["macro"]] == "info.yaml must declare top_module"
    assert all("instance_count" not in row for row in result["designs"])


@pytest.mark.parametrize("project", [None, []])
def test_metadata_exclusions_allow_later_measurement(tmp_path, monkeypatch, project):
    invalid, no_top, no_sources, valid = PROJECTS
    cache_project(tmp_path, invalid, info={"project": project})
    cache_project(tmp_path, no_top, info={"project": {"top_module": " "}})
    cache_project(tmp_path, no_sources, sources=())
    cache_project(tmp_path, valid)
    sample = tmp_path / "sample.json"
    sample.write_text(
        json.dumps({"id": "tt06", "shuttles": ["tt06"], "projects": PROJECTS})
    )
    responses = {valid["macro"]: (0, report(valid))}
    result = run_fixture(tmp_path, monkeypatch, responses, sample)
    assert [row.get("exclusion_reason") for row in result["designs"]] == [
        "info.yaml must contain a project mapping",
        "info.yaml must declare top_module",
        "info.yaml must declare source_files",
        None,
    ]
    assert result["designs"][-1]["instance_count"] == 53
    assert result["exclusions_by_reason"] == {
        "invalid project metadata": 1,
        "no top module in project metadata": 1,
        "no source files in project metadata": 1,
    }


def test_untrusted_source_path_and_corrupt_blob(tmp_path, monkeypatch):
    a, b, *_ = PROJECTS
    cache_project(tmp_path, a, sources=["../escape.v"])
    manifest = json.loads(cache_project(tmp_path, b).read_text())
    (tmp_path / "blobs" / manifest["artifacts"]["sources"]["sha256"]).write_bytes(
        b"bad"
    )
    result = run_fixture(tmp_path, monkeypatch, {})
    assert result["excluded"] == result["total"] == 4
    assert "source" in result["designs"][0]["exclusion_reason"].lower()
    assert "sha256" in result["designs"][1]["exclusion_reason"].lower()


def test_malformed_report_leaves_later_measurement_intact(tmp_path, monkeypatch):
    first, second, *_ = PROJECTS
    cache_project(tmp_path, first)
    cache_project(tmp_path, second)
    result = run_fixture(
        tmp_path,
        monkeypatch,
        {first["macro"]: (0, []), second["macro"]: (0, report(second))},
    )
    assert "report" in result["designs"][0]["exclusion_reason"]
    assert result["designs"][1]["instance_count"] == 53


@pytest.mark.parametrize(
    "banner",
    [
        "UC Berkeley, ABC 1.01 (compiled Nov 19 2026 03:14:20)",
        "UC Berkeley, ABC 1.01 (compiled Nov 22 2026 07:08:28)",
        "UC Berkeley, ABC 1.01",
    ],
)
def test_tool_builds_pins_the_abc_version_not_the_binary(monkeypatch, tmp_path, banner):
    tool_builds, commands, resolved = tool_builds_fixture(monkeypatch, tmp_path, banner)
    assert tool_builds() == {"yosys": "Yosys 0.67", "abc": "UC Berkeley, ABC 1.01"}
    assert commands == [
        [str(resolved), "-V"],
        [str(resolved.with_name("yosys-abc")), "-c", "version"],
    ]


def test_tool_builds_rejects_a_banner_that_is_only_a_compile_stamp(
    monkeypatch, tmp_path
):
    tool_builds, _, _ = tool_builds_fixture(
        monkeypatch, tmp_path, "(compiled Nov 19 2026 03:14:20)"
    )
    with pytest.raises(ValueError, match="could not identify abc build"):
        tool_builds()


@pytest.mark.parametrize(
    "fields, reason",
    [
        ({"cells_without_area": ["hard_ip"]}, "hard_ip"),
        (
            {"warnings": {"by_category": {"macro_area_excluded": 1}}},
            "macro_area_excluded",
        ),
        ({"area_um2": -1}, "invalid"),
        ({"area_um2": True}, "invalid"),
        ({"warnings": None}, "invalid synthesis warning summary"),
    ],
)
def test_partial_area_excludes_only_that_design(tmp_path, monkeypatch, fields, reason):
    first, second = PROJECTS[:2]
    for project in (first, second):
        cache_project(tmp_path, project)
    # run_fixture supplies the subprocess results keyed by the requested top.
    result = run_fixture(
        tmp_path,
        monkeypatch,
        {
            first["macro"]: (0, {**report(first), **fields}),
            second["macro"]: (0, {**report(second), "area_um2": 0}),
        },
    )
    assert reason in result["designs"][0]["exclusion_reason"]
    assert "area_um2" not in result["designs"][0]
    assert result["designs"][1]["area_um2"] == 0
