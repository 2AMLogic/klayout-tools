"""Overlapping calls must resolve their own deck from extraction through provenance."""

import hashlib
import io
import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from klayout_tools import _warn, extract
from klayout_tools.cli import main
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


def test_overlapping_quiet_loads_keep_the_callers_streams(tmp_path, monkeypatch):
    """A second load begins while a JSON ``extract`` is importing its deck and
    is still importing when that report is written."""
    layout, _, _ = _finfet_inputs(tmp_path)
    importing = [threading.Event(), threading.Event()]
    release = [threading.Event(), threading.Event()]
    decks = []
    for index, label in enumerate(("first", "second")):
        source = tmp_path / f"{label}.py"
        source.write_text(
            DECK_SOURCE + "\nimport builtins\n"
            f"builtins._klt_importing[{index}].set()\n"
            f"builtins._klt_release[{index}].wait(2)\n"
            "print('import noise')\n"
        )
        decks.append(str(source))
    monkeypatch.setattr("builtins._klt_importing", importing, raising=False)
    monkeypatch.setattr("builtins._klt_release", release, raising=False)
    stdout, stderr = io.StringIO(), io.StringIO()
    monkeypatch.setattr(sys, "stdout", stdout)
    monkeypatch.setattr(sys, "stderr", stderr)
    argv = ["extract", layout, "--deck-file", decks[0], "--no-netlist"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(main, [*argv, "--format", "json"])
        assert importing[0].wait(15)
        assert _warn.is_armed()
        second = pool.submit(load_user_deck, decks[1])
        # Give the second load the chance to nest inside the first.
        importing[1].wait(0.5)
        release[0].set()
        assert importing[1].wait(15)
        release[1].set()
        assert first.result(timeout=30) == 0
        second.result(timeout=30)

    assert sys.stdout is stdout and sys.stderr is stderr
    assert not stdout.closed and not stderr.closed
    assert json.loads(stdout.getvalue())["deck"] == "first"
    assert "import noise" not in stderr.getvalue()
