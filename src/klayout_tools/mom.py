"""Quasi-static capacitance/inductance/resistance extraction via a
Method-of-Moments solver (``klt mom``, issue #718, Phase 0/1 of the MoM epic
#701; PEEC inductance/resistance added by issue #797, Phase 1a).

Pure library: :func:`run_mom` returns plain Python data (a JSON-serialisable
``dict``) and never prints -- serialisation and human-readable formatting
live in ``cli/mom_cmd.py``, matching every other ``klt`` verb (see
``layers.py``'s docstring on the same convention).

Geometry extraction from the GDSII/OASIS layout uses ``klayout.db`` in batch
mode only (headless, CI-safe). The numerically hot parts -- surface
discretisation + potential-coefficient matrix fill for capacitance, and
bar/filament discretisation + PEEC partial-inductance/resistance fill for
inductance -- run in the ``klt_mom_native`` Rust extension (``native/mom/``,
this repo's first Rust component); this module's job is only to turn a GDS
layer + stackup spec into the JSON request that extension expects, and to
turn its JSON response into this command's documented payload. See
``docs/cli/mom.md`` for the full spec-file schema, the native extension's
JSON contract, and build instructions.
"""

from __future__ import annotations

import itertools
import json
from typing import Any

from ._layout import load_layout, select_top_cells
from ._native import load_native_extension
from ._paths import parse_layer_datatype
from .mom_outline import _outline_polygons_um
from .mom_spec import (
    DEFAULT_PORT_REFERENCE_IMPEDANCE_OHM as DEFAULT_PORT_REFERENCE_IMPEDANCE_OHM,
)
from .mom_spec import MomError as MomError
from .mom_spec import _is_dielectric_entry, resolve_mom_spec
from .mom_spec import _resolve_stackup_from_pdk as _resolve_stackup_from_pdk
from .touchstone import TOUCHSTONE_VERSION, format_s2p

#: Mirrors ``native/mom/src/contract.rs``'s ``DEFAULT_PANEL_SIZE_UM`` -- kept
#: in sync manually (no shared source of truth across the Rust/Python
#: boundary for a single scalar constant); a spec omitting ``panel_size_um``
#: gets this value both here (for the reported field) and in the native
#: solver (which defaults the same way if the request omits the field).
DEFAULT_PANEL_SIZE_UM = 0.5

#: Mirrors ``native/mom/src/contract.rs``'s ``DEFAULT_FILAMENT_SIZE_UM`` --
#: same manual-sync convention as ``DEFAULT_PANEL_SIZE_UM`` above. Only
#: consulted when the spec sets ``compute_inductance: true``.
DEFAULT_FILAMENT_SIZE_UM = 1.0

#: Mirrors ``native/mom/src/contract.rs``'s ``DEFAULT_SEGMENT_SIZE_UM`` --
#: same manual-sync convention as the other two defaults above. Only
#: consulted when the spec sets a non-empty ``frequencies_hz`` (issue #893).
DEFAULT_SEGMENT_SIZE_UM = 5.0

#: `1` -- capacitance-only (issue #718/#719).
#: `2` -- adds the PEEC inductance/resistance fields (issue #797), each
#:        present only when the spec sets ``compute_inductance: true`` --
#:        see ``native/mom/src/contract.rs``'s own schema-version note.
#:        Issue #893's full-wave sweep fields (present only when the spec
#:        sets a non-empty ``frequencies_hz``) are added without a further
#:        bump -- purely additive, per ``docs/json-contract.md``'s envelope
#:        policy (see ``native/mom/src/contract.rs``'s
#:        ``RESPONSE_SCHEMA_VERSION`` doc for the full note). Issue #894's
#:        ``ports``/``s_parameters`` fields (present only when the spec sets
#:        exactly two ``ports``) are added under the same "no bump" policy.
SCHEMA_VERSION = 2


def _load_native() -> Any:
    return load_native_extension(
        "klt_mom_native",
        MomError,
        "native/mom/",
        "pip install ./native/mom",
        docs_link="docs/cli/mom.md#building-the-native-extension",
    )


