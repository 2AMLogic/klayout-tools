"""Retain the flat substrate census independently of the rail verdict."""

import json
from unittest.mock import patch

import pytest

from klayout_tools import extract, lvs, lvs_substrate_checkpoint
from klayout_tools.cli import main
from test_abstract_nwell_body_pins import _gate_reference
from test_abstract_substrate_body_pins import (
    _EXPECTED,
    _INV_CELL,
    _INV_LEF,
    _INV_PINS,
    _corpus_row,
    _substrate_finding,
    _write,
)
from test_abstract_substrate_body_pins_scope import (
    _ROW_LEF,
    _ROW_PINS,
)
from test_abstract_substrate_body_pins_scope import _island_row as scoped_row
from test_lvs_substrate_same_named_nets import (
    _CELL,
    _LEF,
    _PINS,
)
from test_lvs_substrate_same_named_nets import _island_row as same_named_row


def _row_request(directory, layout, deck, cell, lef_text, pins, expected, instances=2):
    lef = directory / "row.lef"
    lef.write_text(lef_text)
    return {
        "layout": {
            "file": _write(directory, layout),
            "deck": deck,
            "top": "top",
            "abstract_cells": [cell],
            "abstract_cell_lef": [str(lef)],
        },
        "reference": _gate_reference(directory, cell, pins, ("A", "Y"), instances),
        "options": {"power_connectivity": {"expected_nets": dict(expected)}},
    }


@pytest.fixture
def request_data(tmp_path):
    return _row_request(
        tmp_path,
        _corpus_row("VGND"),
        "sky130",
        _INV_CELL,
        _INV_LEF,
        _INV_PINS,
        _EXPECTED,
    )


@pytest.fixture
def flat():
    # The abstract pass uses lvs.extract_netlist_from_layout. Count only the
    # second, flat extraction the substrate check requests.
    with patch.object(
        extract,
        "extract_netlist_from_layout",
        wraps=extract.extract_netlist_from_layout,
    ) as calls:
        yield calls


def _run(directory, request, *, progress=False, **options):
    path = directory / "request.json"
    path.write_text(
        json.dumps({**request, "options": {**request["options"], **options}})
    )
    return lvs.run_lvs(str(path), progress=progress)


def test_resume_regrades_the_retained_bodies(tmp_path, request_data, flat, capsys):
    first = _run(tmp_path, request_data, progress=True, keep_extracted=True)
    assert flat.call_count == 1
    assert first["power_connectivity"]["status"] == "match"
    fresh_lines = capsys.readouterr().err

    resumed = _run(tmp_path, request_data, progress="heartbeat", resume_extract=True)
    assert resumed["layout_checkpoint"]["resumed"]
    assert flat.call_count == 1
    assert resumed["power_connectivity"]["status"] == "match"
    resumed_lines = capsys.readouterr().err

    request_data["options"]["power_connectivity"]["expected_nets"]["VNB"] = "VPWR"
    changed = _run(tmp_path, request_data, resume_extract=True)
    assert capsys.readouterr().err == ""
    assert flat.call_count == 1
    assert changed["power_connectivity"]["status"] == "mismatch"
    finding = _substrate_finding(changed["power_connectivity"])
    assert finding["expected_net"] == "VPWR"
    assert [(g["net"], g["instance_count"]) for g in finding["nets"]] == [("VGND", 2)]
    fresh = _run(tmp_path, request_data)
    assert flat.call_count == 2
    assert _substrate_finding(fresh["power_connectivity"]) == finding

    trigger = "substrate_bulk checking power_connectivity.expected_nets for VNB"
    assert (
        fresh_lines.index(trigger)
        < fresh_lines.index("substrate_bulk running flat extraction")
        < fresh_lines.index("klt lvs: read_layout")
    )
    assert resumed_lines.index(trigger) < resumed_lines.index(
        "substrate_bulk reusing retained census"
    )
    for report in (first, resumed):
        timing = report["timing"]
        assert "substrate_bulk" in timing["stages"]
        assert sum(timing["stages"].values()) + timing[
            "unattributed_seconds"
        ] == pytest.approx(timing["total_seconds"], abs=0.001 * len(timing["stages"]))


