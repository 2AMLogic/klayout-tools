"""``klt extract --safe-spice-names`` at the CLI and under ngspice-47
(issue #9207).

The deck- and report-level contract lives in
``test_extract_safe_spice_names.py``; this file holds the CLI flag and its
request-document key, the by-name refusals, and the live proof that an
ngspice ``.control`` block can name what the flag renamed -- the issue's own
failure, reproduced on the unflagged deck and closed on the flagged one.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.extract import ExtractError, run_extract
from test_extract import (
    _make_inverter_layout,
    _make_series_nmos_layout,
    _write_gds,
)


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    """``tests/test_extract.py``'s own ``tmp_path`` override, repeated here
    for the same reason (issue #2659): seed a ``.git`` marker so the layout
    records a locatable ``scope: "repo"`` ``file`` envelope."""
    (tmp_path / ".git").mkdir()
    return tmp_path


def _extract(path: str, out: Path, **kwargs) -> dict:
    return run_extract(path, "sky130", output=str(out), **kwargs)


# --------------------------------------------------------------------------- #
# refusals
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        (
            {"no_netlist": True},
            "--safe-spice-names cannot be combined with --no-netlist",
        ),
        (
            {"subcircuit_cell": "TOP", "subcircuit_output": "sub.spice"},
            "--safe-spice-names cannot be combined with --subcircuit",
        ),
    ],
)
def test_incompatible_flags_are_refused_by_name(tmp_path, kwargs, message):
    path = _write_gds(_make_series_nmos_layout(), tmp_path / "series.gds")
    with pytest.raises(ExtractError, match=message):
        run_extract(path, "sky130", safe_spice_names=True, **kwargs)


def test_the_runset_engine_refuses_the_flag(tmp_path):
    from klayout_tools import extract_runset

    assert (
        extract_runset.REFUSED_FLAG_BY_PARAM["safe_spice_names"] == "--safe-spice-names"
    )
    assert extract_runset.refused_flags({"safe_spice_names": True}) == [
        "--safe-spice-names"
    ]
    assert extract_runset.refused_flags({"safe_spice_names": False}) == []


# --------------------------------------------------------------------------- #
# CLI: flag and request key
# --------------------------------------------------------------------------- #


def _run_cli(tmp_path: Path, capsys, *extra: str) -> tuple[int, dict | str]:
    layout = _write_gds(_make_series_nmos_layout(), tmp_path / "series.gds")
    capsys.readouterr()
    rc = main(
        [
            "extract",
            layout,
            "--deck",
            "sky130",
            "--format",
            "json",
            "--no-progress",
            *extra,
        ]
    )
    captured = capsys.readouterr()
    return rc, captured.out, captured.err


def test_cli_flag_and_request_key_produce_identical_reports(tmp_path, capsys):
    rc, out, _ = _run_cli(
        tmp_path, capsys, "--safe-spice-names", "-o", str(tmp_path / "cli.spice")
    )
    assert rc == 0
    from_flag = json.loads(out)
    deck = (tmp_path / "cli.spice").read_text()
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "schema": "klt.extract.request/1",
                "file": str(tmp_path / "series.gds"),
                "deck": "sky130",
                "output": str(tmp_path / "cli.spice"),
                "safe_spice_names": True,
                "progress": False,
            }
        )
    )
    capsys.readouterr()
    rc = main(["extract", str(request), "--format", "json"])
    assert rc == 0
    from_request = json.loads(capsys.readouterr().out)

    del from_flag["timing"], from_request["timing"]
    assert from_request == from_flag
    [anonymous] = [net for net in from_request["nets"] if net["name"] == "\\$2"]
    assert anonymous["spice_name"] == "n_2"
    assert (tmp_path / "cli.spice").read_text() == deck


def test_cli_refusal_is_a_clear_envelope_error(tmp_path, capsys):
    rc, out, err = _run_cli(tmp_path, capsys, "--safe-spice-names", "--no-netlist")

    assert rc == 1
    assert out == ""
    envelope = json.loads(err)
    assert envelope["error"]["message"].startswith(
        "--safe-spice-names cannot be combined with --no-netlist"
    )


# --------------------------------------------------------------------------- #
# ngspice-47: the control language can name what was renamed
# --------------------------------------------------------------------------- #

_MODELS = (
    ".model nfet nmos level=1 vto=0.5 kp=120u\n"
    ".model pfet pmos level=1 vto=-0.5 kp=120u\n"
)
_PROBES = (
    ("merged", "v(xdut1.{merged})"),
    ("anonymous", "v(xdut2.{anonymous})"),
    ("device", "@m.xdut2.{device}[id]"),
)


def _renamed_top(deck: Path, name: str) -> None:
    """Retitle a fixture deck's ``.SUBCKT`` so two of them can coexist in one
    bench."""
    deck.write_text(
        deck.read_text()
        .replace(".SUBCKT TOP ", f".SUBCKT {name} ")
        .replace(".ENDS TOP", f".ENDS {name}")
    )


def _bench(tag: str, merged: str, anonymous: str, device: str) -> str:
    vectors = (
        (name, probe.format(merged=merged, anonymous=anonymous, device=device))
        for name, probe in _PROBES
    )
    controls = "".join(
        f"echo {name.upper()}_PROBE\nprint {vector}\n"
        f"let {name} = {vector}\nprint {name}\n"
        for name, vector in vectors
    )
    return (
        f".include inv_{tag}.spice\n.include ser_{tag}.spice\n{_MODELS}"
        "Vdd VPWR 0 3.3\nVs VGND 0 0\nVb VPB 0 3.3\n"
        "Va1 A1 0 1.2\nVa2 A2 0 0.2\nRL Y 0 100k\n"
        "XDUT1 VGND VPB VPWR INV_TOP\nXDUT2 A1 A2 VGND Y vsubs SER_TOP\n"
        f".op\n.control\nset noaskquit\nrun\n{controls}echo PROBE_DONE\n.endc\n.end\n"
    )


def _ngspice(deck: Path) -> tuple[str, str]:
    run = subprocess.run(
        ["ngspice", "-b", deck.name],
        capture_output=True,
        text=True,
        cwd=deck.parent,
        timeout=120,
    )
    return run.stdout, run.stderr


@pytest.mark.skipif(shutil.which("ngspice") is None, reason="needs ngspice")
def test_ngspice_control_block_names_the_renamed_tokens(tmp_path):
    """The issue's own failure, reproduced and closed: with the original
    spellings ``let`` cannot name an anonymous net, a merged-label net or a
    device current; with the renamed spellings ``print`` and ``let`` resolve
    all three. The inverter's ``A|B`` gate is demoted off the port list so
    it is an *internal* node -- a port collapses onto its parent wire in
    ngspice and is never a probe target."""
    inverter = _write_gds(
        _make_inverter_layout(extra_a_label="B"), tmp_path / "inv.gds"
    )
    series = _write_gds(_make_series_nmos_layout(), tmp_path / "ser.gds")
    pins = frozenset({"VGND", "VPWR", "VPB"})
    for flag in (False, True):
        tag = "on" if flag else "off"
        inverter_report = run_extract(
            inverter,
            "sky130",
            output=str(tmp_path / f"inv_{tag}.spice"),
            declared_pins=pins,
            safe_spice_names=flag,
        )
        series_report = _extract(
            series, tmp_path / f"ser_{tag}.spice", safe_spice_names=flag
        )
        _renamed_top(tmp_path / f"inv_{tag}.spice", "INV_TOP")
        _renamed_top(tmp_path / f"ser_{tag}.spice", "SER_TOP")

        def spelled(entry: dict, renamed: bool = flag) -> str:
            return entry["spice_name"] if renamed else entry["name"]

        merged = next(net for net in inverter_report["nets"] if net["name"] == "A|B")
        anonymous = next(net for net in series_report["nets"] if net["name"] == "\\$2")
        bench = tmp_path / f"bench_{tag}.spice"
        bench.write_text(
            _bench(tag, spelled(merged), spelled(anonymous), "m_1" if flag else "m$1")
        )
        stdout, stderr = _ngspice(bench)
        assert "PROBE_DONE" in stdout
        if flag:
            assert "Error" not in stderr
            assert re.search(r"^merged = ", stdout, re.MULTILINE)
            assert re.search(r"^anonymous = ", stdout, re.MULTILINE)
            assert re.search(r"^device = ", stdout, re.MULTILINE)
        else:
            assert stderr.count("Error") >= 3
            assert not re.search(r"^(merged|anonymous|device) = ", stdout, re.MULTILINE)
