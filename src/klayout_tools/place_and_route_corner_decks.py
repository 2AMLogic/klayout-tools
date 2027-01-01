"""The Liberty decks a ``klt place-and-route`` run reads beyond ``pdk.corner``'s
standard-cell one: each macro's, the post-route sweep corners' and the timing
repair corners'.

``request.pdk.repair_corners`` (issue #12204) names corners that the ``place``
and ``cts`` sessions load together with ``pdk.corner``, so ``repair_design``
and ``repair_timing`` see every one of them: setup at a slow corner and hold
at a fast one in the same run. Every other stage stays single-corner at
``pdk.corner``, and the report-only post-route sweep (``pdk.sweep_corners``)
is unrelated.

Request validation, corner resolution, the Liberty-loading Tcl and the
response field live here, outside the script and orchestrator modules. This
module loads neither, so both may load it.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext, suppress
from dataclasses import dataclass
from functools import partial
from typing import TYPE_CHECKING, Any

from . import macros as macro_spec
from ._liberty_includes import engine_unopened_includes
from ._openroad_engine import checked_output
from ._tcl import tcl_literal
from .pdk_io_library import IoViews, with_io_corner
from .pdk_sweep_corners import list_sweep_corners
from .place_and_route_base import STAGE_ORDER, PlaceAndRouteError
from .place_and_route_macro_lib import (
    RequiredMacroCell,
    captured_identity,
    check_output_transition_tables,
    liberty_identity,
)

if TYPE_CHECKING:
    from .place_and_route_request_checks import _RequestLevelChecks

_FIELD = "request.pdk.repair_corners"

#: The stages that call ``repair_design``/``repair_timing``.
REPAIR_STAGES = ("place", "cts")


def _sweep_macro_libs(
    macros: list[dict[str, Any]] | None,
    corner: str,
    *,
    required_cells: dict[str, list[RequiredMacroCell]] | None = None,
) -> list[str]:
    """The ``request.macros[].lib`` paths to read at corner ``corner``, in
    request order (issue #9340) -- ``macro_lib_for_corner``'s own resolution, so a
    ``lib`` with no entry for it (and no ``default``) is that helper's hard error."""
    paths: list[str] = []
    for macro in macros or []:
        lib = macro_spec.macro_lib_for_corner(
            {**macro, "cell": macro["cell_name"]}, corner, error_cls=PlaceAndRouteError
        )
        if required_cells is not None and macro["has_signal_pins"]:
            model = RequiredMacroCell(macro["cell_name"], macro["instance"], corner)
            if lib is None:
                raise PlaceAndRouteError(
                    f"{_FIELD} requires request.macros[].lib for {model.description} "
                    "-- add that corner's macro liberty or a 'default' entry"
                )
            required_cells.setdefault(lib, []).append(model)
        if lib is not None:
            paths.append(lib)
    return paths


def extra_corner_liberties(
    corner: dict[str, Any], macros: list[dict[str, Any]] | None
) -> list[str]:
    return [*corner.get("io_liberties", ()), *_sweep_macro_libs(macros, corner["name"])]


def corner_load_lines(
    decks: Sequence[tuple[str, Sequence[str]]], *, current: str | None = None
) -> list[str]:
    """Tcl loading each ``(corner name, liberty paths)`` entry into its own
    corner, on either OpenSTA command set (issue #12383). The post-route sweep
    and the repair sessions both load through it.

    With ``define_corners``, the corners are declared first and each deck binds
    as it is read (``read_liberty -corner``). OpenROAD 26Q4 builds have neither:
    every deck is read, then ``define_scene`` binds each corner's own decks by
    the file name they were read under. The script tests for ``define_corners``
    because some builds that have it also have ``define_scene``.

    ``current`` names the corner that commands which act on a single one use.
    ``define_corners`` takes the first corner for that and ``define_scene``
    the last, so the ``define_scene`` branch selects it with ``set_scene``.
    """
    corner_lines = [
        "define_corners " + " ".join(tcl_literal(name) for name, _ in decks),
        *(
            f"read_liberty -corner {tcl_literal(name)} {tcl_literal(path)}"
            for name, paths in decks
            for path in paths
        ),
    ]
    scene_lines = [
        # A deck several corners share is read once and bound to each.
        *(
            f"read_liberty {tcl_literal(path)}"
            for path in dict.fromkeys(path for _, paths in decks for path in paths)
        ),
        # `define_scene` deletes a lone scene named "default" when the next one
        # is defined, so a corner of that name has to come last.
        *(
            f"define_scene {tcl_literal(name)} "
            f"-liberty [list {' '.join(map(tcl_literal, paths))}]"
            for name, paths in sorted(decks, key=lambda deck: deck[0] == "default")
        ),
        *([f"set_scene {tcl_literal(current)}"] if current is not None else []),
    ]
    return [
        "if {[llength [info commands define_corners]]} {",
        *(f"    {line}" for line in corner_lines),
        "} else {",
        *(f"    {line}" for line in scene_lines),
        "}",
    ]


def requested_repair_corners(pdk_spec: Any) -> tuple[str, ...] | None:
    """Read the optional list of distinct repair corner names."""
    value = pdk_spec.get("repair_corners") if isinstance(pdk_spec, dict) else None
    if value is None:
        return None
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(item, str) and item for item in value)
    ):
        raise PlaceAndRouteError(f"{_FIELD} must be a non-empty list of corner names")
    if duplicates := sorted({name for name in value if value.count(name) > 1}):
        raise PlaceAndRouteError(
            f"{_FIELD} names corner(s) more than once: {', '.join(duplicates)}"
        )
    return tuple(value)


