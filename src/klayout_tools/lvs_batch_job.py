"""The job half of ``klt lvs --backend batch`` (issue #10076): what is
uploaded and what runs.

Split out of :mod:`klayout_tools.lvs_batch`, which owns the entry point, the
backend selection and the transport calls, so each file stays under the
per-file size ratchet. Here: the job's constants and error class, the check
that the request has the shape the first route carries, :func:`package` (the
git-tracked input tree and the runner's ``request.json``) and
:func:`build_job_spec`. The collected report's half is
:mod:`klayout_tools.lvs_batch_report`.
"""

from __future__ import annotations

import math
import os
from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple

from . import _batch_common, _batch_tree, sim_batch
from .lvs_base import LvsError
from .lvs_netgen_includes import library_includes

BACKEND_ENV = "KLT_LVS_BACKEND"

#: Default ``--batch-timeout-s``: 50 minutes, so the default job (timeout plus
#: the batch overhead) fits the fleet's default 3600 s whole-job ceiling.
DEFAULT_TIMEOUT_S = 3000.0

BATCH_TREE_FILENAME = "tree.tar.gz"
BATCH_REQUEST_FILENAME = "request.json"
BATCH_JOB_TOOL = "klayout"

#: The request shape the first route carries (issue #10076): the
#: inline-extraction layout form against a gate-level Verilog reference, on
#: the KLayout comparer. Every other shape is refused before submission.
SUPPORTED_ENGINE = "klayout"
SUPPORTED_REFERENCE_FORM = "gate-level-verilog"

#: ``(section, key)`` request fields naming one input file, and a list of
#: input files: each must be a git-tracked file under the batch root, and is
#: sent to the runner root-relative.
INPUT_FILE_FIELDS = (
    ("layout", "file"),
    ("layout", "def_pins"),
    ("reference", "netlist"),
)
INPUT_FILE_LIST_FIELDS = (
    ("layout", "abstract_cell_lef"),
    ("reference", "pin_order_files"),
)
#: List-shaped fields the local parser reads *only* as a non-empty list of
#: paths (a bare string or an empty list is a request error there, so it is
#: one here, before any S3 write), with the local parser's own message. The
#: other list fields (``abstract_cell_lef``) also take a bare string.
LIST_ONLY_FIELDS = {
    ("reference", "pin_order_files"): (
        "request.reference.pin_order_files must be a non-empty list of "
        ".spice/.cdl path strings -- omit the key entirely to resolve pin "
        "orders from request.reference.library alone"
    ),
}
#: List fields naming a SPICE library the compare reads through its
#: ``.include`` directives: each included file is an input too, so it must be
#: uploaded for the runner to pin the same closure a local run does.
LIBRARY_FIELDS = (("reference", "pin_order_files"),)
#: ``(section, key)`` request fields the runner cannot honour, with why.
REFUSED_FIELDS = {
    ("reference", "pdk_root"): (
        "names a PDK install on this host; the runner resolves its own "
        "(name reference.pdk to pick its variant)"
    ),
    ("options", "keep_extracted"): (
        "writes the extracted netlist under the request's checkout, which "
        "stays on the runner -- the report binds the original stream, so no "
        "intermediate SPICE is needed"
    ),
}
#: Request fields applied on this host, so never sent: ``portable_paths``
#: rewrites the collected report here, where the checkout exists, and
#: ``batch`` is the caller-side job knobs.
CALLER_SIDE_FIELDS = ("portable_paths", "batch")

_NO_FALLBACK = "(no local fallback: the compare was not run on this host)"


