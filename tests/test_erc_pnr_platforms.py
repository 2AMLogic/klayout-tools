"""``klt erc --pnr-response`` on the gf180mcu, IHP and ASAP7 libraries
(issue #11813). Sky130's output is pinned by ``tests/test_erc_pnr.py``."""

import json
import subprocess
import sys

import pytest

from helpers.erc_pnr_cells import ASAP7, GF180MCU_7T, GF180MCU_9T, IHP
from klayout_tools.cli import main
from klayout_tools.place_and_route_cell_libraries import (
    _NO_TAPCELL_LIBRARIES,
    _TAPCELL_CELLS,
)
from klayout_tools.place_and_route_pdn_presets import _PDN_PRESETS
from klayout_tools.place_and_route_power_pins import (
    _LIBRARY_RAILS,
    _POWER_PIN_PATTERNS,
    rail_label_evidence,
)
from klayout_tools.place_and_route_supply_profiles import (
    SUPPLY_LIBRARIES,
    supply_profile,
)

#: library -> (PDK variant, LEF/DEF map resolution, map file, preset, fixture)
_CASES = {
    "gf180mcu_fd_sc_mcu7t5v0": (
        "gf180mcuD",
        "family",
        "gf180mcu.map",
        "gf180mcu_7t_6M",
        GF180MCU_7T,
    ),
    "gf180mcu_fd_sc_mcu9t5v0": (
        "gf180mcuC",
        "exact",
        "gf180mcuC.map",
        "gf180mcu_9t_6M",
        GF180MCU_9T,
    ),
    "sg13g2_stdcell": ("ihp-sg13g2", "family", "sg13g2.map", "sg13g2", IHP),
    "sg13cmos5l_stdcell": (
        "ihp-sg13cmos5l",
        "family",
        "sg13cmos5l.map",
        "sg13cmos5l",
        IHP,
    ),
    "asap7sc7p5t_28": ("asap7", "exact", "asap7.map", "asap7sc7p5t", ASAP7),
}
_TIE_IDS = {
    'erc.missing_tie:["nwell_tap"]',
    'erc.missing_tie:["substrate_tap"]',
}


def _library_block(library):
    """ASAP7's preset library names its pins in ``request.library``."""
    if not library.startswith("asap7"):
        return None
    return {"power_pins": [("power", "VDD", True), ("ground", "VSS", True)]}


def _report(library, *, preset=True, power_net="VDD", ground_net="VSS"):
    variant, resolution, map_file, preset_name, _ = _CASES[library]
    power = {
        "preset": preset_name if preset else None,
        "pdn": True,
        "global_connect": True,
        "power_net": power_net,
        "ground_net": ground_net,
        "tapcell_master": supply_profile(library).tapcell_master,
        "straps": [dict(s) for s in _PDN_PRESETS[preset_name]["straps"]],
    }
    power.update(rail_label_evidence(power, library, _library_block(library)))
    return {
        "status": "ok",
        "stage_reached": "route",
        "macros": [],
        "provenance": {
            "pdk": {"name": variant},
            "deck": {"name": f"{library}__typ"},
        },
        "layer_map": {"resolution": resolution, "path": f"$PDK_ROOT/{map_file}"},
        "power": power,
    }


def _run(capsys, args):
    code = main([*args, "--format", "json"])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _generate(tmp_path, capsys, report):
    run = tmp_path / "run.json"
    run.write_text(json.dumps(report))
    code, out, err = _run(capsys, ["erc", "--pnr-response", str(run)])
    assert code == 0, err
    spec = tmp_path / "supply.json"
    spec.write_text(out)
    assert _run(capsys, ["erc", "--validate-spec", str(spec)])[0] == 0
    return spec, out


def _erc(tmp_path, capsys, spec, library, **layout):
    gds = tmp_path / "block.gds"
    layout.setdefault("labels", {"nwell_tap": ("VDD",), "substrate_tap": ("VSS",)})
    _CASES[library][4].write(gds, **layout)
    _, out, err = _run(capsys, ["erc", str(gds), str(spec), "--findings-only"])
    assert out, err
    return json.loads(out)


