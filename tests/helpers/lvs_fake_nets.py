"""Stand-ins for ``klayout.db`` nets and devices, for the ``klt lvs`` tests that
call ``lvs._build_mismatches`` with a fake logger (no real ``NetlistComparer``).

``FakeNamed`` is the bare ``.expanded_name()`` object (a ``kdb.Net`` /
``Device`` / ``Circuit`` as the classifier reads it). ``FakeConnectedNet``
adds the two ``kdb.Net`` iterators ``lvs._adjacent_nets`` walks to build the
merge/split locality graph (issue #1533), and carries what
``extract_base.net_attachment_id`` reads off a net -- each terminal's device
``expanded_name()`` and ``terminal_def().name`` (issue #9342) -- so the
classifier's rows get a real attachment-list id rather than ``None``. Wire
nets together with ``wire_together``.

Lifted into ``helpers/`` out of ``test_lvs.py``, which the file-size ratchet
caps at its comparison size.
"""

from __future__ import annotations


class FakeNamed:
    """Stands in for a `klayout.db.Net`/`Device` object: `.expanded_name()`."""

    def __init__(self, name: str) -> None:
        self._name = name

    def expanded_name(self) -> str:
        return self._name


class FakeTerminalDefinition:
    def __init__(self, terminal_id: int) -> None:
        self._id = terminal_id
        # `kdb.DeviceTerminalDefinition.name`: `extract_base.net_attachment_id`
        # lower-cases it into each `<device>.<terminal>` entry.
        self.name = f"T{terminal_id}"

    def id(self) -> int:
        return self._id


class FakeConnectedDeviceClass:
    def __init__(self, arity: int) -> None:
        self._terminals = [FakeTerminalDefinition(i) for i in range(arity)]

    def terminal_definitions(self) -> list[FakeTerminalDefinition]:
        return self._terminals


class FakeConnectedDevice:
    """Stands in for a `klayout.db.Device` as `lvs._adjacent_nets` reads it:
    `device_class().terminal_definitions()` + `net_for_terminal()`, and as
    `extract_base.net_attachment_id` reads it: `expanded_name()`."""

    def __init__(self, nets: list, name: str) -> None:
        self._nets = list(nets)
        self._name = name
        self._device_class = FakeConnectedDeviceClass(len(self._nets))

    def expanded_name(self) -> str:
        return self._name

    def device_class(self) -> FakeConnectedDeviceClass:
        return self._device_class

    def net_for_terminal(self, terminal_id: int):
        return self._nets[terminal_id]


class FakeTerminalRef:
    """Stands in for a `klayout.db.NetTerminalRef`: the device plus the one
    terminal of it this net is wired to (`terminal_def()`)."""

    def __init__(self, device: FakeConnectedDevice, terminal_id: int) -> None:
        self._device = device
        self._terminal_id = terminal_id

    def device(self) -> FakeConnectedDevice:
        return self._device

    def terminal_def(self) -> FakeTerminalDefinition:
        return self._device.device_class().terminal_definitions()[self._terminal_id]


class FakeConnectedNet(FakeNamed):
    """Extends `FakeNamed` with the two `kdb.Net` iterators
    `lvs._adjacent_nets` walks to build the merge/split locality graph
    (issue #1533). Wire nets together with `wire_together`."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.terminals: list[FakeTerminalRef] = []

    def each_terminal(self) -> list[FakeTerminalRef]:
        return list(self.terminals)

    def each_subcircuit_pin(self) -> list:
        return []


def wire_together(*nets: FakeConnectedNet) -> None:
    """Attach one shared device to every net, making them mutually adjacent;
    net `i` sits on the device's terminal `i`, as a real `NetTerminalRef` has."""
    name = "D_" + "_".join(net.expanded_name() for net in nets)
    device = FakeConnectedDevice(list(nets), name)
    for terminal_id, net in enumerate(nets):
        net.terminals.append(FakeTerminalRef(device, terminal_id))
