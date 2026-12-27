"""Command-level diagnostics and bulk ties for a private FinFET deck."""

import json
import os
import subprocess
import sys
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.user_deck_fixtures import VT, draw_finfet_inverter
from klayout_tools.cli import main
from klayout_tools.extract import ExtractError, run_extract
from klayout_tools.lvs import LvsError, run_lvs
from test_user_deck import (
    INVERTER_REFERENCE,
    _checkout,
    _cli_error,
    _extract_finfet,
    _finfet_inputs,
    _lvs_finfet,
)


def _request(layout, reference, deck):
    return {
        "layout": {"file": layout, "top": "INV"},
        "reference": {"netlist": reference},
        "deck_file": deck,
    }


def test_deck_module_rejects_coefficient_file_before_import(tmp_path, capsys):
    module = tmp_path / "private_rules.py"
    module.write_text("raise RuntimeError('unexpected deck import')")
    layout = str(tmp_path / "layout.gds")
    coefficients = str(tmp_path / "coeff.json")
    with pytest.raises(ExtractError, match="cannot be combined with --parasitics-file"):
        run_extract(layout, None, deck_file=str(module), parasitics_file=coefficients)
    message = _cli_error(
        [
            "extract",
            layout,
            "--deck-file",
            str(module),
            "--parasitics",
            "--parasitics-file",
            coefficients,
        ],
        capsys,
    )
    assert "cannot be combined with --parasitics, --parasitics-file" in message