def reject_rebuild_combination(pdk_spec: Any) -> None:
    """``repair_corners`` and ``rebuild_corners`` are exclusive corner modes,
    for a run and for ``--check`` alike."""
    if requested_repair_corners(pdk_spec) is not None and (
        "rebuild_corners" in pdk_spec
    ):
        raise PlaceAndRouteError(
            f"{_FIELD} and request.pdk.rebuild_corners are mutually exclusive -- "
            "rebuild_corners builds one layout per corner, repair_corners "
            "repairs one layout at several"
        )


def validate_repair_corners(
    pdk_spec: Any, *, clock_period_ns: float | None, resizer_repair: bool
) -> tuple[str, ...] | None:
    """Reject a repair-corner list when the request cannot use it."""
    names = requested_repair_corners(pdk_spec)
    if names is None:
        return None
    reject_rebuild_combination(pdk_spec)
    if clock_period_ns is None:
        raise PlaceAndRouteError(
            f"{_FIELD} requires request.constraints.clocks or clock_period_ns "
            "-- repair_timing needs a clock"
        )
    if not resizer_repair:
        raise PlaceAndRouteError(
            f"{_FIELD} requires repair_timing, which request.resizer_repair: false "
            "turns off -- drop the corners or the switch"
        )
    return names


def repair_corner_names(names: tuple[str, ...], corner: str) -> list[str]:
    """Put the nominal corner first and load it only once."""
    return [corner, *(name for name in names if name != corner)]


def reaches_repair_stage(target_stage: str) -> bool:
    return STAGE_ORDER.index(target_stage) >= STAGE_ORDER.index(REPAIR_STAGES[0])


def repair_stdcell_decks(
    names: list[str], cell_library: str, pdk_info: dict[str, Any]
) -> dict[str, str]:
    return {
        entry["name"]: entry["path"]
        for entry in list_sweep_corners(
            cell_library,
            pdk_info,
            PlaceAndRouteError,
            names,
            field=_FIELD,
            merge_hint="; drop request.pdk.repair_corners",
        )
    }


