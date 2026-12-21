"""The device a recognised spiral winding becomes (issues #6726, #10071):
its ``kdb.DeviceClass`` and the ``GenericDeviceExtractor`` that instantiates
it. Kept out of ``extract_inductors.py`` (file-size ratchet); the recognition
rule is :class:`~klayout_tools.decks.InductorDevice`'s.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import InductorDevice


def inductor_device_class(name: str, centre_tap: bool = False) -> kdb.DeviceClass:
    """The ``kdb.DeviceClass`` one :class:`~klayout_tools.decks.InductorDevice`
    named ``name`` registers: the winding's signal terminals -- ``A``/``B``,
    plus ``C`` (the centre tap) for a ``centre_tap`` entry -- then ``SUB``
    (the substrate or well beneath it), and no parameters. ``A`` and ``B``
    are declared equivalent (an inductor is symmetric); ``C`` is a terminal
    of its own.

    Shared by the extractor's ``setup()`` and by the reference-netlist reader
    (:mod:`klayout_tools.netlist_inductor_recovery`), so both sides of a
    compare register a structurally identical class for the same name.
    """
    import klayout.db as kdb

    device_class = kdb.DeviceClass()
    device_class.name = name
    terminal_a = kdb.DeviceTerminalDefinition("A", "Terminal A")
    device_class.add_terminal(terminal_a)
    terminal_b = kdb.DeviceTerminalDefinition("B", "Terminal B")
    device_class.add_terminal(terminal_b)
    if centre_tap:
        device_class.add_terminal(kdb.DeviceTerminalDefinition("C", "Centre tap"))
    device_class.add_terminal(
        kdb.DeviceTerminalDefinition("SUB", "Substrate or well beneath the winding")
    )
    device_class.equivalent_terminal_id(terminal_a.id(), terminal_b.id())
    return device_class


def port_layers(entry: InductorDevice) -> tuple[str, ...]:
    """The extractor's port layer names, in :attr:`InductorDevice.terminals`
    order (``SUB``, last, is fed by the substrate layers instead)."""
    return tuple(f"port_{label.lower()}" for label in entry.port_labels)


def build_inductor_extractor(
    entry: InductorDevice, sub_layer_count: int
) -> kdb.GenericDeviceExtractor:
    """A fresh ``kdb.GenericDeviceExtractor`` that turns each recognised
    marker (with its labelled port polygons and the substrate/well
    placeholder under it) into one device named ``entry.name``.

    Layers, in definition order: ``marker``, the :func:`port_layers`, then
    ``sub_layer_count`` substrate/well layers in priority order -- the ``SUB``
    terminal lands on the first one the marker has shape on, so an inductor
    straddling substrate and well resolves to the substrate deterministically.
    The caller has already validated the marker (exactly one pin per port),
    so the guards here only protect against a layer geometry the recognition
    did not hand over.
    """
    import klayout.db as kdb

    name = entry.name
    ports = port_layers(entry)

    class _InductorExtractor(kdb.GenericDeviceExtractor):
        def setup(self) -> None:
            self.name = name
            self.define_layer("marker", f"{name} recognition marker")
            for layer, label in zip(ports, entry.port_labels, strict=True):
                self.define_layer(layer, f"{name} terminal {label} pin")
            for index in range(sub_layer_count):
                self.define_layer(f"sub{index}", f"{name} substrate/well {index}")
            device_class = inductor_device_class(name, entry.centre_tap)
            self._terminals = [d.id() for d in device_class.terminal_definitions()]
            self.register_device_class(device_class)

        def get_connectivity(
            self, layout: kdb.Layout, layers: list[int]
        ) -> kdb.Connectivity:
            conn = kdb.Connectivity()
            marker = layers[0]
            conn.connect(marker, marker)
            for layer in layers[1:]:
                conn.connect(layer, marker)
            return conn

        def extract_devices(self, layer_geometry: list[kdb.Region]) -> None:
            marker = layer_geometry[0]
            pins = layer_geometry[1 : 1 + len(ports)]
            subs = layer_geometry[1 + len(ports) :]
            component = marker.merged()
            if component.count() != 1 or any(pin.is_empty() for pin in pins):
                self.error(
                    f"{name}: expected one marker with geometry for every terminal. "
                    "The device is not extracted.",
                    kdb.Polygon(component.bbox()),
                )
                return
            sub = next(
                (
                    (1 + len(ports) + i, region)
                    for i, region in enumerate(subs)
                    if not region.is_empty()
                ),
                None,
            )
            if sub is None:
                self.error(
                    f"{name}: no substrate or well region under its marker. "
                    "The device is not extracted.",
                    kdb.Polygon(component.bbox()),
                )
                return
            device = self.create_device()
            for index, (terminal, pin) in enumerate(
                zip(self._terminals[:-1], pins, strict=True)
            ):
                # Clipping a single physical pin can leave several pieces.
                # All of them connect to the same conductor in the netlist.
                self.define_terminal(device, terminal, 1 + index, next(pin.each()))
            polygons = sorted(
                sub[1].each(),
                key=lambda p: (p.bbox().left, p.bbox().bottom, p.bbox().right),
            )
            self.define_terminal(device, self._terminals[-1], sub[0], polygons[0])

    return _InductorExtractor()
