"""`klt pex --digital-in-place` through the entry points and the committed
example (issue #10244): the refusals `run_pex`/`run_pex_dry_run` raise
before anything extracts or simulates, then `examples/signoff/digital-in-place/`
end to end -- one request over both blocks, one report, and `klt signoff` grading
the manifest that cites it. The unit tests are `tests/test_pex_digital_in_place.py`,
the #10445 transient rule `tests/test_digital_in_place_transient_benches.py`, the
signoff side of the opt-in `tests/test_signoff_digital_in_place.py`.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from klayout_tools.cli import main
from klayout_tools.pex import PexError, run_pex
from klayout_tools.pex_dry_run import run_pex_dry_run

_REPO = Path(__file__).resolve().parent.parent
_EXAMPLE = _REPO / "examples" / "signoff" / "digital-in-place"
_PINS = frozenset({"A", "VPWR", "VGND", "VOUT"})
_PULSE_CARD = "Vsw A 0 PULSE(0 1.8 2n 0.5n 0.5n 40n 80n)"


#: Where the committed manifest expects its evidence: the citation is
#: invoking-directory-relative, so the scratch copy reproduces the path.
_EXAMPLE_REL = Path("examples") / "signoff" / "digital-in-place"


@pytest.fixture
def example(tmp_path):
    """A scratch copy of the committed example at its repo-relative path
    under `tmp_path`, so outputs never land in the repository and the
    manifest's citation resolves from `tmp_path` as from the repo root."""
    target = tmp_path / _EXAMPLE_REL
    shutil.copytree(_EXAMPLE, target, ignore=shutil.ignore_patterns(".klt"))
    return target


def _unreachable(monkeypatch, name):
    def _boom(*_args, **_kwargs):
        raise AssertionError(f"{name} must not be called")

    monkeypatch.setattr(f"klayout_tools.pex.{name}", _boom)


def test_run_pex_refuses_a_declaration_before_extraction(
    tmp_path, example, monkeypatch
):
    _unreachable(monkeypatch, "run_extract")
    request = str(example / "pex.request.json")
    layout = str(example / "mixed-signal.gds")

    with pytest.raises(PexError, match="'NOWHERE' is not instantiated"):
        run_pex(
            layout,
            [request],
            "sky130",
            digital_in_place_cell="NOWHERE",
            digital_switch_sources=["Vsw"],
        )
    with pytest.raises(PexError, match="requires --digital-switch-source"):
        run_pex(layout, [request], "sky130", digital_in_place_cell="INV")


def test_run_pex_refuses_a_bad_source_before_extraction(tmp_path, example, monkeypatch):
    _unreachable(monkeypatch, "run_extract")
    bench = example / "testbench.spice"
    bench.write_text(bench.read_text().replace(_PULSE_CARD, "Vsw A 0 DC 1.8"))
    args = (
        str(example / "mixed-signal.gds"),
        [str(example / "pex.request.json")],
        "sky130",
    )

    with pytest.raises(PexError, match="drives it with 'DC'"):
        run_pex(
            *args,
            declared_pins=_PINS,
            digital_in_place_cell="INV",
            digital_switch_sources=["Vsw"],
        )
    with pytest.raises(PexError, match="has no V-source by that name"):
        run_pex(
            *args,
            declared_pins=_PINS,
            digital_in_place_cell="INV",
            digital_switch_sources=["Vnope"],
        )


@pytest.mark.parametrize("run", [run_pex_dry_run, run_pex])
@pytest.mark.parametrize(
    "source",
    [
        "Vsw A 0 DC\n+ 0 ; former PULSE(0 1.8 2n 0.5n 0.5n 40n 80n)",
        f".subckt spare A\n{_PULSE_CARD}\n.ends spare\nVsw A 0 DC 0",
        f".macro spare A\n{_PULSE_CARD}\n.eom spare\nVsw A 0 DC 0",
    ],
)
def test_only_the_active_source_can_supply_the_waveform(
    example, monkeypatch, run, source
):
    _unreachable(monkeypatch, "run_sim")
    bench = example / "testbench.spice"
    bench.write_text(bench.read_text().replace(_PULSE_CARD, source))
    with pytest.raises(PexError, match="drives it with 'DC'"):
        run(
            str(example / "mixed-signal.gds"),
            [str(example / "pex.request.json")],
            "sky130",
            declared_pins=_PINS,
            digital_in_place_cell="INV",
            digital_switch_sources=["Vsw"],
        )