def repair_deck_hashes(
    names: list[str], cell_library: str, pdk_info: dict[str, Any]
) -> dict[str, str | None]:
    """Hash each named repair deck independently; an unavailable deck maps to None."""
    hashes: dict[str, str | None] = {}
    for name in names:
        try:
            path = repair_stdcell_decks([name], cell_library, pdk_info)[name]
            hashes[name] = liberty_identity(path)
        except (PlaceAndRouteError, OSError):
            hashes[name] = None
    return hashes


@dataclass(frozen=True)
class RepairCorners:
    """The Liberty decks ``place`` and ``cts`` load. Empty (the default) keeps
    every stage's single-corner load."""

    #: ``(corner name, liberty paths)``, the standard-cell deck first and then
    #: each macro's. ``pdk.corner`` leads, and is the current corner of the
    #: sessions that load them all.
    decks: tuple[tuple[str, tuple[str, ...]], ...] = ()
    #: ``(liberty path, :func:`liberty_identity`)`` for every deck, taken once
    #: before the first stage: what the stages must read, what ``--resume`` keys
    #: on and what the report records.
    digests: tuple[tuple[str, str | None], ...] = ()

    @property
    def names(self) -> list[str]:
        return [name for name, _ in self.decks]

    @property
    def macro_paths(self) -> list[str]:
        return [path for _, paths in self.decks for path in paths[1:]]

    def load_lines(self, stage: str, default_lines: list[str]) -> list[str]:
        """``stage``'s ``read_liberty`` lines: ``default_lines`` unless the
        stage repairs at the repair corners, each of which binds its own decks
        (:func:`corner_load_lines`). ``pdk.corner`` stays the current one."""
        if not self.decks or stage not in REPAIR_STAGES:
            return default_lines
        return corner_load_lines(self.decks, current=self.names[0])

    def adapt_lines(self, stage: str, lines: list[str]) -> list[str]:
        """``stage``'s finished script with what OpenROAD needs once several
        corners are loaded:

        - ``report_power_metric`` must name one (``pdk.corner``): it has no
          default and fails the stage (``STA-0103``).
        - ``clock_tree_synthesis`` must insert no dummy loads: with
          ``define_corners`` it picks them from every corner's library but can
          place only the first's, and fails the stage on any other
          (``CTS-0118``). 26Q4 builds did not, but get the same flag so both
          command sets behave alike."""
        if len(self.decks) < 2 or stage not in REPAIR_STAGES:
            return lines
        suffixes = {
            "report_power_metric": f" -corner {tcl_literal(self.decks[0][0])}",
            "clock_tree_synthesis": " -dont_use_dummy_load",
        }
        return [line + suffixes.get(line.split(" ", 1)[0], "") for line in lines]

    def input_paths(self, stage: str) -> list[str]:
        """The files ``--resume`` must hash for ``stage`` beyond the run's own."""
        if stage not in REPAIR_STAGES:
            return []
        return [path for _, paths in self.decks for path in paths]

    def pinned(self, stage: str) -> dict[str, str | None]:
        """The run's first digests of the decks ``stage`` reads: every deck for
        a repair stage, else only ``pdk.corner``'s. Empty without repair."""
        if not self.decks:
            return {}
        read = self.decks if stage in REPAIR_STAGES else self.decks[:1]
        digests = dict(self.digests)
        return {path: digests[path] for _, paths in read for path in paths}

    def stage_digests(
        self, stage: str, liberty_paths: list[str]
    ) -> dict[str, str | None]:
        """The identity ``--resume`` keys ``stage`` on for each Liberty input. A
        pinned deck is not read again, so a cache hit cannot rest on other bytes
        than the report names."""
        digests = self.pinned(stage)
        for path in [*liberty_paths, *self.input_paths(stage)]:
            if path not in digests:
                # An unreadable file is the stage hash's own error to raise.
                with suppress(OSError):
                    digests[path] = liberty_identity(path)
        return digests

    def require_unchanged(self, paths: Iterable[str], reader: str) -> None:
        """Fail when a pinned deck among ``paths`` no longer holds the bytes it
        held before the first stage; ``reader`` names what reads it. A path
        that is not pinned is not checked."""
        digests = dict(self.digests)
        for path in dict.fromkeys(paths):
            if path in digests and liberty_identity(path) != digests[path]:
                raise PlaceAndRouteError(
                    f"{_FIELD}: Liberty deck '{path}' changed during the run "
                    f"(detected at {reader}), so the report could not name "
                    "what was read -- leave the decks in place and run again"
                )

    def _opening_includes(self, reader: str) -> AbstractContextManager[None]:
        """Fail a repair run whose engine, run for ``reader``, reports an
        include it could not open: that session timed without what it held."""
        if not self.decks:
            return nullcontext()
        return checked_output(partial(_require_opened_includes, reader))

    @contextmanager
    def _unchanged(self, paths: Iterable[str], reader: str) -> Iterator[None]:
        """:meth:`require_unchanged` before and after ``reader``'s engine runs,
        none of which may miss an include."""
        paths = list(paths)
        self.require_unchanged(paths, reader)
        with self._opening_includes(reader):
            yield
        self.require_unchanged(paths, reader)

    def unchanged_decks(self, stage: str) -> AbstractContextManager[None]:
        """Guard ``stage``'s engine run."""
        return self._unchanged(self.pinned(stage), f"the {stage} stage")

    def unchanged_sweep(
        self, corners: list[dict[str, str]], macros: list[dict[str, Any]] | None
    ) -> AbstractContextManager[None]:
        """Guard the post-route sweep over ``corners``: its grades join the
        route commit, which ``--resume`` hands back without reading a deck."""
        paths = _sweep_deck_paths(corners, macros) if self.decks else []
        return self._unchanged(paths, "the post-route corner sweep")

    @contextmanager
    def post_route_sessions(
        self,
        model_corners: list[dict[str, str]],
        macros: list[dict[str, Any]] | None,
    ) -> Iterator[None]:
        """Guard the post-route timing sessions, then check what they read:
        ``pdk.corner``'s decks and those of each corner given a timing model."""
        reader = "the post-route timing sessions"
        with self._opening_includes(reader):
            yield
        if self.decks:
            self.require_unchanged(
                [*self.decks[0][1], *_sweep_deck_paths(model_corners, macros)], reader
            )

    def response_fields(self, target_stage: str) -> dict[str, list[str] | None]:
        """``timing_repair.corners``: absent when the request named none,
        ``null`` when the run stopped before the first repair."""
        if not self.decks:
            return {}
        return {"corners": self.names if reaches_repair_stage(target_stage) else None}

    def stamp_provenance(
        self, provenance: dict[str, Any], target_stage: str
    ) -> dict[str, Any]:
        """``provenance`` naming the standard-cell decks the completed stages
        read: ``deck.content_hash`` and, past the first repair,
        ``repair_decks``. Never re-hashed here: a file replaced after its last
        use must show up in ``--check`` as drift."""
        if not self.decks:
            return provenance
        digests = dict(self.digests)
        deck = {**provenance["deck"], "content_hash": digests[self.decks[0][1][0]]}
        stamped = {**provenance, "deck": deck}
        if len(self.decks) > 1 and reaches_repair_stage(target_stage):
            stamped["repair_decks"] = {
                name: digests[paths[0]] for name, paths in self.decks[1:]
            }
        return stamped


