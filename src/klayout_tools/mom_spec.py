"""Load MoM solver specifications and resolve their stackup and ports."""

from __future__ import annotations

from typing import Any

from . import pdk_stackup
from ._jsonnum import is_finite_number
from ._paths import load_spec_json, reject_unknown_keys

#: Matches the default for ports without an explicit reference impedance in
#: ``native/mom/src/contract.rs``.
DEFAULT_PORT_REFERENCE_IMPEDANCE_OHM = 50.0


class MomError(Exception):
    """Raised when ``klt mom`` cannot run: a bad layout/spec file, a stackup
    entry that matches no shapes, the native extension not being built, or a
    solver-level failure surfaced from the Rust core (e.g. a singular
    potential-coefficient matrix).

    The CLI turns this into a clean stderr message + exit code 1, never a
    traceback -- see ``docs/json-contract.md``.
    """


#: The keys each part of the ``klt mom`` spec file recognises (issue #2243).
#: Any other key is rejected with its full path rather than ignored -- see
#: ``docs/cli/mom.md``'s "Unrecognised spec keys".
_SPEC_KEYS = (
    "stackup",
    "stackup_from_pdk",
    "background_permittivity",
    "panel_size_um",
    "compute_inductance",
    "filament_size_um",
    "frequencies_hz",
    "shunt_only",
    "segment_size_um",
    "ports",
)
#: A ``stackup[]`` entry naming a ``conductor`` maps a GDS layer to a
#: conductor (issue #2243); any other is a dielectric layer of the substrate
#: stack (issue #10058). The key sets never mix: a conductor's
#: ``conductivity_S_per_m`` is the metal's, a dielectric layer's the medium's.
_CONDUCTOR_ENTRY_KEYS = ("layer", "conductor", "z0_um", "z1_um", "conductivity_S_per_m")
_DIELECTRIC_ENTRY_KEYS = (
    "z0_um",
    "z1_um",
    "permittivity",
    "conductivity_S_per_m",
    "resistivity_ohm_cm",
    "ground_plane",
)
_STACKUP_FROM_PDK_KEYS = ("pdk", "layers", "corner")
_PORT_KEYS = ("position_um", "reference_impedance_ohm")

#: Each dielectric layer's ``z1_um`` must equal the next one's ``z0_um`` to
#: this tolerance (um): floating-point noise, never a genuine gap or overlap.
_LAYER_CONTIGUITY_ABS_TOL = 1e-9


def _is_dielectric_entry(entry: Any) -> bool:
    """A ``stackup[]`` entry is a dielectric layer when it names no conductor."""
    return isinstance(entry, dict) and "conductor" not in entry


def _validate_spec_keys(spec: dict[str, Any], spec_path: str) -> None:
    """Reject unknown keys anywhere in a ``klt mom`` spec (issue #2243).

    Runs before the layout is read or any solver runs. Covers the top level,
    every explicit ``stackup[]`` entry (against the conductor or the
    dielectric key set, by whether it names a ``conductor``) and a supplied
    ``stackup_from_pdk`` object -- the latter is checked even when an
    explicit ``stackup`` makes it otherwise unused, so a typo in it never
    passes silently. :func:`_parse_ports` checks the keys in each
    ``ports[]`` entry.
    """
    reject_unknown_keys(spec, _SPEC_KEYS, spec_path, "", MomError)
    explicit_stackup = spec.get("stackup")
    entries = explicit_stackup if isinstance(explicit_stackup, list) else []
    for i, entry in enumerate(entries):
        if isinstance(entry, dict):
            keys = (
                _DIELECTRIC_ENTRY_KEYS
                if _is_dielectric_entry(entry)
                else _CONDUCTOR_ENTRY_KEYS
            )
            reject_unknown_keys(entry, keys, spec_path, f"stackup[{i}]", MomError)
    stackup_from_pdk = spec.get("stackup_from_pdk")
    if isinstance(stackup_from_pdk, dict):
        reject_unknown_keys(
            stackup_from_pdk,
            _STACKUP_FROM_PDK_KEYS,
            spec_path,
            "stackup_from_pdk",
            MomError,
        )


