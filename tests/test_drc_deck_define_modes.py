"""Test native DRC constant overrides in report checks, listings and requests."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

import klayout_tools.drc_batch as drc_batch
from klayout_tools.cli import main
from klayout_tools.cli._drc_batch_cmd import to_request
from klayout_tools.drc import DrcError
from test_drc_deck_define_cli import (
    _default_deck,
    _error,
    _Launch,
    _run_args,
    _sha256,
    _stub_klayout,
    _write_gds,
)
from test_drc_deck_define_cli import _no_ambient_pdk as _no_ambient_pdk
from test_drc_sky130a_feol_sibling_deck import _install

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def test_check_rerun_replays_the_define_from_the_recorded_change(
    tmp_path, monkeypatch, capsys
):
    root = _install(tmp_path / "pdk", "sky130A")
    (tmp_path / ".git").mkdir()
    launches: list[_Launch] = []
    _stub_klayout(monkeypatch, launches)
    gds = _write_gds(tmp_path / "hvi.gds")

    assert main(_run_args(gds, root, "--deck-define", "FEOL=true")) == 4
    report_path = tmp_path / "report.json"
    report_path.write_text(capsys.readouterr().out, encoding="utf-8")

    assert (
        main(
            [
                "drc",
                "--check",
                str(report_path),
                "--rerun",
                "--pdk-root",
                root,
                "--format",
                "json",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["status"] == "match"

    run, rerun = launches
    assert b"FEOL    = true" in rerun.deck_bytes
    assert rerun.deck_bytes == run.deck_bytes


def test_check_rerun_of_a_define_report_whose_deck_now_refuses_is_an_error(
    tmp_path, monkeypatch, capsys
):
    """The installed deck changed so the switch is set twice: the replay is
    refused, never run without the override the committed report had."""
    root = _install(tmp_path / "pdk", "sky130A")
    (tmp_path / ".git").mkdir()
    launches: list[_Launch] = []
    _stub_klayout(monkeypatch, launches)
    gds = _write_gds(tmp_path / "hvi.gds")
    assert main(_run_args(gds, root, "--deck-define", "FEOL=true")) == 4
    report_path = tmp_path / "report.json"
    report_path.write_text(capsys.readouterr().out, encoding="utf-8")
    Path(_default_deck(root)).write_text(
        "if x\n  FEOL = false\nelse\n  FEOL = true\nend\n", encoding="utf-8"
    )
    launches.clear()

    assert (
        main(
            [
                "drc",
                "--check",
                str(report_path),
                "--rerun",
                "--pdk-root",
                root,
                "--format",
                "json",
            ]
        )
        == 1
    )

    assert "assigns FEOL as a boolean constant 2 times" in _error(capsys)
    assert launches == []


def test_check_rejects_a_define_flag_and_still_matches_on_the_installed_hash(
    tmp_path, monkeypatch, capsys
):
    root = _install(tmp_path / "pdk", "sky130A")
    (tmp_path / ".git").mkdir()
    _stub_klayout(monkeypatch, [])
    gds = _write_gds(tmp_path / "hvi.gds")
    assert main(_run_args(gds, root, "--deck-define", "FEOL=true")) == 4
    report_path = tmp_path / "report.json"
    report_path.write_text(capsys.readouterr().out, encoding="utf-8")

    assert (
        main(
            [
                "drc",
                "--check",
                str(report_path),
                "--deck-define",
                "FEOL=true",
                "--format",
                "json",
            ]
        )
        == 1
    )
    assert "--deck-define cannot be combined with --check" in _error(capsys)

    assert (
        main(
            ["drc", "--check", str(report_path), "--pdk-root", root, "--format", "json"]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["status"] == "match"


def test_check_rejects_a_zero_violation_cap_before_a_define(tmp_path, capsys):
    assert (
        main(
            [
                "drc",
                "--check",
                str(tmp_path / "report.json"),
                "--deck-define",
                "FEOL=true",
                "--max-violations",
                "0",
                "--format",
                "json",
            ]
        )
        == 1
    )
    assert _error(capsys).startswith("--max-violations cannot be combined with --check")


def _list_args(root: str, *extra: str) -> list[str]:
    return [
        "drc",
        "--list-rule-categories",
        "--engine",
        "klayout",
        "--pdk",
        "sky130A",
        "--pdk-root",
        root,
        *extra,
    ]


def test_list_rule_categories_honours_the_define(tmp_path, monkeypatch, capsys):
    root = _install(tmp_path, "sky130A")
    launches: list[_Launch] = []
    _stub_klayout(monkeypatch, launches)

    assert main(_list_args(root, "--deck-define", "FEOL=true", "--format", "json")) == 0

    listing = json.loads(capsys.readouterr().out)
    (launch,) = launches
    assert b"FEOL    = true" in launch.deck_bytes
    assert listing["deck_file"] == _default_deck(root)
    assert listing["rule_categories"] == ["hvi.2"]
    assert listing["provenance"]["deck"]["content_hash"] == _sha256(_default_deck(root))
    assert listing["provenance"]["deck"]["defines"]["changes"] == [
        {"name": "FEOL", "from": "false", "to": "true", "line": 1}
    ]

    assert main(_list_args(root, "--deck-define", "NOPE=true", "--format", "json")) == 1
    assert "assigns NOPE nowhere" in _error(capsys)


def test_list_rule_categories_text_names_the_define(tmp_path, monkeypatch, capsys):
    root = _install(tmp_path, "sky130A")
    _stub_klayout(monkeypatch, [])

    assert main(_list_args(root, "--deck-define", "FEOL=true")) == 0

    captured = capsys.readouterr()
    assert captured.out == "hvi.2\n"
    assert "deck defines (derived deck launched): FEOL=true" in captured.err


def test_engine_both_passes_the_define_to_the_native_side(
    tmp_path, monkeypatch, capsys
):
    root = _install(tmp_path, "sky130A")
    launches: list[_Launch] = []
    _stub_klayout(monkeypatch, launches)
    gds = _write_gds(tmp_path / "hvi.gds")
    args = _run_args(
        gds, root, "--deck", "sky130", "--deck-define", "FEOL=true", engine="both"
    )

    assert main(args) == 4

    (launch,) = launches
    assert b"FEOL    = true" in launch.deck_bytes
    result = json.loads(capsys.readouterr().out)
    assert (
        result["reports"]["native"]["provenance"]["deck"]["defines"]["changes"][0][
            "name"
        ]
        == "FEOL"
    )
    assert "defines" not in result["reports"]["curated"]["provenance"]["deck"]

    assert (
        main(
            _run_args(
                gds,
                root,
                "--deck",
                "sky130",
                "--deck-define",
                "NOPE=true",
                engine="both",
            )
        )
        == 1
    )
    assert "assigns NOPE nowhere" in _error(capsys)
    assert len(launches) == 1  # nothing ran for the refused request


def test_engine_both_with_no_native_deck_reports_native_unavailable(
    tmp_path, monkeypatch, capsys
):
    """An install that ships no native deck: there is nothing to override, and
    the cross-check says so (``native_unavailable``) exactly as it does without
    a ``--deck-define`` -- never a launch, never a silent drop."""
    root = _install(tmp_path, "sky130A", sibling=False)
    Path(_default_deck(root)).unlink()
    launches: list[_Launch] = []
    _stub_klayout(monkeypatch, launches)
    gds = _write_gds(tmp_path / "hvi.gds")

    code = main(
        _run_args(
            gds, root, "--deck", "sky130", "--deck-define", "FEOL=true", engine="both"
        )
    )

    assert code == 4
    result = json.loads(capsys.readouterr().out)
    assert result["comparison"]["state"] == "native_unavailable"
    assert launches == []


def test_print_deck_hash_names_the_installed_deck_and_validates_the_define(
    tmp_path, monkeypatch, capsys
):
    root = _install(tmp_path, "sky130A")
    launches: list[_Launch] = []
    _stub_klayout(monkeypatch, launches)
    gds = _write_gds(tmp_path / "hvi.gds")
    args = ["--print-deck-hash", "--format", "json"]

    assert main(_run_args(gds, root, "--deck-define", "FEOL=true", *args)) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["content_hash"] == _sha256(_default_deck(root))

    assert main(_run_args(gds, root, "--deck-define", "NOPE=true", *args)) == 1
    assert "assigns NOPE nowhere" in _error(capsys)
    assert launches == []


def test_request_document_defines(tmp_path, monkeypatch, capsys):
    root = _install(tmp_path, "sky130A")
    launches: list[_Launch] = []
    _stub_klayout(monkeypatch, launches)
    gds = _write_gds(tmp_path / "hvi.gds")
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "schema": "klt.drc.request/1",
                "file": gds,
                "engine": "klayout",
                "pdk": "sky130A",
                "pdk_root": root,
                "deck_defines": {"FEOL": True},
            }
        ),
        encoding="utf-8",
    )

    assert main(["drc", str(request), "--format", "json"]) == 4

    (launch,) = launches
    assert b"FEOL    = true" in launch.deck_bytes
    assert json.loads(capsys.readouterr().out)["provenance"]["deck"]["defines"]


@pytest.mark.parametrize(
    ("field", "expected"),
    [
        ({"deck_defines": ["FEOL=true"]}, "must be a JSON object"),
        ({"deck_defines": {"FEOL": 1}}, "VALUE must be true or false"),
        ({"deck_defines": {"A=B": True}}, "cannot represent one"),
    ],
)
def test_a_malformed_request_define_is_a_clean_error(tmp_path, capsys, field, expected):
    gds = _write_gds(tmp_path / "hvi.gds")
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "schema": "klt.drc.request/1",
                "file": gds,
                "engine": "klayout",
                "pdk_root": str(tmp_path / "missing-pdk"),
                **field,
            }
        ),
        encoding="utf-8",
    )

    assert main(["drc", str(request), "--format", "json"]) == 1
    assert expected in _error(capsys)


@pytest.mark.parametrize(
    "mode",
    [
        ["--engine", "klayout"],
        ["--engine", "both", "--deck", "sky130"],
        ["--engine", "klayout", "--print-deck-hash"],
        ["--engine", "klayout", "--list-rule-categories"],
    ],
)
def test_define_syntax_is_checked_before_pdk_resolution(tmp_path, capsys, mode):
    inputs = (
        [] if "--list-rule-categories" in mode else [_write_gds(tmp_path / "input.gds")]
    )
    args = [
        "drc",
        *inputs,
        *mode,
        "--pdk",
        "sky130A",
        "--pdk-root",
        str(tmp_path / "missing-pdk"),
        "--deck-define",
        "FEOL=1",
        "--format",
        "json",
    ]

    assert main(args) == 1
    assert "VALUE must be true or false" in _error(capsys)


def test_batch_request_carries_the_defines_to_the_runner():
    """``--backend batch`` sends one request document for the runner to
    execute; the overrides travel in it as the flag's own field, so the
    runner's ``klt drc`` derives the same deck a local run would -- and a
    runner too old to know the field refuses it as unknown (#11421)."""
    from klayout_tools.cli.drc_cmd import _REQUEST_FIELD_DESTS

    args = argparse.Namespace(
        deck_define=["FEOL=true", "BEOL=false"],
        deck_var=["thr=2"],
        engine="klayout",
        pdk="sky130A",
        pdk_root=None,
        file="hvi.gds",
        **{dest: None for dest in ("repeat", "timeout_s", "top", "deck", "deck_file")},
    )

    request = to_request(args, _REQUEST_FIELD_DESTS)

    assert request["deck_defines"] == {"FEOL": "true", "BEOL": "false"}
    assert request["deck_vars"] == {"thr": "2"}
    assert "deck_defines" not in drc_batch.CALLER_SIDE_FIELDS
    assert "deck_defines" not in drc_batch.REFUSED_PATH_FIELDS

    malformed = argparse.Namespace(**{**vars(args), "deck_define": ["FEOL"]})
    with pytest.raises(DrcError, match="--deck-define must be NAME=VALUE"):
        to_request(malformed, _REQUEST_FIELD_DESTS)