NO_REPAIR_CORNERS = RepairCorners()


def _sweep_deck_paths(
    corners: list[dict[str, str]], macros: list[dict[str, Any]] | None
) -> list[str]:
    """The Liberty files the post-route sweep over ``corners`` reads."""
    return [
        path
        for corner in corners
        for path in (corner["path"], *extra_corner_liberties(corner, macros))
    ]


def _require_opened_includes(reader: str, stdout: str, stderr: str) -> None:
    if missing := engine_unopened_includes(stdout, stderr):
        raise PlaceAndRouteError(
            f"{_FIELD}: the engine could not open include_file '{missing[0]}' "
            f"at {reader}, so it timed without what that file held -- keep the "
            "file readable by the engine and run again"
        )


def _capture_digests(
    loaded: tuple[tuple[str, tuple[str, ...]], ...],
    required_cells: dict[str, list[RequiredMacroCell]],
) -> tuple[tuple[str, str | None], ...]:
    """The identity of every repair deck. Each ``include_file`` must open in the
    read that takes it: the engine only warns about one that does not, and an
    identity taken without the file would match itself for the rest of the
    run."""
    digests: dict[str, str | None] = {}
    for corner, paths in loaded:
        for path in paths:
            digests[path], missing = captured_identity(path)
            if missing:
                models = required_cells.get(path)
                reader = models[0].description if models else f"corner '{corner}'"
                raise PlaceAndRouteError(
                    f"{_FIELD}: include_file '{missing[0]}' cannot be opened from "
                    f"the working directory, in Liberty '{path}' for {reader}"
                )
    return tuple(digests.items())