def test_census_waits_for_an_observed_expectation(tmp_path, request_data, flat):
    options = request_data["options"]["power_connectivity"]
    options["expected_nets"] = {"VGND": "VGND", "UNOBSERVED": "VGND"}
    _run(tmp_path, request_data, keep_extracted=True, resume_extract=True)
    directory = tmp_path / ".klt/lvs"
    assert flat.call_count == 0 and not list(directory.glob("substrate-bulk-*.json"))

    options["expected_nets"]["VNB"] = "VGND"
    flat.side_effect = extract.ExtractError("fixture extraction failed")
    attempted = _run(tmp_path, request_data, keep_extracted=True, resume_extract=True)
    assert attempted["layout_checkpoint"]["resumed"]
    (excluded,) = attempted["power_connectivity"]["excluded_pins"]
    assert (
        excluded["pin"] == "VNB" and "fixture extraction failed" in excluded["reason"]
    )
    assert not list(directory.glob("substrate-bulk-*.json"))

    flat.side_effect = None
    retry = _run(tmp_path, request_data, resume_extract=True)
    assert flat.call_count == 2
    assert retry["power_connectivity"]["substrate_pin_method"]["pins"] == ["VNB"]


def test_resume_reads_the_current_layout_bytes(tmp_path, request_data, flat):
    first = _run(tmp_path, request_data, keep_extracted=True)
    assert first["power_connectivity"]["status"] == "match"
    _write(tmp_path, _corpus_row("VPWR"))
    again = _run(tmp_path, request_data, resume_extract=True)
    assert flat.call_count == 2
    (group,) = _substrate_finding(again["power_connectivity"])["nets"]
    assert (group["net"], group["instance_count"]) == ("VPWR", 2)


def test_replacement_during_flat_read_cannot_publish_under_old_key(
    tmp_path, request_data, monkeypatch
):
    real = extract.extract_netlist_from_layout

    def replace_then_read(*args, **kwargs):
        _write(tmp_path, _corpus_row("VPWR"))
        return real(*args, **kwargs)

    monkeypatch.setattr(extract, "extract_netlist_from_layout", replace_then_read)
    report = _run(tmp_path, request_data, keep_extracted=True)
    (excluded,) = report["power_connectivity"]["excluded_pins"]
    assert excluded["pin"] == "VNB" and "layout changed" in excluded["reason"]
    assert not list((tmp_path / ".klt/lvs").glob("substrate-bulk-*.json"))


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("top", None),
        ("label_scope", "top"),
        ("label_layers", {"metal1": [68, 5]}),
        ("declared_pins", ["a0", "y0"]),
        ("join_same_named_nets", True),
    ],
)
def test_changed_flat_options_trigger_fresh_work(
    tmp_path, request_data, flat, name, value
):
    _run(tmp_path, request_data, keep_extracted=True)
    request_data["layout"][name] = value
    _run(tmp_path, request_data, resume_extract=True)
    assert flat.call_count == 2


@pytest.mark.parametrize(
    "function", ["klt_version", "klayout_version", "deck_content_hash"]
)
def test_changed_extractor_or_deck_triggers_fresh_work(
    tmp_path, request_data, flat, monkeypatch, function
):
    _run(tmp_path, request_data, keep_extracted=True)
    monkeypatch.setattr(lvs_substrate_checkpoint, function, lambda *args: "different")
    _run(tmp_path, request_data, resume_extract=True)
    assert flat.call_count == 2


@pytest.mark.parametrize(
    "damage", ["missing", "malformed", "incomplete", "changed-net"]
)
def test_unusable_census_runs_flat_even_after_layout_resumes(
    tmp_path, request_data, flat, damage
):
    _run(tmp_path, request_data, keep_extracted=True)
    (path,) = (tmp_path / ".klt/lvs").glob("substrate-bulk-*.json")
    record = json.loads(path.read_text())
    if damage == "missing":
        path.unlink()
    elif damage == "malformed":
        path.write_text("{")
    elif damage == "incomplete":
        path.write_text("{}")
    else:
        # A parseable edit that would silently certify the wrong rail.
        record["census"]["devices"][0][0] = "VPWR"
        path.write_text(json.dumps(record))
    again = _run(tmp_path, request_data, keep_extracted=True, resume_extract=True)
    assert again["layout_checkpoint"]["resumed"]
    assert again["power_connectivity"]["status"] == "match"
    assert flat.call_count == 2
    _run(tmp_path, request_data, resume_extract=True)
    assert flat.call_count == 2


def _assert_resumed_finding(directory, request, flat, pin, net, count):
    first = _run(directory, request, keep_extracted=True)["power_connectivity"]
    again = _run(directory, request, resume_extract=True)["power_connectivity"]
    assert flat.call_count == 1
    assert first["status"] == again["status"] == "mismatch"
    finding = _substrate_finding(first, pin)
    assert _substrate_finding(again, pin) == finding
    assert [(g["net"], g["instance_count"]) for g in finding["nets"]] == [(net, count)]


