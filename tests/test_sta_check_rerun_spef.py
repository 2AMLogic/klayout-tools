"""Tests for the SPEF digest(s) in ``klt sta --check`` (issue #9588).

Cheap mode re-hashes the request's caller-supplied SPEF(s) (a scalar ``spef``
path or a ``spef`` min/max/nom map) against the committed report's recorded
``spef_content_hash`` entries, and names only the entry that moved. Split out
of ``test_sta_check_rerun.py`` to keep that file under the per-file size
ratchet; the shared ``--check`` helpers are imported from it.
"""

from __future__ import annotations

import pytest

from klayout_tools import _sta_spef_inputs, post_route_sta
from klayout_tools.cli import main
from test_post_route_sta import (
    _setup_matrix_env,
    _setup_multi_corner_env,
    _setup_success_env,
    _setup_verilog_success_env,
    _sha256_of,
    _spef_text,
    _stub_openroad_matrix,
    _stub_openroad_multi_corner,
    _stub_openroad_success,
)
from test_sta_check_rerun import _commit_report, _edit_report, _verify

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


# --------------------------------------------------------------------------- #
# --check: the caller-supplied SPEF digest(s) (#9588)
# --------------------------------------------------------------------------- #


def _forbid_openroad(monkeypatch) -> None:
    def boom(*args, **kwargs):
        raise AssertionError("--check must not invoke openroad")

    monkeypatch.setattr(post_route_sta.subprocess, "run", boom)


def _moved(out: dict) -> list[str]:
    return [c["field"] for c in out["checks"] if not c["match"]]


def _entry(out: dict, field: str) -> dict:
    (entry,) = [c for c in out["checks"] if c["field"] == field]
    return entry


@pytest.mark.parametrize(
    "setup",
    [_setup_success_env, _setup_verilog_success_env, _setup_multi_corner_env],
    ids=["def", "verilog", "shared"],
)
def test_check_scalar_spef_is_one_entry_and_names_only_itself(
    tmp_path, monkeypatch, capsys, setup
):
    spef = tmp_path / "top.spef"
    spef.write_text(_spef_text("clk"), encoding="utf-8")
    request = setup(tmp_path, monkeypatch, spef="top.spef")
    if setup is _setup_multi_corner_env:
        _stub_openroad_multi_corner(monkeypatch)
        deck = [
            f"corners[{c}].deck.content_hash" for c in ("tt_025C_1v80", "ss_100C_1v60")
        ]
    else:
        _stub_openroad_success(monkeypatch, spef_check=(1, 1, 1, 1))
        deck = ["provenance.deck.content_hash"]
    report = _commit_report(tmp_path, capsys, request)
    _forbid_openroad(monkeypatch)

    code, out = _verify(capsys, request, report)
    assert code == 0 and out["status"] == "match"
    # One entry however many Liberty corners share the SPEF, after every
    # pre-existing entry but the request digest (#11143), which is last.
    assert [c["field"] for c in out["checks"]] == [
        "provenance.input.content_hash",
        *deck,
        "spef_content_hash",
        "provenance.request_sha256",
    ]
    assert (
        _entry(out, "spef_content_hash")["expected"]
        == _entry(out, "spef_content_hash")["actual"]
        == _sha256_of(spef)
    )

    # Byte-identical rewrite: the digest decides, not the mtime.
    spef.write_text(_spef_text("clk"), encoding="utf-8")
    code, out = _verify(capsys, request, report)
    assert code == 0 and out["status"] == "match"

    spef.write_text(_spef_text("reset"), encoding="utf-8")
    code, out = _verify(capsys, request, report)
    assert code == 3 and out["status"] == "drifted"
    assert _moved(out) == ["spef_content_hash"]
    assert _entry(out, "spef_content_hash")["actual"] == _sha256_of(spef)


@pytest.mark.parametrize("setup", [_setup_success_env, _setup_verilog_success_env])
def test_check_map_spef_changed_entry_names_only_that_corner(
    tmp_path, monkeypatch, capsys, setup
):
    request = setup(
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
    assert _entry(out, field)["expected"] is None
    assert _entry(out, field)["actual"] is not None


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
    assert _entry(out, "spef_content_hash")["actual"] == _sha256_of(tmp_path / "a.spef")

    link.unlink()
    link.symlink_to("b.spef")
    code, out = _verify(capsys, request, report)
    assert code == 3
    assert _moved(out) == ["spef_content_hash"]
    assert _entry(out, "spef_content_hash")["actual"] == _sha256_of(tmp_path / "b.spef")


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
