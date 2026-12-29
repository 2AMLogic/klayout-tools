"""Bend (serpentine) measurement for recognised resistor bodies (issue #9428).

KLayout's ``DeviceExtractorResistor`` values every body as a straight bar:
``L`` is half the non-port edge length (``area / W`` for a constant-width
body) and ``R = L / W * sheet_rho``. A folded (serpentine) body therefore
reads as one long bar, although the PDK model that gave the class its
coefficients counts every bend separately -- so a body drawn in a PCell's
folded convention cannot match its own schematic card.

For a :class:`~klayout_tools.decks.ResistorDevice` carrying a bend model
(``bend_kappa``), :func:`apply_resistor_bend_models` measures each folded
body the way IHP-Open-PDK's own LVS runset does
(``libs.tech/klayout/tech/lvs/rule_decks/custom_extractor.lvs``,
``GeneralNTerminalExtractor#calc_res_params``, v0.3.0):

* ``w`` -- the port-adjacent edges (those shared with the terminal shapes);
* ``l`` -- the shortest body edge touching a port edge that is not itself
  one, plus ``w`` once the body has bends;
* ``b`` -- corner points of the body not touching a terminal, divided by 4;
* ``ps`` -- the smallest notch of the body (projection metrics, searched
  within ten run lengths).

and reports the model-effective length of the PDK's closed form:::

    leff = (b + 1) * l + (2 / kappa * weff + ps) * b
    weff = W + bend_width_offset_um

``bend_width_offset_um`` follows the ngspice compact model
(``resistors_mod.lib``) at the PDK revision each deck is pinned to, because
the vendor changed that model between revisions (issue #11970):

* **sg13g2** (release v0.3.0): the offset is the class's ``width_offset_um``.
  The compact model, the ``value=`` attribute of the ``sg13g2_pr/*.sym``
  device symbols and the PyCell's ``CbResCalc`` all agree.
* **sg13cmos5l** (IHP-Open-PDK ``d2cc0355``): ``0``, the drawn ``W``. The
  compact model's ``weff`` is ``w + dw_*_par`` (0 at the typical corner) and
  it applies the width offset separately, as ``r3_cmc``'s ``xw``. The symbols
  and ``CbResCalc`` disagree: they keep the offset in the bend term. Its
  ``.subckt rsil`` has no bend term at all (``leff = l``); a folded ``rsil``
  is still valued here, since an extracted card carries no bend count and
  ``L`` is then the only way the bends reach simulation.

The LVS runset computes no ``leff`` at either revision.

``L`` becomes ``leff`` and ``R`` is re-derived from it, so the class's own
sheet-rho / end-term / width-offset coefficients (applied by
:mod:`klayout_tools.extract_device_corrections`) finish the model value,
with ``width_offset_um`` in the body-width denominator on both decks. For
``b = 0`` the formula is the identity, which is why a straight body is never
touched.

The three measurements ride the ``kdb.Device`` as secondary (non-primary)
parameters, so neither ``NetlistComparer`` nor ``NetlistSpiceWriter`` sees
them unless ``klt lvs`` promotes them for a reference card that states them
(:mod:`klayout_tools.lvs_resistor_bends`). A folded body of a class carrying
*no* bend model is reported as an approximation instead: its ``L`` stays the
straight-bar ``area / W``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck, ResistorDevice

#: KLayout device-class parameter names for the measurements, as carried on
#: a folded device of a bend-model class. Secondary by design: see the module
#: docstring.
BENDS_PARAM = "BENDS"
BEND_SPACE_PARAM = "BEND_SPACE"
RUN_LENGTH_PARAM = "RUN_L"

#: The runset searches for the smallest notch within ten run lengths
#: (``get_notch_min(poly_sp_polygon, 10 * length)``).
_NOTCH_SEARCH_RUNS = 10


@dataclass(frozen=True)
class ResistorBendMeasurement:
    """One folded body's vendor-runset measurements.

    ``center`` is the merged body's bounding-box centre in database units --
    the displacement KLayout's resistor extractor stamps on the ``kdb.Device``
    it creates for that body (``Device.trans``), which is how a device is
    paired with its measurement after the netlist exists.
    """

    center: tuple[int, int]
    run_length_um: float
    bends: int
    space_um: float


def _measure_folded_body(
    polygon: kdb.Polygon,
    conductors: kdb.Region,
    dbu: float,
) -> ResistorBendMeasurement | None:
    """Measure one merged resistor body the way the vendor runset does.

    ``conductors`` is the class's terminal region without any body, merged
    once per class by :func:`_measure_bodies`. ``None`` when the body is not
    a recognised two-terminal device shape (not exactly two terminal shapes
    touch it -- KLayout's extractor skips it too) or no body edge runs on
    from a port edge, so there is nothing to value the bends against.
    """
    import klayout.db as kdb

    region = kdb.Region(polygon)
    # The touching terminal shapes, copied into a fresh Region: the extraction
    # pipeline's derived regions can report an empty bounding box, which makes
    # a `not_interacting` against them match nothing (KLayout 0.30.12).
    contacts = kdb.Region()
    for contact in conductors.interacting(region).each():
        contacts.insert(contact)
    if contacts.count() != 2:
        return None
    port_edges = region.edges() & contacts.edges()
    run_edges = region.edges().interacting(port_edges) - port_edges
    run_lengths = [edge.length() for edge in run_edges.each()]
    if not run_lengths:
        return None
    width_um = 0.5 * port_edges.length() * dbu
    run_length_um = min(run_lengths) * dbu
    bends = region.corners().not_interacting(contacts).count() // 4
    space_um = 0.0
    if bends > 0:
        # ``metrics`` is not the second positional parameter of
        # ``Region#notch_check`` (that is ``whole_edges``), so it is passed by
        # keyword: positionally, ``kdb.Metrics.Projection`` would bind
        # ``whole_edges=True`` and leave the metric at its Euclidian default.
        notches = region.notch_check(
            _NOTCH_SEARCH_RUNS * min(run_lengths), metrics=kdb.Metrics.Projection
        )
        distances = [pair.distance() for pair in notches.each()]
        if distances:
            space_um = min(distances) * dbu
        run_length_um += width_um
    center = polygon.bbox().center()
    return ResistorBendMeasurement(
        center=(center.x, center.y),
        run_length_um=run_length_um,
        bends=bends,
        space_um=space_um,
    )


def _measure_bodies(
    body: kdb.Region, terminal: kdb.Region, dbu: float
) -> dict[tuple[int, int], ResistorBendMeasurement]:
    """Every folded (more-than-four-corner) merged body of one class, keyed
    by its bounding-box centre. A plain bar is skipped without any region
    operation beyond the merge, which keeps a straight-body array's
    extraction cost unchanged; the terminal region is merged once per class.
    """
    import klayout.db as kdb

    measurements: dict[tuple[int, int], ResistorBendMeasurement] = {}
    folded = [polygon for polygon in body.merged().each() if polygon.num_points() > 4]
    if not folded:
        return measurements
    conductors = kdb.Region()
    for conductor in (terminal - body).merged().each():
        conductors.insert(conductor)
    for polygon in folded:
        measurement = _measure_folded_body(polygon, conductors, dbu)
        if measurement is not None:
            measurements[measurement.center] = measurement
    return measurements


def _bend_parameters(device_class: Any) -> None:
    """Declare the three measurement parameters on ``device_class`` once."""
    import klayout.db as kdb

    for name, description in (
        (BENDS_PARAM, "Bends (issue #9428)"),
        (BEND_SPACE_PARAM, "Bend spacing (um, issue #9428)"),
        (RUN_LENGTH_PARAM, "Per-run length (um, issue #9428)"),
    ):
        if not device_class.has_parameter(name):
            device_class.add_parameter(
                kdb.DeviceParameterDefinition(name, description, 0.0, False)
            )


def model_effective_length_um(
    resistor: ResistorDevice, measurement: ResistorBendMeasurement, w_um: float
) -> float:
    """``(b + 1) * l + (2 / kappa * weff + ps) * b`` for one folded body."""
    assert resistor.bend_kappa is not None
    weff_um = w_um + resistor.bend_width_offset_um
    return (measurement.bends + 1) * measurement.run_length_um + (
        2.0 / resistor.bend_kappa * weff_um + measurement.space_um
    ) * measurement.bends


def _device_center(device: kdb.Device, dbu: float) -> tuple[int, int]:
    """The database-unit bounding-box centre KLayout's resistor extractor
    stamped on ``device`` as its ``trans`` displacement."""
    displacement = device.trans.disp
    return (round(displacement.x / dbu), round(displacement.y / dbu))


def _value_folded_device(
    spec: ResistorDevice,
    measurement: ResistorBendMeasurement,
    device: kdb.Device,
    # The netlist's own mutable class object: `Device.device_class()` is a
    # const reference, which cannot take a new parameter.
    device_class: kdb.DeviceClass,
) -> None:
    """Value one folded device through its class's bend model.

    A class carrying no bend model is left at the straight-bar ``L`` and
    gets only ``BENDS`` -- the mark :func:`resistor_bend_approximations`
    reports -- since there is no model to value it through."""
    _bend_parameters(device_class)
    device.set_parameter(BENDS_PARAM, float(measurement.bends))
    if spec.bend_kappa is None:
        return
    if not device_class.has_parameter("W"):
        return
    w_um = device.parameter("W")
    if not w_um:
        return
    effective_um = model_effective_length_um(spec, measurement, w_um)
    device.set_parameter("L", effective_um)
    device.set_parameter("R", effective_um / w_um * spec.sheet_rho_ohm_sq)
    device.set_parameter(BEND_SPACE_PARAM, measurement.space_um)
    device.set_parameter(RUN_LENGTH_PARAM, measurement.run_length_um)


def apply_resistor_bend_models(
    netlist: kdb.Netlist,
    deck: ExtractionDeck,
    resistors: list[tuple[ResistorDevice, kdb.Region, kdb.Region, Any]],
    dbu: float,
) -> None:
    """Value every folded resistor body the deck recognised (issue #9428).

    ``resistors`` is ``_resolve_resistors``' result -- each recognised class
    with its body and terminal regions -- read here, where the geometry is
    still in hand. A class carrying ``bend_kappa`` gets each of its folded
    devices re-valued through the bend model (``L`` the model-effective
    length, ``R`` re-derived from it, ``BENDS``/``BEND_SPACE``/``RUN_L``
    attached); this runs *before* ``_apply_device_parameter_corrections`` so
    the class's end-term and width-offset corrections finish ``R`` exactly as
    for a straight body, and before any series combine, whose summed ``R``
    then stays linear in the summed model-effective length. A folded device
    of any other class is only marked with ``BENDS``, for
    :func:`resistor_bend_approximations`. A split-terminal entry (its own
    extractor) is not measured. Straight bodies yield nothing: a layout
    without a folded resistor is byte-identical.
    """
    folded: dict[
        str, tuple[ResistorDevice, dict[tuple[int, int], ResistorBendMeasurement]]
    ] = {}
    for spec, body, terminal, split in resistors:
        if split is None and not body.is_empty():
            measurements = _measure_bodies(body, terminal, dbu)
            if measurements:
                folded[spec.name.lower()] = (spec, measurements)
    if not folded:
        return
    for circuit in netlist.each_circuit():
        for device in circuit.each_device():
            class_name = device.device_class().name
            entry = folded.get(class_name.lower())
            if entry is None:
                continue
            spec, measurements = entry
            measurement = measurements.get(_device_center(device, dbu))
            if measurement is not None:
                _value_folded_device(
                    spec,
                    measurement,
                    device,
                    netlist.device_class_by_name(class_name),
                )


def resistor_bend_approximations(
    circuit: kdb.Circuit | None, deck: ExtractionDeck
) -> list[dict[str, Any]]:
    """The disclosure for folded bodies of classes carrying no bend model.

    One ``{"device", "class", "bends"}`` record per device of the extracted
    ``circuit`` whose body has bends but whose deck class declares no
    ``bend_kappa``: its ``L`` is the straight-bar ``area / W``, not a model
    value (issue #9428). Sorted by device name; ``[]`` when ``circuit`` is
    ``None`` or nothing is folded.
    """
    bend_model_classes = {
        resistor.name.lower() for resistor in deck.resistors if resistor.bend_kappa
    }
    approximations: list[dict[str, Any]] = []
    for device in circuit.each_device() if circuit is not None else ():
        device_class = device.device_class()
        if (
            device_class.name.lower() in bend_model_classes
            or not device_class.has_parameter(BENDS_PARAM)
            or device.parameter(BENDS_PARAM) <= 0
        ):
            continue
        approximations.append(
            {
                "device": device.expanded_name(),
                "class": device_class.name,
                "bends": int(device.parameter(BENDS_PARAM)),
            }
        )
    approximations.sort(key=lambda entry: entry["device"])
    return approximations