def _missing(run):
    return sorted(
        f["layer"] for f in run["erc_findings"] if f["rule"] == "erc.missing_tie"
    )


@pytest.mark.parametrize("preset", [True, False])
@pytest.mark.parametrize("library", _CASES)
def test_spec_covers_the_stack_and_is_deterministic(tmp_path, capsys, library, preset):
    report = _report(library, preset=preset)
    spec_path, text = _generate(tmp_path, capsys, report)
    assert _generate(tmp_path, capsys, report)[1] == text
    spec = json.loads(text)
    levels = [level["name"] for level in spec["stackup"]]
    assert spec["stackup"][0]["role"] == "gate"
    assert [via["between"] for via in spec["vias"]] == [
        list(pair) for pair in zip(levels[:-1], levels[1:], strict=True)
    ]
    straps = [strap["layer"] for strap in report["power"]["straps"]]
    assert set(straps) <= set(levels)
    assert [net["name"] for net in spec["nets"]] == ["VDD", "VSS"]


@pytest.mark.parametrize(
    ("library", "stack", "cuts"),
    [
        (
            "gf180mcu_fd_sc_mcu7t5v0",
            "poly:30/0 Metal1:34/0 Metal2:36/0 Metal3:42/0 Metal4:46/0 Metal5:81/0",
            "Contact:33/0 Via1:35/0 Via2:38/0 Via3:40/0 Via4:41/0",
        ),
        (
            "sg13g2_stdcell",
            "poly:5/0 Metal1:8/0 Metal2:10/0 Metal3:30/0 Metal4:50/0 "
            "Metal5:67/0 TopMetal1:126/0 TopMetal2:134/0",
            "Cont:6/0 Via1:19/0 Via2:29/0 Via3:49/0 Via4:66/0 "
            "TopVia1:125/0 TopVia2:133/0",
        ),
        (
            "sg13cmos5l_stdcell",
            "poly:5/0 Metal1:8/0 Metal2:10/0 Metal3:30/0 Metal4:50/0 TopMetal1:126/0",
            "Cont:6/0 Via1:19/0 Via2:29/0 Via3:49/0 TopVia1:125/0",
        ),
        (
            "asap7sc7p5t_28",
            "poly:7/0 LISD:17/0 M1:19/0 M2:20/0 M3:30/0 M4:40/0 M5:50/0 "
            "M6:60/0 M7:70/0 M8:80/0 M9:90/0",
            "SDT:88/0 V0:18/0 V1:21/0 V2:25/0 V3:35/0 V4:45/0 V5:55/0 V6:65/0 "
            "V7:75/0 V8:85/0",
        ),
    ],
)
def test_layer_numbers(tmp_path, capsys, library, stack, cuts):
    spec = json.loads(_generate(tmp_path, capsys, _report(library))[1])
    assert " ".join(f"{e['name']}:{e['layer']}" for e in spec["stackup"]) == stack
    assert " ".join(f"{e['name']}:{e['layer']}" for e in spec["vias"]) == cuts


@pytest.mark.parametrize(
    ("library", "datatype"),
    [
        ("gf180mcu_fd_sc_mcu9t5v0", 10),
        ("sg13g2_stdcell", 25),
        ("sg13cmos5l_stdcell", 25),
        ("asap7sc7p5t_28", 251),
    ],
)
def test_metal_labels_are_the_streams_text_layers(tmp_path, capsys, library, datatype):
    spec = json.loads(_generate(tmp_path, capsys, _report(library))[1])
    metals = {s["layer"] for s in _PDN_PRESETS[_CASES[library][3]]["straps"]}
    for level in spec["stackup"]:
        if level["name"] in metals:
            number = level["layer"].split("/")[0]
            assert level["label_layer"] == f"{number}/{datatype}"


