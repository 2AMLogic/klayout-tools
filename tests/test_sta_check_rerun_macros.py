"""``macros[].lef_content_hash`` and ``macro_liberties`` under ``klt sta
``--check`` / ``--rerun`` (issue #11038).

Cheap mode hashes the request, including its macro paths. Full mode also
detects changes to the contents of the macro files used in the run.
"""

from __future__ import annotations

import pytest

from klayout_tools import post_route_sta
from klayout_tools.post_route_sta import run_sta
from test_post_route_sta import (
    _setup_multi_corner_env,
    _setup_success_env,
    _stub_openroad_multi_corner,
    _stub_openroad_success,
)
from test_post_route_sta_macro_digests import (
    _MACRO_LEF,
    ANY_LIB,
    MACRO,
    SS_LIB,
    TT,
    _rewrite,
    _sram,
    _write_macro_views,
)
from test_sta_check_rerun import _commit_report, _edit_report, _verify

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_SETUPS = [_setup_success_env, _setup_multi_corner_env]


def _liberty_field(prefix: str) -> str:
    """The drift field of the first macro liberty under ``prefix`` -- a
    corner entry's, or the single-corner top level's (empty)."""
    return f"{prefix}macro_liberties.0.content_hash"


def _forbid_openroad(monkeypatch) -> None:
    def boom(*args, **kwargs):
        raise AssertionError("--check must not invoke openroad")

    monkeypatch.setattr(post_route_sta.subprocess, "run", boom)


_STUBS = {
    _setup_success_env: _stub_openroad_success,
    _setup_multi_corner_env: _stub_openroad_multi_corner,
}


def _macro_request(tmp_path, monkeypatch, setup) -> str:
    """One macro whose only liberty is keyed `default`, so every analyzed
    corner reads the same file; OpenROAD stubbed for ``setup``'s shape."""
    _write_macro_views(tmp_path)
    request = setup(tmp_path, monkeypatch, macros=[_sram({"default": ANY_LIB})])
    _STUBS[setup](monkeypatch)
    return request


def test_cheap_check_does_not_read_macro_files(tmp_path, monkeypatch, capsys):
    """Editing macro liberty bytes leaves a cheap check of the same request green."""
    request = _macro_request(tmp_path, monkeypatch, _setup_success_env)
    report = _commit_report(tmp_path, capsys, request)
    _rewrite(tmp_path / ANY_LIB, "410.0")
    _forbid_openroad(monkeypatch)

    code, out = _verify(capsys, request, report)

    assert code == 0 and out["status"] == "match"
    assert [check["field"] for check in out["checks"]] == [
        "provenance.input.content_hash",
        "provenance.deck.content_hash",
        "provenance.request_sha256",
    ]


def test_cheap_check_detects_a_respelled_macro_path(tmp_path, monkeypatch, capsys):
    request = _macro_request(tmp_path, monkeypatch, _setup_success_env)
    report = _commit_report(tmp_path, capsys, request)
    _edit_report(
        request, lambda d: d["macros"][0]["lib"].update(default=f"./{ANY_LIB}")
    )
    _forbid_openroad(monkeypatch)

    code, out = _verify(capsys, request, report)

    assert code == 3 and out["status"] == "drifted"
    assert [c["field"] for c in out["checks"] if not c["match"]] == [
        "provenance.request_sha256"
    ]


@pytest.mark.parametrize("setup", _SETUPS, ids=["one_corner", "corners"])
def test_rerun_verifies_an_unedited_macro_view(tmp_path, monkeypatch, capsys, setup):
    request = _macro_request(tmp_path, monkeypatch, setup)
    report = _commit_report(tmp_path, capsys, request)

    code, out = _verify(capsys, request, report, "--rerun")

    assert code == 0 and out["status"] == "match" and out["drift"] == []
    assert out["fresh"]["macros"][0]["lef_content_hash"].startswith("sha256:")


@pytest.mark.parametrize("setup", _SETUPS, ids=["one_corner", "corners"])
@pytest.mark.parametrize("view", ["liberty", "lef"])
def test_rerun_names_an_edited_macro_view(tmp_path, monkeypatch, capsys, setup, view):
    request = _macro_request(tmp_path, monkeypatch, setup)
    report = _commit_report(tmp_path, capsys, request)
    if view == "lef":
        # Other LEF bytes, same MACRO name: the cell identity does not move.
        (tmp_path / "sram_8x8.lef").write_text(
            _MACRO_LEF.replace("SIZE 20.0 BY 10.0", "SIZE 20.0 BY 11.0"),
            encoding="utf-8",
        )
        expected = ["macros.0.lef_content_hash"]
    else:
        _rewrite(tmp_path / ANY_LIB, "410.0")
        corners = [f"corners.{i}." for i in (0, 1)]
        expected = [
            _liberty_field(prefix)
            for prefix in ([""] if setup is _setup_success_env else corners)
        ]

    code, out = _verify(capsys, request, report, "--rerun")

    assert code == 3 and out["status"] == "drifted"
    assert [entry["field"] for entry in out["drift"]] == expected
    assert all(entry["committed"] != entry["fresh"] for entry in out["drift"])


@pytest.mark.parametrize("setup", _SETUPS, ids=["one_corner", "corners"])
def test_rerun_of_a_report_written_before_the_digests_reads_drifted(
    tmp_path, monkeypatch, capsys, setup
):
    """A committed report from an older ``klt`` lacks the fields; the fresh
    one grew them, and a key only the fresh report carries is drift until the
    report is regenerated."""
    request = _macro_request(tmp_path, monkeypatch, setup)
    report = _commit_report(tmp_path, capsys, request)

    def strip(data):
        for holder in data.get("corners") or [data]:
            del holder["macro_liberties"]
        for macro in data["macros"]:
            del macro["lef_content_hash"]

    _edit_report(report, strip)

    code, out = _verify(capsys, request, report, "--rerun")

    assert code == 3 and out["status"] == "drifted"
    prefix = ["corners.0.macro_liberties", "corners.1.macro_liberties"]
    expected = (prefix if setup is _setup_multi_corner_env else ["macro_liberties"]) + [
        "macros.0.lef_content_hash"
    ]
    assert [entry["field"] for entry in out["drift"]] == expected
    assert all(entry["committed"] is None for entry in out["drift"])


def test_unread_liberty_entries_change_no_report(tmp_path, monkeypatch, capsys):
    """A `lib` entry for a corner the request does not analyze is never read,
    so editing it moves no digest and no verdict."""
    _write_macro_views(tmp_path)
    request = _setup_success_env(tmp_path, monkeypatch, macros=[MACRO])
    _stub_openroad_success(monkeypatch)
    report = _commit_report(tmp_path, capsys, request)
    assert [r["lib_key"] for r in run_sta(request)["macro_liberties"]] == [TT]
    for unread in (SS_LIB, ANY_LIB):
        _rewrite(tmp_path / unread, "410.0")

    code, out = _verify(capsys, request, report, "--rerun")

    assert code == 0 and out["status"] == "match"
