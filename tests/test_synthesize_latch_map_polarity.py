"""``request.latch_map`` polarity guard (issue #9215): ``latch_map`` is a 1:1
pin substitution, so an entry naming a latch of the other polarity must be
refused when the resolved liberty declares it -- unless the entry opts into
``invert_enable`` (issue #9411), which inserts a ``$_NOT_`` on the enable and
so requires a cell of the *opposite* polarity."""

from __future__ import annotations

import json
import os

import pytest

from klayout_tools import pdk as pdk_module
from klayout_tools import synthesize, synthesize_driving_cell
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
from test_synthesize_arithmetic import requires_engine
from test_synthesize_latch_map import (
    _CLOCK_GATE_RTL,
    _LATCH_CELLS,
    _REAL_SKY130_VARIANT,
    requires_latch_engine,
)

#: A hand-written liberty (no PDK data) whose ``latch`` groups use the two
#: syntaxes the installed libraries do -- sky130's quoted cell names and
#: ``latch ("IQ","IQ_N")`` and gf180's bare ``cell(NAME) { latch(IQ,IQN)`` --
#: and whose ``enable`` values are the forms seen there (``"E"``, ``"GATE"``,
#: ``"!GATE_N"``) plus the ones a reader must decline rather than guess.
_FIXTURE_LIBERTY = """\
library (fixture) {
    default_operating_conditions : "tt_025C_1v80";
    nom_process : 1.0;
    nom_temperature : 25.0;
    nom_voltage : 1.8;
    cell (LAT_P) {
        area : 1;
        latch (IQ, IQ_N) { data_in : "D"; enable : "E"; }
    }
    cell ("LAT_N") {
        area : 1;
        latch ("IQ","IQ_N") { data_in : "D"; enable : "!GATE_N"; }
    }
    cell (LAT_N_TICK) {
        area : 1;
        latch (IQ, IQ_N) { data_in : "D"; enable : "GATE_N'"; }
    }
    cell (LAT_N_PAREN) {
        area : 1;
        latch(IQ,IQN) { enable : "(!E)" ; data_in : "D" ; }
    }
    cell (LAT_COMPOUND) {
        area : 1;
        latch (IQ, IQ_N) { data_in : "D"; enable : "E&EN"; }
    }
    cell (LAT_NO_ENABLE) {
        area : 1;
        latch (IQ, IQ_N) { data_in : "D"; }
    }
    cell (FLOP) {
        area : 1;
        ff (IQ, IQ_N) { clocked_on : "CLK"; next_state : "D"; }
    }
    cell (NO_SEQUENTIAL_GROUP) { area : 1; }
}
"""

_GF180_LIBRARY = "gf180mcu_fd_sc_mcu7t5v0"
#: The issue #9215 report's entry: gf180mcu ships active-high-enable latches
#: only (every ``latq_*``/``latrnq_*`` has liberty ``enable : "E"``).
_GF180_ENTRY = {
    "cell": "gf180mcu_fd_sc_mcu7t5v0__latq_1",
    "enable": "E",
    "data": "D",
    "q": "Q",
}


def _entry(cell, enable="E", **extra):
    return {"cell": cell, "enable": enable, "data": "D", "q": "Q", **extra}


def _inverted(cell, enable="E"):
    return _entry(cell, enable, invert_enable=True)


@pytest.fixture
def fixture_liberty(tmp_path):
    return _write(tmp_path / "fixture.lib", _FIXTURE_LIBERTY)


@pytest.mark.parametrize(
    "expression, polarity",
    [
        ("E", "positive"),
        (" GATE ", "positive"),
        ("(E)", "positive"),
        ("!GATE_N", "negative"),
        ("! GATE_N", "negative"),
        ("GATE_N'", "negative"),
        ("(!E)", "negative"),
        ("(E)&(F)", None),
        ("E&EN", None),
        ("!(E|F)", None),
        ("(E", None),
        ("!E'", None),
        ("!", None),
        ("", None),
    ],
)
def test_latch_enable_polarity_expression_forms(expression, polarity):
    assert synthesize_driving_cell.latch_enable_polarity(expression) == polarity


def test_liberty_latch_polarities_reads_the_fixture(fixture_liberty):
    assert synthesize_driving_cell.liberty_latch_polarities(fixture_liberty) == {
        "LAT_P": "positive",
        "LAT_N": "negative",
        "LAT_N_TICK": "negative",
        "LAT_N_PAREN": "negative",
    }


