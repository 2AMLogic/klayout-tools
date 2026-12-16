"""Records and builder for the emitted parasitic network."""

from __future__ import annotations

from dataclasses import dataclass, field

#: Cross-net short-candidate threshold (ohms). An injected parasitic
#: resistor whose two endpoints resolve to *different* original nets at or
#: below this value is reported as a short candidate. The comparison is
#: **inclusive** (``<=``): a resistor measuring exactly the threshold is a
#: candidate. 1 ohm sits far above the extractor's own minimum series
#: resistance (``1e-3`` ohm, the clamp every *within-net* segment receives)
#: and far below any intentionally emitted cross-net resistance -- the
#: substrate DC tie's ``1e12`` ohm shunt, which is excluded from the check
#: entirely as an intentional tie. Within-net resistors are never short
#: candidates regardless of value, and functional (drawn) devices are not
#: part of the checked network at all.
DEFAULT_SHORT_THRESHOLD_OHM = 1.0

#: Absolute ground-capacitance reconciliation tolerance (fF). The emitted
#: capacitor values ride through a Farad round-trip and a per-node split, so
#: the sum can differ from the declared total by floating-point noise; the
#: report itself rounds capacitance to 6 decimal places, so anything below
#: ``1e-6`` fF is below the report's own resolution.
CAP_TOLERANCE_ABS_FF = 1e-6

#: Relative ground-capacitance reconciliation tolerance. ``pass`` requires
#: ``|computed - declared| <= max(CAP_TOLERANCE_ABS_FF, CAP_TOLERANCE_REL *
#: |declared|)`` -- the relative term keeps large-picofarad nets from
#: tripping on round-trip noise that scales with the value.
CAP_TOLERANCE_REL = 1e-9

#: Maximum entries in any ``details`` list. Counts stay complete even when
#: the list truncates (``details_truncated: true``) -- bounded output, full
#: accounting.
MAX_DETAIL_ITEMS = 20

#: Owner sentinel for nodes shared by every net: the substrate/global
#: ground (and SPICE's node ``0``). ``None`` rather than a string so the
#: owner slot keeps the ``int`` net-id type for every real net.
GROUND_OWNER = None


@dataclass(frozen=True)
class IntegrityNode:
    """One node of the emitted parasitic network.

    ``uid`` is the record-unique identity every element endpoint
    references; ``name`` is the netlist spelling detail lists display;
    ``owner_net_id`` is the original net (``Net.cluster_id``) this node
    belongs to, or :data:`GROUND_OWNER` for the shared ground.
    """

    uid: int
    name: str
    owner_net_id: int | None


@dataclass(frozen=True)
class IntegrityResistor:
    """One injected parasitic resistor (series or shunt).

    ``owner_net_id`` is the original net whose model emitted this resistor;
    ``intentional_dc_tie`` marks the substrate DC-reference shunts
    (``R<net>_dctie <net> 0 1e12``, issue #1263), which are excluded from
    every resistor check -- they are intentional cross-net (net-to-ground)
    elements, not bookkeeping defects.
    """

    name: str
    node_a: int
    node_b: int
    resistance_ohm: float
    owner_net_id: int | None
    intentional_dc_tie: bool = False


@dataclass(frozen=True)
class IntegrityInductor:
    """One injected series inductor (the ``--mom-rlc-net`` splice).

    Inductors conduct at DC, so they join the connectivity graph exactly
    like resistors; only the ``--mom-rlc-net`` splice emits any.
    """

    name: str
    node_a: int
    node_b: int
    owner_net_id: int | None


@dataclass(frozen=True)
class IntegrityCapacitor:
    """One injected capacitor.

    ``kind`` is ``"ground"`` (net-to-ground; the only capacitors the
    declared-total reconciliation sums -- each counted exactly once) or
    ``"coupling"`` (net-to-net; kept separate from the ground
    reconciliation and never summed into it). ``owner_net_id`` is the
    emitting net for ground caps, :data:`GROUND_OWNER` for coupling caps
    (whose endpoints already carry their own owners).
    """

    name: str
    node_a: int
    node_b: int
    capacitance_ff: float
    kind: str
    owner_net_id: int | None


