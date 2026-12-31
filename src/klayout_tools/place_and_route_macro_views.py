"""Abstract LEF and Liberty timing models of the routed block (issues #11141,
#11290).

``request.macro_views: true`` makes a ``"route"``-stage run also write the
views a parent design needs to place the block as a hard macro, all naming
the cell after ``hdl_toplevel``:

- ``<hdl_toplevel>.abstract.lef`` (``write_abstract_lef``), written by the
  ``route`` stage's own session;
- ``<hdl_toplevel>.timing.lib`` (``write_timing_model``) at ``pdk.corner``.
  The ``route`` session checkpoints its global-routing estimate of it as
  ``<hdl_toplevel>.timing-estimate.lib``; the reported file is published from
  that checkpoint or, with ``post_route_spef``, written by the ``read_spef``
  session, so an estimate is never presented as a post-route model;
- ``<hdl_toplevel>.timing_models/<hdl_toplevel>__<corner>.lib``, one per
  corner ``pdk.sweep_corners`` covers, each from its own single-corner session
  (:mod:`klayout_tools.place_and_route_macro_models`). The file stem is the
  ``library`` it declares, so ``klt liberty check`` accepts it; together they
  are the ``{corner: path}`` map a parent's ``macros[].lib`` takes. The
  directory is this design's alone
  (:mod:`klayout_tools.place_and_route_macro_files`).

This module is the plan (which session writes what, where), the finishing of
each written file, its check against the abstract LEF, and the report /
``--check`` side. See "Abstract LEF and timing model of the routed block" in
``docs/cli/place-and-route.md``.

Without the field nothing here adds a script line or a response key.
"""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Mapping
from contextlib import suppress
from typing import TYPE_CHECKING, Any, NamedTuple

from ._provenance import content_hash
from ._report_verify import get_path, hash_check
from ._tcl import tcl_literal
from .lef_header import read_lef_header
from .liberty_parse import LibertyParseError, parse_liberty_text
from .place_and_route_base import PlaceAndRouteError
from .place_and_route_macro_files import (
    CORNER_LIB_SEPARATOR,
    corner_lib_dir,
    corner_lib_path,
    corner_lib_paths,
    is_corner_name,
    view_paths,
)
from .place_and_route_macro_lib import delay_only_output_arc_findings

if TYPE_CHECKING:
    from .place_and_route_clock import ClockConstraints

#: ``macro_views.parasitics_source`` values.
PARASITICS_SPEF = "post_route_spef"
PARASITICS_ESTIMATE = "global_routing_estimate"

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

#: ``write_timing_model`` states the cell's ``area`` with no terminating
#: ``;`` (OpenROAD 26Q3-1510, live), which the strict Liberty reader behind
#: ``klt liberty check`` refuses; every later attribute would be swallowed.
_AREA_UNTERMINATED_RE = re.compile(
    rb"^([ \t]*area[ \t]*:[ \t]*[-+0-9.eE]+)[ \t]*$", re.M
)


def validate_macro_views(value: Any) -> bool:
    """Optional ``request.macro_views``: a boolean, omitted meaning ``False``."""
    if value is None:
        return False
    if not isinstance(value, bool):
        raise PlaceAndRouteError("request.macro_views must be a boolean")
    return value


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


def require_view(path: str) -> None:
    """Fail when OpenROAD reported success but wrote no file at ``path``."""
    if not os.path.isfile(path):
        raise PlaceAndRouteError(
            "request.macro_views: OpenROAD reported success but wrote no "
            f"file at '{path}'"
        )


def finalize_timing_model(path: str, lef_path: str, cell_name: str) -> None:
    """Rewrite the timing model OpenROAD wrote at ``path`` into the file the
    report hashes: run-dependent header text removed (as for the LEF), the
    ``area`` attribute terminated, and a ``pg_pin`` group for each power or
    ground pin the abstract LEF declares and the model lacks --
    ``write_timing_model`` writes the signal pins only, so without them the
    two views disagree on the cell's pin set."""
    with open(path, "rb") as handle:
        original = handle.read()
    text = original
    for pattern, replacement in _RUN_DEPENDENT_TEXT["lib"]:
        text = pattern.sub(replacement, text)
    text = _AREA_UNTERMINATED_RE.sub(rb"\1;", text)
    missing = _missing_power_pins(text, path, lef_path, cell_name)
    if missing:
        opener = re.compile(
            rb'^([ \t]*cell[ \t]*\([ \t]*"?'
            + re.escape(cell_name.encode())
            + rb'"?[ \t]*\)[ \t]*\{[ \t]*\n)',
            re.M,
        )
        groups = "".join(
            f"    pg_pin({name}) {{\n      pg_type : {pg_type};\n    }}\n"
            for name, pg_type in missing
        )
        text = opener.sub(lambda match: match.group(1) + groups.encode(), text, 1)
    if text != original:
        with open(path, "wb") as handle:
            handle.write(text)


