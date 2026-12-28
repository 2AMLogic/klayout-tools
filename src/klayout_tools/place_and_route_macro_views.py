"""Abstract LEF and Liberty timing model of the routed block (issue #11141).

``request.macro_views: true`` makes a ``"route"``-stage run also write the two
views a parent design needs to place the block as a hard macro:
``<hdl_toplevel>.abstract.lef`` (``write_abstract_lef``) and
``<hdl_toplevel>.timing.lib`` (``write_timing_model``), both naming the block
after ``hdl_toplevel``. The route session writes the LEF and checkpoints
its global-routing timing model. The final Liberty comes from that
checkpoint or, with ``post_route_spef``, from the ``read_spef`` session.
See "Macro views" in ``docs/cli/place-and-route.md``.

Without the field nothing here adds a script line or a response key.
"""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Mapping
from contextlib import suppress
from typing import Any, NamedTuple

from ._provenance import content_hash
from ._report_verify import get_path, hash_check
from ._tcl import tcl_literal
from .place_and_route_base import PlaceAndRouteError

#: ``macro_views.parasitics_source`` values.
PARASITICS_SPEF = "post_route_spef"
PARASITICS_ESTIMATE = "global_routing_estimate"

#: View key (as in the response and ``request.macros[]``) -> file name suffix.
_SUFFIXES = {"lef": ".abstract.lef", "lib": ".timing.lib"}

#: Header text that varies from run to run, removed before a view is hashed:
#: without this a re-run of an unchanged block would report drift.
_RUN_DEPENDENT_TEXT = {
    "lef": ((re.compile(rb"^[ \t]*#[^\n]*\n", re.M), b""),),
    "lib": (
        (re.compile(rb"^[ \t]*(?:date|revision)[ \t]*:[^\n]*\n", re.M), b""),
        (re.compile(rb'^([ \t]*comment[ \t]*:[ \t]*)"[^"\n]*"', re.M), rb'\1""'),
        (re.compile(rb"^[ \t]*/\*[^\n]*?\*/[ \t]*\n", re.M), b""),
    ),
}


def validate_macro_views(value: Any) -> bool:
    """Optional ``request.macro_views``: a boolean, omitted meaning ``False``."""
    if value is None:
        return False
    if not isinstance(value, bool):
        raise PlaceAndRouteError("request.macro_views must be a boolean")
    return value


def view_paths(directory: str, hdl_toplevel: str) -> dict[str, str]:
    """Where a run writing into ``directory`` puts each view."""
    return {
        key: os.path.join(directory, f"{hdl_toplevel}{suffix}")
        for key, suffix in _SUFFIXES.items()
    }


def _discard(path: str) -> None:
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise PlaceAndRouteError(
            f"could not remove the stale macro view '{path}': {exc}"
        ) from exc


def _strip_run_dependent_text(path: str, key: str) -> None:
    """Rewrite ``path`` without its run-dependent header text, if it has any."""
    with open(path, "rb") as handle:
        original = handle.read()
    text = original
    for pattern, replacement in _RUN_DEPENDENT_TEXT[key]:
        text = pattern.sub(replacement, text)
    if text != original:
        with open(path, "wb") as handle:
            handle.write(text)


def _publish_estimate(source: str, path: str) -> None:
    """Publish a normalized copy, preserving the committed route estimate."""
    temporary = f"{path}.tmp"
    try:
        shutil.copyfile(source, temporary)
        _strip_run_dependent_text(temporary, "lib")
        os.replace(temporary, path)
    except OSError as exc:
        with suppress(OSError):
            os.unlink(temporary)
        raise PlaceAndRouteError(
            f"request.macro_views: could not publish the estimated model at "
            f"'{path}': {exc}"
        ) from exc


