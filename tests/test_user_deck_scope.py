"""Overlapping calls must resolve their own deck from extraction through provenance."""

import hashlib
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from klayout_tools import extract
from klayout_tools.decks import get_extraction_deck
from klayout_tools.decks.user_deck import (
    load_user_deck,
    registered_deck,
    registered_user_deck,
)
from klayout_tools.lvs import run_lvs
from test_user_deck import DECK_SOURCE, _finfet_inputs


def test_overlapping_extract_calls_can_share_a_stem(tmp_path, monkeypatch):
    inputs = {}
    for label in ("alpha", "beta"):
        directory = tmp_path / label
        directory.mkdir()
        layout, _, _ = _finfet_inputs(directory)
        source = directory / "process.py"
        source.write_text(
            DECK_SOURCE.replace('nfet_class="nfin"', f'nfet_class="{label}"')
        )
        inputs[label] = (layout, source, directory / "out.sp")

    validate = extract.validate_run_extract_args
    both_registered = threading.Barrier(2, timeout=15)
    first_done = threading.Event()

    def interleave(*args, **kwargs):
        both_registered.wait()
        if threading.current_thread().name == "beta":
            assert first_done.wait(timeout=15)
        return validate(*args, **kwargs)

    monkeypatch.setattr(extract, "validate_run_extract_args", interleave)

    def run(label):
        threading.current_thread().name = label
        layout, source, output = inputs[label]
        try:
            return extract.run_extract(
                layout, None, deck_file=str(source), output=str(output)
            )
        finally:
            if label == "alpha":
                first_done.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        reports = list(pool.map(run, inputs))
    for label, report in zip(inputs, reports, strict=True):
        assert report["device_counts"] == {label: 1, "pfin": 1}
        expected = hashlib.sha256(inputs[label][1].read_bytes()).hexdigest()
        assert report["provenance"]["deck"]["content_hash"] == f"sha256:{expected}"
    assert registered_deck("process") is None


def test_nested_lvs_restores_the_enclosing_deck(tmp_path):
    layout, path, ref = _finfet_inputs(tmp_path)
    outer = load_user_deck(path)
    inner = tmp_path / "inner"
    inner.mkdir()
    same_name = inner / Path(path).name
    same_name.write_text(DECK_SOURCE)
    plain = {"layout": {"netlist": ref}, "reference": {"netlist": ref}}
    request = {
        "layout": {"file": layout},
        "reference": {"netlist": ref},
        "deck_file": str(same_name),
    }
    with registered_user_deck(outer):
        assert run_lvs(json.dumps(plain))["status"] == "match"
        assert registered_deck(outer.name) is outer
        assert run_lvs(json.dumps(request))["status"] == "match"
        assert get_extraction_deck(outer.name) is outer.deck
    assert registered_deck(outer.name) is None