#: Tolerance for "a conductor's z-extent sits inside this dielectric slab" --
#: same rationale/magnitude as ``pdk_stackup.py``'s own ``_VALUE_ABS_TOL``:
#: the curated stackup tables are contiguous by construction, so this only
#: absorbs floating-point noise, never a genuine gap.
_SLAB_MATCH_ABS_TOL = 1e-9


def _slab_for_conductor(
    dielectrics: list[dict[str, Any]], conductor: dict[str, Any]
) -> dict[str, Any] | None:
    """The single dielectric slab (from ``pdk_stackup.stackup()``'s
    ``dielectrics``) whose z-range contains ``conductor``'s z-extent, or
    ``None`` if none does (should not happen for a curated stack -- see
    ``pdk_stackup.py``'s own "dielectrics form a contiguous partition"
    invariant -- but this stays a lookup miss rather than an assertion, so a
    future curated family that violates it fails as "cannot derive
    background_permittivity" rather than an internal crash)."""
    z0, z1 = conductor["z0_um"], conductor["z1_um"]
    for slab in dielectrics:
        if (
            slab["z0_um"] <= z0 + _SLAB_MATCH_ABS_TOL
            and z1 <= slab["z1_um"] + _SLAB_MATCH_ABS_TOL
        ):
            return slab
    return None


def _derive_background_permittivity(
    dielectrics: list[dict[str, Any]],
    by_name: dict[str, dict[str, Any]],
    names: list[str],
    spec_path: str,
) -> float | None:
    """The permittivity shared by every dielectric slab the named conductors'
    z-extents sit inside, or ``None`` when no matched slab states one.

    Raises :class:`MomError` when the matched slabs disagree -- ``klt mom``'s
    MVP solves a single homogeneous medium, so a value is never averaged or
    picked. Only called for a spec that omits ``background_permittivity``: an
    explicit value is always honored over this derivation, and a spec that
    sets one never consults the slabs at all, so a PDK curated with per-slab
    permittivities that differ across the named conductors' slabs resolves
    fine there (issue #8835). The caller only errors on a ``None`` return
    when the spec sets no explicit ``background_permittivity`` of its own.
    """
    permittivities: dict[float, list[str]] = {}
    for name in names:
        slab = _slab_for_conductor(dielectrics, by_name[name])
        if slab is not None and slab["permittivity"] is not None:
            permittivities.setdefault(slab["permittivity"], []).append(name)

    if len(permittivities) > 1:
        detail = "; ".join(
            f"{eps:g} ({', '.join(matched)})" for eps, matched in permittivities.items()
        )
        raise MomError(
            f"spec '{spec_path}': stackup_from_pdk.layers span dielectric slabs "
            f"with differing permittivity ({detail}) -- klt mom's MVP solves a "
            "single homogeneous medium, so pick conductors that sit in one slab "
            "or set an explicit 'background_permittivity'"
        )
    return next(iter(permittivities)) if permittivities else None