def _stackup_boxes(
    layout: Any, top_cell: Any, spec: dict[str, Any], spec_path: str
) -> tuple[
    list[str],
    dict[str, list[dict[str, float]]],
    dict[str, list[dict[str, Any]]],
    dict[str, float | None],
]:
    """Read every stackup entry's GDS shapes into per-conductor boxes (um).

    Multiple stackup entries may name the same ``conductor`` -- their boxes
    are merged into one electrical node (this is how a multi-layer
    conductor, e.g. a coax outer shield's four wall segments, is expressed;
    see ``docs/cli/mom.md``'s "Spec file" section). Returns conductor names
    in first-seen order (stable, so the response's row/column order is
    deterministic), the box lists keyed by name, the exact polygon outlines
    of each conductor's non-box shapes keyed by name (issue #9434: the bbox
    above stays the capacitance geometry, while the PEEC/full-wave path
    reads a polygon with 45-degree segments from this outline as drawn), and
    each conductor's ``conductivity_S_per_m`` (``None`` if no stackup entry
    set it -- only required when the spec's ``compute_inductance`` is set,
    checked by the native solver).
    """
    dbu = layout.dbu
    order: list[str] = []
    boxes: dict[str, list[dict[str, float]]] = {}
    polygons: dict[str, list[dict[str, Any]]] = {}
    conductivity: dict[str, float | None] = {}

    # Dielectric layers (#10058) name no conductor; resolve_mom_spec handled them.
    for entry in itertools.filterfalse(_is_dielectric_entry, spec["stackup"]):
        for key in ("layer", "conductor", "z0_um", "z1_um"):
            if key not in entry:
                raise MomError(
                    f"spec '{spec_path}': stackup entry missing {key!r}: {entry!r}"
                )
        layer_datatype = parse_layer_datatype(
            str(entry["layer"]), spec_path, "stackup entry 'layer'", MomError
        )
        name = str(entry["conductor"])
        if name not in boxes:
            boxes[name] = []
            polygons[name] = []
            order.append(name)
            conductivity[name] = None

        if "conductivity_S_per_m" in entry:
            value = float(entry["conductivity_S_per_m"])
            existing = conductivity[name]
            if existing is not None and existing != value:
                raise MomError(
                    f"spec '{spec_path}': conductor {name!r} has conflicting "
                    f"conductivity_S_per_m values ({existing!r} vs {value!r}) across "
                    "its stackup entries -- a conductor's conductivity must agree "
                    "everywhere it is named"
                )
            conductivity[name] = value

        layer_index = layout.find_layer(*layer_datatype)
        if layer_index is None:
            # Layer declared in the spec but absent from this particular
            # layout -- not an error by itself (a shared stackup spec may
            # list layers that a given fixture doesn't use); the "every
            # conductor got at least one shape" check below is what catches
            # a genuine mismatch.
            continue

        it = top_cell.begin_shapes_rec(layer_index)
        while not it.at_end():
            shape = it.shape()
            box = shape.bbox().transformed(it.trans())
            boxes[name].append(
                {
                    "x0_um": box.left * dbu,
                    "y0_um": box.bottom * dbu,
                    "x1_um": box.right * dbu,
                    "y1_um": box.top * dbu,
                    "z0_um": float(entry["z0_um"]),
                    "z1_um": float(entry["z1_um"]),
                }
            )
            polygons[name].extend(
                _outline_polygons_um(
                    shape,
                    it.trans(),
                    dbu,
                    float(entry["z0_um"]),
                    float(entry["z1_um"]),
                )
            )
            it.next()

    empty = [name for name in order if not boxes[name]]
    if empty:
        raise MomError(
            f"spec '{spec_path}': conductor(s) {empty!r} matched no shapes -- "
            "check the stackup's layer/datatype numbers against the layout"
        )
    return order, boxes, polygons, conductivity


