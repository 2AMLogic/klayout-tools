"""The ``klt extract --pdk`` model-binding SPICE writer, split out of
``pdk_models`` (issue #8231): the public wrapper, the lazy ``klayout.db``
import, the read-only ``bindings`` contract, and the card shapes the three
unbound rewrites own -- including the disconnected-terminal behaviours the
shared terminal lookup has to keep distinct between the bound and the unbound
paths."""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from types import MappingProxyType

import klayout.db as kdb
import pytest

from klayout_tools import pdk_models, pdk_spice_writer
from klayout_tools.decks import get_extraction_deck
from klayout_tools.extract_passive_regions import mom_capacitor_device_class
from klayout_tools.pdk_models import (
    DeviceBinding,
    create_model_binding_delegate,
    resolve_device_bindings,
)

REPO_ROOT = Path(__file__).resolve().parent.parent
SPLIT_MODULES = (
    "src/klayout_tools/pdk_models.py",
    "src/klayout_tools/pdk_spice_cards.py",
    "src/klayout_tools/pdk_spice_writer.py",
)

MOS_PARAMS = {"L": 0.15, "W": 0.65, "AS": 0.084, "AD": 0.0931, "PS": 4.84, "PD": 2.6}
MOS_CONNS = {"D": "d", "G": "g", "S": "s", "B": "b"}
RES_PARAMS = {"R": 120000.0, "L": 5.5, "W": 0.42}
CAP_PARAMS = {"C": 1.119e-13, "A": 2.0, "P": 6.0}
NC = r"nc_\d+"


def _named(ctor):
    """A device-class factory building a fresh ``ctor()`` per render -- every
    spec needs its own, because ``Netlist.add`` takes ownership of a class."""

    def factory(class_name):
        cls = ctor()
        cls.name = class_name
        return cls

    return factory


def _generic(terminals, params):
    def factory(class_name):
        cls = kdb.DeviceClass()
        cls.name = class_name
        for terminal in terminals:
            cls.add_terminal(kdb.DeviceTerminalDefinition(terminal, terminal))
        for param in params:
            cls.add_parameter(kdb.DeviceParameterDefinition(param, param))
        return cls

    return factory


def _mom(class_name):
    return mom_capacitor_device_class(class_name)


def _sky130_bindings() -> dict[str, DeviceBinding]:
    return resolve_device_bindings("sky130", "sky130", get_extraction_deck("sky130"))


def _cards(
    specs, bindings, tmp_path: Path, global_nets: Sequence[str] = ()
) -> tuple[str, object]:
    """Write one netlist holding ``specs`` through the public factory and
    return ``(text, delegate)``. A spec is ``(class factory, class name,
    instance, parameters, {terminal: net | None}, properties)``; a ``None``
    net leaves that terminal dangling."""
    netlist = kdb.Netlist()
    circuit = kdb.Circuit()
    circuit.name = "TOP"
    netlist.add(circuit)
    nets: dict[str, kdb.Net] = {}
    for factory, class_name, instance, params, connections, properties in specs:
        cls = factory(class_name)
        netlist.add(cls)
        device = circuit.create_device(cls, instance)
        for name, value in params.items():
            device.set_parameter(name, value)
        for terminal, net_name in connections.items():
            if net_name is not None:
                if net_name not in nets:
                    nets[net_name] = circuit.create_net(net_name)
                device.connect_terminal(terminal, nets[net_name])
        for key, value in properties.items():
            device.set_property(key, value)
    delegate = create_model_binding_delegate(bindings, global_nets)
    writer = kdb.NetlistSpiceWriter(delegate)
    writer.use_net_names = True
    path = tmp_path / "n.spice"
    netlist.write(str(path), writer, "t")
    return path.read_text(encoding="utf-8"), delegate


def _device_cards(text: str) -> list[str]:
    """The device-instance cards of ``text``: every non-empty line that is
    neither a comment nor a dot-directive, with KLayout's ``+`` continuations
    folded back into their card."""
    cards: list[str] = []
    for line in text.splitlines():
        if not line or line.startswith(("*", ".")):
            continue
        if line.startswith("+"):
            cards[-1] += " " + line[1:].strip()
        else:
            cards.append(line)
    return cards