class MacroViews(NamedTuple):
    """One run's macro-view plan: what each OpenROAD session has to write."""

    requested: bool
    output_dir: str
    hdl_toplevel: str
    post_route_spef: bool

    def _estimate_path(self) -> str:
        return os.path.join(self.output_dir, f"{self.hdl_toplevel}.timing-estimate.lib")

    def _timing_model_line(self, path: str) -> str:
        name = tcl_literal(self.hdl_toplevel)
        return (
            f"write_timing_model -library_name {name} -cell_name {name} "
            f"{tcl_literal(path)}"
        )

    def stage_lines(self, stage: str) -> list[str]:
        """Tcl appended to ``stage``'s script, after its ``write_db``:
        ``write_timing_model`` rearranges the session's clock constraints
        while it works, so it must not precede a report or the checkpoint."""
        if not self.requested or stage != "route":
            return []
        path = view_paths(self.output_dir, self.hdl_toplevel)["lef"]
        return [
            f"write_abstract_lef {tcl_literal(path)}",
            self._timing_model_line(self._estimate_path()),
        ]

    def spef_lines(self) -> list[str]:
        """Tcl appended to the ``read_spef`` session. Removes any earlier
        timing model first, so the one reported is the one that session wrote."""
        if not self.requested:
            return []
        path = view_paths(self.output_dir, self.hdl_toplevel)["lib"]
        _discard(path)
        return [self._timing_model_line(path)]

    def stage_artifacts(self, stage: str) -> list[str]:
        """File names ``--resume`` needs on disk to reuse ``stage``."""
        if not self.requested or stage != "route":
            return []
        paths = view_paths(self.output_dir, self.hdl_toplevel)
        return [
            os.path.basename(paths["lef"]),
            os.path.basename(self._estimate_path()),
        ]

    def discard_stale(self, stage: str) -> None:
        """Before ``route`` runs, drop an earlier run's views, requested or
        not: left beside a new routed block they would describe the old one."""
        if stage == "route":
            for path in view_paths(self.output_dir, self.hdl_toplevel).values():
                _discard(path)
            _discard(self._estimate_path())

    def warnings(self, spef_sta: Mapping[str, Any] | None) -> list[str]:
        if not self.requested or not spef_sta or spef_sta["annotation_complete"]:
            return []
        return [
            "macro_views: the timing model was written from a read_spef session "
            "with incomplete annotation, so it is not a complete post-route "
            "measurement; see spef_sta.annotation_warning."
        ]

    def response_fields(self, target_stage: str, liberty_corner: str) -> dict[str, Any]:
        """The additive ``macro_views`` response key: absent when the views
        were not requested, ``null`` when ``route`` was not reached."""
        if not self.requested:
            return {}
        if target_stage != "route":
            return {"macro_views": None}
        block: dict[str, Any] = {"cell_name": self.hdl_toplevel}
        for key, path in view_paths(self.output_dir, self.hdl_toplevel).items():
            use_estimate = key == "lib" and not self.post_route_spef
            source = self._estimate_path() if use_estimate else path
            if not os.path.isfile(source):
                raise PlaceAndRouteError(
                    "request.macro_views: OpenROAD reported success but wrote no "
                    f"file at '{source}'"
                )
            if use_estimate:
                _publish_estimate(source, path)
            else:
                _strip_run_dependent_text(path, key)
            block[key] = {"path": path, "content_hash": content_hash(path)}
        block["liberty_corner"] = liberty_corner
        block["parasitics_source"] = (
            PARASITICS_SPEF if self.post_route_spef else PARASITICS_ESTIMATE
        )
        return {"macro_views": block}


def check_entries(
    report_unit: Mapping[str, Any],
    unit_dir: str,
    hdl_toplevel: str,
    request_dir: str,
    *,
    prefix: str = "",
) -> list[dict[str, Any]]:
    """Cheap ``--check`` entries re-hashing the views ``report_unit`` (a report,
    or one of its ``corner_runs[]``) records; none when it records no views.

    Each file is looked for where this request writes it (``unit_dir``), so a
    ``portable_paths`` report checks the same way as any other.
    """
    recorded = report_unit.get("macro_views")
    if recorded is None:
        return []
    entries = []
    for key, path in view_paths(unit_dir, hdl_toplevel).items():
        entry = hash_check(
            f"{prefix}macro_views.{key}.content_hash",
            get_path(recorded, (key, "content_hash")),
            content_hash(path),
        )
        entry["file"] = os.path.relpath(path, request_dir)
        entries.append(entry)
    return entries
