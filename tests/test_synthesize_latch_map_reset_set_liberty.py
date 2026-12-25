"""``request.latch_map``'s single-control keys against the Liberty (issue
#11072): what :mod:`klayout_tools.synthesize_latch_map` reads -- the control
pin and its level from ``clear``/``preset``, as ``q`` sees it -- and what it
refuses rather than guesses. The fixture and entry shapes live in
``test_synthesize_latch_map_reset_set.py``."""

from __future__ import annotations

import json

import pytest

from klayout_tools import synthesize, synthesize_driving_cell, synthesize_latch_map
from klayout_tools.cli import main
from klayout_tools.synthesize import SynthesizeError
from test_synthesize import (
    _GCD_RTL,
    _base_request,
    _isolate_pdk,
    _make_pdk_install,
    _stub_yosys_success,
    _write,
    _write_request,
)
from test_synthesize_latch_map_reset_set import (
    _CONTROL_LIBERTY,
    _PLAIN,
    _RESET_N,
    _RESET_P,
    _SET_N,
    _SET_N_AS_RESET,
    _refused,
    _resolve,
)


@pytest.fixture
def control_liberty(tmp_path):
    return _write(tmp_path / "control.lib", _CONTROL_LIBERTY)


# --------------------------------------------------------------------------- #
# Liberty validation
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "key, entry",
    [
        ("positive_reset", _RESET_N),
        ("positive_reset", _RESET_P),
        ("negative_reset", {**_RESET_N, "enable": "EN", "cell": "LAT_N_RN"}),
        ("negative_reset", {**_RESET_N, "invert_enable": True}),
        ("positive_set", _SET_N),
        (
            "positive_set",
            {"cell": "LAT_S", "enable": "E", "data": "D", "q": "Q", "set": "S"},
        ),
        # No `function` declares no inversion: the request author owns it.
        ("positive_reset", {**_RESET_N, "cell": "LAT_RN_NOFN"}),
    ],
)
def test_accepted_single_control_entries(control_liberty, key, entry):
    latch_map = _resolve(key, entry)
    block = synthesize._validate_latch_map_against_liberty(latch_map, control_liberty)
    assert block == {"mapped": latch_map, "validated": True, "techmap_path": None}


@pytest.mark.parametrize("cell", ["LAT_RN_NQ", "LAT_RN_TICK"])
def test_inverted_q_swaps_clear_and_preset(control_liberty, cell):
    """The control acts on the state variable, so a ``Q`` that is its
    complement turns the cell's ``clear`` into a set as ``q`` sees it."""
    entry = {**_RESET_N, "cell": cell}
    message = _refused({"positive_reset": entry}, control_liberty)
    assert message.startswith(
        "request.latch_map.positive_reset.cell has no latch preset"
    )
    assert "map this cell under 'positive_set'" in message
    set_entry = {**entry, "set": "RN"}
    del set_entry["reset"]
    latch_map = _resolve("positive_set", set_entry)
    block = synthesize._validate_latch_map_against_liberty(latch_map, control_liberty)
    assert block["mapped"] == {"positive_set": set_entry}


def test_unreadable_q_function_is_refused(control_liberty):
    assert _refused(
        {"positive_reset": {**_RESET_N, "cell": "LAT_RN_BADFN"}}, control_liberty
    ) == (
        "request.latch_map.positive_reset.q 'Q' has function 'IQ2&EN' in cell "
        "'LAT_RN_BADFN' in the resolved liberty 'control.lib', which names no "
        "single pin; latch_map reads the reset against the latch state "
        "variable, so q must carry it or its complement"
    )


@pytest.mark.parametrize(
    "key, entry, other_key",
    [
        ("positive_reset", _SET_N_AS_RESET, "positive_set"),
        (
            "positive_reset",
            {"cell": "LAT_S", "enable": "E", "data": "D", "q": "Q", "reset": "S"},
            "positive_set",
        ),
        ("positive_set", {**_RESET_N, "set": "RN"}, "positive_reset"),
    ],
)
def test_wrong_kind_is_refused(control_liberty, key, entry, other_key):
    # A reset key naming a set-only cell, and the reverse: the entry's
    # control pin is a real pin of the cell, but not one the cell resets on.
    message = _refused({key: entry}, control_liberty)
    assert message.startswith(f"request.latch_map.{key}.cell has no latch ")
    assert f"'{entry['cell']}'" in message
    assert "control.lib" in message
    assert f"map this cell under '{other_key}'" in message


def test_wrong_kind_message_quotes_the_other_control(control_liberty):
    assert _refused({"positive_reset": _SET_N_AS_RESET}, control_liberty) == (
        "request.latch_map.positive_reset.cell has no latch clear in cell "
        "'LAT_SN' in the resolved liberty 'control.lib', only preset "
        "'(!SETN)', so its control sets the latch; map this cell under "
        "'positive_set' or name a latch with a clear"
    )


