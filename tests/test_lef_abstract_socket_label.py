"""`klt lef-abstract` publishes a pin's ``name``, never its ``label``
(issue #8370).

A socket descriptor pin may declare ``label`` -- the physical text drawn in
the layout, which `klt socket-check` matches -- while ``name`` stays the
published interface name. LEF translation keys on ``name`` only: the ``PIN``
statements and the ``pins[]`` report carry the published name, and the label
never reaches the LEF text or the JSON.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from test_lef_abstract import MET1_NET, _basic_descriptor, _run

#: ``(published name, layout label, LEF use)`` -- two published names share
#: one physical label, the case a document-level label->name map cannot carry.
PORTS = (
    ("PORT0", "ROLE_VDD", "POWER"),
    ("PORT1", "ROLE_VDD", "POWER"),
    ("RETURN", "ROLE_GND", "GROUND"),
)


def _published_descriptor() -> dict:
    return _basic_descriptor(
        pins=[
            {
                "name": name,
                "label": label,
                "layer": list(MET1_NET),
                "x": 0.1 + 2.0 * i,
                "y": 0.1,
                "use": use,
            }
            for i, (name, label, use) in enumerate(PORTS)
        ]
    )


def test_lef_writes_published_pin_names_never_the_label(tmp_path, monkeypatch):
    report = _run(tmp_path, monkeypatch, descriptor=_published_descriptor())

    lef = Path(report["output"]).read_text()
    assert re.findall(r"^\s*PIN (\S+)$", lef, flags=re.MULTILINE) == [
        "PORT0",
        "PORT1",
        "RETURN",
    ]
    assert "ROLE_VDD" not in lef
    assert "ROLE_GND" not in lef
    assert re.search(
        r"^\s*PIN RETURN\b[\s\S]*?^\s*USE GROUND ;", lef, flags=re.MULTILINE
    )


def test_lef_json_report_carries_published_names_and_no_label(tmp_path, monkeypatch):
    report = _run(tmp_path, monkeypatch, descriptor=_published_descriptor())

    assert [pin["name"] for pin in report["pins"]] == ["PORT0", "PORT1", "RETURN"]
    dumped = json.dumps(report)
    assert '"label"' not in dumped
    assert "ROLE_" not in dumped