def _publish_estimate(source: str, path: str, lef_path: str, cell_name: str) -> None:
    """Publish a finished copy, preserving the committed route estimate."""
    temporary = f"{path}.tmp"
    try:
        shutil.copyfile(source, temporary)
        finalize_timing_model(temporary, lef_path, cell_name)
        os.replace(temporary, path)
    except OSError as exc:
        with suppress(OSError):
            os.unlink(temporary)
        raise PlaceAndRouteError(
            f"request.macro_views: could not publish the estimated model at "
            f"'{path}': {exc}"
        ) from exc


def _missing_power_pins(
    text: bytes, path: str, lef_path: str, cell_name: str
) -> list[tuple[str, str]]:
    """``(pin, pg_type)`` for each ``USE POWER``/``USE GROUND`` pin of the
    LEF ``MACRO cell_name`` that the Liberty ``cell`` does not declare, in
    LEF order. A LEF or model this cannot read adds nothing: the check
    (:func:`check_timing_model`) reports the mismatch instead."""
    try:
        macro = next(
            (m for m in read_lef_header(lef_path)["macros"] if m["name"] == cell_name),
            None,
        )
        library = parse_liberty_text(
            text.decode("utf-8", errors="replace"), source=path
        )
    except (OSError, LibertyParseError):
        return []
    if macro is None:
        return []
    declared = {
        group.args[0]
        for cell in library.children("cell")
        if cell.args and cell.args[0] == cell_name
        for group in cell.groups
        if group.args and group.kind in ("pin", "pg_pin")
    }
    return [
        (pin["name"], "primary_power" if pin["use"] == "POWER" else "primary_ground")
        for pin in macro["pins"]
        if pin["use"] in ("POWER", "GROUND") and pin["name"] not in declared
    ]


def check_timing_model(path: str, lef_path: str) -> dict[str, Any]:
    """``klt liberty check <path> --lef <lef_path>`` on an emitted model, plus
    the output-transition-table check a parent runs on ``macros[].lib``
    (issue #10204): ``{"status", "finding_count", "findings": [{"code",
    "message"}]}``. A parent consumes these files, so a defect is better
    named here than as its ``ORD-2001`` or ``SIGSEGV``."""
    from .liberty_check import check_liberty  # local: only this check needs it

    report = check_liberty([path], lef=lef_path)
    findings = [
        {"code": found["code"], "message": found["message"]}
        for found in report["findings"]
    ]
    findings.extend(
        {"code": "output_transition_table_missing", "message": line.strip()}
        for line in delay_only_output_arc_findings([path])
    )
    return {
        "status": "fail" if findings else "pass",
        "finding_count": len(findings),
        "findings": findings,
    }


def check_warnings(models: list[dict[str, Any]]) -> list[str]:
    """One ``warnings[]`` entry per emitted model whose check found something;
    a model without a ``corner`` is ``macro_views.lib``. The run still
    succeeds -- OpenROAD reads its own output -- but the verdict must not sit
    unnoticed in the report."""
    warnings = []
    for model in models:
        check = model["liberty_check"]
        if check["status"] == "pass":
            continue
        corner = model.get("corner")
        which, where = (
            (f"for corner '{corner}'", "timing_models[]")
            if corner is not None
            else ("at pdk.corner", "lib")
        )
        found = "; ".join(f"{f['code']}: {f['message']}" for f in check["findings"])
        warnings.append(
            f"macro_views: the timing model written {which} has "
            f"{check['finding_count']} finding(s) against the abstract LEF: "
            f"{found}. See macro_views.{where}.liberty_check."
        )
    return warnings