def test_compound_control_is_refused(control_liberty):
    assert _refused(
        {"positive_reset": {**_RESET_N, "cell": "LAT_COMPOUND_CLEAR"}}, control_liberty
    ) == (
        "request.latch_map.positive_reset.cell has latch clear 'RN&EN' in cell "
        "'LAT_COMPOUND_CLEAR' in the resolved liberty 'control.lib', which "
        "names no single pin; latch_map cannot tell which pin resets the "
        "latch or at what level, so name a latch whose clear is a single pin "
        "(PIN, !PIN or PIN')"
    )


def test_latch_without_control_is_refused_and_pointed_at_the_plain_key(control_liberty):
    assert _refused(
        {"positive_reset": {**_RESET_N, "cell": "LAT_NOCTL"}}, control_liberty
    ) == (
        "request.latch_map.positive_reset.cell has no latch clear or preset in "
        "cell 'LAT_NOCTL' in the resolved liberty 'control.lib', so latch_map "
        "cannot tell which pin resets the latch; 'positive_reset' needs a "
        "latch with a single-pin clear -- for a latch with neither, use the "
        "'positive' key"
    )


def test_cell_with_both_controls_is_refused(control_liberty):
    assert _refused(
        {"positive_reset": {**_RESET_N, "cell": "LAT_RSN"}}, control_liberty
    ) == (
        "request.latch_map.positive_reset.cell has both latch clear ('(!RN)') "
        "and preset ('(!SETN)') in the resolved liberty 'control.lib'; "
        "latch_map connects only the reset, so the cell's preset pin would be "
        "left unconnected -- name a latch with a clear and no preset"
    )


def test_control_pin_that_is_not_the_control_pin_is_refused(control_liberty):
    assert _refused(
        {"positive_reset": {**_RESET_N, "cell": "LAT_RN_X", "reset": "X"}},
        control_liberty,
    ) == (
        "request.latch_map.positive_reset.reset 'X' is not the reset pin of "
        "cell 'LAT_RN_X' in the resolved liberty 'control.lib' (its latch "
        "clear is '(!RN)'); latch_map.reset must name that pin"
    )


def test_control_pin_the_cell_lacks_is_refused_by_the_pin_check(control_liberty):
    assert _refused(
        {"positive_reset": {**_RESET_N, "reset": "NOPE"}}, control_liberty
    ) == (
        "request.latch_map.positive_reset.reset 'NOPE' is not a pin of cell "
        "'LAT_RN' in the resolved liberty 'control.lib' (its pins are D, E, RN, Q)"
    )


def test_shared_checks_run_under_the_single_control_key(control_liberty):
    # The unknown-cell and enable-polarity checks name the key as written,
    # and the polarity advice points at the sibling single-control key.
    assert _refused(
        {"positive_reset": {**_RESET_N, "cell": "NOPE"}}, control_liberty
    ) == (
        "request.latch_map.positive_reset.cell 'NOPE' is not a cell in the "
        "resolved liberty 'control.lib'"
    )
    message = _refused(
        {"positive_reset": {**_RESET_N, "enable": "EN", "cell": "LAT_N_RN"}},
        control_liberty,
    )
    assert "request.latch_map.positive_reset.cell 'LAT_N_RN'" in message
    assert "active-low" in message
    assert "map this cell under 'negative_reset'" in message


def test_unreadable_liberty_refuses_a_single_control_key(tmp_path):
    missing = str(tmp_path / "missing.lib")
    with pytest.raises(SynthesizeError) as excinfo:
        synthesize._validate_latch_map_against_liberty(
            {"negative_reset": {**_RESET_N, "invert_enable": True}}, missing
        )
    assert str(excinfo.value) == (
        "request.latch_map.negative_reset needs the resolved liberty "
        "'missing.lib' to read cell 'LAT_RN': the reset pin and its active "
        "level come from its latch clear/preset and must not be guessed, but "
        "the liberty could not be read -- fix the liberty, or use the "
        "'negative' key for a latch without a reset"
    )
    # A plain map is left unchecked there, exactly as before.
    block = synthesize._validate_latch_map_against_liberty(
        {"negative": _PLAIN}, missing
    )
    assert block["validated"] is False


def test_refused_entry_writes_no_techmap(tmp_path):
    liberty = _write(tmp_path / "control.lib", _CONTROL_LIBERTY)
    with pytest.raises(SynthesizeError, match="positive_reset"):
        synthesize._prepare_latch_map(
            {"positive_reset": _SET_N_AS_RESET},
            liberty,
            str(tmp_path),
            "top",
        )
    assert not (tmp_path / "top_latch_map.v").exists()


