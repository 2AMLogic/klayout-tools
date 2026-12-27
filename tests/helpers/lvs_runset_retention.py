"""Shared setup of the ``options.keep_extracted`` tests under
``engine: "klayout-runset"`` (issue #11103).

The fake runset is the shared one (:mod:`helpers.lvs_runset_fixtures`).
``configure_netlists`` adds, on both sides, a ``DeviceClassResistor``
carrying ``L``/``W``/``A``/``P`` beside its ``R`` and a custom ``SPIRAL``
class; the fixture's own NMOS device stays unnamed.
"""

from __future__ import annotations

import klayout.db as kdb

from helpers import lvs_runset_fixtures as fx

RESISTOR = {"R": 10.0, "L": 2.0, "W": 0.5, "A": 1.25, "P": 9.5}
SPIRAL = {"w": 5.0, "s": 2.0, "nturns": 3.0}

RESISTOR_COMMENT = "* klt layout device R1 class RES: R=10.0 L=2.0 W=0.5 A=1.25 P=9.5"
SPIRAL_COMMENT = "* klt layout device L1 class SPIRAL: w=5.0 s=2.0 nturns=3.0"
NMOS_COMMENT = (
    "* klt layout device $1 class NMOS: L=0.2 W=0.4 AS=0.16 AD=0.16 PS=1.6 PD=1.6"
)


def _spiral_class():
    device_class = kdb.DeviceClass()
    device_class.name = "SPIRAL"
    for name, primary in (("w", True), ("s", False), ("nturns", False)):
        device_class.add_parameter(
            kdb.DeviceParameterDefinition(name, name, 0.0, primary)
        )
    device_class.add_terminal(kdb.DeviceTerminalDefinition("A", "Terminal A"))
    device_class.add_terminal(kdb.DeviceTerminalDefinition("B", "Terminal B"))
    return device_class


def add_devices(netlist, *, spiral: bool) -> None:
    """A named resistor and (unless ``spiral`` is off) a named spiral, each
    between two nets of their own in ``TOP``."""
    resistor = kdb.DeviceClassResistor()
    resistor.name = "RES"
    netlist.add(resistor)
    top = netlist.circuit_by_name("TOP")
    ra, rb, la, lb = (top.create_net(name) for name in ("ra", "rb", "la", "lb"))
    r1 = top.create_device(resistor, "R1")
    r1.connect_terminal("A", ra)
    r1.connect_terminal("B", rb)
    for name, value in RESISTOR.items():
        r1.set_parameter(name, value)
    if spiral:
        spiral_class = _spiral_class()
        netlist.add(spiral_class)
        l1 = top.create_device(spiral_class, "L1")
        l1.connect_terminal("A", la)
        l1.connect_terminal("B", lb)
        for name, value in SPIRAL.items():
            l1.set_parameter(name, value)


def install_fake_klayout(monkeypatch, tmp_path):
    """The shared fake runset with the extra devices on both sides."""
    state = fx.install_fake_klayout(monkeypatch, tmp_path)
    state["netlist_options"]["configure_netlists"] = lambda layout, reference: (
        add_devices(layout, spiral=True),
        add_devices(reference, spiral=state["reference_has_spiral"]),
    )
    state["reference_has_spiral"] = True
    return state


def write_request(tmp_path, *, portable_paths=False, **options) -> str:
    """A request *file* in ``tmp_path``, so ``<request-dir>`` is ``tmp_path``."""
    path = tmp_path / "request.json"
    path.write_text(
        fx.request(tmp_path, 1, options=options, portable_paths=portable_paths)
    )
    return str(path)


def retained_path(tmp_path, top="TOP"):
    return tmp_path / ".klt" / "lvs" / f"{top}.spice"
