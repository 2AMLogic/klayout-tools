"""Effective settings and replay globals in GF180 native DRC reports."""

from __future__ import annotations

import json

import pytest

from klayout_tools.cli import main
from klayout_tools.drc_gf180_options import gf180_effective_options
from klayout_tools.drc_report_check import drc_rerun_result
from klayout_tools.drc_rerun_replay import recorded_native_deck_vars
from test_drc_gf180mcu_native_deck import _installed_gf180_script, _stub_family_install
from test_drc_klayout_engine import _stub_klayout_drc_subprocess, _write_gds


@pytest.mark.parametrize(
    ("engine", "override", "threads"),
    [
        ("klayout", [], 32),
        ("klayout", ["--deck-var", "threads=2"], 2),
        ("both", ["--deck-var", "threads=2"], 2),
    ],
)
def test_effective_options_from_full_gf180_log(
    tmp_path, monkeypatch, capsys, real_build_identity_git, engine, override, threads
):
    root = _stub_family_install(tmp_path, monkeypatch, "gf180mcuD")
    # Startup echo from open_pdks f6eeac7d, followed by enough rule output
    # to evict the entire echo from the report's deck_output tail.
    prefix = "2026-12-21 16:56:41 +0000: Memory Usage (423992K) : "
    log = (
        "\n".join(
            prefix + line
            for line in (
                "MIM Option selected: B",
                "Verbose enabled: false",
                "Number of parallel workers: 1",
                f"Number of threads for DRC functions: {threads}",
                "Run mode: deep",
                "metal_top selected: 11K",
                "metal_level selected: 5LM",
            )
        )
        + "\n"
        + "Executing rule DM3.2b\n" * 501
    )
    commands = []
    _stub_klayout_drc_subprocess(monkeypatch, stdout=log, captured_cmds=commands)
    gds = _write_gds(tmp_path / "a.gds")
    main(
        [
            "drc",
            gds,
            "--engine",
            engine,
            "--deck",
            "gf180mcu",
            "--pdk",
            "gf180mcuD",
            "--pdk-root",
            root,
            "--format",
            "json",
            *override,
        ]
    )
    report = json.loads(capsys.readouterr().out)
    native = report["reports"]["native"] if engine == "both" else report
    deck = native["provenance"]["deck"]
    assert native["deck_output"]["truncated"]
    assert "Run mode" not in native["deck_output"]["stdout"]
    assert deck["options_effective"] == {
        "mim_option": "B",
        "workers": 1,
        "threads": threads,
        "run_mode": "deep",
        "metal_top": "11K",
        "metal_level": "5LM",
    }
    expected_inputs = {"variant": "gf180mcuD", **({"threads": "2"} if override else {})}
    assert recorded_native_deck_vars(native) == deck["options"] == expected_inputs
    (command,) = commands
    globals_sent = dict(
        command[i + 1].split("=", 1) for i, arg in enumerate(command) if arg == "-rd"
    )
    assert {
        k: v for k, v in globals_sent.items() if k not in {"input", "report"}
    } == expected_inputs
    if engine == "both":
        assert report["identity"]["native_deck"] == deck


def test_partial_option_echo_only_records_observed_gf180_settings(tmp_path):
    log = (
        "Number of parallel workers: 4\n"
        "Number of threads for DRC functions: max\n"
        "Run mode: flat\n"
        "Warning about metal_top selected: 9K\n"
    )
    assert gf180_effective_options(_installed_gf180_script(tmp_path), log) == {
        "workers": 4,
        "run_mode": "flat",
    }
    assert gf180_effective_options(str(tmp_path / "other.drc"), log) == {}


def test_effective_options_drift_only_when_recorded():
    committed = {"provenance": {"deck": {"options": {"variant": "gf180mcuD"}}}}
    fresh = {
        "provenance": {
            "deck": {
                "options": {"variant": "gf180mcuD"},
                "options_effective": {"threads": 2},
            }
        }
    }
    assert (
        drc_rerun_result(report_path="r.json", committed=committed, fresh=fresh)[
            "drift"
        ]
        == []
    )
    committed["provenance"]["deck"]["options_effective"] = {"threads": 32}
    result = drc_rerun_result(report_path="r.json", committed=committed, fresh=fresh)
    assert result["drift"] == [
        {
            "field": "provenance.deck.options_effective.threads",
            "committed": 32,
            "fresh": 2,
        }
    ]
