"""Primitive ``R``-card resistor models (issue #10380): sky130's drawn metal
resistors are written under the ``.model`` its own library defines, and read
back as their deck class on both sides of a ``klt lvs`` compare."""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import pdk_models, pdk_spice_writer
from klayout_tools.decks import get_extraction_deck
from klayout_tools.extract import run_extract
from klayout_tools.lvs import read_netlist, run_lvs
from klayout_tools.netlist_capacitor_recovery import (
    make_capacitor_class_recovery_reader,
)
from klayout_tools.netlist_plain_r_cards import deck_resistor_model_classes
from klayout_tools.pdk_resistor_models import (
    RESISTOR_MODEL_BINDING,
    deck_primitive_resistor_models,
    primitive_resistor_bindings,
    primitive_resistor_models,
)
from test_extract import _make_pdk_install, _make_sky130_metal_resistor_layout

LEVELS = range(1, 6)
#: (class, GDS layer of ``metN.drawing``, extracted ohms of a 6um x 1um bar)
METAL_RESISTORS = [
    ("res_generic_m1", 68, 0.72),
    ("res_generic_m2", 69, 0.72),
    ("res_generic_m3", 70, 0.282),
    ("res_generic_m4", 71, 0.282),
    ("res_generic_m5", 72, 0.174),
]
SKY130_MODELS = {f"res_generic_m{n}": f"sky130_fd_pr__res_generic_m{n}" for n in LEVELS}


# --------------------------------------------------------------------------- #
# The curated table
# --------------------------------------------------------------------------- #


def test_sky130_metal_resistors_bind_to_the_pdk_model_name():
    assert primitive_resistor_models("sky130", "sky130A") == SKY130_MODELS
    bindings = primitive_resistor_bindings("sky130", "sky130A")
    assert set(bindings) == set(SKY130_MODELS)
    for name, model in SKY130_MODELS.items():
        binding = bindings[name]
        assert binding.kind == RESISTOR_MODEL_BINDING
        assert binding.subckt == model
        assert binding.terminals == ("A", "B")
        assert binding.dropped_params == ()


def test_every_table_class_is_one_the_sky130_deck_declares():
    declared = {resistor.name for resistor in get_extraction_deck("sky130").resistors}
    assert set(SKY130_MODELS) <= declared
    # the poly flavours are bound to real subcircuits and are not re-modelled
    assert not {"res_generic_po", "res_high_po", "res_xhigh_po"} & set(SKY130_MODELS)


def test_the_table_adds_no_x_subcircuit_binding():
    # The #1621 carve-out stands: a `.model` is not a subcircuit, so neither
    # the writer's `X`-card table nor `klt lvs`'s ingestion map learns one.
    assert "res_generic_m1" not in pdk_models._RESISTOR_MODEL_TABLE["sky130", "sky130"]
    assert "sky130_fd_pr__res_generic_m1" not in pdk_models.build_device_binding_map(
        "sky130"
    )
    assert "res_generic_m1" not in pdk_models.resolve_device_bindings(
        "sky130", "sky130A", get_extraction_deck("sky130")
    )


@pytest.mark.parametrize(
    ("deck", "variant"),
    [
        ("gf180mcu", "gf180mcuA"),
        ("gf180mcu", "gf180mcuD"),
        ("sg13g2", "ihp-sg13g2"),
        ("sg13cmos5l", "ihp-sg13cmos5l"),
        ("sky130", "gf180mcuA"),
    ],
)
def test_other_decks_and_families_have_no_primitive_models(deck, variant):
    assert primitive_resistor_models(deck, variant) == {}
    assert primitive_resistor_bindings(deck, variant) == {}


def test_read_side_lookup_spans_the_deck_and_folds_case():
    assert deck_resistor_model_classes("sky130") == {
        model.upper(): name.upper() for name, model in SKY130_MODELS.items()
    }
    assert deck_primitive_resistor_models("sky130") == SKY130_MODELS
    for deck in (None, "gf180mcu", "sg13g2", "no-such-deck"):
        assert deck_resistor_model_classes(deck) == {}
        assert deck_primitive_resistor_models(deck) == {}