@dataclass(frozen=True)
class IntegrityNet:
    """The per-net declaration the per-net checks need.

    ``required_terminal_uids`` are the emitted terminal/pin nodes
    (injection's per-terminal leg nodes, in emission order) -- the nodes
    the open check requires to end up in one connected component.
    ``declared_capacitance_ff`` is the net's declared total ground
    capacitance (the ``parasitics.nets[].capacitance_ff`` value). A net
    whose ground-capacitance total was produced by a replacement model
    that does not emit comparable ground capacitors sets
    ``capacitance_checkable=False`` with a ``capacitance_reason`` -- the
    reconciliation then reports ``not_applicable`` instead of comparing
    unequal quantities. (The current MoM substitution stays checkable: it
    rewrites the declared entry *before* injection, so declared and
    emitted still describe the same capacitance.) ``network_dropped``
    (``--parasitic-variant``, issue #3056) marks a net whose series R and
    ground C were both deliberately omitted: its lone node then has no
    emitted element by design, so it is not reported as an orphan.

    Issue #9918 adds the inputs of the ``poly_dominance`` finding: the
    net's lumped series-R terms as ``parasitics.nets[].by_layer[]`` reports
    them (``poly_resistance_ohm``, the poly role's own term, and
    ``metal_resistance_ohm``, summed over the metal levels) and its census of
    the legs it emits -- ``gate_terminal_count`` MOS gate legs, and every
    non-gate leg as ``"<device>.<terminal>"`` in ``non_gate_terminals``, in
    emission order; a terminal left on the hub with no leg is in neither.
    ``poly_dead_end_ohm`` is the part of the poly term that Pass 1 measured as
    a dead-end gate branch (``None``: not measured). All stay at their
    defaults for a record built without them, which makes the finding
    ``not_applicable``.
    """

    net_id: int
    net: str
    rc_model: str
    required_terminal_uids: tuple[int, ...] = ()
    declared_capacitance_ff: float = 0.0
    capacitance_checkable: bool = True
    capacitance_reason: str | None = None
    network_dropped: bool = False
    poly_resistance_ohm: float = 0.0
    metal_resistance_ohm: float = 0.0
    gate_terminal_count: int = 0
    non_gate_terminals: tuple[str, ...] = ()
    poly_dead_end_ohm: float | None = None


@dataclass
class ParasiticNetworkRecord:
    """Everything the checker needs about one extraction's emitted network.

    Built once per ``--parasitics`` run by :func:`klayout_tools.
    extract_parasitics._inject_parasitics` (which knows every node it
    minted and every device it created) and consumed exactly once by
    :func:`~klayout_tools.parasitic_integrity.check_parasitic_network`.
    """

    nodes: list[IntegrityNode] = field(default_factory=list)
    resistors: list[IntegrityResistor] = field(default_factory=list)
    inductors: list[IntegrityInductor] = field(default_factory=list)
    capacitors: list[IntegrityCapacitor] = field(default_factory=list)
    nets: list[IntegrityNet] = field(default_factory=list)
    short_threshold_ohm: float = DEFAULT_SHORT_THRESHOLD_OHM
    cap_tolerance_abs_ff: float = CAP_TOLERANCE_ABS_FF
    cap_tolerance_rel: float = CAP_TOLERANCE_REL
    max_detail_items: int = MAX_DETAIL_ITEMS