@pytest.mark.parametrize("run", [run_pex_dry_run, run_pex])
@pytest.mark.parametrize(
    ("card", "message"),
    [
        ("Vsw A 0 PULSE(0 0 2n 0.5n 0.5n 40n 80n)", "PULSE levels are both 0"),
        ("Vsw A 0 PULSE(1.8 1.8 2n 0.5n 0.5n 40n 80n)", "levels are both 1.8"),
        ("Vsw A 0 PULSE(0 1.8 900n 0.5n 0.5n 40n 80n)", "delay 900n is at or past"),
        ("Vsw A 0 PULSE(0 1.8 200n 0.5n 0.5n 40n 80n)", "delay 200n is at or past"),
        ("Vsw A 0 PWL(0 0 100n 0)", "every PWL value is 0"),
        ("Vsw A 0 PWL(0 0 250n 0 251n 1.8)", "PWL holds 0 until 250n"),
    ],
)
def test_a_static_switching_card_is_refused_before_anything_runs(
    example, monkeypatch, run, card, message
):
    """Issue #10301: the committed request stops at 200n, and both entry
    points read that off it."""
    _unreachable(monkeypatch, "run_extract")
    _unreachable(monkeypatch, "run_sim")
    bench = example / "testbench.spice"
    bench.write_text(bench.read_text().replace(_PULSE_CARD, card))
    with pytest.raises(PexError, match=message):
        run(
            str(example / "mixed-signal.gds"),
            [str(example / "pex.request.json")],
            "sky130",
            declared_pins=_PINS,
            digital_in_place_cell="INV",
            digital_switch_sources=["Vsw"],
        )


def test_dry_run_checks_the_declaration_like_the_real_run(example):
    args = (
        str(example / "mixed-signal.gds"),
        [str(example / "pex.request.json")],
        "sky130",
    )
    deck = dict(
        declared_pins=_PINS, digital_in_place_cell="INV", digital_switch_sources=["Vsw"]
    )

    assert run_pex_dry_run(*args, **deck)["status"] == "valid"
    with pytest.raises(PexError, match="'NOWHERE' is not instantiated"):
        run_pex_dry_run(*args, **{**deck, "digital_in_place_cell": "NOWHERE"})
    with pytest.raises(PexError, match="exactly one --top"):
        run_pex_dry_run(*args, top=["MIXED_TOP", "INV"], **deck)


# --- End to end: one request over both blocks, one report ------------------ #


def _pex(example, capsys, *extra, pins="A,VPWR,VGND,VOUT", request=None):
    exit_code = main(
        [
            "pex",
            str(example / "mixed-signal.gds"),
            request or str(example / "pex.request.json"),
            "--deck",
            "sky130",
            "--pins",
            pins,
            "-o",
            str(example / "extracted.spice"),
            "--backend",
            "local",
            "--format",
            "json",
            *extra,
        ]
    )
    out = capsys.readouterr().out
    # Where the committed manifest's citation expects the report.
    (example / "pex.json").write_text(out)
    return exit_code, json.loads(out)


def _item7_analog(report):
    return next(
        i for i in report["items"] if i["id"] == 7 and i["partition"] == "analog"
    )


@_SKIP_NO_NGSPICE
def test_example_runs_both_blocks_through_one_request(example, capsys, monkeypatch):
    monkeypatch.chdir(example.parents[2])
    exit_code, report = _pex(
        example, capsys, "--digital-in-place", "INV", "--digital-switch-source", "Vsw"
    )

    assert exit_code == 0
    assert report["status"] == "pass"
    assert report["body_bias"]["status"] == "biased"
    block = report["digital_in_place"]
    assert (block["top"], block["cell"], block["instance_count"]) == (
        "MIXED_TOP",
        "INV",
        1,
    )
    assert block["stimulus"] == {
        "sources": ["Vsw"],
        "cards": [
            {
                "testbench": 0,
                "source": "Vsw",
                "card": _PULSE_CARD,
                "tran_stop_s": 2e-07,
            }
        ],
        "legs": ["schematic", "extracted"],
        "verification": "source_cards_only",
    }
    paths = block["boundary_paths"]
    assert paths["inter_block_coupling"]["modelled"] is True
    assert paths["inter_block_coupling"]["lateral"] is False
    assert paths["shared_supply_ground"]["modelled"] is False
    assert paths["substrate"]["modelled"] is False
    assert paths["substrate"]["dc_tie"]["nets"][0]["net"] == "vsubs"
    assert report["extraction"]["top"] == "MIXED_TOP"

    assert (
        main(
            [
                "signoff",
                "--manifest",
                str(example / "manifest.json"),
                "--format",
                "json",
            ]
        )
        == 3
    )
    item = _item7_analog(json.loads(capsys.readouterr().out))
    assert (item["status"], item["reason"]) == ("met", None)
    assert item["citation"]["digital_in_place"] == block