# --------------------------------------------------------------------------- #
# The writer: a `resistor_model` binding keeps the unbound `R` card
# --------------------------------------------------------------------------- #


def test_bound_resistor_model_writes_the_r_card_under_the_model(tmp_path):
    netlist = kdb.Netlist()
    circuit = kdb.Circuit()
    circuit.name = "RES"
    netlist.add(circuit)
    device_class = kdb.DeviceClassResistor()
    device_class.name = "res_generic_m1"
    netlist.add(device_class)
    device = circuit.create_device(device_class, "$1")
    nets = [circuit.create_net(name) for name in ("RA", "RB")]
    for terminal, net in zip(device_class.terminal_definitions(), nets, strict=True):
        device.connect_terminal(terminal.id(), net)
    for param, value in (("R", 0.72), ("L", 6.0), ("W", 1.0)):
        device.set_parameter(param, value)

    def card(bindings):
        delegate = pdk_spice_writer.create_model_binding_delegate(bindings)
        writer = kdb.NetlistSpiceWriter(delegate)
        writer.use_net_names = True
        netlist.write(str(tmp_path / "r.spice"), writer, "t")
        return [
            line
            for line in (tmp_path / "r.spice").read_text().splitlines()
            if line[:1] in ("R", "X")
        ]

    # bare micrometres under the model (issue #10429); the suffix without it
    (bound,) = card(primitive_resistor_bindings("sky130", "sky130A"))
    assert bound == "R$1 RA RB 0.72 sky130_fd_pr__res_generic_m1 L=6 W=1"
    (bare,) = card({})
    assert bare == "R$1 RA RB 0.72 res_generic_m1 L=6U W=1U"


def test_public_wrapper_builds_the_same_delegate():
    delegate = pdk_models.create_model_binding_delegate(
        primitive_resistor_bindings("sky130", "sky130A")
    )
    assert isinstance(delegate, kdb.NetlistSpiceWriterDelegate)
    assert type(delegate).__name__ == "_ModelBindingSpiceWriterDelegate"


# --------------------------------------------------------------------------- #
# The reader: an `R` card under the model is read back as its class
# --------------------------------------------------------------------------- #


def _read(tmp_path, text, **options):
    path = tmp_path / "n.spice"
    path.write_text(text)
    netlist = kdb.Netlist()
    read_netlist(
        netlist, str(path), make_capacitor_class_recovery_reader({}, **options)
    )
    return [
        (
            device.device_class().name,
            id(device.device_class()),
            [
                device.parameter(p.id())
                for p in device.device_class().parameter_definitions()
            ],
        )
        for circuit in netlist.each_circuit()
        for device in circuit.each_device()
    ]


@pytest.mark.parametrize("level", LEVELS)
def test_valued_model_card_is_read_under_the_deck_class(tmp_path, level):
    card = f"R$1 RA RB 0.72 sky130_fd_pr__res_generic_m{level} L=6U W=1U"
    [(name, _, params)] = _read(
        tmp_path, card, resistor_model_classes=deck_resistor_model_classes("sky130")
    )
    assert name == f"RES_GENERIC_M{level}"
    assert params[:3] == [0.72, 6.0, 1.0]  # R, L (um), W (um)


def test_model_and_bare_cards_share_one_device_class(tmp_path):
    # One class object per name is what `Netlist.combine_devices` groups by.
    devices = _read(
        tmp_path,
        "R$1 RA RB 0.72 sky130_fd_pr__res_generic_m1 L=6U W=1U\n"
        "R$2 RA RB 0.5 res_generic_m1 L=6U W=1U\n",
        resistor_model_classes=deck_resistor_model_classes("sky130"),
    )
    assert [(name, class_id) for name, class_id, _ in devices] == [
        ("RES_GENERIC_M1", devices[0][1]),
        ("RES_GENERIC_M1", devices[0][1]),
    ]