def test_latch_control_liberty_error_ignores_plain_keys(control_liberty):
    assert (
        synthesize_latch_map.latch_control_liberty_error(
            {"negative": _PLAIN}, control_liberty
        )
        is None
    )
    assert (
        synthesize_latch_map.latch_control_liberty_error(
            {"positive_reset": _RESET_N}, str(control_liberty) + ".missing"
        )
        is not None
    )


def test_control_reader_helpers(control_liberty):
    library = synthesize_driving_cell._parse_liberty_or_none(control_liberty)
    assert synthesize_latch_map._q_inverted(library, "LAT_RN", "Q") is False
    assert synthesize_latch_map._q_inverted(library, "LAT_RN_NQ", "Q") is True
    assert synthesize_latch_map._q_inverted(library, "LAT_RN_TICK", "Q") is True
    assert synthesize_latch_map._q_inverted(library, "LAT_RN_NOFN", "Q") is False
    assert synthesize_latch_map._q_inverted(library, "LAT_RN_BADFN", "Q") is None
    assert synthesize_latch_map._q_inverted(library, "LAT_RN", "NOQE") is False
    assert synthesize_latch_map._control_pin(library, "LAT_RN", "clear") == (
        "RN",
        "negative",
    )
    assert synthesize_latch_map._control_pin(library, "LAT_R", "clear") == (
        "R",
        "positive",
    )
    assert synthesize_latch_map._control_pin(library, "LAT_RN", "preset") is None
    assert (
        synthesize_latch_map._control_pin(library, "LAT_COMPOUND_CLEAR", "clear")
        is None
    )
    assert (
        synthesize_latch_map._declared(library, "LAT_COMPOUND_CLEAR", "clear")
        == "RN&EN"
    )
    assert synthesize_latch_map._declared(library, "LAT_NOCTL", "clear") is None
    assert synthesize_latch_map._source_attribute("reset", False) == "clear"
    assert synthesize_latch_map._source_attribute("reset", True) == "preset"
    assert synthesize_latch_map._source_attribute("set", True) == "clear"


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def _cli(tmp_path, monkeypatch, capsys, latch_map):
    """``klt synthesize`` against a stub sky130 install whose liberty is the
    fixture (Yosys stubbed); ``(exit code, the JSON emitted)``."""
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    _make_pdk_install(install_root, "sky130A")
    liberty = (
        install_root
        / "sky130A"
        / "libs.ref"
        / "sky130_fd_sc_hd"
        / "lib"
        / "sky130_fd_sc_hd__tt_025C_1v80.lib"
    )
    liberty.write_text(_CONTROL_LIBERTY, encoding="utf-8")
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    _write(tmp_path / "gcd.v", _GCD_RTL)
    request_path = _write_request(
        tmp_path / "request.json", _base_request(latch_map=latch_map)
    )
    _stub_yosys_success(monkeypatch)
    exit_code = main(["synthesize", request_path, "--format", "json"])
    captured = capsys.readouterr()
    return exit_code, json.loads(captured.err if exit_code else captured.out)


@pytest.mark.parametrize(
    "key, entry, fragment",
    [
        ("positive_reset", _SET_N_AS_RESET, "only preset"),
        (
            "positive_reset",
            {**_RESET_N, "cell": "LAT_RN_X", "reset": "X"},
            "is not the reset pin",
        ),
        ("positive_reset", {**_RESET_N, "reset": "NOPE"}, "is not a pin of"),
        (
            "positive_reset",
            {**_RESET_N, "cell": "LAT_COMPOUND_CLEAR"},
            "names no single pin",
        ),
        ("positive_reset", {**_RESET_N, "cell": "LAT_RSN"}, "both latch clear"),
    ],
)
def test_cli_refused_single_control_entry_exits_one(
    tmp_path, monkeypatch, capsys, real_build_identity_git, key, entry, fragment
):
    exit_code, err = _cli(tmp_path, monkeypatch, capsys, {key: entry})
    assert exit_code == 1
    assert err["schema_version"] == 1
    assert err["error"]["command"] == "synthesize"
    assert f"request.latch_map.{key}" in err["error"]["message"]
    assert fragment in err["error"]["message"]
    assert not list((tmp_path / ".klt").rglob("*_latch_map.v"))


def test_cli_accepted_single_control_entry_echoes_it(
    tmp_path, monkeypatch, capsys, real_build_identity_git
):
    entry = {**_RESET_N, "invert_enable": True}
    exit_code, report = _cli(tmp_path, monkeypatch, capsys, {"negative_reset": entry})
    assert exit_code == 0
    assert report["latch_map"]["mapped"] == {"negative_reset": entry}
    assert report["latch_map"]["validated"] is True