@_SKIP_NO_NGSPICE
def test_a_run_declaring_the_analog_cell_is_not_the_manifests_claim(
    example, capsys, monkeypatch
):
    """Issue #10301, finding 1: `ANALOG_R` is placed under the top, so the
    run is a well-formed coupled report -- of a cell the manifest did not
    name as its digital one."""
    monkeypatch.chdir(example.parents[2])
    exit_code, report = _pex(
        example,
        capsys,
        "--digital-in-place",
        "ANALOG_R",
        "--digital-switch-source",
        "Vsw",
    )

    assert exit_code == 0 and report["status"] == "pass"
    assert report["digital_in_place"]["cell"] == "ANALOG_R"
    assert (
        main(
            [
                "signoff",
                "--manifest",
                str(example / "manifest.json"),
                "--format",
                "json",
            ]
        )
        == 3
    )
    item = _item7_analog(json.loads(capsys.readouterr().out))
    assert (item["status"], item["reason"]) == ("unmet", "digital_not_in_place")
    assert item["detail"]["expected_cell"] == "INV"
    assert item["detail"]["reported_cell"] == "ANALOG_R"


@_SKIP_NO_NGSPICE
def test_pin_mismatch_reports_the_stimulus_legs_as_planned(
    example, capsys, monkeypatch
):
    monkeypatch.chdir(example.parents[2])
    schematic = example / "schematic.spice"
    schematic.write_text(
        schematic.read_text().replace("MIXED_TOP A VPWR", "MIXED_TOP VPWR A")
    )
    bench = example / "testbench.spice"
    bench.write_text(bench.read_text().replace("Xdut A VPWR", "Xdut VPWR A"))

    code, report = _pex(
        example, capsys, "--digital-in-place", "INV", "--digital-switch-source", "Vsw"
    )

    assert code == 4 and report["pin_order_mismatch"]
    assert all(row["extracted_value"] is None for row in report["delta"])
    stimulus = report["digital_in_place"]["stimulus"]
    assert "legs" not in stimulus
    assert stimulus["planned_legs"] == ["schematic", "extracted"]


@_SKIP_NO_NGSPICE
def test_optional_leg_without_a_report_is_omitted_from_a_passing_run(
    example, capsys, monkeypatch
):
    monkeypatch.chdir(example.parents[2])
    monkeypatch.setattr(
        "klayout_tools.pex._run_device_only_sim",
        lambda *args, **kwargs: (None, None),
    )
    code, report = _pex(
        example,
        capsys,
        "--device-only-leg",
        "--digital-in-place",
        "INV",
        "--digital-switch-source",
        "Vsw",
    )
    assert code == 4 and report["status"] == "pass"
    assert report["digital_in_place"]["stimulus"]["legs"] == ["schematic", "extracted"]


@_SKIP_NO_NGSPICE
def test_without_the_declaration_the_report_is_unchanged(example, capsys, monkeypatch):
    monkeypatch.chdir(example.parents[2])
    _, plain = _pex(example, capsys)
    plain_netlist = (example / "extracted.spice").read_bytes()
    _, declared = _pex(
        example, capsys, "--digital-in-place", "INV", "--digital-switch-source", "Vsw"
    )

    assert (example / "extracted.spice").read_bytes() == plain_netlist
    assert "digital_in_place" in plain and plain["digital_in_place"] is None
    # The declared run's one other addition: the top the statement is held to.
    assert "top" not in plain["extraction"]
    assert declared["extraction"].pop("top") == "MIXED_TOP"
    assert {k: v for k, v in declared.items() if k != "digital_in_place"} == {
        k: v for k, v in plain.items() if k != "digital_in_place"
    }