class LvsBatchError(LvsError):
    """An :class:`~klayout_tools.lvs_base.LvsError` that also carries a
    machine-readable ``code``, the batch job id and the transport's
    ``details``, as :class:`~klayout_tools.drc_batch.DrcBatchError` does on
    the DRC batch path."""

    def __init__(
        self,
        message: str = "",
        code: str | None = None,
        job_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.job_id = job_id
        self.details = {**(details or {}), **({"job_id": job_id} if job_id else {})}


def _abs(path: str, base_dir: str) -> str:
    return path if os.path.isabs(path) else os.path.join(base_dir, path)


def _section(request: dict[str, Any], name: str) -> dict[str, Any]:
    value = request.get(name)
    if not isinstance(value, dict):
        raise LvsBatchError(f"request.{name} must be a JSON object")
    return value


def _check_shape(request: dict[str, Any]) -> None:
    """Refuse what the route cannot reproduce, naming the field."""
    engine = request.get("engine", SUPPORTED_ENGINE)
    if engine != SUPPORTED_ENGINE:
        raise LvsBatchError(
            f"engine '{engine}' cannot apply to --backend batch: the route "
            f"carries engine '{SUPPORTED_ENGINE}' only -- use --backend local"
        )
    layout = _section(request, "layout")
    reference = _section(request, "reference")
    if "netlist" in layout:
        raise LvsBatchError(
            "layout.netlist cannot apply to --backend batch: the route exists "
            "for the long inline extraction of layout.file, and binds the "
            "report to the original stream. Compare a pre-extracted netlist "
            "with --backend local (its compare is short)"
        )
    if not isinstance(layout.get("file"), str) or not layout["file"]:
        raise LvsBatchError("--backend batch requires a layout.file request")
    if not layout.get("deck"):
        # The collected report's deck binding is checked against this name.
        raise LvsBatchError("request.layout.deck is required when layout.file is given")
    if reference.get("netlist") is None:
        raise LvsBatchError("request.reference.netlist is required")
    form = reference.get("form", "plain-element")
    if form != SUPPORTED_REFERENCE_FORM:
        raise LvsBatchError(
            f"reference.form '{form}' cannot apply to --backend batch: the "
            f"route carries '{SUPPORTED_REFERENCE_FORM}' only (the routed "
            "block compared against its gate-level netlist) -- use "
            "--backend local"
        )
    options = request.get("options")
    if options is not None and not isinstance(options, dict):
        raise LvsBatchError("request.options must be a JSON object")
    refused = [
        f"{section}.{key} ({why})"
        for (section, key), why in REFUSED_FIELDS.items()
        if (request.get(section) or {}).get(key) is not None
    ]
    if refused:
        raise LvsBatchError(
            f"{', '.join(refused)} cannot apply to --backend batch: each "
            "names something on this host the runner cannot see or return. "
            "Omit the listed fields or use --backend local"
        )
    if reference.get("library") and not reference.get("pdk"):
        raise LvsBatchError(
            "reference.library needs reference.pdk on --backend batch: it "
            "selects the runner image's PDK variant, whose own install "
            "resolves the library's pin order. Name reference.pin_order_files "
            "instead for a pin-order library tracked in the checkout"
        )


def package(
    request: dict[str, Any],
    base_dir: str,
    *,
    batch_root: str | None,
    include: Sequence[str],
    exclude: Sequence[str],
    max_bytes: int | None = None,
) -> tuple[_batch_tree.TrackedTree, dict[str, Any]]:
    """Validate ``request`` (a ``klt lvs`` request document) and select the
    input tree, **without** building the archive. Returns the tree and the
    runner request: every input path made root-relative, caller-side fields
    (:data:`CALLER_SIDE_FIELDS`) dropped."""
    return stage(
        request,
        base_dir,
        batch_root=batch_root,
        include=include,
        exclude=exclude,
        max_bytes=max_bytes,
    )[:2]


class Staged(NamedTuple):
    """What :func:`stage` selected: the input ``tree``, the ``request`` the
    runner receives, the caller's ``spellings`` of its input paths and, per
    library in :data:`LIBRARY_FIELDS`, the root-relative ``includes`` its
    ``.include`` closure pulls in."""

    tree: _batch_tree.TrackedTree
    request: dict[str, Any]
    spellings: dict[str, str]
    includes: dict[str, tuple[str, ...]]


class _Inputs:
    """Request input paths resolved against one batch root: each must be a
    git-tracked file under the root that the include / exclude globs keep."""

    def __init__(
        self, base_dir: str, root: str, tracked: set[str], chosen: set[str]
    ) -> None:
        self.base_dir, self.root = base_dir, root
        self.tracked, self.chosen = tracked, chosen

    def path(self, path: str, what: str) -> str:
        """``path`` as a root-relative POSIX path."""
        if not isinstance(path, str) or not path:
            raise LvsBatchError(f"{what} must be a non-empty path string")
        rel = _batch_tree.relative_tracked(
            _abs(path, self.base_dir),
            self.root,
            self.tracked,
            what=what,
            flag="",
            err_cls=LvsBatchError,
        )
        _batch_tree.require_selected(rel, self.chosen, what=what, err_cls=LvsBatchError)
        return rel

    def closure(self, rel: str) -> tuple[str, ...]:
        """The files the pin-order library ``rel`` pulls in through its
        ``.include`` directives, resolved as a local run resolves them: each
        must be tracked under the root and selected, or the runner would read
        a different closure."""
        path = os.path.join(self.root, rel)
        try:
            with open(path, "rb") as handle:
                text = handle.read()
        except OSError as exc:
            raise LvsBatchError(
                f"could not read pin-order library {path}: {exc}"
            ) from exc
        found: list[str] = []
        for record in library_includes(path, text):
            if record.get("sha256") is None:
                continue  # `$VAR`, not found, unreadable: no file to upload
            member = self.path(record["path"], f"pin-order include of {rel}")
            if member not in found:
                found.append(member)
        return tuple(found)


def _list_value(section: str, key: str, given: Any) -> list[Any] | None:
    """The list a list-shaped request field names (a bare string is one
    entry, except where :data:`LIST_ONLY_FIELDS` says the local parser refuses
    it), or ``None`` for a field that is omitted."""
    only = LIST_ONLY_FIELDS.get((section, key))
    if given is None or (not given and only is None):
        return None
    if only is not None and (not isinstance(given, list) or not given):
        raise LvsBatchError(only)
    value = [given] if isinstance(given, str) else given
    if not isinstance(value, list):
        raise LvsBatchError(
            f"request.{section}.{key} must be a path string or a list of path strings"
        )
    return value


def _stage_inputs(
    request: dict[str, Any], runner_request: dict[str, Any], inputs: _Inputs
) -> tuple[dict[str, str], dict[str, tuple[str, ...]]]:
    """Make every input path field of ``runner_request`` root-relative.
    Returns the caller's spelling of each path and each library's includes."""
    spellings: dict[str, str] = {}
    includes: dict[str, tuple[str, ...]] = {}
    for section, key in INPUT_FILE_FIELDS:
        value = (request.get(section) or {}).get(key)
        if value is not None:
            rel = inputs.path(value, f"request.{section}.{key}")
            runner_request[section][key] = rel
            spellings[rel] = value
    for section, key in INPUT_FILE_LIST_FIELDS:
        value = _list_value(section, key, (request.get(section) or {}).get(key))
        if value is None:
            continue
        rels = [inputs.path(item, f"request.{section}.{key}") for item in value]
        runner_request[section][key] = rels
        spellings.update(zip(rels, value, strict=True))
        if (section, key) in LIBRARY_FIELDS:
            includes.update({rel: inputs.closure(rel) for rel in rels})
    return spellings, includes


def stage(
    request: dict[str, Any],
    base_dir: str,
    *,
    batch_root: str | None,
    include: Sequence[str],
    exclude: Sequence[str],
    max_bytes: int | None = None,
) -> Staged:
    """:func:`package`, plus ``{root-relative: as the caller spelled it}`` for
    every input path field -- the spelling the report's request echoes are
    restored to (:func:`klayout_tools.lvs_batch_report.bind_to_caller`) -- and
    each pin-order library's include closure (:data:`LIBRARY_FIELDS`), which
    must be uploaded for the runner to read what a local run reads. A bare
    string in a list-shaped field names one file, as the local parser reads
    it (except where :data:`LIST_ONLY_FIELDS` says it does not); the runner
    always receives the list form."""
    _check_shape(request)
    layout = _abs(request["layout"]["file"], base_dir)
    if not os.path.isfile(layout):
        raise LvsBatchError(f"layout file not found: {layout}")
    root = _batch_tree.resolve_root(
        layout, batch_root, what="layout", err_cls=LvsBatchError
    )
    files = _batch_tree.tracked_files(root, err_cls=LvsBatchError)
    selected = _batch_tree.select_files(files, include, exclude)
    runner_request = {
        key: (dict(value) if isinstance(value, dict) else value)
        for key, value in request.items()
        if key not in CALLER_SIDE_FIELDS
    }
    inputs = _Inputs(base_dir, root, set(files), set(selected))
    spellings, includes = _stage_inputs(request, runner_request, inputs)
    tree = _batch_tree.measure_tree_within_cap(
        root,
        selected,
        err_cls=LvsBatchError,
        max_bytes=max_bytes,
        select_hint="the layout, the reference, the pin-order library and its "
        "includes, and the abstraction LEF",
    )
    return Staged(tree, runner_request, spellings, includes)


def pinned_inputs(
    runner_request: dict[str, Any],
    includes: Mapping[str, Sequence[str]] | None = None,
) -> dict[str, Any]:
    """The staged inputs a report pins, by the field that pins them, and the
    deck it is bound to. ``pin_order_includes`` is each pin-order library's
    include closure as :func:`stage` resolved it (:attr:`Staged.includes`)."""
    reference = runner_request["reference"]
    return {
        "layout": runner_request["layout"]["file"],
        "deck": runner_request["layout"]["deck"],
        "reference": reference["netlist"],
        "pin_order_files": list(reference.get("pin_order_files") or ()),
        "pin_order_includes": {
            library: tuple(members) for library, members in (includes or {}).items()
        },
    }


def build_tarball(
    tree: _batch_tree.TrackedTree, runner_request: dict[str, Any], path: str
) -> None:
    """The tracked files plus the generated ``request.json`` member."""
    _batch_tree.write_request_tarball(
        tree, runner_request, path, filename=BATCH_REQUEST_FILENAME
    )


def build_job_spec(
    *,
    tarball_path: str,
    pdk: str | None,
    timeout_s: float,
    client_version: str | None = None,
    version_check: str = "enforce",
    progress: bool | None = None,
) -> sim_batch.BatchJobSpec:
    """The LVS job: runner-version preflight, extract the tree, run ``klt lvs
    request.json`` there under ``timeout`` (report to ``report.json``, stderr
    teed to ``stderr.log``). Exit 3/4 are verdicts carried by the report, so
    they finish the job ``done``; any other non-zero exit fails it. An
    explicit ``--progress`` / ``--no-progress`` (``progress`` ``True`` /
    ``False``) is forwarded to the runner's ``klt lvs``; ``None`` leaves its
    default (heartbeat lines on a non-TTY stderr)."""
    switch = {True: " --progress", False: " --no-progress", None: ""}[progress]
    command = _batch_common.build_job_command(
        tree_member=BATCH_TREE_FILENAME,
        run=(
            f"{BACKEND_ENV}=local timeout --kill-after=30 "
            f"{int(math.ceil(timeout_s))} "
            f"klt lvs {BATCH_REQUEST_FILENAME} --format json{switch}"
        ),
        err_cls=LvsBatchError,
        stdout_target=sim_batch.BATCH_REPORT_FILENAME,
        client_version=client_version,
        version_check=version_check,
        tree_root_subdir="",
        extra_tail="case $rc in 3|4) rc=0;; esac",
    )
    return _batch_common.build_job_spec(
        cmd=command,
        tool=BATCH_JOB_TOOL,
        pdk_variant=pdk,
        tree_member=BATCH_TREE_FILENAME,
        tree_label="layout tree",
        tarball_path=tarball_path,
        timeout_s=timeout_s,
    )


__all__ = [
    "BACKEND_ENV",
    "BATCH_JOB_TOOL",
    "BATCH_REQUEST_FILENAME",
    "BATCH_TREE_FILENAME",
    "CALLER_SIDE_FIELDS",
    "DEFAULT_TIMEOUT_S",
    "INPUT_FILE_FIELDS",
    "INPUT_FILE_LIST_FIELDS",
    "LIBRARY_FIELDS",
    "LIST_ONLY_FIELDS",
    "LvsBatchError",
    "REFUSED_FIELDS",
    "SUPPORTED_ENGINE",
    "SUPPORTED_REFERENCE_FORM",
    "Staged",
    "build_job_spec",
    "build_tarball",
    "package",
    "pinned_inputs",
    "stage",
]