def _resolve_stackup_from_pdk(
    request: Any, spec_path: str, *, derive_background_permittivity: bool = True
) -> tuple[list[dict[str, Any]], dict[str, Any], float | None]:
    """Expand a spec's ``stackup_from_pdk`` object into the same per-entry
    shape a hand-authored ``stackup[]`` array uses, resolved against
    :func:`klayout_tools.pdk_stackup.stackup` -- see ``docs/cli/mom.md``'s
    "Deriving a `stackup` from an installed PDK" section.

    ``request`` is the spec's ``stackup_from_pdk`` value:
    ``{"pdk": <variant>, "layers": [<conductor name>, ...], "corner":
    <optional, default "nom">}``. PDK resolution itself always uses
    :func:`klayout_tools.pdk.find_pdk`'s own environment-variable/store
    search (``$PDK_ROOT``, etc.) -- there is deliberately no spec- or
    CLI-level root override here, so this stays a single self-describing
    spec field with no second source of truth (see the issue's resolved
    design questions). Thickness mode is always ``"curated"`` (gap-free):
    ``klt mom``'s panel discretisation cannot represent the ~10 nm gaps
    ``"tech-lef"`` mode would introduce (they would mesh as opens), so that
    mode is never reachable through this path.

    ``derive_background_permittivity`` (keyword-only, default ``True``) says
    whether the caller needs a permittivity derived from the dielectric
    slabs. Pass ``False`` for a spec that sets its own explicit
    ``background_permittivity`` (always honored over the derived value, per
    ``docs/cli/mom.md``): the slabs are then never looked up, grouped or
    compared, so conductors spanning slabs with differing permittivity
    resolve instead of raising (issue #8835). Conductor lookup, geometry,
    conductivity and the ``echo`` are identical on both paths.

    Returns ``(entries, echo, background_permittivity)``:

    - ``entries`` -- ``stackup[]``-shaped dicts (``layer``, ``conductor``,
      ``z0_um``, ``z1_um``, and ``conductivity_S_per_m`` when the resolved
      PDK reports one), one per named conductor, in ``request["layers"]``
      order.
    - ``echo`` -- the resolved request, recorded in the run's output for
      reproducibility (a re-run against a different PDK release could
      resolve differently): ``{"pdk", "root", "corner", "conductors"}``.
    - ``background_permittivity`` -- derived from the dielectric slab every
      named conductor's z-extent sits inside, when every matched slab that
      states a permittivity agrees; ``None`` when
      ``derive_background_permittivity`` is ``False`` or no matched slab
      states one (the caller only errors on that when the spec sets no
      explicit ``background_permittivity`` of its own).

    Raises :class:`MomError` for a malformed ``stackup_from_pdk`` object, an
    unresolvable PDK install/family (wrapping
    :class:`klayout_tools.pdk.PdkNotFoundError` /
    :class:`klayout_tools.pdk_stackup.PdkStackupError`), a named conductor
    absent from the resolved stackup, or -- only when deriving -- named
    conductors whose z-extents sit in dielectric slabs with differing
    (non-null) permittivity.
    """
    if not isinstance(request, dict):
        raise MomError(f"spec '{spec_path}': 'stackup_from_pdk' must be an object")
    reject_unknown_keys(
        request, _STACKUP_FROM_PDK_KEYS, spec_path, "stackup_from_pdk", MomError
    )
    if "pdk" not in request or "layers" not in request:
        raise MomError(
            f"spec '{spec_path}': 'stackup_from_pdk' must set 'pdk' and 'layers'"
        )
    variant = str(request["pdk"])
    layers = request["layers"]
    if not isinstance(layers, list) or not layers:
        raise MomError(
            f"spec '{spec_path}': 'stackup_from_pdk.layers' must be a "
            "non-empty array of conductor names"
        )
    names = [str(name) for name in layers]
    corner = str(request.get("corner", pdk_stackup.DEFAULT_CORNER))

    try:
        resolved = pdk_stackup.stackup(
            variant=variant, corner=corner, thickness="curated"
        )
    except (pdk_stackup.PdkNotFoundError, pdk_stackup.PdkStackupError) as exc:
        raise MomError(
            f"spec '{spec_path}': could not resolve 'stackup_from_pdk': {exc}"
        ) from exc

    by_name = {c["name"]: c for c in resolved["conductors"]}
    missing = [name for name in names if name not in by_name]
    if missing:
        raise MomError(
            f"spec '{spec_path}': stackup_from_pdk.layers names conductor(s) "
            f"{missing!r} not present in the resolved '{resolved['pdk']}' "
            f"stackup (available: {sorted(by_name)})"
        )

    entries: list[dict[str, Any]] = []
    for name in names:
        conductor = by_name[name]
        entry: dict[str, Any] = {
            "layer": conductor["gds_layer"],
            "conductor": name,
            "z0_um": conductor["z0_um"],
            "z1_um": conductor["z1_um"],
        }
        if conductor["conductivity_S_per_m"] is not None:
            entry["conductivity_S_per_m"] = conductor["conductivity_S_per_m"]
        entries.append(entry)

    background_permittivity = (
        _derive_background_permittivity(
            resolved["dielectrics"], by_name, names, spec_path
        )
        if derive_background_permittivity
        else None
    )

    echo = {
        "pdk": resolved["pdk"],
        "root": resolved["root"],
        "corner": resolved["corner"],
        "conductors": entries,
    }
    return entries, echo, background_permittivity


def _finite_number(entry: dict[str, Any], key: str, path: str, spec_path: str) -> float:
    """``entry[key]`` as a finite float, or :class:`MomError` naming the field."""
    value = entry[key]
    if not is_finite_number(value):
        raise MomError(
            f"spec '{spec_path}': {path}.{key} must be a finite number, got {value!r}"
        )
    return float(value)


