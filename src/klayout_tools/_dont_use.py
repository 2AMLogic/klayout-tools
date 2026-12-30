"""Resolve and validate OpenROAD cell exclusions for a place-and-route request."""

import re
import string
from dataclasses import dataclass
from fnmatch import fnmatchcase
from typing import Any

from .place_and_route_asap7 import RVT_LIBRARIES
from .synthesize_driving_cell import (
    ABC_DONT_USE_GLOBS,
    DONT_USE_PATTERN_RE,
    first_matching_glob,
    liberty_cell_names,
    resolve_dont_use_globs,
)

_FIELD = "request.library.dont_use"
# A run of ``*``; a ``[...]`` class, closed where fnmatch closes it (a leading
# ``]`` or ``!]`` is a member); or one other character.
_GLOB_TOKEN = re.compile(r"\*+|\[(?:!\]|\]|![^\]]|[^!\]])[^\]]*\]|.")
# What a class can be spelled out in: no space, and no hierarchy divider.
_CELL_CHARS = string.ascii_letters + string.digits + string.punctuation.replace("/", "")

#: Per-library defaults that only hold repair may use (issue #11927). ASAP7's
#: ``HB*`` masters are dedicated delay cells: the resizer must not pick one for
#: general buffering or sizing, but inserting them is what hold repair is for.
#: Not in :data:`ABC_DONT_USE_GLOBS`: ``klt synthesize`` has no hold repair.
HOLD_REPAIR_ONLY_GLOBS: dict[str, tuple[str, ...]] = {
    name: ("HB*xp*_ASAP7*",) for name in ("asap7sc7p5t_28", *RVT_LIBRARIES)
}


def validate_patterns(raw: Any, *, error_cls: type[Exception]) -> tuple[str, ...]:
    """Accept a nonempty list of Tcl-safe, case-sensitive cell patterns."""
    if not isinstance(raw, list) or not raw:
        raise error_cls(f"{_FIELD} must be a non-empty list of cell patterns")
    for index, pattern in enumerate(raw):
        if not isinstance(pattern, str) or not DONT_USE_PATTERN_RE.fullmatch(pattern):
            raise error_cls(
                f"{_FIELD}[{index}] must be a non-empty cell pattern, got {pattern!r}"
            )
    return tuple(dict.fromkeys(raw))


def library_default_patterns(cell_library: str) -> tuple[str, ...]:
    """The built-in exclusions, hold-repair-only ones last."""
    return ABC_DONT_USE_GLOBS.get(cell_library, ()) + HOLD_REPAIR_ONLY_GLOBS.get(
        cell_library, ()
    )


def effective_patterns(
    cell_library: str, library: dict[str, Any] | None
) -> tuple[str, ...]:
    """What every post-floorplan OpenROAD session excludes when it opens."""
    return resolve_dont_use_globs(
        library_default_patterns(cell_library),
        (library or {}).get("dont_use", ()),
        "additive",
    )


def _token_regex(token: str) -> str:
    """The Tcl regex for one :data:`_GLOB_TOKEN` match."""
    if token.startswith("*"):
        return ".*"
    if token == "?":
        return "."
    if len(token) == 1:
        return re.escape(token)
    # Spell a class out, so that validation's matcher decides its members.
    negated = token[1] == "!"
    members = "".join(
        re.escape(char) for char in _CELL_CHARS if fnmatchcase(char, token) != negated
    )
    if not members:
        return "." if negated else "(?!)"
    return f"[{'^' if negated else ''}{members}]"


def _lib_cells_arg(glob: str) -> str:
    """Tcl argument for applying a glob to OpenROAD's loaded Liberty cells."""
    if not (glob.startswith("-") or any(token in glob for token in ("[", "?", "**"))):
        return f"{{{glob}}}"
    # OpenSTA's basic matcher lacks character classes, counts bytes for '?',
    # and doesn't collapse consecutive stars. Pass Liberty cell handles to the
    # resizer, matched by a regex that agrees with validation's fnmatch. Not
    # ``fnmatch.translate``: its output is a CPython detail that Tcl cannot
    # always compile (it emits atomic groups).
    body = "".join(map(_token_regex, _GLOB_TOKEN.findall(glob)))
    return rf"[get_lib_cells -regexp {{\A(?:{body})\Z}}]"


def _set_lines(patterns: tuple[str, ...]) -> list[str]:
    return [f"set_dont_use {_lib_cells_arg(glob)}" for glob in patterns]


def dont_use_lines(
    cell_library: str, library: dict[str, Any] | None = None
) -> list[str]:
    """The ``set_dont_use`` lines a session of this request opens with."""
    patterns = effective_patterns(cell_library, library)
    if cell_library in HOLD_REPAIR_ONLY_GLOBS:
        return _set_lines(patterns)
    # Elsewhere OpenROAD gets each pattern as written: matching it differently
    # would change those libraries' results (issue #11927 is ASAP7 only).
    return [f"set_dont_use {{{glob}}}" for glob in patterns]


