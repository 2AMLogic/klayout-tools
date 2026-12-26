"""``models.param_file`` (issue #4759): a SPICE parameter file (e.g. gf180mcu's
``libs.tech/ngspice/design.ngspice``) ``.include``d ahead of the ``.lib``
cards. Split out of ``sim.py`` / ``sim_staging.py`` to keep the file-size
ratchet; ``sim.py`` re-exports :func:`corner_lib_lines`, and ``sim_staging``
reads a staged parameter file with :func:`read_param_file`.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterator, Sequence
from typing import TYPE_CHECKING, Any

from ._provenance import sha256_file
from .sim_errors import SimError
from .sim_model_paths import resolve_lib_ref
from .sim_netlist_includes import IncludeSearchPath
from .sim_staging_directives import ModelStagingError

if TYPE_CHECKING:
    from .sim_staging import StagedNetlist, _Stager

#: ngspice splits or rewrites a directory spelled with one of these, and stops
#: searching it once it has read the next file (issue #10634).
_SPLIT_DIRECTORY_RE = re.compile(r"[\t\n\r\x16\x1b &',;<>\\{]")


def resolve_param_file(
    points: list[Any],
    models: dict[str, Any],
    request_dir: str,
    resolve_lib_ref: Callable[[str, dict[str, Any], str], str] = resolve_lib_ref,
) -> str | None:
    """Resolve ``models.param_file`` with ``models.lib``'s own rule
    (``resolve_lib_ref``), existence-check it up front, and record the absolute
    path on every point. ``None`` when the request does not set the field
    (points and decks are then untouched). The default ``resolve_lib_ref`` is
    :func:`klayout_tools.sim_model_paths.resolve_lib_ref`; a caller may pass
    its own."""
    ref = models.get("param_file")
    if ref is None:
        return None
    if not isinstance(ref, str) or not ref:
        raise SimError("request.models.param_file must be a non-empty string")
    path = resolve_lib_ref(ref, models, request_dir)
    if not os.path.isfile(path):
        raise SimError(f"model parameter file not found: {path}")
    for point in points:
        point.param_file = path
    return path


def param_file_environment(
    param_file: str | None, relative_path: Callable[[str], dict[str, Any]]
) -> dict[str, Any]:
    """Additive ``environment`` provenance; empty when the field is unset."""
    if param_file is None:
        return {}
    return {
        "models_param_file": relative_path(param_file),
        "models_param_file_sha256": sha256_file(param_file),
    }


def corner_lib_lines(point: Any, models_lib: str | None) -> list[str]:
    """The ``.lib`` cards selecting this corner's model sections, in
    declaration order -- the one place every generated deck
    (``_write_corner_deck``, ``_write_xyce_deck``, and
    ``op_sanity._write_op_deck``) derives them from, so a sweep, its
    cross-validation oracle, and ``--op-lint`` can never disagree about which
    model cards a corner selects.

    Three shapes, in order: a multi-section bundle (one line per section,
    each against its own per-section library when it declared one --
    ``CornerPoint.section_lib``), a bare-string process corner (one line
    against ``models_lib``), or no process axis at all (no lines).

    Issue #4759: ``models.param_file`` defines the globals the model sections
    reference, so its ``.include`` precedes every ``.lib`` card.
    """
    lines = [f".include {point.param_file}"] if point.param_file else []
    if point.process_sections is not None:
        lines.extend(
            f".lib {point.section_lib(index, models_lib)} {section}"
            for index, section in enumerate(point.process_sections)
        )
    elif point.process is not None:
        lines.append(f".lib {models_lib} {point.process}")
    return lines


def declared_model_refs(models: dict[str, Any]) -> Iterator[tuple[str, str, Any]]:
    """``(field, label, ref)`` for ``models.lib`` then ``models.param_file``."""
    for key, label in (
        ("lib", "model library"),
        ("param_file", "model parameter file"),
    ):
        if models.get(key) is not None:
            yield f"models.{key}", label, models.get(key)


def rewrite_model_refs(models: Any, lib_names: dict[Any, str]) -> None:
    """Replace ``models.lib`` / ``models.param_file`` by their staged names."""
    for key in ("lib", "param_file") if isinstance(models, dict) else ():
        if models.get(key) in lib_names:
            models[key] = lib_names[models[key]]


class _ParamFileSearch(IncludeSearchPath):
    """The search list, noting each directory :data:`_SPLIT_DIRECTORY_RE` names.

    ngspice keeps a ``..`` as written, so ``p,f/../common`` is one of them, and
    so is any directory reached from there by a relative path."""

    def __init__(self) -> None:
        super().__init__()
        self.split: set[str] = set()

    def visit(self, path: str) -> None:
        directory = os.path.dirname(os.path.abspath(path))
        if _SPLIT_DIRECTORY_RE.search(directory):
            self.split.add(directory)
        super().visit(path)

    def resolve(self, target: str, origin: str) -> str:
        resolved = super().resolve(target, origin)
        found = os.path.dirname(resolved)
        expanded = os.path.expanduser(target)
        own = os.path.dirname(os.path.abspath(origin))
        carriers = ("",) if os.path.isabs(expanded) else (*self.dirs, own)
        spellings = [(entry, os.path.join(entry, expanded)) for entry in carriers]
        carrier, spelled = next(
            pair for pair in spellings if os.path.abspath(pair[1]) == resolved
        )
        if found not in self.dirs and (
            carrier in self.split
            or _SPLIT_DIRECTORY_RE.search(os.path.dirname(spelled))
        ):
            self.split.add(found)
        return resolved


def read_param_file(
    stager: _Stager,
    netlist: StagedNetlist,
    request: dict[str, Any],
    staged_names: dict[str, str],
) -> None:
    """Read a staged ``models.param_file`` in the deck's order (issue #10637).

    :func:`corner_lib_lines` puts its ``.include`` before the netlist's, and
    ngspice searches directories in the order it read them, expanding every
    ``.lib`` card last. So the parameter file and its includes are read
    against their own directories only, the netlist's directories follow, and
    then come the libraries, starting with the parameter file's own.

    ngspice stops searching a directory it splits (issue #10634), so one that
    only the parameter file brought must not precede what is read next.
    """
    ref = (request.get("models") or {}).get("param_file")
    if ref is None:
        return
    from .sim_staging_read import read_files

    name = staged_names[ref]
    item = next(entry for entry in stager.pending if entry.staged_name == name)
    stager.pending.remove(item)
    search = stager.search = _ParamFileSearch()
    dirs = search.dirs

    def read_netlist() -> None:
        dirs[:] = [entry for entry in dirs if entry not in search.split]
        _refuse_shadowed_targets(netlist.targets, dirs)
        dirs.extend(entry for entry in netlist.search_dirs if entry not in dirs)

    label = f"model {item.staged_name}"
    read_files(stager, item, label=label, after_includes=read_netlist)
    dropped = search.split.difference(netlist.search_dirs)
    dirs[:] = [entry for entry in dirs if entry not in dropped]


def _refuse_shadowed_targets(
    targets: Sequence[tuple[str, str]], param_dirs: Sequence[str]
) -> None:
    """The netlist was staged on its own, possibly by an earlier capture.
    Refuse a relative target of it that the deck would find in a directory
    the parameter file put on the search list first."""
    for target, staged in targets:
        for directory in param_dirs:
            loaded = os.path.abspath(os.path.join(directory, target))
            if not os.path.isfile(loaded):
                continue
            if os.path.samefile(loaded, staged):
                break
            raise ModelStagingError(
                f"models.param_file: the netlist's relative target {target!r} is "
                f"ambiguous. ngspice reads the parameter file before the netlist, "
                f"so it would load '{loaded}' instead of '{staged}'. Rename one of "
                "the two files, or `.include` the intended one by absolute path"
            )