def resolve_repair_corners(
    names: tuple[str, ...] | None,
    *,
    cell_library: str,
    pdk_info: dict[str, Any],
    corner: str,
    liberty_path: str,
    macros: list[dict[str, Any]],
    required_cells: dict[str, list[RequiredMacroCell]],
    io_views: IoViews | None = None,
) -> RepairCorners:
    """The decks for ``names`` plus the run's own ``corner``. A name the cell
    library does not ship, a missing signal macro model or an ``include_file``
    that cannot be opened is a request error."""
    if names is None:
        return NO_REPAIR_CORNERS
    ordered = repair_corner_names(names, corner)
    decks = repair_stdcell_decks(ordered[1:], cell_library, pdk_info)
    decks[corner] = liberty_path
    loaded = tuple(
        (
            name,
            (
                decks[name],
                *(io_views.liberties(name, PlaceAndRouteError) if io_views else []),
                *_sweep_macro_libs(macros, name, required_cells=required_cells),
            ),
        )
        for name in ordered
    )
    return RepairCorners(loaded, _capture_digests(loaded, required_cells))


def resolve_run_decks(
    checks: _RequestLevelChecks,
    pdk_info: dict[str, Any],
    corner: str,
    liberty_path: str,
    io_views: IoViews | None = None,
) -> tuple[list[str], list[dict[str, Any]], RepairCorners]:
    """``(macro_liberty_paths, sweep_corners, repair_corners)`` for a run at
    ``corner``, resolved before any stage: an unknown corner name, a macro
    ``lib`` with no entry for a corner, or a macro deck the engine cannot use
    is a request error here rather than after the route."""
    nominal = with_io_corner({"name": corner}, io_views, PlaceAndRouteError)
    macro_libs = extra_corner_liberties(nominal, checks.macros)
    swept = list_sweep_corners(
        checks.cell_library, pdk_info, PlaceAndRouteError, checks.sweep_corners
    )
    corners = [with_io_corner(c, io_views, PlaceAndRouteError) for c in swept]
    swept_libs = [
        path
        for entry in corners
        for path in extra_corner_liberties(entry, checks.macros)
    ]
    required_cells: dict[str, list[RequiredMacroCell]] = {}
    repair = resolve_repair_corners(
        checks.timing_margins.repair_corners,
        cell_library=checks.cell_library,
        pdk_info=pdk_info,
        corner=corner,
        liberty_path=liberty_path,
        macros=checks.macros,
        required_cells=required_cells,
        io_views=io_views,
    )
    check_output_transition_tables(
        macro_libs + swept_libs + repair.macro_paths, required_cells
    )
    return macro_libs, corners, repair
