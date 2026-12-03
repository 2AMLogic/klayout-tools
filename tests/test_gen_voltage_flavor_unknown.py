"""Regression tests for issue #8622: an unrecognised ``voltage_flavor`` on a
PDK family with entries in ``_PDK_VOLTAGE_FLAVOR_LAYERS`` raises ``GenError``
(exit 1, JSON error envelope) naming the bad value, family, and sorted accepted
names, while a family absent from that table keeps the ``drc_hints.notes``
entry and exits 0."""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

from klayout_tools import gen_layer_params, pdk
from klayout_tools.cli import main
from klayout_tools.gen import GenError, generate
from klayout_tools.gen_voltage_flavor import _voltage_flavor_hints

_VARIANTS = {
    "sky130": "sky130A",
    "gf180mcu": "gf180mcuD",
    "sg13g2": "ihp-sg13g2",
    "sg13cmos5l": "ihp-sg13cmos5l",
}


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    monkeypatch.delenv("PDK_ROOT", raising=False)
    monkeypatch.delenv("PDK", raising=False)
    monkeypatch.setattr(pdk, "STORE_DIRS", [])
    monkeypatch.setattr(pdk, "CONVENTIONAL_PREFIXES", [])


@pytest.fixture()
def pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    for variant in _VARIANTS.values():
        (root / variant / "libs.tech").mkdir(parents=True)
    return root


def test_cli_reproducer_sky130_medium_voltage_exits_1_with_accepted_names(
    tmp_path, pdk_root, capsys
):
    """Exact CLI reproducer from #8622: ``medium_voltage`` on ``sky130A`` exits
    1 with the standard JSON error envelope naming ``medium_voltage``,
    ``sky130``, and ``hvi, lvt, native, nvt``; ``hvi`` still exits 0 and draws
    ``75/20``."""
    bad_out = tmp_path / "bad.gds"
    rc = main(
        [
            "gen",
            "mos_array",
            "--pdk",
            "sky130A",
            "--pdk-root",
            str(pdk_root),
            "--cell-name",
            "t",
            "--params",
            '{"w_um":1,"l_um":0.5,"rows":1,"cols":1,"dummy":0,'
            '"voltage_flavor":"medium_voltage","gate_contact":true}',
            "-o",
            str(bad_out),
            "--format",
            "json",
        ]
    )
    captured = capsys.readouterr()
    assert rc == 1
    assert captured.out == ""
    assert not bad_out.exists()
    envelope = json.loads(captured.err)
    assert envelope["schema_version"] == 1
    assert envelope["error"]["command"] == "gen"
    msg = envelope["error"]["message"]
    assert "'medium_voltage'" in msg
    assert "'sky130'" in msg
    assert "hvi, lvt, native, nvt" in msg

    good_out = tmp_path / "good.gds"
    rc_ok = main(
        [
            "gen",
            "mos_array",
            "--pdk",
            "sky130A",
            "--pdk-root",
            str(pdk_root),
            "--cell-name",
            "t",
            "--params",
            '{"w_um":1,"l_um":0.5,"rows":1,"cols":1,"dummy":0,'
            '"voltage_flavor":"hvi","gate_contact":true}',
            "-o",
            str(good_out),
            "--format",
            "json",
        ]
    )
    captured_ok = capsys.readouterr()
    assert rc_ok == 0
    report = json.loads(captured_ok.out)
    assert report["drc_hints"]["voltage_flavor_mark_present"] is True
    assert report["drc_hints"]["notes"] == []
    layout = kdb.Layout()
    layout.read(str(good_out))
    assert not layout.top_cell().bbox_per_layer(layout.layer(75, 20)).empty()


@pytest.mark.parametrize(
    ("family", "bad_name", "accepted"),
    [
        ("sky130", "medium_voltage", "hvi, lvt, native, nvt"),
        ("sky130", "HVI", "hvi, lvt, native, nvt"),
        ("gf180mcu", "hvi", "medium_voltage"),
        ("sg13g2", "hvi", "hv"),
        ("sg13cmos5l", "medium_voltage", "hv"),
    ],
)
def test_mos_array_unknown_or_mixed_case_flavor_lists_family_accepted_names(
    tmp_path, pdk_root, family, bad_name, accepted
):
    output = tmp_path / f"{family}_{bad_name}.gds"
    with pytest.raises(GenError) as exc_info:
        generate(
            {
                "generator": "mos_array",
                "pdk": {"variant": _VARIANTS[family], "root": str(pdk_root)},
                "params": {"voltage_flavor": bad_name},
                "options": {"output": str(output)},
            }
        )
    msg = str(exc_info.value)
    assert f"'{bad_name}'" in msg
    assert f"'{family}'" in msg
    assert accepted in msg
    assert not output.exists()


@pytest.mark.parametrize(
    "generator", ["mos_array", "diff_pair", "guard_ring", "esd_device"]
)
def test_all_four_generators_reject_unknown_voltage_flavor(
    tmp_path, pdk_root, generator
):
    output = tmp_path / f"{generator}_bad.gds"
    with pytest.raises(
        GenError, match=r"'medium_voltage'.*'sky130'.*hvi, lvt, native, nvt"
    ):
        generate(
            {
                "generator": generator,
                "pdk": {"variant": "sky130A", "root": str(pdk_root)},
                "params": {"voltage_flavor": "medium_voltage"},
                "options": {"output": str(output)},
            }
        )
    assert not output.exists()


def test_family_absent_from_table_keeps_no_marker_layer_note_and_exits_0(
    tmp_path, pdk_root, monkeypatch
):
    """When a family has no entry in ``_PDK_VOLTAGE_FLAVOR_LAYERS``, a non-empty
    ``voltage_flavor`` still succeeds (exit 0) and records the ``no marker layer
    resolved`` note in ``drc_hints.notes``."""
    without_sky130 = {
        fam: dict(entries)
        for fam, entries in gen_layer_params._PDK_VOLTAGE_FLAVOR_LAYERS.items()
        if fam != "sky130"
    }
    monkeypatch.setattr(gen_layer_params, "_PDK_VOLTAGE_FLAVOR_LAYERS", without_sky130)

    output = tmp_path / "no_table_family.gds"
    report = generate(
        {
            "generator": "mos_array",
            "pdk": {"variant": "sky130A", "root": str(pdk_root)},
            "params": {"voltage_flavor": "hvi"},
            "options": {"output": str(output)},
        }
    )
    assert output.exists()
    assert report["drc_hints"]["voltage_flavor"] == "hvi"
    assert report["drc_hints"]["voltage_flavor_mark_present"] is False
    assert report["drc_hints"]["notes"] == [
        "params.voltage_flavor 'hvi' has no marker layer resolved for the "
        "resolved PDK family ('sky130') -- no marker was drawn"
    ]

    notes: list[str] = []
    hints = _voltage_flavor_hints("unlisted_family", {"voltage_flavor": "hv"}, notes)
    assert hints == {
        "voltage_flavor": "hv",
        "voltage_flavor_mark_present": False,
    }
    assert notes == [
        "params.voltage_flavor 'hv' has no marker layer resolved for the "
        "resolved PDK family ('unlisted_family') -- no marker was drawn"
    ]