def test_liberty_latch_polarities_unreadable_is_none(tmp_path):
    missing = str(tmp_path / "missing.lib")
    assert synthesize_driving_cell.liberty_latch_polarities(missing) is None
    broken = _write(
        tmp_path / "broken.lib",
        'library (b) { cell (X) { latch (IQ) { enable : "E" } }',
    )
    assert synthesize_driving_cell.liberty_latch_polarities(broken) is None


@pytest.mark.parametrize(
    "polarity, cell, actual",
    [("negative", "LAT_P", "active-high"), ("positive", "LAT_N", "active-low")],
)
def test_polarity_mismatch_is_rejected(fixture_liberty, polarity, cell, actual):
    # The same shape-validation the real flow applies first.
    latch_map = synthesize._resolve_latch_map({"latch_map": {polarity: _entry(cell)}})
    with pytest.raises(SynthesizeError) as excinfo:
        synthesize._validate_latch_map_against_liberty(latch_map, fixture_liberty)
    message = str(excinfo.value)
    assert f"request.latch_map.{polarity}" in message
    assert f"'{cell}'" in message
    assert actual in message
    assert "fixture.lib" in message


@pytest.mark.parametrize(
    "latch_map",
    [
        {"positive": _entry("LAT_P")},
        {"negative": _entry("LAT_N", "GATE_N")},
        {"positive": _entry("LAT_P"), "negative": _entry("LAT_N_TICK", "GATE_N")},
    ],
)
def test_matched_polarity_is_accepted(fixture_liberty, latch_map):
    block = synthesize._validate_latch_map_against_liberty(latch_map, fixture_liberty)
    assert block == {"mapped": latch_map, "validated": True, "techmap_path": None}


@pytest.mark.parametrize("polarity", ["positive", "negative"])
@pytest.mark.parametrize(
    "cell",
    ["LAT_COMPOUND", "LAT_NO_ENABLE", "FLOP", "NO_SEQUENTIAL_GROUP"],
)
def test_undeterminable_polarity_is_accepted_as_before(fixture_liberty, polarity, cell):
    latch_map = {polarity: _entry(cell)}
    block = synthesize._validate_latch_map_against_liberty(latch_map, fixture_liberty)
    assert block == {"mapped": latch_map, "validated": True, "techmap_path": None}


def test_both_checks_need_the_liberty(tmp_path):
    # Unreadable liberty: neither check runs, exactly as before.
    for latch_map in ({"negative": _entry("LAT_P")}, {"negative": _entry("NOPE")}):
        block = synthesize._validate_latch_map_against_liberty(
            latch_map, str(tmp_path / "missing.lib")
        )
        assert block["validated"] is False


def test_unknown_cell_message_is_unchanged(fixture_liberty):
    with pytest.raises(SynthesizeError) as excinfo:
        synthesize._validate_latch_map_against_liberty(
            {"negative": _entry("NOPE")}, fixture_liberty
        )
    assert str(excinfo.value) == (
        "request.latch_map.negative.cell 'NOPE' is not a cell in the resolved "
        "liberty 'fixture.lib'"
    )


def test_mismatch_writes_no_techmap(tmp_path):
    liberty = _write(tmp_path / "fixture.lib", _FIXTURE_LIBERTY)
    with pytest.raises(SynthesizeError, match="active-high"):
        synthesize._prepare_latch_map(
            {"negative": _entry("LAT_P")}, liberty, str(tmp_path), "top"
        )
    assert not (tmp_path / "top_latch_map.v").exists()


def test_cli_polarity_mismatch_exits_one_with_json_error(
    tmp_path, monkeypatch, capsys, real_build_identity_git
):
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
    liberty.write_text(_FIXTURE_LIBERTY, encoding="utf-8")
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    _write(tmp_path / "gcd.v", _GCD_RTL)
    request_path = _write_request(
        tmp_path / "request.json",
        _base_request(latch_map={"negative": _entry("LAT_P")}),
    )
    _stub_yosys_success(monkeypatch)

    exit_code = main(["synthesize", request_path, "--format", "json"])

    assert exit_code == 1
    err = json.loads(capsys.readouterr().err)
    assert err["schema_version"] == 1
    assert err["error"]["command"] == "synthesize"
    assert "request.latch_map.negative" in err["error"]["message"]
    assert "active-high" in err["error"]["message"]
    assert not list((tmp_path / ".klt").rglob("*_latch_map.v"))


# --------------------------------------------------------------------------- #
# Real libraries: sky130 (both polarities) and gf180 (active-high only)
# --------------------------------------------------------------------------- #