class IntegrityRecordBuilder:
    """Accumulates a :class:`ParasiticNetworkRecord` during injection.

    Lives here rather than as inline list-appends in
    :func:`klayout_tools.extract_parasitics._inject_parasitics` so the
    wiring adds no branches to that (complexity-baselined) function: every
    emission site is one straight-line builder call. Uids are assigned
    sequentially in registration order -- deterministic, because the
    injection pass itself is deterministic.
    """

    def __init__(self) -> None:
        self._nodes: list[IntegrityNode] = []
        self._resistors: list[IntegrityResistor] = []
        self._inductors: list[IntegrityInductor] = []
        self._capacitors: list[IntegrityCapacitor] = []
        self._nets: list[IntegrityNet] = []

    def add_node(self, name: str, owner_net_id: int | None) -> int:
        """Register ``name`` (netlist spelling) as owned by
        ``owner_net_id`` and return its uid."""
        uid = len(self._nodes)
        self._nodes.append(IntegrityNode(uid=uid, name=name, owner_net_id=owner_net_id))
        return uid

    def add_resistor(
        self,
        name: str,
        node_a: int,
        node_b: int,
        resistance_ohm: float,
        owner_net_id: int | None,
        *,
        intentional_dc_tie: bool = False,
    ) -> None:
        self._resistors.append(
            IntegrityResistor(
                name=name,
                node_a=node_a,
                node_b=node_b,
                resistance_ohm=resistance_ohm,
                owner_net_id=owner_net_id,
                intentional_dc_tie=intentional_dc_tie,
            )
        )

    def add_inductor(
        self, name: str, node_a: int, node_b: int, owner_net_id: int | None
    ) -> None:
        self._inductors.append(
            IntegrityInductor(
                name=name, node_a=node_a, node_b=node_b, owner_net_id=owner_net_id
            )
        )

    def add_ground_capacitor(
        self,
        name: str,
        node: int,
        ground_uid: int,
        capacitance_ff: float,
        owner_net_id: int | None,
    ) -> None:
        """One net-to-ground capacitor; ``node`` is the net-side endpoint
        and ``ground_uid`` the shared ground node's uid."""
        self._capacitors.append(
            IntegrityCapacitor(
                name=name,
                node_a=node,
                node_b=ground_uid,
                capacitance_ff=capacitance_ff,
                kind="ground",
                owner_net_id=owner_net_id,
            )
        )

    def add_coupling_capacitor(
        self, name: str, node_a: int, node_b: int, capacitance_ff: float
    ) -> None:
        self._capacitors.append(
            IntegrityCapacitor(
                name=name,
                node_a=node_a,
                node_b=node_b,
                capacitance_ff=capacitance_ff,
                kind="coupling",
                owner_net_id=GROUND_OWNER,
            )
        )

    def add_net(
        self,
        net_id: int,
        net: str,
        rc_model: str,
        required_terminal_uids: tuple[int, ...],
        declared_capacitance_ff: float,
        *,
        capacitance_checkable: bool = True,
        capacitance_reason: str | None = None,
        network_dropped: bool = False,
        poly_resistance_ohm: float = 0.0,
        metal_resistance_ohm: float = 0.0,
        gate_terminal_count: int = 0,
        non_gate_terminals: tuple[str, ...] = (),
        poly_dead_end_ohm: float | None = None,
    ) -> None:
        self._nets.append(
            IntegrityNet(
                net_id=net_id,
                net=net,
                rc_model=rc_model,
                required_terminal_uids=tuple(required_terminal_uids),
                declared_capacitance_ff=declared_capacitance_ff,
                capacitance_checkable=capacitance_checkable,
                capacitance_reason=capacitance_reason,
                network_dropped=network_dropped,
                poly_resistance_ohm=poly_resistance_ohm,
                metal_resistance_ohm=metal_resistance_ohm,
                gate_terminal_count=gate_terminal_count,
                non_gate_terminals=tuple(non_gate_terminals),
                poly_dead_end_ohm=poly_dead_end_ohm,
            )
        )

    def build(self, record: ParasiticNetworkRecord) -> ParasiticNetworkRecord:
        """Fill ``record`` (caller-supplied, so the caller controls the
        threshold/tolerance fields) with the accumulated elements."""
        record.nodes.extend(self._nodes)
        record.resistors.extend(self._resistors)
        record.inductors.extend(self._inductors)
        record.capacitors.extend(self._capacitors)
        record.nets.extend(self._nets)
        return record
