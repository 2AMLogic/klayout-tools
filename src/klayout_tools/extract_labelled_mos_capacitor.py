"""Extraction of two-terminal, text-labelled MOS capacitors."""

from __future__ import annotations

from functools import cache
from typing import TYPE_CHECKING

from ._layout import ActiveIndex, region, texts
from .extract_inductors import _labelled

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck, LabelledMosCapacitor


def resolve_labelled_mos_capacitors(
    layout: kdb.Layout,
    cell: kdb.Cell,
    deck: ExtractionDeck,
    active: kdb.Region,
    poly: kdb.Region,
    nwell: kdb.Region,
    dummy: kdb.Region,
) -> tuple[list[tuple[LabelledMosCapacitor, kdb.Region]], kdb.Region, list[str], int]:
    """Reserve labelled gate cores while preserving shared diffusion."""
    import klayout.db as kdb

    @cache
    def drawn(pair: tuple[int, int]) -> kdb.Region:
        return region(layout, cell, pair)

    @cache
    def gates() -> kdb.Region:
        return active & poly

    claimed = kdb.Region()
    devices = []
    warnings = []
    dropped = 0
    for spec in deck.labelled_mos_capacitors:
        labels = _labelled(texts(layout, cell, spec.text_layer), spec.label)
        if labels.is_empty():
            continue
        marked = gates().interacting(labels)
        claimed += marked
        excluded = nwell.holes() - nwell
        for pair in spec.excludes:
            excluded += drawn(pair)
        pplus = drawn(spec.pplus)
        if spec.in_well:
            eligible = marked.inside(nwell & pplus)
        else:
            eligible = marked.not_overlapping(pplus + drawn(spec.nplus_block))
        # A partially excluded gate cannot supply the full model dimensions.
        valid = eligible.not_overlapping(excluded)
        for label in labels.not_interacting(valid).each():
            warnings.append(
                f"{spec.name} label at {label.trans.disp.to_dtype(layout.dbu)} µm: "
                "no eligible gate core "
                "(check active, implant, well, thick oxide and exclusion layers)."
            )
        dropped += valid.inside(dummy).count()
        core = valid - dummy
        if not core.is_empty():
            devices.append((spec, core))
    return devices, claimed, warnings, dropped


def labelled_mos_capacitor_class(spec: LabelledMosCapacitor) -> kdb.DeviceClass:
    """Shared by layout extraction and the SPICE X-card reader."""
    import klayout.db as kdb

    cls = kdb.DeviceClass()
    cls.name = spec.name
    cls.add_terminal(kdb.DeviceTerminalDefinition("G", "Gate"))
    cls.add_terminal(kdb.DeviceTerminalDefinition(spec.body_terminal, "Body tie"))
    cls.add_parameter(kdb.DeviceParameterDefinition("W", "Gate height"))
    cls.add_parameter(kdb.DeviceParameterDefinition("L", "Gate width"))
    return cls


def _extractor(spec: LabelledMosCapacitor) -> kdb.GenericDeviceExtractor:
    import klayout.db as kdb

    class Extractor(kdb.GenericDeviceExtractor):
        def setup(self) -> None:
            self.name = spec.name
            self.define_layer("core", "Labelled gate")
            self.define_layer("body", "Substrate or well")
            self.register_device_class(labelled_mos_capacitor_class(spec))

        def get_connectivity(
            self, layout: kdb.Layout, layers: list[int]
        ) -> kdb.Connectivity:
            conn = kdb.Connectivity()
            conn.connect(layers[0], layers[0])
            return conn

        def extract_devices(self, geometry: list[kdb.Region]) -> None:
            for gate in geometry[0].each():
                device = self.create_device()
                box = gate.bbox()
                device.set_parameter("W", box.height() * self.dbu())
                device.set_parameter("L", box.width() * self.dbu())
                self.define_terminal(device, "G", "core", gate)
                self.define_terminal(device, spec.body_terminal, "body", gate)

    return Extractor()


def _cores_with_local_tie(
    cores: kdb.Region,
    pads: kdb.Region,
    reach: int,
    well: kdb.Region | None,
) -> kdb.Region:
    """A nearby pad must belong to the same body, even across narrow well gaps."""
    import klayout.db as kdb

    if well is None:
        return cores.interacting(pads.sized(reach))
    gate_index, pad_index = ActiveIndex(cores), ActiveIndex(pads)
    valid = kdb.Region()
    for polygon in well.merged().interacting(cores).each():
        island = kdb.Region(polygon)
        valid += gate_index.intersect(island).interacting(
            pad_index.intersect(island).sized(reach)
        )
    return valid


def extract_labelled_mos_capacitors(
    l2n: kdb.LayoutToNetlist,
    devices: list[tuple[LabelledMosCapacitor, kdb.Region]],
    poly: kdb.Region,
    nwell: kdb.Region,
    substrate: kdb.Region,
    tap: kdb.Region,
    contact: kdb.Region,
    metal1: kdb.Region,
    layout: kdb.Layout,
    cell: kdb.Cell,
    warnings: list[str],
) -> None:
    """Require a local contacted tie, then attach to the deck's actual body net."""
    for spec, cores in devices:
        ties = (
            (tap & nwell) - region(layout, cell, spec.nplus_block)
            if spec.in_well
            else tap - nwell
        )
        contacted = ties.interacting(contact & metal1)
        valid = _cores_with_local_tie(
            cores,
            metal1 & contacted,
            round(spec.tie_reach_um / layout.dbu),
            nwell if spec.in_well else None,
        )
        for missing in (cores - valid).each():
            warnings.append(
                f"{spec.name} at {missing.bbox().to_dtype(layout.dbu)} µm: "
                f"missing contacted {spec.body_terminal} tie."
            )
        if not valid.is_empty():
            l2n.register(valid, f"{spec.name}_gate")
            l2n.extract_devices(
                _extractor(spec),
                {"core": valid, "body": nwell if spec.in_well else substrate},
            )
            l2n.connect(valid, poly)