@pytest.mark.parametrize("library", _CASES)
def test_ties_grade_the_librarys_tap_geometry(tmp_path, capsys, library):
    spec, _ = _generate(tmp_path, capsys, _report(library))
    run = _erc(tmp_path, capsys, spec, library)
    coverage = run["erc_coverage"]
    assert _TIE_IDS <= set(coverage["checked"])
    assert coverage["skipped"] == []
    assert coverage["checked_by_well_assertion"] == [
        'erc.missing_tie:["substrate_tap"]'
    ]
    assert run["erc_findings"] == []


@pytest.mark.parametrize("piece", ["contacts", "diffusion"])
@pytest.mark.parametrize("tie", ["nwell_tap", "substrate_tap"])
@pytest.mark.parametrize("library", _CASES)
def test_removed_tap_or_contact_is_a_missing_tie(tmp_path, capsys, library, tie, piece):
    spec, _ = _generate(tmp_path, capsys, _report(library))
    run = _erc(tmp_path, capsys, spec, library, omit=(tie, piece))
    assert _missing(run) == [tie]
    assert run["erc_coverage"]["skipped"] == []


@pytest.mark.parametrize("tie", ["nwell_tap", "substrate_tap"])
@pytest.mark.parametrize("library", _CASES)
def test_foreign_class_tap_on_the_rail_does_not_tie(tmp_path, capsys, library, tie):
    spec, _ = _generate(tmp_path, capsys, _report(library))
    run = _erc(tmp_path, capsys, spec, library, foreign=tie)
    assert _missing(run) == [tie]


@pytest.mark.parametrize("library", _CASES)
def test_renamed_supplies_tie_the_librarys_rail_names(tmp_path, capsys, library):
    report = _report(library, power_net="VCC", ground_net="GND")
    assert report["power"]["library_rail_labels"] == {"VDD": "VCC", "VSS": "GND"}
    spec_path, text = _generate(tmp_path, capsys, report)
    spec = json.loads(text)
    assert {n["name"]: n.get("same_net_as") for n in spec["nets"]} == {
        "VCC": None,
        "GND": None,
        "VDD": "VCC",
        "VSS": "GND",
    }
    assert [tie["net"] for tie in spec["ties"]] == ["VCC", "GND"]
    run = _erc(
        tmp_path,
        capsys,
        spec_path,
        library,
        labels={"nwell_tap": ("VDD", "VCC"), "substrate_tap": ("VSS", "GND")},
    )
    assert run["erc_findings"] == []
    assert _TIE_IDS <= set(run["erc_coverage"]["checked"])


@pytest.mark.parametrize("library", _CASES)
def test_native_names_need_no_echoed_mapping(tmp_path, capsys, library):
    report = _report(library)
    expected = _generate(tmp_path, capsys, report)[1]
    del report["power"]["library_rail_labels"]  # a response from before the echo
    assert _generate(tmp_path, capsys, report)[1] == expected


def _refused(tmp_path, capsys, report):
    path = tmp_path / "run.json"
    path.write_text(json.dumps(report))
    code, out, err = _run(capsys, ["erc", "--pnr-response", str(path)])
    assert code == 1
    assert not out
    return json.loads(err)["error"]["message"]


def _no_mapping(power):
    power["power_net"] = "VCC"
    del power["library_rail_labels"]


def _opaque_pins(power):
    power["power_net"] = "VCC"
    pins = [("power", "^V.*$", True), ("ground", "VSS", True)]
    power.update(rail_label_evidence(power, "sg13g2_stdcell", {"power_pins": pins}))
    assert power["library_rail_labels"] is None


def _rerailed(power):
    power["global_connections"] = [{"net_role": "ground", "pin_pattern": "^VD"}]
    power.update(rail_label_evidence(power, "sg13g2_stdcell", None))


