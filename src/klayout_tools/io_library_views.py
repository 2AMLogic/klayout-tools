"""Where an I/O library description's views come from, and the Liberty
corner (issue #11567).

:func:`resolve_views` turns a validated description's ``source`` into the
files the loader reads: for ``pdk_library`` the library is
``libs.ref/<library>/{lef,gds,lib}`` of the resolved PDK (``--pdk`` /
``--pdk-root`` beat the description's ``pdk`` block, which beats ``$PDK``);
for ``stream`` every path is relative to the description file's directory,
like every klt request document. The Liberty half names the one corner the
description's ``source: "liberty"`` currents read, converts its
``current_unit``, and reads ``drive_current`` off a pin.

A leaf of the ``klt chip`` verb group: it imports the PDK resolver (the
documented exception to verb self-containment) and the Liberty parser, and
nothing of the loader's other halves.
"""

from __future__ import annotations

import glob
import math
import os
import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from . import pdk as _pdk
from .io_library_description import IoLibraryError
from .liberty_parse import LibertyParseError, parse_liberty

_UNIT_RE = re.compile(r"^\s*([0-9]*\.?[0-9]+(?:[eE][-+]?[0-9]+)?)\s*([A-Za-z]+)\s*$")
_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
_POWER_SUPPLY_RE = re.compile(r"\bpower_supply\s*\([^)]*\)\s*\{([^{}]*)\}")
_POWER_RAIL_RE = re.compile(r'\bpower_rail\s*\(\s*"?([^",\s)]+)')
_VOLTAGE_MAP_RE = re.compile(r'\bvoltage_map\s*\(\s*"?([^",\s)]+)')
_SI_PREFIX = {
    "f": 1e-15,
    "p": 1e-12,
    "n": 1e-9,
    "u": 1e-6,
    "m": 1e-3,
    "": 1.0,
    "k": 1e3,
}


@dataclass(frozen=True)
class LibraryViews:
    """Where a description's cell views come from, all absolute paths."""

    lef_paths: tuple[str, ...]
    liberty_paths: tuple[str, ...]
    gds_path: str
    pdk: dict[str, Any] | None
    library: str | None
    gds_declared_hash: str | None = None


def _resolve_pdk(
    description: dict[str, Any],
    *,
    pdk_variant: str | None,
    pdk_root: str | None,
    required: bool,
) -> dict[str, Any] | None:
    block = description.get("pdk") or {}
    variant = pdk_variant or block.get("variant")
    root = pdk_root or block.get("root")
    if variant is None and root is None and not required:
        return None
    try:
        return _pdk.find_pdk(variant=variant, root=root)
    except _pdk.PdkNotFoundError as exc:
        raise IoLibraryError(str(exc)) from exc


def _files(directory: str, suffix: str) -> list[str]:
    return sorted(glob.glob(os.path.join(glob.escape(directory), f"*{suffix}")))


def _stream_views(
    description: dict[str, Any],
    *,
    base_dir: str,
    pdk_variant: str | None,
    pdk_root: str | None,
) -> LibraryViews:
    source = description["source"]
    gds_path = os.path.join(base_dir, source["gds_path"])
    if not os.path.isfile(gds_path):
        raise IoLibraryError(
            f"I/O library source gds_path: file not found: {source['gds_path']}"
        )
    lef_paths = tuple(os.path.join(base_dir, p) for p in source.get("lef_paths", ()))
    liberty_paths = tuple(
        os.path.join(base_dir, p) for p in source.get("liberty_paths", ())
    )
    for label, paths in (("lef_paths", lef_paths), ("liberty_paths", liberty_paths)):
        missing = [p for p in paths if not os.path.isfile(p)]
        if missing:
            raise IoLibraryError(
                f"I/O library source {label}: file not found: {missing[0]}"
            )
    return LibraryViews(
        lef_paths=lef_paths,
        liberty_paths=liberty_paths,
        gds_path=gds_path,
        pdk=_resolve_pdk(
            description, pdk_variant=pdk_variant, pdk_root=pdk_root, required=False
        ),
        library=description["name"],
        gds_declared_hash=source.get("content_hash"),
    )


def _library_lefs(lib_dir: str) -> list[str]:
    """The LEF files of a PDK library. IHP ships ``<name>_notracks.lef`` beside
    ``<name>.lef``, a variant redefining every ``MACRO``: the second file is
    read, the variant is not (issue #12385)."""
    paths = _files(os.path.join(lib_dir, "lef"), ".lef")
    return [
        path
        for path in paths
        if not (
            path.endswith("_notracks.lef")
            and path.removesuffix("_notracks.lef") + ".lef" in paths
        )
    ]


def _library_gds(lib_dir: str, library: str) -> str:
    named = os.path.join(lib_dir, "gds", f"{library}.gds")
    if os.path.isfile(named):
        return named
    candidates = _files(os.path.join(lib_dir, "gds"), ".gds")
    if len(candidates) == 1:
        return candidates[0]
    raise IoLibraryError(
        f"library '{library}' has no gds/{library}.gds and "
        f"{len(candidates)} GDS files to choose from"
    )


