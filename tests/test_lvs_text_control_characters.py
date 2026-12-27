"""``klt lvs --format text``: control characters in the report's strings as the
stdout report shows them (issue #10580).

A netlist names its own device classes, nets and circuits, and the text report
printed those names raw: an ESC in one drove the terminal, and a newline
started a forged report line. A separate file from ``test_lvs.py``, which is
far over the per-file size ratchet."""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.cli.lvs_cmd import EXIT_MISMATCH, _print_text
from test_signoff_attest_local_only_carry_controls import _no_control_characters

#: ESC, CR, DEL, a C1 CSI, and a newline followed by a fake report line.
_RAW = "x\x1b[31mA\rB\x7fC\x9bD\nstatus: match"
#: The same value as the text report shows it, on one line.
_SHOWN = "x\\x1b[31mA\\rB\\x7fC\\x9bD\\nstatus: match"
#: Stands in for the value to give the line the report prints it on.
_PLAIN = "café-placeholder"


def _report() -> dict:
    """A report with every optional line of the text renderer present."""
    pins = {"method": "geometry", "pins": ["VNB", "VPB"]}
    return {
        "layout": {"path": "café.gds", "scope": "repo"},
        "reference": "ref.spice",
        "top": "top",
        "reference_top": "top_ref",
        "engine": "klayout",
        "parameter_tolerance": {"W": 0.01},
        "status": "mismatch",
        "mismatch_count": 1,
        "mismatches_omitted": True,
        "ignore_devices_in_cells": ["fill"],
        "ignored_device_cells": [
            {"cell": "fill", "devices_dropped": 2, "instance_count": 1}
        ],
        "warnings": ["no pin text in 'top'"],
        "error_count": 1,
        "counts": {
            kind: {"layout": 2, "reference": 2, "matched": 1}
            for kind in ("nets", "devices", "pins")
        },
        "power_connectivity": {
            "status": "mismatch",
            "reason": "one rail differs",
            "unchecked_expected_pins": ["VPWR"],
            "unmatched_domains": [{"index": 0, "domain": {"power": "VDDé"}}],
            "excluded_pins": [
                {"pin": "VPB", "instance_count": 3, "reason": "well layer"}
            ],
            "well_pin_method": copy.deepcopy(pins),
            "substrate_pin_method": copy.deepcopy(pins),
            "findings": [
                {"severity": "error", "rule": "power.net", "description": "VGND open"}
            ],
        },
        "category_counts": {"topology": 1},
        "mismatches": [
            {
                "severity": "error",
                "category": "topology",
                "side": "reference",
                "description": "device class 'NMOS' has no counterpart",
            }
        ],
    }


#: ``_report()`` as the renderer printed it before issue #10580.
_CLEAN_TEXT = """\
layout: café.gds
reference: ref.spice
top: top
reference top: top_ref
engine: klayout
parameter_tolerance: {'W': 0.01}
status: mismatch
mismatches: 1
mismatches_omitted: True (--omit-mismatches)
ignored_device_cells: fill=2 (1 inst)
warning: no pin text in 'top'
errors: 1
  nets: layout=2  reference=2  matched=1
  devices: layout=2  reference=2  matched=1
  pins: layout=2  reference=2  matched=1
power_connectivity: mismatch
  (one rail differs)
  unchecked_expected_pins: VPWR (named in options.power_connectivity.expected_nets \
but never observed on any layout-side instance)
  unmatched_domains: domains[0] {"power": "VDD\\u00e9"} (matched no layout-side \
instance; nothing was checked for it)
  excluded_pin: VPB (3 instance(s)) -- well layer
  well_pin_method: geometry (VNB, VPB)
  substrate_pin_method: geometry (VNB, VPB)
  [error] power.net  VGND open

category_counts:
  topology: 1

[error] topology  (reference)  device class 'NMOS' has no counterpart
"""


def _power(report: dict) -> dict:
    return report["power_connectivity"]


