"""The I/O library beside the core library in P&R, STA and simulation.

The physical views come from the same open_pdks install as the core. A library
can ship an aggregate LEF (Sky130) or one LEF per master (GF180). Its timing
models can be per pad and have independent core and pad supply voltages.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeGuard

from ._liberty_includes import liberty_identity
from ._tcl import tcl_literal


def _basename(value: Any) -> TypeGuard[str]:
    return (
        isinstance(value, str)
        and bool(value.strip())
        and value not in {".", ".."}
        and Path(value).name == value
        and "\x00" not in value
    )


@dataclass(frozen=True)
class IoLibrary:
    name: str
    lib: dict[str, list[str]]


def io_library(pdk: dict[str, Any], error_cls: type[Exception]) -> IoLibrary | None:
    """Validate the optional selector. Files in lib are relative to the lib view."""
    if "io_library" not in pdk:
        return None
    value = pdk["io_library"]
    field = "request.pdk.io_library"
    if not isinstance(value, dict) or set(value) - {"name", "lib"}:
        raise error_cls(f"{field} must be an object with name and optional lib")
    name = value.get("name")
    if not _basename(name) or name == pdk["cell_library"]:
        raise error_cls(
            f"{field}.name must name an I/O library distinct from cell_library"
        )
    lib = value.get("lib", {})
    if not isinstance(lib, dict):
        raise error_cls(
            f"{field}.lib must map core corner names to lists of Liberty filenames"
        )
    for corner, files in lib.items():
        if not corner or not isinstance(files, list) or not files:
            raise error_cls(
                f"{field}.lib requires a non-empty filename list for each corner"
            )
        if not all(_basename(f) and f.endswith(".lib") for f in files):
            raise error_cls(
                f"{field}.lib[{corner!r}] requires .lib filenames without directories"
            )
    return IoLibrary(name, lib)


@dataclass(frozen=True)
class IoViews:
    directory: Path
    selection: IoLibrary
    lefs: tuple[str, ...]

    def liberties(self, corner: str, error_cls: type[Exception]) -> list[str]:
        folder = self.directory / "lib"
        names = self.selection.lib.get(corner)
        if names is None:
            path = folder / f"{self.selection.name}__{corner}.lib"
            return [str(path)] if _basename(corner) and path.is_file() else []
        paths = [folder / name for name in dict.fromkeys(names)]
        for path in paths:
            if not path.is_file():
                raise error_cls(
                    f"I/O library '{self.selection.name}' has no Liberty "
                    f"'{path.name}' for corner '{corner}'"
                )
        return [str(path) for path in paths]

    def gds(self, error_cls: type[Exception]) -> str:
        path = self.directory / "gds" / f"{self.selection.name}.gds"
        if not path.is_file():
            raise error_cls(
                f"I/O library '{self.selection.name}' has no GDS view at '{path}'"
            )
        return str(path)


def physical_views(
    selection: IoLibrary | None, pdk_info: dict[str, Any], error_cls: type[Exception]
) -> IoViews | None:
    if selection is None:
        return None
    name = selection.name
    root = pdk_info["assets"]["libs_ref"]
    if not root or not (directory := Path(root) / name).is_dir():
        raise error_cls(
            f"I/O library '{name}' not found in resolved PDK '{pdk_info['variant']}'"
        )
    folder = directory / "lef"
    aggregate = folder / f"{name}.lef"
    if aggregate.is_file():
        lefs = [aggregate]
    else:
        lefs = sorted(
            p
            for p in folder.glob("*.lef")
            if p.name.startswith(name + "__") and p.is_file()
        )
    if not lefs:
        raise error_cls(
            f"I/O library '{name}' has no aggregate or per-cell LEF in '{folder}'"
        )
    return IoViews(directory, selection, tuple(map(str, lefs)))


def _foreach_io_instance(lefs: Sequence[str], body: list[str]) -> list[str]:
    """OpenDB names a dbLib after the LEF stem on read_lef."""
    if not lefs:
        return []
    libraries = " ".join(tcl_literal(Path(p).stem) for p in lefs)
    return [
        f"set klt_io_libs [list {libraries}]",
        "foreach inst [[ord::get_db_block] getInsts] {",
        "  set master [$inst getMaster]",
        "  if {[[$master getLib] getName] ni $klt_io_libs} continue",
        *body,
        "}",
    ]


def preserve_placements(lefs: Sequence[str]) -> list[str]:
    return _foreach_io_instance(
        lefs,
        [
            "  if {![$inst isPlaced]} {",
            '    error "I/O instance [$inst getName] is unplaced in the floorplan DEF"',
            "  }",
            "  if {![$inst isFixed]} { $inst setPlacementStatus FIRM }",
        ],
    )


def timing_gap_lines(lefs: Sequence[str]) -> list[str]:
    return _foreach_io_instance(
        lefs,
        [
            "  set cell [$master getName]",
            '  if {[sta::find_liberty_cell $cell] eq "NULL"} {',
            '    puts "KLT_IO_MISSING_LIBERTY $cell"',
            "  }",
        ],
    )


def timing_report(corner: dict[str, Any], stdout: str) -> dict[str, Any]:
    if "io_name" not in corner:
        return {}
    marker = "KLT_IO_MISSING_LIBERTY "
    gaps = sorted(
        {line[len(marker) :] for line in stdout.splitlines() if line.startswith(marker)}
    )
    return {
        "io_library": {
            "name": corner["io_name"],
            "liberties": [Path(p).name for p in corner["io_liberties"]],
            "liberty_content_hashes": corner["io_liberty_hashes"],
            "missing_liberty_cells": gaps,
        }
    }


def with_io_corner(
    corner: dict[str, str], views: IoViews | None, error_cls: type[Exception]
) -> dict[str, Any]:
    """Bind the I/O files once for a resolved core-corner session.

    ``io_liberty_hashes`` maps each Liberty filename to the digest of what the
    engine reads for it, ``include_file`` fragments included, taken before the
    session runs so that a later change shows up as drift.
    """
    if views is None:
        return corner
    liberties = views.liberties(corner["name"], error_cls)
    hashes: dict[str, str | None] = {}
    for path in liberties:
        try:
            hashes[Path(path).name] = liberty_identity(path)
        except OSError as exc:
            raise error_cls(f"could not hash I/O Liberty '{path}': {exc}") from exc
    return {
        **corner,
        "io_name": views.selection.name,
        "io_lefs": views.lefs,
        "io_liberties": liberties,
        "io_liberty_hashes": hashes,
    }