def test_a_reader_without_the_lookup_keeps_the_model_as_the_class(tmp_path):
    [(name, _, _)] = _read(
        tmp_path, "R$1 RA RB 0.72 sky130_fd_pr__res_generic_m1 L=6U W=1U\n"
    )
    assert name == "SKY130_FD_PR__RES_GENERIC_M1"


# --------------------------------------------------------------------------- #
# The round trip: a `--pdk` layout netlist compares against every spelling
# --------------------------------------------------------------------------- #


def _extract_with_pdk(tmp_path, gds_layer: int, stem: str, pdk_root: str) -> str:
    gds = tmp_path / f"{stem}.gds"
    _make_sky130_metal_resistor_layout(gds_layer).write(str(gds))
    report = run_extract(
        str(gds),
        "sky130",
        pdk_variant="sky130A",
        pdk_root=pdk_root,
        output=str(tmp_path / f"{stem}.spice"),
    )
    assert report["device_counts"] == {f"res_generic_m{gds_layer - 67}": 1}
    assert report["devices"][0]["class"] == f"res_generic_m{gds_layer - 67}"
    return report["netlist_path"]


def _lvs(tmp_path, layout: str, reference: str, options=None, **reference_spec):
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "layout": {"netlist": layout, "deck": "sky130", "top": "RES"},
                "reference": {
                    "netlist": reference,
                    "top": "RES",
                    "deck": "sky130",
                    **reference_spec,
                },
                "options": options or {},
            }
        )
    )
    return run_lvs(str(request))


def _placeholder_findings(report):
    return [
        e for e in report["mismatches"] if e["category"] == "device.placeholder_value"
    ]


@pytest.mark.parametrize(("name", "gds_layer", "r_ohm"), METAL_RESISTORS)
@pytest.mark.parametrize("form", [None, "subckt-call"])
@pytest.mark.parametrize("prefixed", [True, False])
def test_pdk_layout_metal_resistor_compares_with_its_schematic(
    tmp_path, name, gds_layer, r_ohm, form, prefixed
):
    """The issue's reproduction: `klt lvs` reads a `--pdk` extracted deck
    whose card carries `sky130_fd_pr__res_generic_mN` against a schematic
    that names either the model or the bare class, valued or valueless."""
    layout = _extract_with_pdk(
        tmp_path, gds_layer, "layout", _make_pdk_install(tmp_path, "sky130A")
    )
    assert f"R$1 RA RB {r_ohm} sky130_fd_pr__{name} L=6 W=1" in Path(layout).read_text()
    model = f"sky130_fd_pr__{name}" if prefixed else name
    value = "" if form == "subckt-call" else f"{r_ohm} "
    reference = tmp_path / "ref.spice"
    # an independent spelling of the same bar: unit-suffixed geometry reads
    # as microns under either form, the layout's bare `L=6 W=1` under its model
    reference.write_text(
        f".subckt RES RA RB\nR1 RA RB {value}{model} W=1U L=6U\n.ends\n"
    )

    report = _lvs(tmp_path, layout, str(reference), **({"form": form} if form else {}))
    assert report["status"] == "match", report
    assert report["counts"]["devices"] == {"layout": 1, "reference": 1, "matched": 1}
    # a valueless schematic carries the `0` placeholder, excluded and disclosed
    assert bool(_placeholder_findings(report)) == (form == "subckt-call")
    # opting the class into an `R` compare fills it from `rsh * L / W`, the
    # figure the extractor wrote
    report = _lvs(
        tmp_path,
        layout,
        str(reference),
        {"compare_parameters": {name: ["R", "L", "W"]}},
        **({"form": form} if form else {}),
    )
    assert report["status"] == "match", report
    assert not _placeholder_findings(report)


def test_two_pdk_extracted_decks_compare_with_each_other(tmp_path):
    # The same writer on both sides of the compare.
    root = _make_pdk_install(tmp_path, "sky130A")
    layout = _extract_with_pdk(tmp_path, 68, "a", root)
    reference = _extract_with_pdk(tmp_path, 68, "b", root)
    report = _lvs(tmp_path, layout, reference)
    assert report["status"] == "match", report
    assert report["counts"]["devices"] == {"layout": 1, "reference": 1, "matched": 1}