@dataclass(frozen=True)
class HoldRepairExclusions:
    """What one request's hold repair has to toggle: ``lifted``, the defaults
    allowed while it runs, and ``requested``, the caller's own
    ``library.dont_use``, which stays in force throughout."""

    lifted: tuple[str, ...] = ()
    requested: tuple[str, ...] = ()

    def around(self, hold_repair: str) -> list[str]:
        """``hold_repair`` run with ``lifted`` allowed, excluded again after."""
        if not self.lifted:
            return [hold_repair]
        return [
            *(f"unset_dont_use {_lib_cells_arg(glob)}" for glob in self.lifted),
            # `unset_dont_use` clears cells, not the pattern that set them, so
            # a caller pattern overlapping a lifted one is applied again.
            *_set_lines(self.requested),
            hold_repair,
            *_set_lines(self.lifted),
        ]

    def reported_lifts(self, cells: frozenset[str] | None) -> list[str] | None:
        """Lifted defaults matching a cell that no requested pattern matches,
        or None if the cell list is needed. Patterns against names only: the
        Liberty's own ``dont_use`` attribute is not read."""
        if cells is not None:
            return [
                glob
                for glob in self.lifted
                if any(
                    fnmatchcase(cell, glob)
                    and not first_matching_glob(cell, self.requested)
                    for cell in cells
                )
            ]
        # Without names, one pattern of literal text and '*' proves full
        # coverage if it matches a default's own text: only its '*' can absorb
        # a '*' there. '?' and classes are not taken as proof.
        proofs = tuple(g for g in self.requested if not {"?", "["} & set(g))
        covered = all(first_matching_glob(glob, proofs) for glob in self.lifted)
        return [] if covered else None


#: A library with no hold-repair-only default: nothing to toggle.
NO_HOLD_LIFT = HoldRepairExclusions()


def hold_repair_exclusions(
    cell_library: str, library: dict[str, Any] | None
) -> HoldRepairExclusions:
    """A default the caller also requested by the same pattern is not lifted."""
    requested = tuple((library or {}).get("dont_use", ()))
    lifted = tuple(
        glob
        for glob in HOLD_REPAIR_ONLY_GLOBS.get(cell_library, ())
        if glob not in requested
    )
    return HoldRepairExclusions(lifted, requested)


def always_excluded_patterns(
    cell_library: str, library: dict[str, Any] | None, *, hold_repair: bool
) -> tuple[str, ...]:
    """Patterns in force throughout the requested repair passes."""
    patterns = effective_patterns(cell_library, library)
    if not hold_repair:
        return patterns
    lifted = hold_repair_exclusions(cell_library, library).lifted
    return tuple(glob for glob in patterns if glob not in lifted)


def cell_exclusion_fields(
    cell_library: str,
    library: dict[str, Any] | None,
    liberty_path: str,
    *,
    error_cls: type[Exception],
) -> dict[str, dict[str, list[str] | bool | None]]:
    """``{"cell_exclusions": {...}}`` -- the response block for a supplied
    ``library.dont_use``, or ``{}`` when the request omitted the field
    (presence-only-when-supplied, unlike ``klt synthesize``'s always-present
    block; see ``docs/json-contract.md``).

    ``validated`` carries the same disclosure ``synthesize.py``'s
    ``cell_exclusions`` does: ``True`` when each requested pattern was
    matched against the resolved Liberty's own cell names, ``None`` when
    that cell list could not be established and the zero-match check was
    skipped (:func:`liberty_cell_names` returning ``None``) -- never passing
    off an unchecked list as a checked one. A ``null`` here cannot also
    mean "nothing to check" as it can for synthesize: the request list is
    validated non-empty before this runs.
    """
    if not library or "dont_use" not in library:
        return {}
    # The orchestrator owns these tables and imports this module at startup.
    from .place_and_route import _ANTENNA_DIODE_CELLS, _CTS_BUFFER_CELLS

    requested = library["dont_use"]
    diode = library.get("antenna_diode", _ANTENNA_DIODE_CELLS.get(cell_library))
    buffer = library.get("cts_buffer", _CTS_BUFFER_CELLS.get(cell_library))
    for role, cell in (
        ("CTS buffer", buffer),
        ("antenna diode", diode[0] if diode else None),
    ):
        if cell and (pattern := first_matching_glob(cell, requested)):
            raise error_cls(
                f"{_FIELD} pattern {pattern!r} excludes the active {role} {cell!r}"
            )
    cells = liberty_cell_names(liberty_path)
    if cells:
        for pattern in requested:
            if not any(fnmatchcase(cell, pattern) for cell in cells):
                raise error_cls(
                    f"{_FIELD} pattern {pattern!r} matches no cell in {liberty_path}"
                )
    block: dict[str, list[str] | bool | None] = {
        "requested": list(requested),
        "library_defaults": list(library_default_patterns(cell_library)),
        "effective": list(effective_patterns(cell_library, library)),
        "validated": True if cells else None,
    }
    if cell_library in HOLD_REPAIR_ONLY_GLOBS:
        hold = hold_repair_exclusions(cell_library, library)
        block["lifted_for_hold_repair"] = hold.reported_lifts(cells)
    return {"cell_exclusions": block}