def solve_capacitance_matrix(
    conductors: list[dict[str, Any]],
    background_permittivity: float,
    *,
    panel_size_um: float = DEFAULT_PANEL_SIZE_UM,
) -> dict[str, Any]:
    """Solve the Maxwell capacitance matrix for box geometry already in
    memory -- the programmatic sibling of :func:`run_mom` (issue #798).

    ``run_mom`` is file-oriented: it reads a GDS layout plus a stackup spec
    from disk and returns this command's own documented envelope
    (``schema_version``/``file``/``spec``/...). A caller that already has
    conductor geometry as plain Python data (e.g. `klt extract`'s
    ``--mom-net`` cross-check, which derives idealised box geometry from an
    extracted net's own per-layer regions rather than re-reading a GDS file)
    does not want that round trip -- it wants the native solver's answer
    directly.

    ``conductors`` -- ``[{"name": str, "boxes": [{"x0_um", "y0_um",
    "x1_um", "y1_um", "z0_um", "z1_um"}, ...]}, ...]``, exactly
    ``solve_mom_json``'s own ``conductors`` request field (see
    ``native/mom/src/contract.rs``'s ``MomRequest``) -- the same shape
    :func:`run_mom` builds internally from a stackup spec's matched GDS
    shapes.

    Returns the native solver's response dict verbatim: ``{"conductors",
    "capacitance_matrix_ff", "panel_count", "warnings"}`` -- deliberately
    *not* wrapped in :func:`run_mom`'s ``schema_version``/``file``/``spec``
    envelope, since those fields describe a file-based invocation this
    function never makes; a programmatic caller builds its own envelope
    around this result.

    Raises :class:`MomError` for a missing/unbuilt extension or a
    solver-level failure (a singular potential-coefficient matrix, or the
    panel-count guard), matching :func:`run_mom`.
    """
    native = _load_native()
    request = {
        "background_permittivity": float(background_permittivity),
        "panel_size_um": float(panel_size_um),
        "conductors": conductors,
    }
    try:
        response_json = native.solve_mom_json(json.dumps(request))
    except ValueError as exc:
        raise MomError(str(exc)) from exc
    return json.loads(response_json)


