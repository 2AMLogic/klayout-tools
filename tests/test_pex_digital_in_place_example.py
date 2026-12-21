"""`klt pex --digital-in-place` through the entry points and the committed
example (issue #10244): the refusals `run_pex`/`run_pex_dry_run` raise
before anything extracts or simulates, then `examples/signoff/digital-in-place/`
end to end -- one request over both blocks, one report, and `klt signoff`
grading the manifest that cites it. The unit tests are
`tests/test_pex_digital_in_place.py`; the signoff side of the opt-in is
`tests/test_signoff_digital_in_place.py`.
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


def test_run_pex_refuses_a_bad_source_before_any_leg_runs(
    tmp_path, example, monkeypatch
):
    _unreachable(monkeypatch, "run_sim")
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


def _pex(example, capsys, *extra):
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
        "cards": [{"testbench": 0, "source": "Vsw", "card": _PULSE_CARD}],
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
def test_without_the_declaration_the_report_is_unchanged(example, capsys, monkeypatch):
    monkeypatch.chdir(example.parents[2])
    _, plain = _pex(example, capsys)
    _, declared = _pex(
        example, capsys, "--digital-in-place", "INV", "--digital-switch-source", "Vsw"
    )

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
    _, report = _pex(example, capsys)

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