def _assert_cards(text: str, patterns: list[str]) -> None:
    """``patterns`` are ``re.fullmatch`` patterns, one per device card, so
    KLayout's numbered ``nc_<n>`` placeholder for a dangling pin can be
    matched without pinning its running index."""
    cards = _device_cards(text)
    assert len(cards) == len(patterns), cards
    for card, pattern in zip(cards, patterns, strict=True):
        assert re.fullmatch(pattern, card), (card, pattern)


# --------------------------------------------------------------------------
# Module boundary: the tables stay loadable without KLayout, the public
# factory stays on ``pdk_models``, and ``bindings`` is a read-only Mapping
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "module",
    [
        "klayout_tools.pdk_models",
        "klayout_tools.pdk_spice_cards",
        "klayout_tools.pdk_spice_writer",
    ],
)
def test_split_modules_import_without_loading_klayout(module):
    script = (
        "import sys\n"
        f"import {module}\n"
        "loaded = sorted(m for m in sys.modules if 'klayout' in m)\n"
        "assert 'klayout' not in sys.modules, loaded\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stderr


def test_public_wrapper_still_lazily_loads_klayout_and_forwards_to_the_writer():
    script = (
        "import sys\n"
        "import klayout_tools.pdk_models as pm\n"
        "import klayout_tools.pdk_spice_writer as psw\n"
        "assert 'klayout' not in sys.modules\n"
        "d = pm.create_model_binding_delegate({})\n"
        "assert 'klayout.db' in sys.modules\n"
        "import klayout.db as kdb\n"
        "assert isinstance(d, kdb.NetlistSpiceWriterDelegate)\n"
        "assert type(d).__name__ == '_ModelBindingSpiceWriterDelegate'\n"
        "assert d.substitution_notes == []\n"
    )
    proc = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stderr


@pytest.mark.parametrize(
    "factory",
    [
        pdk_models.create_model_binding_delegate,
        pdk_spice_writer.create_model_binding_delegate,
    ],
)
def test_bindings_parameter_is_a_read_only_mapping(factory):
    # Both modules carry ``from __future__ import annotations``, so the
    # parameter annotation is the literal source spelling.
    assert factory.__annotations__["bindings"] == "Mapping[str, DeviceBinding]"


def test_read_only_mapping_bindings_write_the_same_bound_card(tmp_path):
    bindings = _sky130_bindings()
    spec = (
        _named(kdb.DeviceClassMOS4Transistor),
        "nfet",
        "M1",
        MOS_PARAMS,
        MOS_CONNS,
        {},
    )
    as_dict, _ = _cards([spec], dict(bindings), tmp_path)
    as_proxy, _ = _cards([spec], MappingProxyType(dict(bindings)), tmp_path)
    assert as_proxy == as_dict
    assert _device_cards(as_proxy) == [
        "XM1 d g s b sky130_fd_pr__nfet_01v8 L=0.15 W=0.65 "
        "AS=0.084 AD=0.0931 PS=4.84 PD=2.6"
    ]


def test_global_nets_header_is_emitted_once_before_the_first_subckt(tmp_path):
    spec = (
        _named(kdb.DeviceClassMOS4Transistor),
        "nfet",
        "M1",
        MOS_PARAMS,
        MOS_CONNS,
        {},
    )
    text, _ = _cards([spec], _sky130_bindings(), tmp_path, ("VSS", "VDD"))
    assert text.count(".GLOBAL") == 1
    assert text.index(".GLOBAL VSS VDD") < text.index(".SUBCKT")
    plain, _ = _cards([spec], _sky130_bindings(), tmp_path)
    assert ".GLOBAL" not in plain


# --------------------------------------------------------------------------
# A dangling terminal: the bound path still emits its ``X`` call, the
# unbound rewrites hand the device back to KLayout's default writer
# --------------------------------------------------------------------------


def test_bound_mos_with_a_dangling_bulk_still_emits_the_x_call(tmp_path):
    conns = {**MOS_CONNS, "B": None}
    spec = (_named(kdb.DeviceClassMOS4Transistor), "nfet", "M1", MOS_PARAMS, conns, {})
    text, _ = _cards([spec], _sky130_bindings(), tmp_path)
    _assert_cards(
        text,
        [
            f"XM1 d g s {NC} sky130_fd_pr__nfet_01v8 L=0.15 W=0.65 "
            r"AS=0\.084 AD=0\.0931 PS=4\.84 PD=2\.6"
        ],
    )


def test_unbound_capacitor_with_a_dangling_pin_keeps_klayouts_default_card(tmp_path):
    named = _named(kdb.DeviceClassCapacitor)
    connected = (named, "cap_mim_1f0", "C1", CAP_PARAMS, {"A": "a", "B": "b"}, {})
    dangling = (named, "cap_mim_1f0", "C2", CAP_PARAMS, {"A": "a", "B": None}, {})
    text, _ = _cards([connected, dangling], {}, tmp_path)
    _assert_cards(
        text,
        [
            r"CC1 a b 1\.119e-13",
            f"CC2 a {NC} " + r"1\.119e-13 cap_mim_1f0",
        ],
    )


def test_unbound_resistor_with_a_dangling_pin_loses_only_the_geometry_suffix(tmp_path):
    named = _named(kdb.DeviceClassResistor)
    bulk = _named(kdb.DeviceClassResistorWithBulk)
    specs = [
        (named, "res_metal1", "R1", RES_PARAMS, {"A": "a", "B": "b"}, {}),
        (named, "res_metal1", "R2", RES_PARAMS, {"A": "a", "B": None}, {}),
        (bulk, "res_high_po", "R3", RES_PARAMS, {"A": "a", "B": "b", "W": "w"}, {}),
        (bulk, "res_high_po", "R4", RES_PARAMS, {"A": "a", "B": "b", "W": None}, {}),
    ]
    text, _ = _cards(specs, {}, tmp_path)
    _assert_cards(
        text,
        [
            r"RR1 a b 120000 res_metal1 L=5\.5U W=0\.42U",
            f"RR2 a {NC} 120000 res_metal1",
            r"XR3 a b w res_high_po r=120000 L=5\.5U W=0\.42U",
            f"RR4 a b {NC} 120000 res_high_po",
        ],
    )


def test_unbound_mom_capacitor_with_a_dangling_pin_keeps_klayouts_params_card(tmp_path):
    params = {"W": 40.0, "L": 40.0, "MMIN": 2.0, "MMAX": 4.0, "FEED": 3.0}
    specs = [
        (_mom, "cap_cmomi", "X1", params, {"A": "a", "B": "b"}, {}),
        (_mom, "cap_cmomi", "X2", params, {"A": None, "B": "b"}, {}),
    ]
    text, _ = _cards(specs, {}, tmp_path)
    _assert_cards(
        text,
        [
            r"XX1 a b cap_cmomi W=40U L=40U MMIN=2 MMAX=4 FEED=double",
            f"XD_X2 {NC} b cap_cmomi PARAMS: W=40 L=40 MMIN=2 MMAX=4 FEED=3",
        ],
    )


# --------------------------------------------------------------------------
# The card shapes each rewrite owns
# --------------------------------------------------------------------------


def test_unbound_card_shapes(tmp_path):
    specs = [
        (
            _named(kdb.DeviceClassCapacitor),
            "cap_mim_1f0",
            "C1",
            CAP_PARAMS,
            {"A": "a", "B": "b"},
            {},
        ),
        (
            _named(kdb.DeviceClassCapacitor),
            "",
            "C2",
            CAP_PARAMS,
            {"A": "a", "B": "b"},
            {},
        ),
        (
            _named(kdb.DeviceClassBJT3Transistor),
            "bjt",
            "Q1",
            {"AE": 0.4624},
            {"C": "c", "B": "b", "E": "e"},
            {},
        ),
        (
            _generic(["A", "B"], ["FOO"]),
            "weird",
            "X3",
            {"FOO": 3.0},
            {"A": "a", "B": "b"},
            {},
        ),
    ]
    text, _ = _cards(specs, {}, tmp_path)
    assert _device_cards(text) == [
        "CC1 a b 1.119e-13",
        "CC2 a b 1.119e-13",
        "QQ1 c b e bjt AE=0.4624P PE=0U AB=0P PB=0U AC=0P PC=0U NE=1",
        "XD_X3 a b weird PARAMS: FOO=3",
    ]


@pytest.mark.parametrize(
    ("class_name", "params", "card"),
    [
        (
            "cap_cmomi",
            {"W": 40.0, "L": 40.0, "MMIN": 2.0, "MMAX": 4.0, "FEED": 3.0},
            "XX1 a b cap_cmomi W=40U L=40U MMIN=2 MMAX=4 FEED=double",
        ),
        (
            "cap_cmomi",
            {"W": 40.0, "L": 40.0, "MMIN": 2.0, "MMAX": 4.0, "FEED": 0.0},
            "XX1 a b cap_cmomi W=40U L=40U MMIN=2 MMAX=4",
        ),
        ("cap_cmomi", {"W": 1.5, "L": 2.5}, "XX1 a b cap_cmomi W=1.5U L=2.5U"),
        (
            "cap_cmomi",
            {"W": 1.5, "L": 2.5, "MMIN": 0.0, "MMAX": 0.0},
            "XX1 a b cap_cmomi W=1.5U L=2.5U",
        ),
        (
            "cap_cmomf",
            {"W": 40.0, "L": 40.0, "MMIN": 2.0, "MMAX": 4.0},
            "XX1 a b cap_cmomf W=40U L=40U MMIN=2 MMAX=4",
        ),
    ],
)
def test_unbound_mom_capacitor_card_omits_what_was_not_measured(
    tmp_path, class_name, params, card
):
    text, _ = _cards(
        [(_mom, class_name, "X1", params, {"A": "a", "B": "b"}, {})], {}, tmp_path
    )
    assert _device_cards(text) == [card]


def test_near_miss_mom_shape_is_left_to_klayout(tmp_path):
    near = _generic(["A", "B"], ["W", "L", "MMIN", "MMAX", "EXTRA"])
    params = {"W": 1.0, "L": 2.0, "MMIN": 1.0, "MMAX": 2.0, "EXTRA": 5.0}
    spec = (near, "cap_cmomi", "X1", params, {"A": "a", "B": "b"}, {})
    text, _ = _cards([spec], {}, tmp_path)
    assert _device_cards(text) == [
        "XD_X1 a b cap_cmomi PARAMS: W=1 L=2 MMIN=1 MMAX=2 EXTRA=5"
    ]


# --------------------------------------------------------------------------
# The debt the split retires stays retired
# --------------------------------------------------------------------------


def test_split_modules_carry_no_complexity_or_type_baseline_debt():
    complexity = json.loads(
        (REPO_ROOT / "complexity-baseline.json").read_text(encoding="utf-8")
    )
    assert not [
        entry for entry in complexity["violations"] if entry["file"] in SPLIT_MODULES
    ]
    types = json.loads((REPO_ROOT / "type-baseline.json").read_text(encoding="utf-8"))
    assert not [
        entry for entry in types["diagnostics"] if entry["file"] in SPLIT_MODULES
    ]
    assert not [
        entry
        for entry in types["diagnostics"]
        if "create_model_binding_delegate" in entry["message"]
    ]


def test_every_function_in_the_split_modules_meets_the_complexity_target():
    script = REPO_ROOT / "scripts" / "check_complexity_baseline.py"
    spec = importlib.util.spec_from_file_location("check_complexity_baseline", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    assert module.run_ruff_c901(paths=list(SPLIT_MODULES)) == []