def _pdk_library_views(
    description: dict[str, Any], *, pdk_variant: str | None, pdk_root: str | None
) -> LibraryViews:
    library = description["source"]["library"]
    info = _resolve_pdk(
        description, pdk_variant=pdk_variant, pdk_root=pdk_root, required=True
    )
    assert info is not None  # required=True either resolves or raises
    libs_ref = info["assets"].get("libs_ref")
    lib_dir = os.path.join(libs_ref, library) if libs_ref else None
    if lib_dir is None or not os.path.isdir(lib_dir):
        raise IoLibraryError(
            f"PDK '{info['variant']}' carries no libs.ref/{library}' directory"
            + ("" if libs_ref else " (no libs.ref asset)")
        )
    lef_paths = tuple(_library_lefs(lib_dir))
    if not lef_paths:
        raise IoLibraryError(
            f"library '{library}' has no LEF files under {lib_dir}/lef"
        )
    return LibraryViews(
        lef_paths=lef_paths,
        liberty_paths=tuple(_files(os.path.join(lib_dir, "lib"), ".lib")),
        gds_path=_library_gds(lib_dir, library),
        pdk=info,
        library=library,
    )


def resolve_views(
    description: dict[str, Any],
    *,
    base_dir: str,
    pdk_variant: str | None = None,
    pdk_root: str | None = None,
) -> LibraryViews:
    """Resolve a validated description's ``source`` into the files to read
    (see this module's docstring).

    Raises :class:`IoLibraryError` when the PDK does not resolve, the install
    carries no such library, the LEF or GDS view is missing or ambiguous, or
    a stream file is missing.
    """
    if description["source"]["kind"] == "stream":
        return _stream_views(
            description, base_dir=base_dir, pdk_variant=pdk_variant, pdk_root=pdk_root
        )
    return _pdk_library_views(description, pdk_variant=pdk_variant, pdk_root=pdk_root)


# --------------------------------------------------------------------------- #
# Liberty
# --------------------------------------------------------------------------- #


def parse_liberty_file(path: str) -> Any:
    try:
        return parse_liberty(path)
    except LibertyParseError as exc:
        raise IoLibraryError(str(exc)) from exc


def current_unit_amps(text: str | None, path: str) -> float:
    """The ampere value of a Liberty ``current_unit`` declaration.

    Units are never defaulted -- a silent default is how a mA-vs-uA figure
    is reported a thousand times off (:mod:`klayout_tools.liberty_units`'s
    rule). Raises :class:`IoLibraryError` naming the file otherwise.
    """
    match = _UNIT_RE.match(text) if text else None
    if not match:
        raise IoLibraryError(
            f"Liberty '{path}' declares no parsable current_unit (got {text!r})"
        )
    unit = match.group(2).lower()
    if not unit.endswith("a") or unit[:-1] not in _SI_PREFIX:
        raise IoLibraryError(
            f"Liberty '{path}' declares an unknown current_unit {text!r}"
        )
    amps = float(match.group(1)) * _SI_PREFIX[unit[:-1]]
    if not (math.isfinite(amps) and amps > 0):
        raise IoLibraryError(
            f"Liberty '{path}' declares a current_unit that is not a positive "
            f"finite current: {text!r}"
        )
    return amps


def liberty_rail_names(path: str) -> set[str]:
    """The supply rails a Liberty file declares: every ``power_rail`` of its
    ``power_supply`` group and every ``voltage_map`` name. Read from the text,
    since the parsed tree keeps only the last of a repeated attribute."""
    with open(path, encoding="utf-8", errors="replace") as handle:
        text = _COMMENT_RE.sub(" ", handle.read())
    names = set(_VOLTAGE_MAP_RE.findall(text))
    for body in _POWER_SUPPLY_RE.findall(text):
        names.update(_POWER_RAIL_RE.findall(body))
    return names


def _stem(path: str) -> str:
    return os.path.splitext(os.path.basename(path))[0]


def liberty_corner_path(paths: Iterable[str], corner: str, library: str | None) -> str:
    """The Liberty file of ``corner`` among ``paths``.

    A file whose stem is ``<library>__<corner>`` (the open_pdks name) wins;
    otherwise a stem equal to ``corner``; otherwise a file whose top-level
    ``library()`` group is named either form. Raises :class:`IoLibraryError`
    naming the corners that exist.
    """
    paths = list(paths)
    stems = [_stem(p) for p in paths]
    wanted = [f"{library}__{corner}"] if library else []
    wanted.append(corner)
    for name in wanted:
        for path, stem in zip(paths, stems, strict=True):
            if stem == name:
                return path
    for path in paths:
        lib = parse_liberty_file(path)
        if lib.args and lib.args[0] in wanted:
            return path
    prefix = f"{library}__" if library else ""
    corners = sorted(
        {
            stem[len(prefix) :] if prefix and stem.startswith(prefix) else stem
            for stem in stems
        }
    )
    raise IoLibraryError(
        f"no Liberty corner '{corner}' among {len(paths)} file(s)"
        + (f" (available corners: {', '.join(corners)})" if corners else "")
    )


def drive_current_ma(
    library_group: Any, cell: str, pin: str, *, current_unit_amps: float
) -> float | None:
    """The positive ``drive_current`` on ``cell``'s ``pin`` in a parsed
    Liberty corner, in mA, or ``None`` when the attribute is absent or is
    zero, negative or not finite -- no usable limit (design note section 5)."""
    for cell_group in library_group.children("cell"):
        if not cell_group.args or cell_group.args[0] != cell:
            continue
        pin_group = next(
            (
                g
                for g in cell_group.groups
                if g.kind == "pin" and g.args and g.args[0] == pin
            ),
            None,
        )
        if pin_group is None:
            return None
        raw = pin_group.attributes.get("drive_current")
        if raw is None:
            return None
        try:
            milliamps = float(raw) * current_unit_amps * 1e3
        except ValueError:
            return None
        return milliamps if math.isfinite(milliamps) and milliamps > 0 else None
    return None


__all__ = [
    "LibraryViews",
    "current_unit_amps",
    "drive_current_ma",
    "liberty_corner_path",
    "liberty_rail_names",
    "parse_liberty_file",
    "resolve_views",
]