def _layer_conductivity(entry: dict[str, Any], path: str, spec_path: str) -> float:
    """The layer's conductivity in S/m: given, ``100 / resistivity_ohm_cm``, or 0."""
    if "conductivity_S_per_m" in entry and "resistivity_ohm_cm" in entry:
        raise MomError(
            f"spec '{spec_path}': {path} sets both conductivity_S_per_m and "
            "resistivity_ohm_cm -- state one, not both"
        )
    if "conductivity_S_per_m" in entry:
        conductivity = _finite_number(entry, "conductivity_S_per_m", path, spec_path)
        if conductivity < 0.0:
            raise MomError(
                f"spec '{spec_path}': {path}.conductivity_S_per_m must not be "
                f"negative, got {conductivity!r}"
            )
        return conductivity
    if "resistivity_ohm_cm" in entry:
        resistivity = _finite_number(entry, "resistivity_ohm_cm", path, spec_path)
        if resistivity <= 0.0:
            raise MomError(
                f"spec '{spec_path}': {path}.resistivity_ohm_cm must be positive, "
                f"got {resistivity!r}"
            )
        return 100.0 / resistivity
    return 0.0


def _dielectric_layer(
    entry: dict[str, Any], path: str, spec_path: str
) -> dict[str, Any]:
    """One dielectric ``stackup[]`` entry as a native-request layer, validated."""
    for key in ("z0_um", "z1_um", "permittivity"):
        if key not in entry:
            raise MomError(
                f"spec '{spec_path}': {path} is a dielectric layer but is missing "
                f"{key!r}: {entry!r}"
            )
    z0 = _finite_number(entry, "z0_um", path, spec_path)
    z1 = _finite_number(entry, "z1_um", path, spec_path)
    if not z1 > z0:
        raise MomError(
            f"spec '{spec_path}': {path} must have z1_um > z0_um, got z0_um = {z0!r} "
            f"and z1_um = {z1!r}"
        )
    permittivity = _finite_number(entry, "permittivity", path, spec_path)
    if permittivity <= 0.0:
        raise MomError(
            f"spec '{spec_path}': {path}.permittivity must be positive, got "
            f"{permittivity!r}"
        )
    ground_plane = entry.get("ground_plane", False)
    if not isinstance(ground_plane, bool):
        raise MomError(
            f"spec '{spec_path}': {path}.ground_plane must be true or false, got "
            f"{ground_plane!r}"
        )
    return {
        "z0_um": z0,
        "z1_um": z1,
        "permittivity": permittivity,
        "conductivity_s_per_m": _layer_conductivity(entry, path, spec_path),
        "ground_plane": ground_plane,
    }


def _check_layer_stack(layers: list[dict[str, Any]], spec_path: str) -> float | None:
    """Check the bottom-to-top layers as one stack; the ground plane's z or ``None``."""
    for lower, upper in zip(layers, layers[1:], strict=False):
        gap = upper["z0_um"] - lower["z1_um"]
        if abs(gap) > _LAYER_CONTIGUITY_ABS_TOL:
            kind = "leave a gap" if gap > 0.0 else "overlap"
            raise MomError(
                f"spec '{spec_path}': dielectric layers z0_um={lower['z0_um']!r}.."
                f"z1_um={lower['z1_um']!r} and z0_um={upper['z0_um']!r}.."
                f"z1_um={upper['z1_um']!r} {kind} -- each layer's z1_um must be the "
                "next layer's z0_um"
            )
    if any(layer["ground_plane"] for layer in layers[1:]):
        raise MomError(
            f"spec '{spec_path}': ground_plane belongs on the bottom-most dielectric "
            "layer (the one with the lowest z0_um) only -- a plane between layers "
            "would shield everything below it"
        )
    if layers and layers[0]["ground_plane"]:
        return layers[0]["z0_um"]
    return None