@pytest.mark.parametrize("verb", ["extract", "lvs"])
@pytest.mark.parametrize("import_fails", [False, True])
def test_deck_import_stdout_is_separate_from_cli_json(tmp_path, verb, import_fails):
    layout, deck, reference = _finfet_inputs(tmp_path)
    with Path(deck).open("a") as stream:
        stream.write("\nprint('Loaded inverter rules')\n")
        if import_fails:
            stream.write("raise ValueError('bad inverter rules')\n")
    request = tmp_path / "request.json"
    request.write_text(json.dumps(_request(layout, reference, deck)))
    args = (
        [layout, "--deck-file", deck, "--no-netlist"]
        if verb == "extract"
        else [str(request)]
    )
    result = subprocess.run(
        [sys.executable, "-m", "klayout_tools.cli", verb, *args, "--format", "json"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if import_fails:
        assert result.returncode == 1, result
        assert result.stdout == ""
        error = json.loads(result.stderr)["error"]
        assert error["command"] == verb
        assert (
            "could not be imported: ValueError: bad inverter rules" in error["message"]
        )
    else:
        assert result.returncode == 0, result
        assert json.loads(result.stdout)["status"] == (
            "extracted" if verb == "extract" else "match"
        )


@pytest.mark.parametrize("verb", ["extract", "lvs"])
@pytest.mark.parametrize("import_fails", [False, True])
def test_deck_import_diagnostics_leave_both_json_streams_parseable(
    tmp_path, verb, import_fails
):
    """``print`` alone misses a child process and native writes (both inherit
    fds 1 and 2) and ``logging`` (stderr, ahead of the error envelope)."""
    layout, deck, reference = _finfet_inputs(tmp_path)
    with Path(deck).open("a") as stream:
        stream.write(
            "\nimport io, logging, os, subprocess, sys, warnings\n"
            "sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8')\n"
            "print('python stdout')\n"
            "print('python stderr', file=sys.stderr)\n"
            "sys.__stdout__.write('original stdout\\n')\n"
            "os.write(1, b'fd 1\\n')\n"
            "os.write(2, b'fd 2\\n')\n"
            "subprocess.run([sys.executable, '--version'], check=True)\n"
            "logging.warning('deck warning')\n"
            "warnings.warn('deck python warning')\n"
        )
        if import_fails:
            stream.write("raise ValueError('bad inverter rules')\n")
    request = tmp_path / "request.json"
    request.write_text(json.dumps(_request(layout, reference, deck)))
    args = (
        [layout, "--deck-file", deck, "--no-netlist"]
        if verb == "extract"
        else [str(request)]
    )
    result = subprocess.run(
        [sys.executable, "-m", "klayout_tools.cli", verb, *args, "--format", "json"],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if import_fails:
        assert result.returncode == 1, result
        assert result.stdout == ""
        assert "bad inverter rules" in json.loads(result.stderr)["error"]["message"]
    else:
        assert result.returncode == 0, result
        assert json.loads(result.stdout)["schema_version"]
        for leaked in ("python st", "original stdout", "fd ", "Python 3", "deck "):
            assert leaked not in result.stderr


def test_a_deck_module_extract_report_cannot_be_inherited(tmp_path):
    """``--check`` verifies an inherited deck by a name klt ships (#11045)."""
    report = tmp_path / "extract.json"
    report.write_text(json.dumps(_extract_finfet(tmp_path)))
    netlist = str(tmp_path / "o.spice")
    request = {
        "layout": {"netlist": netlist, "extract_report": str(report)},
        "reference": {"netlist": netlist},
    }
    with pytest.raises(LvsError, match="extracted with a deck module"):
        run_lvs(json.dumps(request))


def test_lvs_check_detects_deck_drift_without_a_deck_name(tmp_path, capsys):
    _checkout(tmp_path)
    report = _lvs_finfet(tmp_path)
    del report["provenance"]["deck"]["name"]
    saved = tmp_path / "report.json"
    saved.write_text(json.dumps(report))
    with (tmp_path / "invfin.py").open("a") as stream:
        stream.write("\n# Updated inverter rules\n")

    assert main(["lvs", "--check", str(saved), "--format", "json"]) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "drifted"
    assert [row["field"] for row in result["checks"] if not row["match"]] == [
        "provenance.deck.content_hash"
    ]


@pytest.mark.parametrize("verb", ["extract", "lvs"])
def test_check_reports_an_unreadable_deck_as_unverifiable(tmp_path, capsys, verb):
    _checkout(tmp_path)
    report = _extract_finfet(tmp_path) if verb == "extract" else _lvs_finfet(tmp_path)
    saved = tmp_path / "report.json"
    saved.write_text(json.dumps(report))
    deck = tmp_path / "invfin.py"
    deck.chmod(0)
    if os.access(deck, os.R_OK):
        pytest.skip("effective user can read mode-000 files")

    assert main([verb, "--check", str(saved), "--format", "json"]) == 4
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "unverifiable"
    assert [row for row in result["checks"] if not row["match"]] == [
        {
            "field": "provenance.deck.content_hash",
            "expected": report["provenance"]["deck"]["content_hash"],
            "actual": None,
            "match": False,
            "status": "unverifiable",
        }
    ]


@pytest.mark.parametrize("verb", ["extract", "lvs"])
@pytest.mark.parametrize("failure", ["system_exit", "unreadable"])
def test_loader_failures_use_the_cli_error_envelope(tmp_path, capsys, verb, failure):
    layout, deck, reference = _finfet_inputs(tmp_path)
    if failure == "system_exit":
        Path(deck).write_text("raise SystemExit(0)\n")
        expected = "could not be imported: SystemExit: 0"
    else:
        Path(deck).chmod(0)
        if os.access(deck, os.R_OK):
            pytest.skip("effective user can read mode-000 files")
        expected = "could not be read"

    request = tmp_path / "request.json"
    request.write_text(json.dumps(_request(layout, reference, deck)))
    argv = (
        [verb, layout, "--deck-file", deck]
        if verb == "extract"
        else [verb, str(request)]
    )
    assert expected in _cli_error(argv, capsys)


@pytest.mark.parametrize(
    "value, diagnostic",
    [(17, "must be a path string"), ("bad\x00.py", "--deck-file not found")],
)
def test_lvs_rejects_invalid_deck_file_in_json(tmp_path, capsys, value, diagnostic):
    layout, _, reference = _finfet_inputs(tmp_path)
    request = tmp_path / "request.json"
    request.write_text(json.dumps(_request(layout, reference, value)))
    assert diagnostic in _cli_error(["lvs", str(request)], capsys)


@pytest.mark.parametrize("flavour", ["", "_lvt"])
def test_worker_bulk_ties_use_the_deck_class_names(tmp_path, flavour):
    layout, deck, reference = _finfet_inputs(tmp_path)
    if flavour:
        marked = draw_finfet_inverter()
        marked.top_cell().shapes(marked.layer(*VT)).insert(kdb.Box(0, 0, 764, 1500))
        marked.write(layout)
    schematic = INVERTER_REFERENCE.replace("vsub nfin ", f"VSS nfin{flavour} ").replace(
        "VB pfin ", f"VPWR pfin{flavour} "
    )
    Path(reference).write_text(schematic)
    request = _request(layout, reference, deck)
    request["options"] = {"finfet_bulk": {"nmos": "VSS", "pmos": "VPWR"}}
    report = run_lvs(json.dumps(request), supervise=True)
    assert report["status"] == "match", report["mismatches"]
    ties = [
        entry["details"]
        for entry in report["mismatches"]
        if entry["category"] == "device.finfet_bulk_tied"
    ]
    assert [
        (tie["polarity"], tie["device_classes"], tie["status"]) for tie in ties
    ] == [
        ("nmos", [f"nfin{flavour}"], "joined"),
        ("pmos", [f"pfin{flavour}"], "joined"),
    ]