def run_mom(
    file: str,
    spec_path: str,
    *,
    top: str | None = None,
) -> dict[str, Any]:
    """Run ``klt mom``'s quasi-static capacitance (and, optionally, PEEC
    inductance/resistance) extraction end to end.

    ``file`` is a GDSII/OASIS layout; ``spec_path`` is a JSON file with:

    - ``stackup`` (required unless ``stackup_from_pdk`` is set, non-empty
      array): entries of ``{"layer": "<layer>/<datatype>", "conductor":
      "<name>", "z0_um": <float>, "z1_um": <float>, "conductivity_S_per_m":
      <float>}`` (the last is optional -- required only when
      ``compute_inductance`` is set), mapping each GDS layer's shapes to an
      electrical conductor's z-extent. Several entries may share a
      ``conductor`` name to merge shapes on different GDS layers into one
      electrical node. **Wins over ``stackup_from_pdk`` when both are
      present** -- nothing already shipped changes. An entry naming no
      ``conductor`` is instead a dielectric layer of the substrate stack
      (issue #10058): ``{"z0_um", "z1_um", "permittivity",
      "conductivity_S_per_m" | "resistivity_ohm_cm", "ground_plane"}`` --
      see docs/cli/mom.md's "Dielectric and substrate layers". The layers
      reach the native request as ``dielectric_stack`` and drive the layered
      capacitance solve.
      A lossy stack requires positive frequencies. Set ``shunt_only: true``
      to use the panel mesh without invoking the full-wave bar solve.

    - ``stackup_from_pdk`` (optional object, consulted only when ``stackup``
      is absent/empty): ``{"pdk": "<variant>", "layers": ["<conductor
      name>", ...], "corner": "<optional, default 'nom'>"}`` -- resolves the
      named conductors from an installed PDK via
      :func:`klayout_tools.pdk_stackup.stackup` and expands them into the
      same ``stackup[]`` entry shape (issue #1617). PDK resolution uses
      :func:`klayout_tools.pdk.find_pdk`'s own environment/store search
      (``$PDK_ROOT``, etc.); there is no spec- or CLI-level root override.
      Thickness mode is always the curated (gap-free) one -- ``"tech-lef"``
      is never reachable through this path. A named conductor absent from
      the resolved stackup, or an unresolvable PDK install/family, raises
      :class:`MomError`. The resolved request is echoed back under
      ``stackup_from_pdk`` in the output for reproducibility (see below).
    - ``background_permittivity`` (required unless derivable from
      ``stackup_from_pdk``, float): relative permittivity above the stack
      (everywhere for a conductor-only spec).
      When omitted and ``stackup_from_pdk`` was used, it is derived from the
      dielectric slab every named conductor's z-extent sits inside;
      conductors spanning slabs with differing (non-null) permittivity
      raise :class:`MomError` rather than averaging or picking one.
    - ``panel_size_um`` (optional, float): target discretisation panel edge
      length in micrometers; defaults to :data:`DEFAULT_PANEL_SIZE_UM`.
    - ``compute_inductance`` (optional, bool, default ``false``): opt into
      the PEEC partial-inductance/DC-resistance solve alongside capacitance.
      See docs/cli/mom.md's "PEEC inductance/resistance" section for the
      MVP's bar-shaped-conductor restrictions.
    - ``filament_size_um`` (optional, float): target PEEC cross-section
      filament edge length in micrometers; defaults to
      :data:`DEFAULT_FILAMENT_SIZE_UM`. Only consulted when
      ``compute_inductance`` is set.
    - ``frequencies_hz`` (optional, array of float, default empty): opt into
      the frequency-domain, full-wave (retarded Green's function)
      partial-impedance sweep alongside capacitance -- issue #893, Phase 2a
      of the Method-of-Moments epic #701. Each entry is a frequency in Hz
      (must be positive and finite). Every conductor must satisfy the same
      bar-shaped-conductor MVP restriction ``compute_inductance`` uses (see
      docs/cli/mom.md's "Full-wave frequency sweep" section), independent of
      whether ``compute_inductance`` is also set.
    - ``segment_size_um`` (optional, float): target axial mesh segment edge
      length in micrometers for the full-wave solve; defaults to
      :data:`DEFAULT_SEGMENT_SIZE_UM`. Only consulted when
      ``frequencies_hz`` is non-empty.
    - ``ports`` (optional, array, default empty): opt into port definition +
      de-embedding -- issue #894, Phase 2b of the Method-of-Moments epic
      #701. Each entry is ``{"position_um": <float>,
      "reference_impedance_ohm": <float>}`` (the latter optional, defaults
      to :data:`DEFAULT_PORT_REFERENCE_IMPEDANCE_OHM`). When non-empty, must
      have **exactly two** entries (the MVP's canonical two-port case), and
      requires a non-empty ``frequencies_hz`` and exactly two conductors
      satisfying the full-wave solve's own bar-shaped-conductor restriction.
      See docs/cli/mom.md's "Port definition and de-embedding" section.

    ``top`` selects the top cell to discretise when the stream has more than
    one (required in that case, matching ``select_top_cells``'s convention
    -- see ``docs/cli/layers.md``'s ``--top``).

    Returns a dict matching the documented ``klt mom`` JSON schema (see
    ``docs/cli/mom.md``), including ``schema_version``.
    """
    spec, ports, stackup_from_pdk_echo, dielectric_layers = resolve_mom_spec(spec_path)

    layout = load_layout(file, MomError)
    top_cells = select_top_cells(layout, top, MomError)
    if len(top_cells) != 1:
        raise MomError(
            f"klt mom needs exactly one top cell to discretise ({len(top_cells)} "
            f"found in '{file}'); pass --top to select one"
        )

    conductor_order, boxes, polygons, conductivity = _stackup_boxes(
        layout, top_cells[0], spec, spec_path
    )

    panel_size_um = float(spec.get("panel_size_um", DEFAULT_PANEL_SIZE_UM))
    compute_inductance = bool(spec.get("compute_inductance", False))
    filament_size_um = float(spec.get("filament_size_um", DEFAULT_FILAMENT_SIZE_UM))
    frequencies_hz = [float(f) for f in spec.get("frequencies_hz", [])]
    segment_size_um = float(spec.get("segment_size_um", DEFAULT_SEGMENT_SIZE_UM))
    request = {
        "background_permittivity": float(spec["background_permittivity"]),
        "panel_size_um": panel_size_um,
        "compute_inductance": compute_inductance,
        "filament_size_um": filament_size_um,
        "frequencies_hz": frequencies_hz,
        **({"shunt_only": spec["shunt_only"]} if "shunt_only" in spec else {}),
        "segment_size_um": segment_size_um,
        "ports": ports,
        "conductors": [
            {
                "name": name,
                "boxes": boxes[name],
                "conductivity_s_per_m": conductivity[name],
                # Only a conductor with a non-box shape carries exact
                # outlines (issue #9434); a box-only request is unchanged.
                **({"polygons": polygons[name]} if polygons[name] else {}),
            }
            for name in conductor_order
        ],
        # Only a spec with dielectric layers carries a stack (issue #10058);
        # a conductor-only request is unchanged.
        **(
            {"dielectric_stack": {"layers": dielectric_layers}}
            if dielectric_layers
            else {}
        ),
    }

    native = _load_native()
    try:
        response_json = native.solve_mom_json(json.dumps(request))
    except ValueError as exc:
        raise MomError(str(exc)) from exc
    response = json.loads(response_json)

    result = {
        "schema_version": SCHEMA_VERSION,
        "file": file,
        "spec": spec_path,
        "background_permittivity": request["background_permittivity"],
        "panel_size_um": panel_size_um,
        "conductors": response["conductors"],
        "capacitance_matrix_ff": response["capacitance_matrix_ff"],
        "panel_count": response["panel_count"],
        # Non-fatal physicality diagnostics from the solver (empty on a
        # well-resolved solve) -- see docs/cli/mom.md's "Warnings".
        "warnings": response["warnings"],
    }
    if dielectric_layers:
        # Only present when the spec described a stack (issue #10058): the
        # exact ``dielectric_stack`` the native request carried.
        result["dielectric_stack"] = {"layers": dielectric_layers}
        result["shunt_only"] = request.get("shunt_only", False)
        result["shunt_sweep"] = response["shunt_sweep"]
    if stackup_from_pdk_echo is not None:
        # Only present when 'stackup_from_pdk' actually drove the resolved
        # stackup (an explicit 'stackup[]' array wins and this stays absent)
        # -- additive field, echoed for reproducibility since a re-run
        # against a different PDK release could resolve differently (issue
        # #1617).
        result["stackup_from_pdk"] = stackup_from_pdk_echo
    if compute_inductance:
        # Only present when requested -- mirrors the native contract's
        # Option<...>/None-omitted convention (see contract.rs's
        # MomResponse doc), so a capacitance-only spec's output shape is
        # completely unchanged from before this feature existed.
        result["filament_size_um"] = filament_size_um
        result["inductance_matrix_nh"] = response["inductance_matrix_nh"]
        result["resistance_ohm"] = response["resistance_ohm"]
        result["filament_count"] = response["filament_count"]
    if frequencies_hz and not spec.get("shunt_only"):
        # Only present when requested -- same None-omitted convention as
        # compute_inductance above (issue #893).
        result["segment_size_um"] = segment_size_um
        result["full_wave_segment_count"] = response["full_wave_segment_count"]
        result["full_wave_sweep"] = response["full_wave_sweep"]
    if ports:
        # Only present when requested (issue #894) -- echoes the resolved
        # port config (defaults applied) for provenance; each
        # `full_wave_sweep` entry above already carries its own
        # `s_parameters` from the native response.
        result["ports"] = ports
    return result