def _find_real_library_variant(library: str) -> tuple[str, str] | None:
    """Search every install/variant ``list_pdks()`` discovers for one shipping
    a ``libs.ref/<library>/lib`` directory. Returns ``(root, variant)`` or
    ``None``."""
    try:
        result = pdk_module.list_pdks()
    except Exception:
        return None
    for install in result["installs"]:
        for variant in install["variants"]:
            candidate = os.path.join(
                install["root"], variant["name"], "libs.ref", library, "lib"
            )
            if os.path.isdir(candidate):
                return install["root"], variant["name"]
    return None


_REAL_GF180_7T5V0_VARIANT = _find_real_library_variant(_GF180_LIBRARY)

requires_gf180_latch_engine = pytest.mark.skipif(
    _REAL_GF180_7T5V0_VARIANT is None,
    reason="needs an installed gf180mcu_fd_sc_mcu7t5v0 liberty",
)


def _real_liberty(variant: tuple[str, str], library: str, corner: str) -> str:
    root, name = variant
    return os.path.join(
        root, name, "libs.ref", library, "lib", f"{library}__{corner}.lib"
    )


def _run_in(tmp_path, monkeypatch, library, latch_map, rtl=_CLOCK_GATE_RTL):
    """``run_synthesize`` on ``rtl`` (the clock-gate RTL by default) against
    ``library``'s default corner, with ``latch_map``."""
    root, variant = {
        "sky130_fd_sc_hd": _REAL_SKY130_VARIANT,
        _GF180_LIBRARY: _REAL_GF180_7T5V0_VARIANT,
    }[library]
    monkeypatch.setenv("PDK_ROOT", root)
    monkeypatch.setenv("PDK", variant)
    (tmp_path / "clk_gate.v").write_text(rtl)
    request = {
        "sources": ["clk_gate.v"],
        "hdl_toplevel": "clk_gate",
        "pdk": {"cell_library": library},
        "latch_map": latch_map,
    }
    request_path = _write_request(tmp_path / "request.json", request)
    return synthesize.run_synthesize(request_path)


def _no_techmap_written(tmp_path):
    return not list((tmp_path / ".klt").rglob("*_latch_map.v"))


@requires_latch_engine
@pytest.mark.parametrize(
    "cell, polarity",
    [
        ("sky130_fd_sc_hd__dlxtn_1", "negative"),
        ("sky130_fd_sc_hd__dlxtp_1", "positive"),
    ],
)
def test_real_sky130_latch_polarity_is_read_from_liberty(cell, polarity):
    liberty = _real_liberty(_REAL_SKY130_VARIANT, "sky130_fd_sc_hd", "tt_025C_1v80")
    polarities = synthesize_driving_cell.liberty_latch_polarities(liberty)
    assert polarities is not None
    assert polarities[cell] == polarity


@requires_gf180_latch_engine
def test_real_gf180_library_has_active_high_latches_only():
    # The liberty-side fact behind issue #9215: gf180mcu_fd_sc_mcu7t5v0 has
    # latch cells, and every one of them is transparent while E is high.
    liberty = _real_liberty(_REAL_GF180_7T5V0_VARIANT, _GF180_LIBRARY, "tt_025C_5v00")
    polarities = synthesize_driving_cell.liberty_latch_polarities(liberty)
    assert polarities is not None
    assert _GF180_ENTRY["cell"] in polarities
    assert set(polarities.values()) == {"positive"}


@requires_engine
@requires_latch_engine
@pytest.mark.parametrize(
    "polarity, other",
    [("negative", "positive"), ("positive", "negative")],
)
def test_integration_real_sky130_wrong_polarity_cell_is_rejected(
    tmp_path, monkeypatch, polarity, other
):
    with pytest.raises(SynthesizeError, match=f"request.latch_map.{polarity}"):
        _run_in(
            tmp_path, monkeypatch, "sky130_fd_sc_hd", {polarity: _LATCH_CELLS[other]}
        )
    assert _no_techmap_written(tmp_path)


@requires_engine
@requires_gf180_latch_engine
def test_integration_issue_9215_active_low_latch_on_active_high_cell_is_rejected(
    tmp_path, monkeypatch
):
    """The issue's own request: a transparent-low clock-gate latch mapped under
    ``negative`` onto gf180's ``latq_1`` reported ``latches: 0`` with the latch
    transparent on the opposite phase. It must be refused instead."""
    with pytest.raises(SynthesizeError) as excinfo:
        _run_in(tmp_path, monkeypatch, _GF180_LIBRARY, {"negative": _GF180_ENTRY})
    message = str(excinfo.value)
    assert "request.latch_map.negative" in message
    assert _GF180_ENTRY["cell"] in message
    assert "active-high" in message
    assert _no_techmap_written(tmp_path)