class MacroViews(NamedTuple):
    """One run's macro-view plan: what each OpenROAD session has to write."""

    requested: bool
    output_dir: str
    hdl_toplevel: str
    post_route_spef: bool
    #: The sweep, each entry ``{"name", "path"}`` (:func:`list_sweep_corners`):
    #: the corners a timing model is written for, in this order.
    corners: list[dict[str, str]]
    #: The run's clock constraints, for what a model must not carry.
    clocks: ClockConstraints | None = None

    @property
    def clean_run_corner(self) -> bool:
        """Whether the ``pdk.corner`` model needs a session of its own: the
        stage and ``read_spef`` sessions apply constraints a model must not
        carry (:attr:`ClockConstraints.taints_timing_models`)."""
        return self.clocks is not None and self.clocks.taints_timing_models

    def _write_timing_model(self, library_name: str, path: str) -> str:
        cell = tcl_literal(self.hdl_toplevel)
        return (
            f"write_timing_model -library_name {tcl_literal(library_name)} "
            f"-cell_name {cell} {tcl_literal(path)}"
        )

    def _estimate_path(self) -> str:
        return os.path.join(self.output_dir, f"{self.hdl_toplevel}.timing-estimate.lib")

    def _timing_model_line(self, path: str) -> str:
        # The library is the stem of the reported file (``<top>.timing``), as
        # `klt liberty check` requires, also when ``path`` is the estimate it
        # is published from; the cell stays ``<top>``.
        reported = view_paths(self.output_dir, self.hdl_toplevel)["lib"]
        return self._write_timing_model(
            os.path.splitext(os.path.basename(reported))[0], path
        )

    def corner_library_name(self, corner: str) -> str:
        """The ``library`` a per-corner model declares: its own file stem."""
        return f"{self.hdl_toplevel}{CORNER_LIB_SEPARATOR}{corner}"

    def corner_timing_model_line(self, corner: str) -> str:
        return self._write_timing_model(
            self.corner_library_name(corner),
            corner_lib_path(self.output_dir, self.hdl_toplevel, corner),
        )

    def run_corner_model_line(self) -> str:
        """``write_timing_model`` for the clean ``pdk.corner`` session: the
        reported file after ``read_spef``, else the estimate. Removes it first
        (``--resume`` skips :meth:`discard_stale`)."""
        reported = view_paths(self.output_dir, self.hdl_toplevel)["lib"]
        path = reported if self.post_route_spef else self._estimate_path()
        _discard(path)
        return self._timing_model_line(path)

    def stage_lines(self, stage: str) -> list[str]:
        """Tcl appended to ``stage``'s script, after its ``write_db``:
        ``write_timing_model`` rearranges the session's clock constraints
        while it works, so it must not precede a report or the checkpoint."""
        if not self.requested or stage != "route":
            return []
        path = view_paths(self.output_dir, self.hdl_toplevel)["lef"]
        lines = [f"write_abstract_lef {tcl_literal(path)}"]
        if not self.clean_run_corner:
            lines.append(self._timing_model_line(self._estimate_path()))
        return lines

    def spef_lines(self) -> list[str]:
        """Tcl appended to the ``read_spef`` session. Removes any earlier
        timing model first, so the one reported is the one that session wrote."""
        if not self.requested:
            return []
        path = view_paths(self.output_dir, self.hdl_toplevel)["lib"]
        _discard(path)
        return [] if self.clean_run_corner else [self._timing_model_line(path)]

    def stage_artifacts(self, stage: str) -> list[str]:
        """File names ``--resume`` needs on disk to reuse ``stage``: the views
        a stage session writes. The per-corner models (and a
        :attr:`clean_run_corner` one) are written after the stages, like the
        ``read_spef`` session's model, so ``--resume`` regenerates them rather
        than requiring them."""
        if not self.requested or stage != "route":
            return []
        lef = os.path.basename(view_paths(self.output_dir, self.hdl_toplevel)["lef"])
        if self.clean_run_corner:
            return [lef]
        return [lef, os.path.basename(self._estimate_path())]

    def discard_stale(self, stage: str) -> None:
        """Before ``route`` runs, drop an earlier run's views, requested or
        not: left beside a new routed block they would describe the old one.
        That includes a per-corner model for a corner this run does not
        sweep."""
        if stage == "route":
            for path in view_paths(self.output_dir, self.hdl_toplevel).values():
                _discard(path)
            _discard(self._estimate_path())
            self._discard_corner_models()

    def _discard_corner_models(self) -> None:
        for path in corner_lib_paths(self.output_dir, self.hdl_toplevel):
            _discard(path)
        with suppress(OSError):  # absent, or holds files that are not models
            os.rmdir(corner_lib_dir(self.output_dir, self.hdl_toplevel))

    def claim_corner_models(self) -> None:
        """Before the per-corner sessions run: remove every model an earlier
        run of this design wrote, so a model found afterwards is this
        invocation's (``--resume`` skips :meth:`discard_stale`), and make the
        directory the sessions write into."""
        for corner in self.corners:
            if not is_corner_name(corner["name"]):
                raise PlaceAndRouteError(
                    f"request.macro_views: corner name '{corner['name']}' cannot "
                    "be part of a timing model's file name"
                )
        self._discard_corner_models()
        if not self.corners:
            return
        models = corner_lib_dir(self.output_dir, self.hdl_toplevel)
        try:
            os.makedirs(models, exist_ok=True)
        except OSError as exc:
            raise PlaceAndRouteError(
                f"request.macro_views: could not create '{models}': {exc}"
            ) from exc

    def run_corner_model(self, target_stage: str) -> dict[str, Any] | None:
        """``macro_views.lib``: the ``pdk.corner`` model, finished and checked
        like the per-corner ones; ``None`` unless the views were requested and
        ``route`` was reached. Without ``post_route_spef`` it is published from
        the ``route`` session's estimate, which is left as written."""
        if not self.requested or target_stage != "route":
            return None
        paths = view_paths(self.output_dir, self.hdl_toplevel)
        require_view(paths["lef"])
        if self.post_route_spef:
            require_view(paths["lib"])
            finalize_timing_model(paths["lib"], paths["lef"], self.hdl_toplevel)
        else:
            estimate = self._estimate_path()
            require_view(estimate)
            _publish_estimate(estimate, paths["lib"], paths["lef"], self.hdl_toplevel)
        return {
            "path": paths["lib"],
            "content_hash": content_hash(paths["lib"]),
            "liberty_check": check_timing_model(paths["lib"], paths["lef"]),
        }

    def warnings(
        self,
        spef_sta: Mapping[str, Any] | None,
        timing_models: list[dict[str, Any]] | None = None,
        run_corner: dict[str, Any] | None = None,
    ) -> list[str]:
        """``warnings[]`` entries: incomplete SPEF annotation behind the
        models, and each model that failed its check."""
        if not self.requested:
            return []
        incomplete = [
            "macro_views: the timing models were written from read_spef "
            "sessions with incomplete annotation, so they are not complete "
            "post-route measurements; see spef_sta.annotation_warning."
        ] * bool(spef_sta and not spef_sta["annotation_complete"])
        models = [run_corner] if run_corner else []
        return [*incomplete, *check_warnings([*models, *(timing_models or [])])]

    def response_fields(
        self,
        target_stage: str,
        liberty_corner: str,
        timing_models: list[dict[str, Any]] | None = None,
        run_corner: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """The additive ``macro_views`` response key: absent when the views
        were not requested, ``null`` when ``route`` was not reached."""
        if not self.requested:
            return {}
        if target_stage != "route":
            return {"macro_views": None}
        assert run_corner is not None  # `run_corner_model` at "route"
        lef_path = view_paths(self.output_dir, self.hdl_toplevel)["lef"]
        _strip_run_dependent_text(lef_path, "lef")
        block: dict[str, Any] = {
            "cell_name": self.hdl_toplevel,
            "lef": {"path": lef_path, "content_hash": content_hash(lef_path)},
            "lib": run_corner,
        }
        block["liberty_corner"] = liberty_corner
        block["parasitics_source"] = (
            PARASITICS_SPEF if self.post_route_spef else PARASITICS_ESTIMATE
        )
        block["timing_models"] = list(timing_models or [])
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
    ``portable_paths`` report checks the same way as any other. A report
    from before ``timing_models`` (issue #11290) checks as it did.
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
    models = get_path(recorded, ("timing_models",))
    if models is None:
        return entries
    if not isinstance(models, list):
        return [*entries, hash_check(f"{prefix}macro_views.timing_models", None, None)]
    for model in models:
        corner = get_path(model, ("corner",)) if isinstance(model, dict) else None
        # A corner that is not a plain name cannot be turned into a path.
        model_path: str | None = (
            corner_lib_path(unit_dir, hdl_toplevel, corner)
            if is_corner_name(corner)
            else None
        )
        entry = hash_check(
            f"{prefix}macro_views.timing_models[{corner}].lib.content_hash",
            get_path(model, ("lib", "content_hash")),
            content_hash(model_path),
        )
        if model_path is not None:
            entry["file"] = os.path.relpath(model_path, request_dir)
        entries.append(entry)
    return entries