def write_touchstone_s2p(report: dict[str, Any]) -> str:
    """Serialise ``run_mom``'s de-embedded two-port S-parameters (issue
    #894 -- ``report["full_wave_sweep"][i]["s_parameters"]``, present only
    when the spec set exactly two ``ports``) as Touchstone
    :data:`TOUCHSTONE_VERSION` ``.s2p`` text (issue #1518).

    Follows the Touchstone(R) File Format Specification, Rev 1.1 (IBIS Open
    Forum, 2002-04-24):

    - The option line (``# HZ S RI R <z0>``) selects frequency unit ``HZ``
      (matching ``frequency_hz`` directly -- no unit conversion, hence no
      rounding), parameter type ``S``, data format ``RI`` (real/imaginary --
      matching the JSON's ``sJK_real``/``sJK_imag`` fields directly, per the
      acceptance criteria's explicit "no lossy magnitude/phase round-trip"),
      and reference resistance ``R <z0>``.
    - Each data line is ``<freq> S11 S21 S12 S22`` (each ``S`` a `re im`
      pair) -- the spec's 2-port-specific "down the first column, then
      across" ordering (section 8), *not* the row-major ``S11 S12 / S21
      S22`` order used for N > 2 ports.

    Reference-impedance handling (see this issue's "Design Note"): v1.1's
    option line has exactly one scalar ``R`` -- it cannot represent two
    ports with genuinely *different* real reference impedances. Rather than
    silently averaging the two (dropping precision) or emitting the
    inconsistently-supported Touchstone v2.0 ``[Reference]`` keyword, a
    mismatch raises :class:`MomError` -- the "raise a clear error" half of
    the Design Note's two acceptable choices. The common case (``klt mom``'s
    own worked example included, 452.0 ohm on both ports) has matching
    per-port impedances and is unaffected.

    Raises :class:`MomError` when ``report`` has no S-parameters to export
    (``ports`` was not set in the spec file that produced it) or when the
    two ports' ``reference_impedance_ohm`` differ.
    """
    full_wave_sweep = report.get("full_wave_sweep")
    ports = report.get("ports")
    if not full_wave_sweep or not ports:
        raise MomError(
            "cannot write Touchstone output: report has no S-parameters -- "
            "set a two-entry 'ports' array (and a non-empty 'frequencies_hz') "
            "in the spec file that produced this report (see docs/cli/mom.md's "
            "'Port definition and de-embedding' section)"
        )

    z1 = ports[0]["reference_impedance_ohm"]
    z2 = ports[1]["reference_impedance_ohm"]
    if z1 != z2:
        raise MomError(
            "cannot write Touchstone output: ports have differing "
            f"reference_impedance_ohm ({z1!r} vs {z2!r}) -- Touchstone v1.1's "
            "single-scalar '# ... R <z0>' option line cannot represent two "
            "different real reference impedances, and this writer does not "
            "silently average them or emit the inconsistently-supported "
            "Touchstone v2.0 per-port '[Reference]' syntax; see docs/cli/mom.md's "
            "Touchstone export section"
        )

    points = [point["s_parameters"] for point in full_wave_sweep]

    def column(name: str) -> list[complex]:
        return [complex(s[f"{name}_real"], s[f"{name}_imag"]) for s in points]

    return format_s2p(
        [point["frequency_hz"] for point in full_wave_sweep],
        column("s11"),
        column("s21"),
        column("s12"),
        column("s22"),
        z1,
        comments=[
            "klt mom Touchstone (.s2p) export -- issue #1518",
            f"Touchstone Rev {TOUCHSTONE_VERSION} -- frequency unit Hz, "
            "S-parameters, RI (real/imaginary) format",
            f"file: {report.get('file', '<unknown>')}",
            f"spec: {report.get('spec', '<unknown>')}",
        ],
    )
