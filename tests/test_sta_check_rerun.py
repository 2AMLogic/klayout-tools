"""Tests for ``klt sta --check`` / ``--rerun`` (issue #5841).

Cheap mode re-hashes the request's geometry source and liberty(ies) against a
committed report's recorded digests; full mode re-runs the analysis (OpenROAD
stubbed, as ``test_post_route_sta.py`` does) and diffs verdict-bearing fields.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import post_route_sta
from klayout_tools.cli import main
from klayout_tools.post_route_sta_verify import (
    _canonicalize_sta_report_for_rerun_diff,
)
from test_post_route_sta import (
    _base_request,
    _setup_multi_corner_env,
    _setup_success_env,
    _stub_openroad_matrix,
    _stub_openroad_multi_corner,
    _stub_openroad_success,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _commit_report(tmp_path: Path, capsys, request_path: str) -> str:
    """Run ``klt sta`` and commit its JSON report, as a downstream repo would."""
    assert main(["sta", request_path, "--format", "json"]) == 0
    path = tmp_path / "committed.json"
    path.write_text(capsys.readouterr().out, encoding="utf-8")
    return str(path)


def _verify(capsys, request_path: str, report_path: str, *flags: str):
    code = main(
        ["sta", request_path, "--check", report_path, "--format", "json", *flags]
    )
    return code, json.loads(capsys.readouterr().out)


def _edit_report(report_path: str, mutate) -> None:
    data = json.loads(Path(report_path).read_text(encoding="utf-8"))
    mutate(data)
    Path(report_path).write_text(json.dumps(data), encoding="utf-8")


def _find_lib(tmp_path: Path, corner: str) -> Path:
    (lib,) = (tmp_path / "install").rglob(f"*__{corner}.lib")
    return lib


# --------------------------------------------------------------------------- #
# --check (cheap mode)
# --------------------------------------------------------------------------- #


def test_check_match_exits_zero(tmp_path, monkeypatch, capsys):
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    report = _commit_report(tmp_path, capsys, request_path)

    code, out = _verify(capsys, request_path, report)

    assert code == 0
    assert out["mode"] == "check"
    assert out["status"] == "match"
    assert [c["field"] for c in out["checks"]] == [
        "provenance.input.content_hash",
        "provenance.deck.content_hash",
        "provenance.request_sha256",
    ]
    assert all(c["match"] for c in out["checks"])


def test_check_does_not_run_openroad(tmp_path, monkeypatch, capsys):
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    report = _commit_report(tmp_path, capsys, request_path)

    def boom(*args, **kwargs):
        raise AssertionError("--check must not invoke openroad")

    monkeypatch.setattr(post_route_sta.subprocess, "run", boom)

    code, out = _verify(capsys, request_path, report)

    assert code == 0 and out["status"] == "match"


def test_check_drifted_geometry_names_input_hash(tmp_path, monkeypatch, capsys):
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    report = _commit_report(tmp_path, capsys, request_path)
    (tmp_path / "top.def").write_text("# edited def\n", encoding="utf-8")

    code, out = _verify(capsys, request_path, report)

    assert code == 3
    assert out["status"] == "drifted"
    moved = [c["field"] for c in out["checks"] if not c["match"]]
    assert moved == ["provenance.input.content_hash"]


def test_check_drifted_liberty_names_deck_hash(tmp_path, monkeypatch, capsys):
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    report = _commit_report(tmp_path, capsys, request_path)
    with _find_lib(tmp_path, "tt_025C_1v80").open("a", encoding="utf-8") as handle:
        handle.write("/* edited */\n")

    code, out = _verify(capsys, request_path, report)

    assert code == 3
    moved = [c["field"] for c in out["checks"] if not c["match"]]
    assert moved == ["provenance.deck.content_hash"]


def test_check_verilog_mode_without_def(tmp_path, monkeypatch, capsys):
    _setup_success_env(tmp_path, monkeypatch)
    (tmp_path / "top.v").write_text("module top; endmodule\n", encoding="utf-8")
    request = _base_request(verilog="top.v", hdl_toplevel="top")
    del request["def"]
    request_path = _write_request(tmp_path / "request.json", request)
    _stub_openroad_success(monkeypatch)
    report = _commit_report(tmp_path, capsys, request_path)

    code, out = _verify(capsys, request_path, report)
    assert code == 0 and out["status"] == "match"

    (tmp_path / "top.v").write_text("module top; wire x; endmodule\n", encoding="utf-8")
    code, out = _verify(capsys, request_path, report)
    assert code == 3
    assert [c["field"] for c in out["checks"] if not c["match"]] == [
        "provenance.input.content_hash"
    ]


def test_check_multi_corner_names_the_moved_corner(tmp_path, monkeypatch, capsys):
    request_path = _setup_multi_corner_env(tmp_path, monkeypatch)
    _stub_openroad_multi_corner(monkeypatch)
    report = _commit_report(tmp_path, capsys, request_path)

    code, out = _verify(capsys, request_path, report)
    assert code == 0
    assert [c["field"] for c in out["checks"]] == [
        "provenance.input.content_hash",
        "corners[tt_025C_1v80].deck.content_hash",
        "corners[ss_100C_1v60].deck.content_hash",
        "provenance.request_sha256",
    ]

    with _find_lib(tmp_path, "ss_100C_1v60").open("a", encoding="utf-8") as handle:
        handle.write("/* edited */\n")
    code, out = _verify(capsys, request_path, report)
    assert code == 3
    assert [c["field"] for c in out["checks"] if not c["match"]] == [
        "corners[ss_100C_1v60].deck.content_hash"
    ]


def test_check_map_spef_without_pdk_corners(tmp_path, monkeypatch, capsys):
    request = _setup_success_env(
        tmp_path, monkeypatch, spef={"min": "fast.spef", "max": "slow.spef"}
    )
    for name in ("fast.spef", "slow.spef"):
        (tmp_path / name).write_text("*D_NET clk 0.01\n*END\n")
    _stub_openroad_matrix(monkeypatch)
    report = _commit_report(tmp_path, capsys, request)
    fields = [
        f"corners[tt_025C_1v80,{axis}].deck.content_hash" for axis in ("min", "max")
    ]

    code, result = _verify(capsys, request, report)
    assert code == 0
    # The SPEF digests (#9588), then the request digest (#11143), follow every
    # pre-existing entry, which keep their positions.
    assert [c["field"] for c in result["checks"]] == [
        "provenance.input.content_hash",
        *fields,
        *(f"corners[tt_025C_1v80,{axis}].spef_content_hash" for axis in ("min", "max")),
        "provenance.request_sha256",
    ]

    with _find_lib(tmp_path, "tt_025C_1v80").open("a") as stream:
        stream.write("/* edited */\n")
    code, result = _verify(capsys, request, report)
    assert code == 3 and result["status"] == "drifted"
    assert [c["field"] for c in result["checks"] if not c["match"]] == fields


@pytest.mark.parametrize("damage", ["hash", "missing_entry", "removed_axis"])
def test_check_map_spef_names_only_the_affected_entry(
    tmp_path, monkeypatch, capsys, damage
):
    request = _setup_success_env(
        tmp_path, monkeypatch, spef={"min": "x.spef", "max": "x.spef"}
    )
    (tmp_path / "x.spef").write_text("*D_NET clk 0.01\n*END\n")
    _stub_openroad_matrix(monkeypatch)
    report = _commit_report(tmp_path, capsys, request)
    if damage == "hash":
        _edit_report(
            report, lambda d: d["corners"][0]["deck"].update(content_hash=None)
        )
    elif damage == "missing_entry":
        _edit_report(report, lambda d: d["corners"].pop(0))
    else:
        _edit_report(request, lambda d: d["spef"].pop("min"))
    code, result = _verify(capsys, request, report)
    assert code == 3 and result["status"] == "drifted"
    cell = "corners[tt_025C_1v80,min]"
    # A report entry that is gone has neither digest to confirm; a removed
    # request axis is named by its deck entry alone (no SPEF left to hash).
    expected = {
        "hash": [f"{cell}.deck.content_hash"],
        "missing_entry": [f"{cell}.deck.content_hash", f"{cell}.spef_content_hash"],
        # Editing the request moves its own digest too (#11143).
        "removed_axis": [f"{cell}.deck.content_hash", "provenance.request_sha256"],
    }[damage]
    assert [c["field"] for c in result["checks"] if not c["match"]] == expected


@pytest.mark.parametrize("scalar", [False, True], ids=["list", "scalar"])
def test_check_names_corner_removed_from_request(tmp_path, monkeypatch, capsys, scalar):
    request_path = _setup_multi_corner_env(tmp_path, monkeypatch)
    _stub_openroad_multi_corner(monkeypatch)
    report = _commit_report(tmp_path, capsys, request_path)
    request = Path(request_path)
    data = json.loads(request.read_text())
    removed = data["pdk"]["corners"].pop()
    if scalar:
        data["pdk"]["corner"] = data["pdk"].pop("corners")[0]
    request.write_text(json.dumps(data))

    code, result = _verify(capsys, request_path, report)
    assert code == 3
    moved = {check["field"]: check for check in result["checks"] if not check["match"]}
    field = f"corners[{removed}].deck.content_hash"
    expected = {field, "provenance.request_sha256"}
    if scalar:
        expected.add("provenance.deck.content_hash")
    assert set(moved) == expected
    assert moved[field]["expected"] is not None
    assert moved[field]["actual"] is None


def test_check_rejects_unknown_request_field_like_fresh_run(
    tmp_path, monkeypatch, capsys
):
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    report = _commit_report(tmp_path, capsys, request_path)
    request = json.loads(Path(request_path).read_text())
    request["netlsit"] = "other.v"
    Path(request_path).write_text(json.dumps(request))

    assert main(["sta", request_path, "--format", "json"]) == 1
    fresh_error = capsys.readouterr().err
    assert "unknown field" in fresh_error and "netlsit" in fresh_error
    assert main(["sta", request_path, "--check", report, "--format", "json"]) == 1
    assert capsys.readouterr().err == fresh_error


def test_check_refuses_conflicting_corner_selectors(tmp_path, monkeypatch, capsys):
    request_path = _setup_multi_corner_env(tmp_path, monkeypatch)
    _stub_openroad_multi_corner(monkeypatch)
    report = _commit_report(tmp_path, capsys, request_path)
    request = Path(request_path)
    data = json.loads(request.read_text())
    data["pdk"]["corner"] = data["pdk"]["corners"][0]
    request.write_text(json.dumps(data))

    code = main(["sta", request_path, "--check", report, "--format", "json"])
    assert code == 1
    assert "mutually exclusive" in capsys.readouterr().err


def test_check_null_recorded_hash_never_matches(tmp_path, monkeypatch, capsys):
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    report = _commit_report(tmp_path, capsys, request_path)
    _edit_report(
        report, lambda d: d["provenance"]["input"].__setitem__("content_hash", None)
    )

    code, out = _verify(capsys, request_path, report)

    assert code == 3
    assert out["checks"][0]["match"] is False


def test_check_multi_corner_missing_corner_entry_never_matches(
    tmp_path, monkeypatch, capsys
):
    request_path = _setup_multi_corner_env(tmp_path, monkeypatch)
    _stub_openroad_multi_corner(monkeypatch)
    report = _commit_report(tmp_path, capsys, request_path)
    _edit_report(report, lambda d: d["corners"].pop())

    code, out = _verify(capsys, request_path, report)

    assert code == 3
    assert [c["field"] for c in out["checks"] if not c["match"]] == [
        "corners[ss_100C_1v60].deck.content_hash"
    ]


def test_check_missing_or_unparseable_report_is_a_clean_error(
    tmp_path, monkeypatch, capsys
):
    request_path = _setup_success_env(tmp_path, monkeypatch)

    assert main(["sta", request_path, "--check", str(tmp_path / "nope.json")]) == 1
    assert "file not found" in capsys.readouterr().err

    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    assert main(["sta", request_path, "--check", str(bad)]) == 1
    assert "not valid JSON" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# --rerun (full mode)
# --------------------------------------------------------------------------- #


def test_rerun_without_check_is_exit_one(tmp_path, monkeypatch, capsys):
    request_path = _setup_success_env(tmp_path, monkeypatch)

    assert main(["sta", request_path, "--rerun"]) == 1
    assert "--rerun requires --check" in capsys.readouterr().err


def test_rerun_verifies_clean_despite_per_run_bookkeeping(
    tmp_path, monkeypatch, capsys
):
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch, version="26Q3-771-gdeadbeef")
    report = _commit_report(tmp_path, capsys, request_path)
    committed = json.loads(Path(report).read_text(encoding="utf-8"))

    # The next run gets a new engine_log.invocation_id by construction; make
    # the version echoes differ too (a newer openroad, a newer klayout).
    _stub_openroad_success(monkeypatch, version="26Q4-1-gcafef00d")
    _edit_report(
        report,
        lambda d: d["provenance"].__setitem__("klayout_version", "0.30.0-old"),
    )

    code, out = _verify(capsys, request_path, report, "--rerun")

    assert code == 0
    assert out["mode"] == "rerun" and out["status"] == "match"
    assert out["drift"] == []
    assert (
        out["fresh"]["engine_log"]["invocation_id"]
        != committed["engine_log"]["invocation_id"]
    )
    assert out["fresh"]["engine_version"] != committed["engine_version"]


def test_rerun_verifies_unmodified_repo_relative_def(tmp_path, monkeypatch, capsys):
    (tmp_path / ".git").mkdir()
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    report = _commit_report(tmp_path, capsys, request_path)
    committed = json.loads(Path(report).read_text(encoding="utf-8"))
    assert committed["def_path"] == {"path": "top.def", "scope": "repo"}

    code, out = _verify(capsys, request_path, report, "--rerun")

    assert code == 0
    assert out["status"] == "match"
    assert out["drift"] == []


def test_rerun_multi_corner_verifies_clean(tmp_path, monkeypatch, capsys):
    request_path = _setup_multi_corner_env(tmp_path, monkeypatch)
    _stub_openroad_multi_corner(monkeypatch)
    report = _commit_report(tmp_path, capsys, request_path)

    code, out = _verify(capsys, request_path, report, "--rerun")

    assert code == 0 and out["drift"] == []


def test_rerun_doctored_report_never_false_passes(tmp_path, monkeypatch, capsys):
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    report = _commit_report(tmp_path, capsys, request_path)
    _edit_report(report, lambda d: d.__setitem__("worst_slack_ns", 9.99))

    code, out = _verify(capsys, request_path, report, "--rerun")

    assert code == 3
    assert out["status"] == "drifted"
    assert [d["field"] for d in out["drift"]] == ["worst_slack_ns"]


def test_rerun_doctored_multi_corner_names_corner_field(tmp_path, monkeypatch, capsys):
    request_path = _setup_multi_corner_env(tmp_path, monkeypatch)
    _stub_openroad_multi_corner(monkeypatch)
    report = _commit_report(tmp_path, capsys, request_path)
    _edit_report(report, lambda d: d["corners"][1].__setitem__("worst_slack_ns", 1.0))

    code, out = _verify(capsys, request_path, report, "--rerun")

    assert code == 3
    assert [d["field"] for d in out["drift"]] == ["corners.1.worst_slack_ns"]


def test_rerun_input_path_envelope_is_compared(tmp_path, monkeypatch, capsys):
    """Both sides carry the same `{path, scope}` envelope shape, so a path
    that really changed is drift -- not silently normalized away."""
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    report = _commit_report(tmp_path, capsys, request_path)
    _edit_report(
        report,
        lambda d: d["def_path"].update({"path": "other/top.def", "scope": "repo"}),
    )

    code, out = _verify(capsys, request_path, report, "--rerun")

    assert code == 3
    assert [d["field"] for d in out["drift"]] == ["def_path.path", "def_path.scope"]


@pytest.mark.parametrize(
    "setup", [_setup_success_env, _setup_multi_corner_env], ids=["single", "corners"]
)
@pytest.mark.parametrize(
    ("constraint", "applied", "recorded", "field"),
    [
        ("input_delays", {"max_ns": 0.5}, {"max_ns": 0.2}, "engine_log.max_ns"),
        ("output_delays", {"max_ns": 0.5}, {"max_ns": 0.2}, "engine_log.max_ns"),
        ("output_loads", 0.05, 0.02, "engine_log"),
    ],
)
def test_rerun_compares_a_port_named_engine_log(
    tmp_path, monkeypatch, capsys, setup, constraint, applied, recorded, field
):
    """The ``io_constraints`` maps are keyed by port name, so a port may share
    its name with a bookkeeping field without becoming bookkeeping."""
    constraints = {
        "clock_port": "clk",
        "clock_period_ns": 2.0,
        constraint: {"engine_log": applied},
    }
    request_path = setup(tmp_path, monkeypatch, constraints=constraints)
    _stub_openroad_multi_corner(monkeypatch)
    report = _commit_report(tmp_path, capsys, request_path)

    code, out = _verify(capsys, request_path, report, "--rerun")
    assert code == 0 and out["drift"] == []

    _edit_report(
        report,
        lambda d: d["io_constraints"][constraint].__setitem__("engine_log", recorded),
    )
    code, out = _verify(capsys, request_path, report, "--rerun")

    assert code == 3
    assert out["status"] == "drifted"
    assert [d["field"] for d in out["drift"]] == [
        f"io_constraints.{constraint}.{field}"
    ]


def test_rerun_canonicalizer_drops_only_run_scoped_bookkeeping():
    sdf = {"path": "a.sdf", "scope": "repo", "content_hash": "sha256:x"}
    ports = {"output_loads": {"engine_log": 0.05}}
    report = {
        "engine_log": {"invocation_id": "u1"},
        "io_constraints": ports,
        "sdf": dict(sdf),
        "corners": [
            {"corner": "tt", "engine_log": {"invocation_id": "u2"}, "sdf": dict(sdf)},
            {"corner": "ss", "worst_slack_ns": -1.0, "sdf": None},
        ],
    }

    assert _canonicalize_sta_report_for_rerun_diff(report) == {
        "io_constraints": ports,
        "sdf": {"path": "a.sdf", "scope": "repo"},
        "corners": [
            {"corner": "tt", "sdf": {"path": "a.sdf", "scope": "repo"}},
            {"corner": "ss", "worst_slack_ns": -1.0, "sdf": None},
        ],
    }
