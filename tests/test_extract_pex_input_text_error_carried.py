"""The strings each ``ExtractError`` / ``PexError`` names in ``carried``, for
the ``--format text`` error line to show escaped (issues #10766, #10778).

The CLI side of the same contract, and the shared values, are in
``test_extract_pex_input_text_error``.
"""

from __future__ import annotations

import json
import sys

import pytest

from klayout_tools.extract import ExtractError, run_extract
from klayout_tools.extract_batch import _checked_layout
from klayout_tools.extract_preflight import preflight_layout
from klayout_tools.extract_runset import _layout_identity, run_extract_klayout_runset
from klayout_tools.pex import (
    PexError,
    _load_testbench_requests,
    _resolve_measured_reference,
    _resolve_testbench_body,
)
from klayout_tools.pex_async import AsyncLegs
from klayout_tools.pex_dry_run import run_pex_dry_run
from test_extract import _make_inverter_layout, _write_gds
from test_extract_pex_input_text_error import (
    _HOSTILE,
    _deck_error,
    _klayout_read_error,
)

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="a POSIX file name may hold ESC and newline"
)


@pytest.fixture
def gds(tmp_path) -> str:
    return _write_gds(_make_inverter_layout(), tmp_path / "inv.gds")


def test_an_extract_error_carries_nothing_unless_told():
    assert ExtractError("file not found: x").carried == ()


def test_the_extract_errors_name_the_strings_they_cite(gds, tmp_path):
    """The library's errors name what their messages interpolate; ``str`` of
    each -- what a library caller and the JSON envelope read -- is as before."""
    missing = f"{tmp_path}/{_HOSTILE}.gds"
    with pytest.raises(ExtractError) as raised:
        preflight_layout(missing, "sky130")
    assert raised.value.carried == (missing,)
    assert str(raised.value) == f"file not found: {missing}"

    with pytest.raises(ExtractError) as raised:
        preflight_layout(gds, _HOSTILE)
    assert raised.value.carried == (_HOSTILE,)
    assert str(raised.value) == _deck_error(_HOSTILE)

    with pytest.raises(ExtractError) as raised:
        run_extract(gds, _HOSTILE, parasitics=True)
    assert raised.value.carried == (_HOSTILE,)
    assert str(raised.value) == _deck_error(_HOSTILE)

    with pytest.raises(ExtractError) as raised:
        preflight_layout(gds, "sky130", top=_HOSTILE)
    assert raised.value.carried == (_HOSTILE, gds)
    assert str(raised.value) == f"cell '{_HOSTILE}' not found in '{gds}'"

    unreadable = tmp_path / f"{_HOSTILE}.txt"
    unreadable.write_text("not a layout\n")
    klayout_message = _klayout_read_error(str(unreadable))
    with pytest.raises(ExtractError) as raised:
        preflight_layout(str(unreadable), "sky130")
    assert raised.value.carried == (str(unreadable), klayout_message)
    assert str(raised.value) == (
        f"could not read layout '{unreadable}': {klayout_message}"
    )

    deck_file = f"{tmp_path}/{_HOSTILE}.lylvs"
    with pytest.raises(ExtractError) as raised:
        run_extract_klayout_runset(gds, deck_file=deck_file)
    assert raised.value.carried == (deck_file,)
    assert str(raised.value) == f"--deck-file not found: {deck_file}"

    (tmp_path / "deck.lylvs").write_text("# lvs\n")
    with pytest.raises(ExtractError) as raised:
        run_extract_klayout_runset(missing, deck_file=str(tmp_path / "deck.lylvs"))
    assert raised.value.carried == (missing,)
    assert str(raised.value) == f"file not found: {missing}"

    with pytest.raises(ExtractError) as raised:
        _layout_identity(gds, _HOSTILE)
    assert raised.value.carried == (_HOSTILE, gds)

    unreadable = tmp_path / f"{_HOSTILE}.txt"
    unreadable.write_text("not a layout\n")
    klayout_message = _klayout_read_error(str(unreadable))
    with pytest.raises(ExtractError) as raised:
        _layout_identity(str(unreadable), None)
    assert raised.value.carried == (str(unreadable), klayout_message)
    assert str(raised.value) == (
        f"could not read layout '{unreadable}': {klayout_message}"
    )

    with pytest.raises(ExtractError) as raised:
        _layout_identity(missing, None)
    assert raised.value.carried == (missing,)
    assert str(raised.value) == f"file not found: {missing}"

    with pytest.raises(ExtractError) as raised:
        _checked_layout({"file": missing}, str(tmp_path))
    assert raised.value.carried == (missing,)
    assert str(raised.value) == f"layout file not found: {missing}"


def test_the_pex_errors_name_the_strings_they_cite(gds, tmp_path):
    missing = f"{tmp_path}/{_HOSTILE}.json"
    with pytest.raises(PexError) as raised:
        run_pex_dry_run(gds, [], _HOSTILE, extract_only=True)
    deck_error = raised.value.__cause__
    assert isinstance(deck_error, ExtractError)
    assert deck_error.carried == (_HOSTILE,)
    assert str(raised.value) == f"extraction failed: {_deck_error(_HOSTILE)}"

    request = tmp_path / "request.json"
    body = f"{tmp_path}/{_HOSTILE}.spice"
    request.write_text(json.dumps({"netlist": body, "analysis": {"kind": "op"}}))
    with pytest.raises(PexError) as raised:
        _resolve_testbench_body(str(request), {"netlist": body})
    assert raised.value.carried == (str(request), body)
    assert str(raised.value) == f"testbench '{request}': netlist not found: {body}"

    with pytest.raises(PexError) as raised:
        _load_testbench_requests([missing], None)
    assert raised.value.carried == (missing, f"file not found: {missing}")
    assert str(raised.value) == f"testbench '{missing}': file not found: {missing}"

    reference = f"{tmp_path}/{_HOSTILE}.spice"
    with pytest.raises(PexError) as raised:
        _resolve_measured_reference(reference)
    assert raised.value.carried == (reference,)
    assert str(raised.value) == f"--reference-netlist could not be read: {reference}"

    with pytest.raises(PexError) as raised:
        AsyncLegs._load(missing)
    assert raised.value.carried == (missing,)
    assert raised.value.code == "pex_manifest_invalid"
