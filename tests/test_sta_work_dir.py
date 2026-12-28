"""``klt sta --work-dir`` (issue #10184): the caller picks where the run
writes, and the request's own directory stays untouched.

Every case keeps three directories apart -- the caller's cwd, the request's
directory and the work directory -- and checks the files on disk as well as
the JSON. OpenROAD is stubbed exactly as ``test_post_route_sta.py`` does. The
request directory holds only the request and its inputs (the PDK install and
``HOME`` live elsewhere), so "untouched" is an exact listing comparison.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space
from klayout_tools.cli import main
from klayout_tools.post_route_sta_verify import (
    _canonicalize_sta_report_for_rerun_diff,
)
from test_post_route_sta import (
    _base_request,
    _make_pdk_install,
    _stub_openroad_multi_corner,
    _stub_openroad_success,
    _verilog_base_request,
    _wrap_openroad_with_sdf_writer,
    _write,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_CORNERS = ("tt_025C_1v80", "ss_100C_1v60")
_EXTERNAL = {"path": None, "scope": "external"}
#: Every path-valued field of an ``engine_log`` record.
_SIX = (
    "script_path",
    "metrics_path",
    "directory",
    "stdout_path",
    "stderr_path",
    "metadata_path",
)
_LOG_FILES = {"stdout.log", "stderr.log", "invocation.json"}
_REQUEST_DIR = {"request.json", "top.def"}


def _checkout(root: Path) -> Path:
    """A directory ``find_repo_root`` recognises (a ``.git`` entry is all it
    checks)."""
    root.mkdir(parents=True, exist_ok=True)
    (root / ".git").mkdir()
    return root


def _listing(directory: Path) -> set[str]:
    return {str(path.relative_to(directory)) for path in directory.rglob("*")}


def _evidence(
    tmp_path: Path, monkeypatch, *, multi_corner: bool = False, **request_overrides
) -> tuple[Path, str]:
    """``repo/evidence/`` (a checkout) holding only a request and its DEF, with
    the process cwd in a second, unrelated checkout ``caller/``. Returns the
    request directory and the request path."""
    host = tmp_path / "host"
    host.mkdir()
    isolate_pdk_search_space(monkeypatch, host)
    corners = _CORNERS if multi_corner else _CORNERS[:1]
    for corner in corners:
        _make_pdk_install(host / "install", "sky130A", corner=corner)
    monkeypatch.setenv("PDK_ROOT", str(host / "install"))

    evidence = _checkout(tmp_path / "repo") / "evidence"
    evidence.mkdir()
    _write(evidence / "top.def", "# fake routed def\n")
    pdk: dict = {"cell_library": "sky130_fd_sc_hd"}
    pdk.update({"corners": list(corners)} if multi_corner else {"corner": corners[0]})
    request = _write_request(
        evidence / "request.json", _base_request(pdk=pdk, **request_overrides)
    )
    if multi_corner:
        _stub_openroad_multi_corner(monkeypatch)
    else:
        _stub_openroad_success(monkeypatch)
    monkeypatch.chdir(_checkout(tmp_path / "caller"))
    return evidence, request


def _run(capsys, *argv: str) -> tuple[int, dict]:
    code = main(["sta", *argv, "--format", "json"])
    return code, json.loads(capsys.readouterr().out)


def _commit(tmp_path: Path, capsys, *argv: str) -> str:
    """Run ``klt sta`` and keep its JSON report outside all three directories."""
    assert main(["sta", *argv, "--format", "json"]) == 0
    return _write(tmp_path / "committed.json", capsys.readouterr().out)


def _entries(report: dict) -> list[dict]:
    return report.get("corners", [report])


# --------------------------------------------------------------------------- #
# Fresh runs
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("multi_corner", [False, True])
def test_relative_work_dir_is_the_callers_and_leaves_the_request_dir_alone(
    tmp_path, monkeypatch, capsys, multi_corner
):
    evidence, request = _evidence(tmp_path, monkeypatch, multi_corner=multi_corner)

    code, report = _run(capsys, request, "--work-dir", "scratch/sta")

    assert code == 0
    assert _listing(evidence) == _REQUEST_DIR
    # DIR itself, resolved from the caller's cwd -- no `.klt/sta` beneath it.
    work = tmp_path / "caller" / "scratch" / "sta"
    entries = _entries(report)
    scripts = sorted(work.glob("sta_*.tcl"))
    assert len(scripts) == len(entries) == (2 if multi_corner else 1)
    assert len(list(work.glob("*_metrics.json"))) == len(entries)
    assert not (work / ".klt").exists()
    # The request's own inputs still resolve from the request's directory.
    assert report["def_path"] == {"path": "evidence/top.def", "scope": "repo"}
    for script in scripts:
        lines = script.read_text(encoding="utf-8").splitlines()
        assert f"read_def {evidence / 'top.def'}" in lines
    # The work directory is outside the request's repository (it sits in the
    # caller's, which never anchors a report), so every location is withheld
    # and the invocation ID is what finds the logs.
    for entry in entries:
        record = entry["engine_log"]
        for key in _SIX:
            assert record[key] == _EXTERNAL, key
        assert (work / record["script_name"]).is_file()
        logs = work / "openroad-logs" / record["invocation_id"]
        assert {path.name for path in logs.iterdir()} >= _LOG_FILES
    assert len({entry["engine_log"]["invocation_id"] for entry in entries}) == len(
        entries
    )


@pytest.mark.parametrize("multi_corner", [False, True])
def test_work_dir_in_the_request_repo_reports_paths_that_resolve(
    tmp_path, monkeypatch, capsys, multi_corner
):
    evidence, request = _evidence(tmp_path, monkeypatch, multi_corner=multi_corner)
    repo = evidence.parent
    work = repo / "build" / "sta-scratch"

    code, report = _run(capsys, request, "--work-dir", str(work))

    assert code == 0
    assert _listing(evidence) == _REQUEST_DIR
    assert _listing(tmp_path / "caller") == {".git"}
    entries = _entries(report)
    assert len(entries) == (2 if multi_corner else 1)
    for entry in entries:
        record = entry["engine_log"]
        for key in _SIX:
            assert record[key]["scope"] == "repo", key
            assert (repo / record[key]["path"]).exists(), key
        logs = f"build/sta-scratch/openroad-logs/{record['invocation_id']}"
        assert record["script_path"]["path"] == (
            f"build/sta-scratch/{record['script_name']}"
        )
        assert record["directory"]["path"] == logs
        assert record["stdout_path"]["path"] == f"{logs}/stdout.log"
        assert record["metadata_path"]["path"] == f"{logs}/invocation.json"


def test_omitting_the_flag_keeps_the_request_local_layout(
    tmp_path, monkeypatch, capsys
):
    evidence, request = _evidence(tmp_path, monkeypatch)

    code, report = _run(capsys, request)

    assert code == 0
    assert (evidence / ".klt" / "sta" / "sta_top.tcl").is_file()
    assert (evidence / ".klt" / "sta" / "top_metrics.json").is_file()
    assert report["engine_log"]["script_path"] == {
        "path": "evidence/.klt/sta/sta_top.tcl",
        "scope": "repo",
    }
    assert _listing(tmp_path / "caller") == {".git"}


def test_sdf_is_written_to_the_work_dir(tmp_path, monkeypatch, capsys):
    evidence, request = _evidence(tmp_path, monkeypatch, spef="top.spef", sdf=True)
    _write(evidence / "top.spef", "*D_NET clk 0.01\n*END\n")
    _stub_openroad_success(monkeypatch, spef_check=(1, 1, 1, 1))
    scripts = _wrap_openroad_with_sdf_writer(monkeypatch)
    work = evidence.parent / "build" / "sta"

    code, report = _run(capsys, request, "--work-dir", str(work))

    assert code == 0
    assert _listing(evidence) == _REQUEST_DIR | {"top.spef"}
    assert (work / "top.tt_025C_1v80.sdf").is_file()
    assert report["sdf"]["path"] == "build/sta/top.tt_025C_1v80.sdf"
    assert report["sdf"]["scope"] == "repo"
    # The relative `spef` is the request directory's, not the caller's.
    assert report["spef_path"] == {"path": "evidence/top.spef", "scope": "repo"}
    assert f"read_spef {evidence / 'top.spef'}" in scripts[0].splitlines()


def test_verilog_input_still_resolves_from_the_request_dir(
    tmp_path, monkeypatch, capsys
):
    evidence, request = _evidence(tmp_path, monkeypatch)
    _write(evidence / "top.v", "module top(input clk); endmodule\n")
    _write_request(Path(request), _verilog_base_request())

    code, report = _run(capsys, request, "--work-dir", "scratch")

    assert code == 0
    assert _listing(evidence) == _REQUEST_DIR | {"top.v"}
    assert report["verilog_path"] == {"path": "evidence/top.v", "scope": "repo"}
    script = tmp_path / "caller" / "scratch" / "sta_top.tcl"
    lines = script.read_text(encoding="utf-8").splitlines()
    assert f"read_verilog {evidence / 'top.v'}" in lines


def test_empty_work_dir_is_a_usage_error(tmp_path, monkeypatch, capsys):
    """An unset shell variable must not silently fall back to either the
    caller's cwd or the request's directory."""
    evidence, request = _evidence(tmp_path, monkeypatch)

    with pytest.raises(SystemExit) as exc_info:
        main(["sta", request, "--work-dir", ""])

    assert exc_info.value.code == 2
    assert "--work-dir" in capsys.readouterr().err
    assert _listing(evidence) == _REQUEST_DIR
    assert _listing(tmp_path / "caller") == {".git"}


def test_uncreatable_work_dir_is_a_clean_error(tmp_path, monkeypatch, capsys):
    evidence, request = _evidence(tmp_path, monkeypatch)
    _write(tmp_path / "caller" / "taken", "a file, not a directory\n")

    assert main(["sta", request, "--work-dir", "taken/sta", "--format", "json"]) == 1

    error = json.loads(capsys.readouterr().err)["error"]
    assert "could not create output directory" in error["message"]
    assert _listing(evidence) == _REQUEST_DIR


# --------------------------------------------------------------------------- #
# --check / --rerun
# --------------------------------------------------------------------------- #


def test_check_rerun_launches_sta_in_the_work_dir(tmp_path, monkeypatch, capsys):
    evidence, request = _evidence(tmp_path, monkeypatch)
    report = _commit(tmp_path, capsys, request, "--work-dir", "first")

    code, out = _run(
        capsys, request, "--check", report, "--rerun", "--work-dir", "second"
    )

    assert code == 0
    assert out["mode"] == "rerun" and out["status"] == "match"
    assert out["drift"] == []
    second = tmp_path / "caller" / "second"
    record = out["fresh"]["engine_log"]
    assert (second / "sta_top.tcl").is_file()
    logs = second / "openroad-logs" / record["invocation_id"]
    assert {path.name for path in logs.iterdir()} >= _LOG_FILES
    assert _listing(evidence) == _REQUEST_DIR


def test_plain_check_creates_no_scratch_directory(tmp_path, monkeypatch, capsys):
    evidence, request = _evidence(tmp_path, monkeypatch)
    report = _commit(tmp_path, capsys, request, "--work-dir", "first")
    caller = _listing(tmp_path / "caller")

    code, out = _run(capsys, request, "--check", report, "--work-dir", "unused")

    assert code == 0
    assert out["mode"] == "check" and out["status"] == "match"
    assert _listing(tmp_path / "caller") == caller
    assert not (tmp_path / "caller" / "unused").exists()
    assert _listing(evidence) == _REQUEST_DIR


@pytest.mark.parametrize("multi_corner", [False, True])
def test_relocated_rerun_matches_a_report_committed_from_the_default_layout(
    tmp_path, monkeypatch, capsys, multi_corner
):
    """The SDF is one of the files the run writes, so its reported location
    moves with ``--work-dir``. That move is the caller's choice for this run,
    not drift in the evidence."""
    evidence, request = _evidence(
        tmp_path, monkeypatch, multi_corner=multi_corner, spef="top.spef", sdf=True
    )
    _write(evidence / "top.spef", "*D_NET clk 0.01\n*END\n")
    if not multi_corner:
        _stub_openroad_success(monkeypatch, spef_check=(1, 1, 1, 1))
    _wrap_openroad_with_sdf_writer(monkeypatch)
    report = _commit(tmp_path, capsys, request)
    committed = json.loads(Path(report).read_text(encoding="utf-8"))
    for entry in _entries(committed):
        assert entry["sdf"]["path"].startswith("evidence/.klt/sta/top.")

    code, out = _run(
        capsys, request, "--check", report, "--rerun", "--work-dir", "scratch"
    )

    assert code == 0
    assert out["status"] == "match" and out["drift"] == []
    scratch = tmp_path / "caller" / "scratch"
    assert len(list(scratch.glob("top.*.sdf"))) == (2 if multi_corner else 1)
    for entry in _entries(out["fresh"]):
        assert entry["sdf"]["scope"] == "external"


def test_relocated_rerun_matches_with_a_bound_macro_lef(tmp_path, monkeypatch, capsys):
    """A LEF master bound to a different netlist name is materialized in the
    work directory; its location moves, its name and bytes do not."""
    evidence, request = _evidence(
        tmp_path, monkeypatch, macros=[{"lef": "vendor.lef", "cell": "Y"}]
    )
    _write(evidence / "vendor.lef", "MACRO X\n  CLASS BLOCK ;\nEND X\nEND LIBRARY\n")
    report = _commit(tmp_path, capsys, request)
    (binding,) = json.loads(Path(report).read_text(encoding="utf-8"))["provenance"][
        "derived_macro_lefs"
    ]
    assert binding["path"] == f"evidence/.klt/sta/{binding['filename']}"

    code, out = _run(
        capsys, request, "--check", report, "--rerun", "--work-dir", "scratch"
    )

    assert code == 0
    assert out["status"] == "match" and out["drift"] == []
    (fresh,) = out["fresh"]["provenance"]["derived_macro_lefs"]
    assert (fresh["path"], fresh["scope"]) == (None, "external")
    assert (tmp_path / "caller" / "scratch" / fresh["filename"]).is_file()
    assert (fresh["filename"], fresh["content_hash"]) == (
        binding["filename"],
        binding["content_hash"],
    )


def test_rerun_without_the_flag_still_compares_output_locations(
    tmp_path, monkeypatch, capsys
):
    """The relocation allowance is opt-in: a plain ``--rerun`` keeps comparing
    ``sdf.path``/``sdf.scope`` exactly as before."""
    evidence, request = _evidence(tmp_path, monkeypatch, spef="top.spef", sdf=True)
    _write(evidence / "top.spef", "*D_NET clk 0.01\n*END\n")
    _stub_openroad_success(monkeypatch, spef_check=(1, 1, 1, 1))
    _wrap_openroad_with_sdf_writer(monkeypatch)
    report = _commit(tmp_path, capsys, request, "--work-dir", "elsewhere")

    code, out = _run(capsys, request, "--check", report, "--rerun")

    assert code == 3
    assert [entry["field"] for entry in out["drift"]] == ["sdf.path", "sdf.scope"]


def test_relocated_canonicalizer_drops_only_output_locations():
    sdf = {"path": "a.sdf", "scope": "repo", "content_hash": "sha256:x"}
    lef = {
        "path": "a.lef",
        "scope": "repo",
        "filename": "a.lef",
        "content_hash": "sha256:y",
    }
    report = {
        "def_path": {"path": "top.def", "scope": "repo"},
        "sdf": {**sdf, "time_unit": "ns"},
        "provenance": {
            "deck": {"path": {"path": None, "scope": "external"}},
            "derived_macro_lefs": [dict(lef)],
        },
        "corners": [
            {"corner": "tt", "sdf": dict(sdf)},
            {"corner": "ss", "sdf": None},
        ],
    }

    assert _canonicalize_sta_report_for_rerun_diff(report, relocated=True) == {
        "def_path": {"path": "top.def", "scope": "repo"},
        "sdf": {"time_unit": "ns"},
        "provenance": {
            "deck": {"path": {"path": None, "scope": "external"}},
            "derived_macro_lefs": [
                {"filename": "a.lef", "content_hash": "sha256:y"},
            ],
        },
        "corners": [
            {"corner": "tt", "sdf": {}},
            {"corner": "ss", "sdf": None},
        ],
    }