@_SKIP_NO_NGSPICE
def test_an_analog_only_report_leaves_item_7_unmet_under_the_opt_in(
    example, capsys, monkeypatch
):
    """AC 3: the same analog cell extracted alone still does not make the
    claim -- the manifest's `require_digital_in_place` says so."""
    monkeypatch.chdir(example.parents[2])
    # ANALOG_R has one labelled port. Its other resistor terminal is internal.
    (example / "schematic.spice").write_text(
        ".subckt ANALOG_R VOUT\nR1 inner VOUT 289.2 res_generic_po L=6U W=1U\n.ends\n"
    )
    (example / "testbench.spice").write_text(
        '.include "schematic.spice"\n.model res_generic_po r\n'
        "Vbias VOUT 0 DC 0.9\nXdut VOUT ANALOG_R\n"
    )
    request = example / "pex.request.json"
    spec = json.loads(request.read_text())
    spec["measurements"] = [spec["measurements"][0]]  # vout_avg on the resistor port
    request.write_text(json.dumps(spec))
    exit_code, report = _pex(example, capsys, "--top", "ANALOG_R", pins="VOUT")

    assert exit_code == 0 and report["status"] == "pass"
    netlist = (example / "extracted.spice").read_text()
    assert ".SUBCKT ANALOG_R VOUT" in netlist
    assert "MIXED_TOP" not in netlist
    assert report["digital_in_place"] is None
    assert (
        main(
            [
                "signoff",
                "--manifest",
                str(example / "manifest.json"),
                "--format",
                "json",
            ]
        )
        == 3
    )
    item = _item7_analog(json.loads(capsys.readouterr().out))
    assert (item["status"], item["reason"]) == ("unmet", "digital_not_in_place")
    assert item["citation"] is None


@_SKIP_NO_NGSPICE
def test_text_output_names_the_cell_the_stimulus_and_each_boundary_path(
    example, capsys, monkeypatch
):
    monkeypatch.chdir(example.parents[2])
    exit_code = main(
        [
            "pex",
            str(example / "mixed-signal.gds"),
            str(example / "pex.request.json"),
            "--deck",
            "sky130",
            "--pins",
            "A,VPWR,VGND,VOUT",
            "-o",
            str(example / "extracted.spice"),
            "--backend",
            "local",
            "--digital-in-place",
            "INV",
            "--digital-switch-source",
            "Vsw",
        ]
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    assert (
        "digital_in_place: cell=INV  instances=1  switched_by=Vsw  "
        "legs=schematic,extracted  (source_cards_only)"
    ) in out
    assert (
        "boundary_paths: inter_block_coupling=modelled(lateral=off)  "
        "shared_supply_ground=not_modelled(distributed_rc=off)  "
        "substrate=not_modelled"
    ) in out


@pytest.mark.parametrize(
    ("selectors", "lateral", "ladder"),
    [
        (["--critical-net", "NOPE"], False, False),
        (["--critical-net", "NOPE", "--distributed-rc"], False, False),
        (["--critical-net-pattern", "A", "--critical-net", "NOPE"], True, False),
        (["--critical-net", "A", "--distributed-rc", "--device-only-leg"], True, True),
    ],
)
@_SKIP_NO_NGSPICE
def test_boundary_paths_follow_the_emitted_networks(
    example, capsys, monkeypatch, selectors, lateral, ladder
):
    monkeypatch.chdir(example.parents[2])
    code, report = _pex(
        example,
        capsys,
        "--digital-in-place",
        "INV",
        "--digital-switch-source",
        "Vsw",
        "--digital-switch-source",
        "sw",
        *selectors,
    )
    assert code == 0
    block = report["digital_in_place"]
    assert block["stimulus"]["sources"] == ["Vsw"]
    assert block["boundary_paths"]["inter_block_coupling"]["lateral"] is lateral
    assert block["boundary_paths"]["shared_supply_ground"]["distributed_rc"] is ladder
    assert (
        main(
            [
                "signoff",
                "--manifest",
                str(example / "manifest.json"),
                "--format",
                "json",
            ]
        )
        == 3
    )
    assert _item7_analog(json.loads(capsys.readouterr().out))["status"] == "met"


def test_only_one_placed_cell_can_be_declared(example, capsys):
    with pytest.raises(SystemExit) as exc:
        main(
            [
                "pex",
                str(example / "mixed-signal.gds"),
                "--digital-in-place",
                "INV",
                "--digital-in-place",
                "ANALOG_R",
            ]
        )
    assert exc.value.code == 2
    assert "specify exactly one digital cell" in capsys.readouterr().err