#: Each free-text field, as the call that puts a value in it.
_FIELDS: dict[str, Callable[[dict, str], object]] = {
    "layout": lambda r, v: r["layout"].update(path=v),
    "layout_string": lambda r, v: r.update(layout=v),
    "reference": lambda r, v: r.update(reference=v),
    "top": lambda r, v: r.update(top=v),
    "reference_top": lambda r, v: r.update(reference_top=v),
    "ignored_cell": lambda r, v: r["ignored_device_cells"][0].update(cell=v),
    "warning": lambda r, v: r.update(warnings=[v]),
    "power_reason": lambda r, v: _power(r).update(reason=v),
    "unchecked_pin": lambda r, v: _power(r).update(unchecked_expected_pins=[v]),
    "excluded_pin": lambda r, v: _power(r)["excluded_pins"][0].update(pin=v),
    "excluded_reason": lambda r, v: _power(r)["excluded_pins"][0].update(reason=v),
    "well_pin": lambda r, v: _power(r)["well_pin_method"].update(pins=[v]),
    "substrate_pin": lambda r, v: _power(r)["substrate_pin_method"].update(pins=[v]),
    "power_finding": lambda r, v: _power(r)["findings"][0].update(description=v),
    "category_count": lambda r, v: r.update(category_counts={v: 1}),
    "mismatch": lambda r, v: r["mismatches"][0].update(description=v),
}


def _text(report: dict, capsys) -> str:
    capsys.readouterr()
    _print_text(report)
    return capsys.readouterr().out


def _poisoned(value: object) -> object:
    """``value`` with ``_RAW`` appended to every string in it but the keys and
    the ``scope`` the path renderer branches on."""
    if isinstance(value, dict):
        return {k: v if k == "scope" else _poisoned(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_poisoned(item) for item in value]
    return value + _RAW if isinstance(value, str) else value


@pytest.mark.parametrize("field", _FIELDS)
def test_text_shows_a_fields_control_characters_on_its_own_line(field, capsys):
    """The hostile value prints as visible escapes, where a plain value would,
    and changes nothing else in the report."""
    plain, hostile = _report(), _report()
    _FIELDS[field](plain, _PLAIN)
    _FIELDS[field](hostile, _RAW)
    before = copy.deepcopy(hostile)

    text = _text(hostile, capsys)

    expected = _text(plain, capsys)
    assert expected.count(_PLAIN) == 1
    assert text == expected.replace(_PLAIN, _SHOWN)
    assert _no_control_characters(text)
    assert hostile == before


def test_text_escapes_every_string_in_the_report(capsys):
    """All of them at once, the fields klt fills itself included, so a line
    printed past the escaping fails here."""
    text = _text(_poisoned(_report()), capsys)

    assert _no_control_characters(text)
    assert text.count("\n") == _CLEAN_TEXT.count("\n")


def test_text_without_control_characters_is_unchanged(capsys):
    assert _text(_report(), capsys) == _CLEAN_TEXT


def test_reference_device_class_name_cannot_drive_the_terminal(
    tmp_path: Path, monkeypatch, capsys
):
    """The issue's reproduction: an ESC in the reference netlist's device
    class name. The JSON report still carries the name as it was read."""
    card = ".subckt top a g b s\nM1 a g b s {} L=0.2u W=0.4u\n.ends\n"
    (tmp_path / "a.spice").write_text(card.format("NMOS"))
    (tmp_path / "b.spice").write_text(card.format("NM\x1b[31mX"))
    monkeypatch.chdir(tmp_path)
    request = json.dumps(
        {
            "layout": {"netlist": "a.spice", "top": "top"},
            "reference": {"netlist": "b.spice", "top": "top"},
        }
    )

    assert main(["lvs", request, "--format", "text"]) == EXIT_MISMATCH
    text = capsys.readouterr().out
    assert main(["lvs", request, "--format", "json"]) == EXIT_MISMATCH
    report = json.loads(capsys.readouterr().out)

    assert _no_control_characters(text)
    assert "NM\\x1b[31MX" in text
    assert any("NM\x1b[31MX" in m["description"] for m in report["mismatches"])
