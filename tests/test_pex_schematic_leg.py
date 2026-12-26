"""The asap7 schematic-leg adaptation and ``--bind-pins-by-name`` (issue #11157).

Extraction is real (a synthetic ASAP7 nFET whose header is ``D G S vsubs``);
the simulation legs are stubbed, and what each stub was asked to simulate is
read back from the request it was handed.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from klayout_tools import pex
from klayout_tools._provenance import content_hash
from klayout_tools.cli import main
from klayout_tools.pex_dry_run import run_pex_dry_run
from klayout_tools.pex_port_binding import bind_leg_ports, bound_netlist_text
from klayout_tools.pex_schematic_leg import (
    absolutize_includes,
    adapt_schematic_cards,
    adapted_schematic_netlist,
)
from test_asap7_finfet import _draw_device, _write

#: Ports in the schematic's own order, without the substrate reference.
_DUT = (
    "* by hand $ kept\n"
    ".subckt TOP G D S\n"
    "MN D G S S nmos_rvt l=20n w=81n\n"
    "* a comment between continuation lines\n"
    "+ nfin = 3 m=2 $ four wide\n"
    ".ends TOP\n"
)
_PORTS_OF_EXTRACTION = "D G S vsubs"


def _report():
    return {
        "corners": [
            {
                "corner_id": "tt",
                "measurements": [
                    {
                        "name": "vout",
                        "value": 1.0,
                        "unit": "V",
                        "status": "pass",
                        "margin": 0.0,
                    }
                ],
            }
        ],
        "corner_count": 1,
        "measurements": [{"name": "vout"}],
    }


@pytest.fixture
def design(tmp_path):
    gds = _write(_draw_device(), tmp_path)
    dut = tmp_path / "dut.spice"
    dut.write_text(_DUT)
    body = tmp_path / "tb.spice"
    body.write_text(f'.include "{dut}"\nVg g 0 0.7\nVd d 0 0.7\nXdut g d 0 TOP\n')
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "netlist": str(body),
                "analysis": {"kind": "tran", "args": "1p 10p"},
                "measurements": [
                    {"name": "vout", "spice": ".meas tran vout FIND v(d) AT=5p"}
                ],
            }
        )
    )
    return gds, dut, str(request)


@pytest.fixture
def legs(monkeypatch):
    """``{side: (request path, the DUT netlist that request includes)}``."""
    seen: dict[str, tuple[str, Path]] = {}

    def fake(request_path, **kwargs):
        body = Path(json.loads(Path(request_path).read_text())["netlist"])
        included = re.search(r'^\.include "([^"]+)"', body.read_text(), re.M)[1]
        side = Path(kwargs["artifacts_dir"]).name
        seen[side] = (str(request_path), Path(included))
        if kwargs.get("submit_only"):
            return {"status": "submitted", "job_id": f"job-{side}", "unit_count": 1}
        return _report()

    monkeypatch.setattr(pex, "run_sim", fake)
    return seen


def _run(design, tmp_path, **kwargs):
    gds, _dut, request = design
    kwargs.setdefault("artifacts_dir", str(tmp_path / "pex"))
    return pex.run_pex(gds, [request], "asap7", **kwargs)


# --------------------------------------------------------------------------- #
# Card adaptation
# --------------------------------------------------------------------------- #


def test_only_m_cards_change():
    text = (
        ".include $PDK_ROOT/models.spice\n"
        "  Mp1 out in vdd vdd pmos_rvt PARAMS: L=20n W=54n NFIN={n} ; c\n"
        "R1 a$1 0 1k $ kept\n"
        ".control\nmeas tran x MAX v(a)\n.endc\n"
    )
    assert adapt_schematic_cards(text) == text.replace(
        "  Mp1 out in vdd vdd pmos_rvt PARAMS: L=20n W=54n NFIN={n} ; c\n",
        "  Np1 out in vdd vdd pmos_rvt L=20n NFIN={n}\n",
    )


def test_continued_card_keeps_multiplier_and_comment_line():
    adapted = adapt_schematic_cards(_DUT)
    assert "NN D G S S nmos_rvt l=20n nfin=3 m=2\n" in adapted
    assert "* a comment between continuation lines\n" in adapted
    assert "* by hand $ kept\n" in adapted and "+" not in adapted


def test_n_card_netlist_needs_no_copy(tmp_path):
    dut = tmp_path / "n.spice"
    dut.write_text("N0 d g s b nmos_rvt L=20n NFIN=2\n")
    assert adapt_schematic_cards(dut.read_text()) is None
    assert adapted_schematic_netlist("asap7", str(dut), work_dir=str(tmp_path)) == str(
        dut
    )


@pytest.mark.parametrize("deck", ["sky130", "gf180mcu", None])
def test_other_decks_and_skipped_modes_are_untouched(tmp_path, deck):
    dut = tmp_path / "m.spice"
    dut.write_text("M1 d g s b nfet w=1 l=0.15\n")
    assert adapted_schematic_netlist(deck, str(dut), work_dir=str(tmp_path)) == str(dut)
    assert adapted_schematic_netlist(
        "asap7", str(dut), work_dir=str(tmp_path), skip=True
    ) == str(dut)


@pytest.mark.parametrize(
    ("card", "reason"),
    [
        ("M1 d g s b nmos_rvt L=20n", "no NFIN"),
        ("M1 d g s b nmos_rvt NFIN=2 AS=1p", "AS="),
        ("M1 d g s b nmos_rvt NFIN=2 nf=2", "NF="),
        ("M1 d g s nmos_rvt NFIN=2", "card shape"),
    ],
)
def test_refusal_names_the_schematic_file_and_line(tmp_path, card, reason):
    dut = tmp_path / "bad.spice"
    dut.write_text(f"* title\n{card}\n")
    with pytest.raises(pex.PexError, match=reason) as error:
        adapted_schematic_netlist("asap7", str(dut), work_dir=str(tmp_path))
    message = str(error.value)
    assert f"schematic netlist {dut}" in message and "line 2" in message


def test_relative_includes_are_rebased_onto_the_dut_directory(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "work").mkdir()
    (tmp_path / "sub" / "extra.spice").write_text(
        '.include "extra.spice"\n.include missing.spice\nR1 a b 1\n'
    )
    dut = tmp_path / "sub" / "dut.spice"
    dut.write_text(".include extra.spice ; rel\nM1 d g s b nmos_rvt NFIN=1\n")
    adapted = adapted_schematic_netlist(
        "asap7", str(dut), work_dir=str(tmp_path / "work")
    )
    assert (
        f'.include "{tmp_path / "sub" / "extra.spice"}"\n' in Path(adapted).read_text()
    )
    assert absolutize_includes(".include $X/a ; c\n", "/d") == ".include $X/a ; c\n"


def test_m_card_behind_an_include_is_refused(tmp_path):
    (tmp_path / "leaf.spice").write_text("M1 d g s b nmos_rvt NFIN=1\n")
    (tmp_path / "mid.spice").write_text('.include "leaf.spice"\n')
    dut = tmp_path / "dut.spice"
    dut.write_text(".include mid.spice\n")
    with pytest.raises(pex.PexError, match="leaf.spice") as error:
        adapted_schematic_netlist("asap7", str(dut), work_dir=str(tmp_path))
    assert "only the DUT file itself is rewritten" in str(error.value)
    # A level-1 helper card carries no NFIN and still runs as written.
    (tmp_path / "leaf.spice").write_text("M1 d g s b helper W=1u L=1u\n")
    assert adapted_schematic_netlist("asap7", str(dut), work_dir=str(tmp_path)) == str(
        dut
    )


def test_unreadable_dut_is_left_to_the_engine(tmp_path):
    missing = str(tmp_path / "none.spice")
    assert adapted_schematic_netlist("asap7", missing, work_dir=str(tmp_path)) == (
        missing
    )


# --------------------------------------------------------------------------- #
# Header binding
# --------------------------------------------------------------------------- #

_EXTRACTED = (
    ".SUBCKT other A B\n.ENDS other\n"
    "* cell TOP\n.SUBCKT TOP D G\n* note\n+ S vsubs\n"
    "R1 S vsubs 1\n.ENDS TOP\n"
)


def test_header_is_reordered_and_substrate_grounded():
    text, pins, grounded = bound_netlist_text(
        _EXTRACTED, top="top", schematic_pins=["s", "g", "d"], substrate={"vsubs"}
    )
    assert pins == ["D", "G", "S", "vsubs"] and grounded == ["vsubs"]
    assert text == (
        ".SUBCKT other A B\n.ENDS other\n* cell TOP\n"
        ".SUBCKT TOP S G D\nRvsubs_portbind vsubs 0 0.001\n"
        "R1 S vsubs 1\n.ENDS TOP\n"
    )


def test_declared_substrate_port_is_bound_not_grounded():
    text, _pins, grounded = bound_netlist_text(
        _EXTRACTED,
        top="TOP",
        schematic_pins=["VSUBS", "D", "G", "S"],
        substrate={"vsubs"},
    )
    assert grounded == [] and ".SUBCKT TOP vsubs D G S\nR1" in text


@pytest.mark.parametrize(
    ("top", "schematic_pins", "message"),
    [
        ("TOP", ["D", "G"], r"Only in the extracted netlist: S\. "),
        ("TOP", ["D", "G", "S", "EN"], "Only in the schematic: EN"),
        ("TOP", ["D", "G", "Q"], "Only in the schematic: Q"),
        ("NOPE", ["D"], "declares no `.subckt NOPE`"),
    ],
)
def test_any_other_one_sided_port_is_refused(top, schematic_pins, message):
    with pytest.raises(pex.PexError, match=message) as error:
        bound_netlist_text(
            _EXTRACTED, top=top, schematic_pins=schematic_pins, substrate={"vsubs"}
        )
    assert error.value.code == "pin_name_mismatch"


def test_binding_off_returns_the_inputs():
    assert bind_leg_ports(
        False,
        reference_netlist="",
        top="TOP",
        schematic_top=None,
        deck_name="asap7",
        extract_report={},
        extracted="a",
        device_only="b",
        work_dir="",
    ) == ("a", "b", {})


# --------------------------------------------------------------------------- #
# Through `run_pex`
# --------------------------------------------------------------------------- #


def test_schematic_leg_simulates_n_cards_and_reports_the_original(
    design, legs, tmp_path
):
    _gds, dut, _request = design
    report = _run(design, tmp_path, bind_pins_by_name=True)

    request_path, included = legs["schematic"]
    assert included != dut and "NN D G S S nmos_rvt" in included.read_text()
    assert Path(request_path).parent == included.parent
    assert dut.read_text() == _DUT
    (testbench,) = report["testbenches"]
    assert testbench["schematic_netlist_sha256"] == content_hash(str(dut))
    assert report["reference_netlist_sha256"] == content_hash(str(dut))


def test_bound_extracted_leg_takes_the_schematic_port_order(design, legs, tmp_path):
    report = _run(design, tmp_path, bind_pins_by_name=True, device_only_leg=True)

    for side in ("extracted", "device-only"):
        text = legs[side][1].read_text()
        assert ".SUBCKT TOP G D S\nRvsubs_portbind vsubs 0 0.001\n" in text
        assert "\nN_1 " in text
    assert report["status"] == "pass"
    assert report["pin_count_mismatch"] is None
    assert report["pin_order_mismatch"] is None
    assert report["port_binding"] == {
        "mode": "name",
        "subcircuit": "TOP",
        "schematic_pins": ["G", "D", "S"],
        "extracted_pins": _PORTS_OF_EXTRACTION.split(),
        "grounded_ports": ["vsubs"],
    }
    # The reported netlist is still the extraction as written.
    assert "portbind" not in (tmp_path / "dev.spice").read_text()


def test_without_the_opt_in_the_pin_diagnostics_fire(design, legs, tmp_path):
    report = _run(design, tmp_path)
    assert report["pin_count_mismatch"]["extracted"]["pin_count"] == 4
    assert "extracted" not in legs and "port_binding" not in report

    _gds, dut, _request = design
    dut.write_text(_DUT.replace("TOP G D S", "TOP G D S vsubs"))
    report = _run(design, tmp_path)
    assert report["pin_order_mismatch"] is not None
    assert "extracted" not in legs


def test_n_card_dut_runs_the_testbench_unmodified(design, legs, tmp_path):
    _gds, dut, request = design
    dut.write_text(".subckt TOP D G S vsubs\nNN D G S S nmos_rvt NFIN=3\n.ends\n")
    _run(design, tmp_path)
    assert legs["schematic"] == (request, dut)


def test_flattened_dut_is_adapted_after_flattening(design, legs, tmp_path):
    _gds, dut, _request = design
    dut.write_text(
        ".subckt fet d g s\nM1 d g s s nmos_rvt NFIN=3\n.ends\n"
        ".subckt TOP G D S\nX1 D G S fet\n.ends TOP\n"
    )
    _run(design, tmp_path, bind_pins_by_name=True, flatten_schematic=True)
    text = legs["schematic"][1].read_text()
    assert "N.X1.M1 D G S S nmos_rvt NFIN=3" in text and "fet" not in text


@pytest.mark.parametrize(
    ("header", "message"),
    [
        (".subckt TOP G D S EN", "Only in the schematic: EN"),
        (".subckt TOP G D", "Only in the extracted netlist: S"),
        (".subckt TOP G D S s", "more than once"),
        (".subckt OTHER G D S", "declares no `.subckt TOP`"),
    ],
)
def test_unbindable_ports_refuse_before_any_leg(
    design, legs, tmp_path, header, message
):
    _gds, dut, _request = design
    dut.write_text(_DUT.replace(".subckt TOP G D S", header))
    with pytest.raises(pex.PexError, match=message) as error:
        _run(design, tmp_path, bind_pins_by_name=True)
    assert error.value.code == "pin_name_mismatch" and legs == {}


@pytest.mark.parametrize(
    "options",
    [
        {"extract_only": True},
        {"measure_command": ["true"]},
        {"top": ["TOP", "OTHER"]},
    ],
)
def test_binding_needs_one_top_and_testbench_mode(design, legs, tmp_path, options):
    gds, _dut, request = design
    testbenches = [] if "top" not in options else [request]
    with pytest.raises(pex.PexError, match="--bind-pins-by-name"):
        pex.run_pex(gds, testbenches, "asap7", bind_pins_by_name=True, **options)
    with pytest.raises(pex.PexError, match="--bind-pins-by-name"):
        run_pex_dry_run(gds, testbenches, "asap7", bind_pins_by_name=True, **options)
    assert legs == {}


def test_dry_run_agrees_with_the_run(design, legs, tmp_path, monkeypatch):
    gds, dut, request = design
    monkeypatch.setattr(
        "klayout_tools.pex_dry_run.run_sim", lambda *a, **k: {"dry_run": True}
    )

    def dry():
        return run_pex_dry_run(gds, [request], "asap7", bind_pins_by_name=True)

    report = dry()
    assert "bind_pins_by_name" in report["not_checked"]
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "dev.gds",
        "dut.spice",
        "request.json",
        "tb.spice",
    ]
    for text in (_DUT.replace("nfin = 3 ", ""), _DUT.replace("TOP", "OTHER")):
        dut.write_text(text)
        with pytest.raises(pex.PexError) as dry_error:
            dry()
        with pytest.raises(pex.PexError) as run_error:
            _run(design, tmp_path, bind_pins_by_name=True)
        assert str(dry_error.value) == str(run_error.value)
    assert legs == {}


def test_submit_and_attach_use_the_adapted_and_bound_netlists(design, legs, tmp_path):
    flags = dict(backend="batch", bind_pins_by_name=True)
    submitted = _run(design, tmp_path, submit_only=True, **flags)
    assert submitted["status"] == "submitted"
    assert "NN D G S S" in legs["schematic"][1].read_text()
    assert ".SUBCKT TOP G D S\n" in legs["extracted"][1].read_text()

    manifest = tmp_path / "pex" / "pex-submit.json"
    assert json.loads(manifest.read_text())["bind_pins_by_name"] is True
    report = _run(design, tmp_path, attach=str(manifest), **flags)
    assert report["status"] == "pass" and report["port_binding"]

    legs.clear()
    with pytest.raises(pex.PexError, match="--bind-pins-by-name differs") as error:
        _run(design, tmp_path, attach=str(manifest), backend="batch")
    assert error.value.code == "resume_fingerprint_mismatch" and legs == {}


def test_cli_flag_binds_by_name(design, legs, tmp_path, capsys):
    gds, _dut, request = design
    argv = ["pex", gds, request, "--deck", "asap7", "--format", "json"]
    argv += ["--outdir", str(tmp_path / "cli"), "--bind-pins-by-name"]
    assert main(argv) == 0
    assert json.loads(capsys.readouterr().out)["port_binding"]["grounded_ports"] == [
        "vsubs"
    ]


def test_cli_dry_run_takes_bind_pins_by_name(design, monkeypatch, capsys):
    gds, _dut, request = design
    monkeypatch.setattr(
        "klayout_tools.pex_dry_run.run_sim", lambda *a, **k: {"dry_run": True}
    )
    argv = ["pex", gds, request, "--deck", "asap7", "--format", "json", "--dry-run"]

    assert main([*argv, "--bind-pins-by-name"]) == 0
    assert "bind_pins_by_name" in json.loads(capsys.readouterr().out)["not_checked"]
    assert main(argv) == 0
    assert "bind_pins_by_name" not in json.loads(capsys.readouterr().out)["not_checked"]