def test_resume_preserves_per_master_attribution(tmp_path, flat):
    request = _row_request(
        tmp_path,
        scoped_row(b_in="ROW_B"),
        "gf180mcu",
        "ROW_A",
        _ROW_LEF,
        _ROW_PINS,
        {"VPW": "WRONG"},
        instances=1,
    )
    # The open island in ROW_B contributes no body to ROW_A's finding.
    _assert_resumed_finding(tmp_path, request, flat, "VPW", "A_GND", 1)


def test_resume_preserves_synthesized_net_identity(tmp_path, flat, request_data):
    _write(tmp_path, _corpus_row(None))
    request_data["options"]["power_connectivity"]["expected_nets"]["VNB"] = "VSUBS"
    _assert_resumed_finding(tmp_path, request_data, flat, "VNB", "vsubs", 2)


def test_resume_preserves_disjoint_same_named_nets(tmp_path, flat):
    request = _row_request(
        tmp_path,
        same_named_row(ties=("VSS", "VSS")),
        "gf180mcu",
        _CELL,
        _LEF,
        _PINS,
        {"VPW": "VSS"},
    )
    _assert_resumed_finding(tmp_path, request, flat, "VPW", "VSS$1", 1)
    request["layout"]["deck_options"] = {"poly_res": "2k"}
    _run(tmp_path, request, resume_extract=True)
    assert flat.call_count == 2


def test_check_rerun_still_extracts(tmp_path, request_data, monkeypatch, capfd):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".git").mkdir()
    saved = tmp_path / "report.json"
    saved.write_text(json.dumps(_run(tmp_path, request_data, keep_extracted=True)))
    assert main(["lvs", "--check", str(saved), "--rerun", "--format", "json"]) == 0
    rerun = json.loads(capfd.readouterr().out)
    assert rerun["status"] == "match" and rerun["drift"] == []
    # Replay runs in a supervised process. The abstract pass's read_layout is
    # under timing.extract_layout; a run-level read_layout is the flat pass.
    stages = rerun["fresh"]["timing"]["stages"]
    assert {"extract_layout", "substrate_bulk", "read_layout"} <= stages.keys()


@pytest.mark.parametrize(
    "census",
    [
        {"substrate_net": None, "devices": []},
        {"substrate_net": "vsubs", "devices": [["VGND", "ROW_A", 1]]},
        {"substrate_net": "vsubs", "devices": [["VGND", ["ROW_A"], 0]]},
    ],
)
def test_partial_or_ill_typed_evidence_cannot_be_graded(tmp_path, census):
    from klayout_tools._digest import canonical_json_sha256

    path = tmp_path / "census.json"
    path.write_text(
        json.dumps(
            {
                "census": census,
                "sha256": canonical_json_sha256([path.name, census]),
            }
        )
    )
    assert lvs_substrate_checkpoint.read_census(path) is None


def test_failed_publication_preserves_the_completed_empty_census(tmp_path, monkeypatch):
    from pathlib import Path

    from klayout_tools.lvs_substrate_checkpoint import (
        FlatNmosBulk,
        read_census,
        write_census,
    )

    path = tmp_path / "census.json"
    empty = FlatNmosBulk.completed((), "vsubs")
    write_census(path, empty)

    def fail_replace(*args):
        raise OSError("disk full")

    monkeypatch.setattr(Path, "replace", fail_replace)
    with pytest.raises(lvs.LvsError, match="could not retain substrate bulk census"):
        write_census(path, FlatNmosBulk.completed((), "different"))
    assert read_census(path) == empty
    assert "no NMOS device" in empty.reason


def test_key_uses_the_registered_user_deck_and_requires_an_engine_version(
    tmp_path, monkeypatch
):
    from klayout_tools.decks.user_deck import open_user_deck, registered_user_deck
    from klayout_tools.lvs_substrate_checkpoint import census_path

    layout = tmp_path / "layout.gds"
    layout.write_bytes(b"layout")
    deck = tmp_path / "custom.py"
    source = "from klayout_tools.decks.sky130 import EXTRACTION_DECK\n"

    def key(text):
        deck.write_text(text)
        with open_user_deck(str(deck)) as loaded, registered_user_deck(loaded):
            return census_path(str(tmp_path), str(layout), loaded.name, {})

    first = key(source)
    assert first is not None and key(source + "# revised\n") != first
    monkeypatch.setattr(lvs_substrate_checkpoint, "klayout_version", lambda: None)
    assert key(source) is None