@pytest.mark.parametrize("library", _CASES)
@pytest.mark.parametrize(
    ("change", "diagnostic"),
    [
        (_no_mapping, "library_rail_labels"),
        (lambda p: p.update(library_rail_labels=None), "library_rail_labels"),
        (lambda p: p.update(power_net="VSS"), "collide"),
        (lambda p: p.update(tapcell_master="custom_tap"), "tapcell_master"),
        (lambda p: p.pop("tapcell_master"), "tapcell_master"),
        (lambda p: p.update(straps=[{"layer": "met1"}]), "ladder"),
        (lambda p: p.update(pdn=False), "power.pdn"),
    ],
)
def test_refused_power_block(tmp_path, capsys, library, change, diagnostic):
    report = _report(library)
    change(report["power"])
    assert diagnostic in _refused(tmp_path, capsys, report)


@pytest.mark.parametrize("change", [_opaque_pins, _rerailed])
def test_ambiguous_rail_mapping_is_refused(tmp_path, capsys, change):
    report = _report("sg13g2_stdcell")
    change(report["power"])
    assert "library_rail_labels" in _refused(tmp_path, capsys, report)


@pytest.mark.parametrize("library", _CASES)
def test_refused_platform(tmp_path, capsys, library):
    for section, key, value, diagnostic in (
        ("provenance", "pdk", {"name": "sky130A"}, "provenance.pdk.name"),
        ("layer_map", "resolution", "none", "layer_map"),
        ("layer_map", "path", "sky130.map", "layer_map"),
        ("root", "macros", [{"cell": "RAM"}], "macros"),
    ):
        report = _report(library)
        (report if section == "root" else report[section])[key] = value
        assert diagnostic in _refused(tmp_path, capsys, report)


@pytest.mark.parametrize(
    "deck",
    ["asap7sc7p5t_lvt__TT", "gf180mcu_fd_sc_mcu12t__tt", "sg13g2_stdcell", None],
)
def test_library_without_a_verified_convention_is_named(tmp_path, capsys, deck):
    report = _report("sg13g2_stdcell")
    report["provenance"]["deck"]["name"] = deck
    message = _refused(tmp_path, capsys, report)
    assert repr(deck) in message
    assert "verified tap convention" in message


def test_every_supported_library_and_preset_has_a_profile():
    """Drift guard: a new tapcell entry, preset or rail name needs a tie
    convention here, and the tap masters stay the ones P&R places."""
    for library in {*_TAPCELL_CELLS, *_NO_TAPCELL_LIBRARIES}:
        master = _TAPCELL_CELLS.get(library, (None,))[0]
        assert supply_profile(library).tapcell_master == master
    assert set(SUPPLY_LIBRARIES) == set(_LIBRARY_RAILS)
    for name, preset in _PDN_PRESETS.items():
        for library in (
            preset["cell_library"],
            *preset.get("also_cell_libraries", ()),
        ):
            layers = {strap["layer"] for strap in preset["straps"]}
            assert layers <= set(supply_profile(library).strap_layers), name
    for library, pins in _POWER_PIN_PATTERNS.items():
        assert rail_label_evidence(
            {"power_net": "A", "ground_net": "B"}, library, None
        )["library_rail_labels"] == dict(
            zip(_LIBRARY_RAILS[library], ("A", "B"), strict=True)
        ), pins


def test_cli_parser_loads_no_supply_platform_deck():
    """A deck is read only when its own profile is built, so one that fails to
    import cannot crash an unrelated ``klt`` command before the JSON error
    envelope exists."""
    script = (
        "import json, sys\n"
        "from klayout_tools.cli import create_parser\n"
        "create_parser()\n"
        "print(json.dumps(sorted(sys.modules)))\n"
    )
    run = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, check=True
    )
    loaded = set(json.loads(run.stdout))
    assert "klayout_tools.place_and_route_supply_profiles" in loaded
    assert not loaded & {
        f"klayout_tools.decks.{name}"
        for name in ("asap7", "gf180mcu", "sg13cmos5l", "sg13g2", "sky130")
    }