def _check_conductors_above_ground(
    entries: list[Any], ground_z: float, spec_path: str
) -> None:
    """No conductor may lie at or below the ground plane it would sit in."""
    below = set()
    for entry in entries:
        if not isinstance(entry, dict) or "conductor" not in entry:
            continue
        name = str(entry["conductor"])
        for face in ("z0_um", "z1_um"):
            try:
                z = float(entry[face])
                if not is_finite_number(z):
                    raise ValueError
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                raise MomError(
                    f"spec '{spec_path}': conductor {name!r} needs a finite {face}"
                ) from exc
            if z <= ground_z:
                below.add(name)
    if below:
        raise MomError(
            f"spec '{spec_path}': conductor(s) {sorted(below)!r} lie at or below "
            f"the ground plane at z = {ground_z!r} um"
        )


def _dielectric_layers(entries: list[Any], spec_path: str) -> list[dict[str, Any]]:
    """Return the validated dielectric layers of the native request, bottom to top."""
    layers = [
        _dielectric_layer(entry, f"stackup[{i}]", spec_path)
        for i, entry in enumerate(entries)
        if _is_dielectric_entry(entry)
    ]
    layers.sort(key=lambda layer: layer["z0_um"])
    ground_z = _check_layer_stack(layers, spec_path)
    if ground_z is not None:
        _check_conductors_above_ground(entries, ground_z, spec_path)
    return layers


def _parse_ports(spec: dict[str, Any], spec_path: str) -> list[dict[str, float]]:
    """Parse the spec's optional ``ports`` array (issue #894), resolving each
    entry's ``reference_impedance_ohm`` default. Returns an empty list when
    the spec omits ``ports`` (the original contract, byte-for-byte
    unaffected). Raises :class:`MomError` for a malformed entry -- the
    native solver is the source of truth for the *value* checks (position
    within the modeled bar span, port count, ascending order); this only
    validates the JSON shape itself.
    """
    raw = spec.get("ports", [])
    if not isinstance(raw, list):
        raise MomError(f"spec '{spec_path}': 'ports' must be an array")
    ports = []
    for i, entry in enumerate(raw):
        if not isinstance(entry, dict) or "position_um" not in entry:
            raise MomError(
                f"spec '{spec_path}': ports[{i}] must be an object with a "
                "'position_um' field"
            )
        reject_unknown_keys(entry, _PORT_KEYS, spec_path, f"ports[{i}]", MomError)
        ports.append(
            {
                "position_um": float(entry["position_um"]),
                "reference_impedance_ohm": float(
                    entry.get(
                        "reference_impedance_ohm",
                        DEFAULT_PORT_REFERENCE_IMPEDANCE_OHM,
                    )
                ),
            }
        )
    return ports


def resolve_mom_spec(
    spec_path: str,
) -> tuple[
    dict[str, Any], list[dict[str, float]], dict[str, Any] | None, list[dict[str, Any]]
]:
    """Return the resolved spec, ports, optional PDK echo and dielectric layers.

    The last element is :func:`_dielectric_layers`' -- empty when the
    spec's ``stackup`` has no dielectric entry.
    """
    spec = load_spec_json(spec_path, MomError)
    _validate_spec_keys(spec, spec_path)

    explicit_stackup = spec.get("stackup")
    ports = _parse_ports(spec, spec_path)
    stackup_from_pdk_echo: dict[str, Any] | None = None
    derived_background_permittivity: float | None = None

    if not (isinstance(explicit_stackup, list) and explicit_stackup):
        stackup_from_pdk_request = spec.get("stackup_from_pdk")
        if stackup_from_pdk_request is None:
            raise MomError(
                f"spec '{spec_path}' must have a non-empty 'stackup' array "
                "(or a 'stackup_from_pdk' object -- see docs/cli/mom.md's "
                "'Deriving a stackup from an installed PDK' section)"
            )
        derived_entries, stackup_from_pdk_echo, derived_background_permittivity = (
            _resolve_stackup_from_pdk(
                stackup_from_pdk_request,
                spec_path,
                derive_background_permittivity="background_permittivity" not in spec,
            )
        )
        spec = {**spec, "stackup": derived_entries}

    dielectric_layers = _dielectric_layers(spec["stackup"], spec_path)

    if "background_permittivity" not in spec:
        if derived_background_permittivity is None:
            raise MomError(f"spec '{spec_path}' must set 'background_permittivity'")
        spec = {**spec, "background_permittivity": derived_background_permittivity}

    return spec, ports, stackup_from_pdk_echo, dielectric_layers
