"""Command-level diagnostics and bulk ties for a private FinFET deck."""

import json
import os
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.user_deck_fixtures import VT, draw_finfet_inverter
from klayout_tools.lvs import run_lvs
from test_user_deck import INVERTER_REFERENCE, _cli_error, _finfet_inputs


def _request(layout, reference, deck):
    return {
        "layout": {"file": layout, "top": "INV"},
        "reference": {"netlist": reference},
        "deck_file": deck,
    }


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
