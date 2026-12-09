"""Tests for ``klt sta --check`` / ``--rerun`` (issue #5841).

Cheap mode re-hashes the request's geometry source and liberty(ies) against a
committed report's recorded digests; full mode re-runs the analysis (OpenROAD
stubbed, as ``test_post_route_sta.py`` does) and diffs verdict-bearing fields.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import _sta_spef_inputs, post_route_sta
from klayout_tools.cli import main
from klayout_tools.post_route_sta_verify import (
    _canonicalize_sta_report_for_rerun_diff,
)
from test_post_route_sta import (
    _base_request,
    _setup_matrix_env,
    _setup_multi_corner_env,
    _setup_success_env,
    _sha256_of,
    _spef_text,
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
    # The SPEF digests (#9588) follow every pre-existing entry, which keep
    # their positions.
    assert [c["field"] for c in result["checks"]] == [
        "provenance.input.content_hash",
        *fields,
        *(f"corners[tt_025C_1v80,{axis}].spef_content_hash" for axis in ("min", "max")),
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
        "removed_axis": [f"{cell}.deck.content_hash"],
    }[damage]
    assert [c["field"] for c in result["checks"] if not c["match"]] == expected


# --------------------------------------------------------------------------- #
# --check: the caller-supplied SPEF digest(s) (#9588)
# --------------------------------------------------------------------------- #


def _forbid_openroad(monkeypatch) -> None:
    def boom(*args, **kwargs):
        raise AssertionError("--check must not invoke openroad")

    monkeypatch.setattr(post_route_sta.subprocess, "run", boom)


def _moved(out: dict) -> list[str]:
    return [c["field"] for c in out["checks"] if not c["match"]]


@pytest.mark.parametrize("shared", [False, True], ids=["one_corner", "shared"])
def test_check_scalar_spef_is_one_entry_and_names_only_itself(
    tmp_path, monkeypatch, capsys, shared
):
    spef = tmp_path / "top.spef"
    spef.write_text(_spef_text("clk"), encoding="utf-8")
    if shared:
        request = _setup_multi_corner_env(tmp_path, monkeypatch, spef="top.spef")
        _stub_openroad_multi_corner(monkeypatch)
        deck = [
            f"corners[{c}].deck.content_hash" for c in ("tt_025C_1v80", "ss_100C_1v60")
        ]
    else:
        request = _setup_success_env(tmp_path, monkeypatch, spef="top.spef")
        _stub_openroad_success(monkeypatch, spef_check=(1, 1, 1, 1))
        deck = ["provenance.deck.content_hash"]
    report = _commit_report(tmp_path, capsys, request)
    _forbid_openroad(monkeypatch)

    code, out = _verify(capsys, request, report)
    assert code == 0 and out["status"] == "match"
    # One entry however many Liberty corners share the SPEF, after every
    # pre-existing entry.
    assert [c["field"] for c in out["checks"]] == [
        "provenance.input.content_hash",
        *deck,
        "spef_content_hash",
    ]
    assert (
        out["checks"][-1]["expected"] == out["checks"][-1]["actual"] == _sha256_of(spef)
    )

    # Byte-identical rewrite: the digest decides, not the mtime.
    spef.write_text(_spef_text("clk"), encoding="utf-8")
    code, out = _verify(capsys, request, report)
    assert code == 0 and out["status"] == "match"

    spef.write_text(_spef_text("reset"), encoding="utf-8")
    code, out = _verify(capsys, request, report)
    assert code == 3 and out["status"] == "drifted"
    assert _moved(out) == ["spef_content_hash"]
    assert out["checks"][-1]["actual"] == _sha256_of(spef)


def test_check_map_spef_changed_entry_names_only_that_corner(
    tmp_path, monkeypatch, capsys
):
    request = _setup_success_env(
        tmp_path, monkeypatch, spef={"min": "fast.spef", "max": "slow.spef"}
    )
    fast, slow = tmp_path / "fast.spef", tmp_path / "slow.spef"
    fast.write_text(_spef_text("clk"), encoding="utf-8")
    slow.write_text(_spef_text("reset"), encoding="utf-8")
    _stub_openroad_matrix(monkeypatch)
    report = _commit_report(tmp_path, capsys, request)
    _forbid_openroad(monkeypatch)

    code, out = _verify(capsys, request, report)
    assert code == 0 and out["status"] == "match"
    spef_checks = [
        c for c in out["checks"] if c["field"].endswith(".spef_content_hash")
    ]
    assert [(c["field"], c["actual"]) for c in spef_checks] == [
        ("corners[tt_025C_1v80,min].spef_content_hash", _sha256_of(fast)),
        ("corners[tt_025C_1v80,max].spef_content_hash", _sha256_of(slow)),
    ]

    fast.write_text(_spef_text("edited"), encoding="utf-8")
    code, out = _verify(capsys, request, report)
    assert code == 3 and out["status"] == "drifted"
    assert _moved(out) == ["corners[tt_025C_1v80,min].spef_content_hash"]


def test_check_map_spef_names_each_liberty_cell_sharing_the_edited_spef(
    tmp_path, monkeypatch, capsys
):
    request = _setup_matrix_env(
        tmp_path, monkeypatch, {"min": "min.spef", "max": "max.spef"}
    )
    _stub_openroad_matrix(monkeypatch)
    report = _commit_report(tmp_path, capsys, request)

    code, out = _verify(capsys, request, report)
    assert code == 0
    assert [c["field"] for c in out["checks"] if "spef" in c["field"]] == [
        f"corners[{corner},{axis}].spef_content_hash"
        for corner in ("tt_025C_1v80", "ss_100C_1v60")
        for axis in ("min", "max")
    ]

    (tmp_path / "min.spef").write_text(_spef_text("edited"), encoding="utf-8")
    code, out = _verify(capsys, request, report)
    assert code == 3
    assert _moved(out) == [
        "corners[tt_025C_1v80,min].spef_content_hash",
        "corners[ss_100C_1v60,min].spef_content_hash",
    ]


@pytest.mark.parametrize("damage", ["null", "absent"])
@pytest.mark.parametrize("scalar", [True, False], ids=["scalar", "map"])
def test_check_unrecorded_spef_hash_never_matches(
    tmp_path, monkeypatch, capsys, scalar, damage
):
    """A report with no `spef_content_hash` (written before the field existed)
    against a request that has a `spef` reads `drifted`, never `match`."""
    (tmp_path / "top.spef").write_text(_spef_text("clk"), encoding="utf-8")
    if scalar:
        request = _setup_success_env(tmp_path, monkeypatch, spef="top.spef")
        _stub_openroad_success(monkeypatch, spef_check=(1, 1, 1, 1))
        field = "spef_content_hash"
    else:
        request = _setup_success_env(tmp_path, monkeypatch, spef={"nom": "top.spef"})
        _stub_openroad_matrix(monkeypatch)
        field = "corners[tt_025C_1v80,nom].spef_content_hash"
    report = _commit_report(tmp_path, capsys, request)

    def mutate(data):
        holder = data if scalar else data["corners"][0]
        if damage == "null":
            holder["spef_content_hash"] = None
        else:
            del holder["spef_content_hash"]

    _edit_report(report, mutate)

    code, out = _verify(capsys, request, report)

    assert code == 3 and out["status"] == "drifted"
    assert _moved(out) == [field]
    assert out["checks"][-1]["expected"] is None
    assert out["checks"][-1]["actual"] is not None


def test_check_spef_symlink_is_hashed_at_its_target(tmp_path, monkeypatch, capsys):
    (tmp_path / "a.spef").write_text(_spef_text("clk"), encoding="utf-8")
    (tmp_path / "b.spef").write_text(_spef_text("reset"), encoding="utf-8")
    link = tmp_path / "current.spef"
    link.symlink_to("a.spef")
    request = _setup_success_env(tmp_path, monkeypatch, spef="current.spef")
    _stub_openroad_success(monkeypatch, spef_check=(1, 1, 1, 1))
    report = _commit_report(tmp_path, capsys, request)

    code, out = _verify(capsys, request, report)
    assert code == 0
    assert out["checks"][-1]["actual"] == _sha256_of(tmp_path / "a.spef")

    link.unlink()
    link.symlink_to("b.spef")
    code, out = _verify(capsys, request, report)
    assert code == 3
    assert _moved(out) == ["spef_content_hash"]
    assert out["checks"][-1]["actual"] == _sha256_of(tmp_path / "b.spef")


@pytest.mark.parametrize("scalar", [True, False], ids=["scalar", "map"])
def test_check_missing_spef_is_a_clean_error(tmp_path, monkeypatch, capsys, scalar):
    spef = tmp_path / "top.spef"
    spef.write_text(_spef_text("clk"), encoding="utf-8")
    if scalar:
        request = _setup_success_env(tmp_path, monkeypatch, spef="top.spef")
        _stub_openroad_success(monkeypatch, spef_check=(1, 1, 1, 1))
    else:
        request = _setup_success_env(tmp_path, monkeypatch, spef={"nom": "top.spef"})
        _stub_openroad_matrix(monkeypatch)
    report = _commit_report(tmp_path, capsys, request)
    spef.unlink()

    assert main(["sta", request, "--check", report, "--format", "json"]) == 1
    err = capsys.readouterr().err
    assert "spef not found" in err and "Traceback" not in err


def test_check_unreadable_spef_is_a_clean_error(tmp_path, monkeypatch, capsys):
    (tmp_path / "top.spef").write_text(_spef_text("clk"), encoding="utf-8")
    request = _setup_success_env(tmp_path, monkeypatch, spef="top.spef")
    _stub_openroad_success(monkeypatch, spef_check=(1, 1, 1, 1))
    report = _commit_report(tmp_path, capsys, request)

    def unreadable(path):
        raise PermissionError(13, "permission denied", path)

    monkeypatch.setattr(_sta_spef_inputs, "content_hash_required", unreadable)

    assert main(["sta", request, "--check", report, "--format", "json"]) == 1
    err = capsys.readouterr().err
    assert "could not hash SPEF input" in err and "permission denied" in err
    assert "Traceback" not in err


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
    assert set(moved) == (
        {field, "provenance.deck.content_hash"} if scalar else {field}
    )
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


def test_rerun_canonicalizer_drops_only_run_scoped_bookkeeping():
    sdf = {"path": "a.sdf", "scope": "repo", "content_hash": "sha256:x"}
    report = {
        "engine_log": {"invocation_id": "u1"},
        "sdf": dict(sdf),
        "corners": [
            {"corner": "tt", "engine_log": {"invocation_id": "u2"}, "sdf": dict(sdf)},
            {"corner": "ss", "worst_slack_ns": -1.0, "sdf": None},
        ],
    }

    assert _canonicalize_sta_report_for_rerun_diff(report) == {
        "sdf": {"path": "a.sdf", "scope": "repo"},
        "corners": [
            {"corner": "tt", "sdf": {"path": "a.sdf", "scope": "repo"}},
            {"corner": "ss", "worst_slack_ns": -1.0, "sdf": None},
        ],
    }
