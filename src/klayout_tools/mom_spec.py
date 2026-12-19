"""Load MoM solver specifications and resolve their stackup and ports."""

from __future__ import annotations

from typing import Any

from . import pdk_stackup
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
    "segment_size_um",
    "ports",
)
_STACKUP_ENTRY_KEYS = ("layer", "conductor", "z0_um", "z1_um", "conductivity_S_per_m")
_STACKUP_FROM_PDK_KEYS = ("pdk", "layers", "corner")
_PORT_KEYS = ("position_um", "reference_impedance_ohm")


def _validate_spec_keys(spec: dict[str, Any], spec_path: str) -> None:
    """Reject unknown keys anywhere in a ``klt mom`` spec (issue #2243).

    Runs before the layout is read or any solver runs. Covers the top level,
    every explicit ``stackup[]`` entry and a supplied ``stackup_from_pdk``
    object -- the latter is checked even when an explicit ``stackup`` makes it
    otherwise unused, so a typo in it never passes silently.
    :func:`_parse_ports` checks the keys in each ``ports[]`` entry.
    """
    reject_unknown_keys(spec, _SPEC_KEYS, spec_path, "", MomError)
    explicit_stackup = spec.get("stackup")
    entries = explicit_stackup if isinstance(explicit_stackup, list) else []
    for i, entry in enumerate(entries):
        if isinstance(entry, dict):
            reject_unknown_keys(
                entry, _STACKUP_ENTRY_KEYS, spec_path, f"stackup[{i}]", MomError
            )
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
) -> tuple[dict[str, Any], list[dict[str, float]], dict[str, Any] | None]:
    """Return the resolved spec, ports with defaults applied, and optional PDK echo."""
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

    if "background_permittivity" not in spec:
        if derived_background_permittivity is None:
            raise MomError(f"spec '{spec_path}' must set 'background_permittivity'")
        spec = {**spec, "background_permittivity": derived_background_permittivity}

    return spec, ports, stackup_from_pdk_echo
