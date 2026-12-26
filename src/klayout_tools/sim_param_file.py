"""``models.param_file`` (issue #4759): a SPICE parameter file (e.g. gf180mcu's
``libs.tech/ngspice/design.ngspice``) ``.include``d ahead of the ``.lib``
cards. Split out of ``sim.py`` / ``sim_staging.py`` to keep the file-size
ratchet; ``sim.py`` re-exports :func:`corner_lib_lines`, and
``sim_staging_models`` takes from here the cards each corner's staged deck
carries and the refusal of a netlist target the parameter file shadows.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator, Sequence
from typing import Any

from ._provenance import sha256_file
from .sim_errors import SimError
from .sim_include_search import _sourcepath_words, _UnsupportedDirectory
from .sim_model_paths import resolve_lib_ref
from .sim_staging_directives import ModelStagingError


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


def _process_cards(entry: Any, default: str | None) -> list[tuple[str | None, str]]:
    """``(library ref, section)`` per ``.lib`` card a process entry's deck
    carries, in declaration order: a bare string is one section of
    ``models.lib``; a bundle names each section, optionally against its own
    library (issue #2522). A fleet shard's wire entry (``_explicit_points[]``)
    carries those libraries in ``process_section_libs``."""
    if isinstance(entry, str):
        return [(None, entry)]
    if not isinstance(entry, dict):
        return []
    sections = entry.get("sections")
    libs: Any = []
    if sections is None:
        sections = entry.get("process_sections")
        if sections is None:
            return _process_cards(entry.get("process"), default)
        libs = entry.get("process_section_libs") or []
    cards = []
    for index, section in enumerate(sections if isinstance(sections, list) else []):
        lib = None
        if isinstance(section, dict):
            lib, section = section.get("lib"), section.get("section")
        elif index < len(libs):
            lib = libs[index]
        if isinstance(section, str) and section:
            cards.append((lib if isinstance(lib, str) and lib else None, section))
    return cards


def model_selections(request: dict[str, Any]) -> list[list[tuple[str, str | None]]]:
    """For every corner of ``request``, the ``.lib <file> <section>`` cards
    its deck carries, in deck order, as ``(library as declared, section)``
    with ``models.param_file`` (the deck's own ``.include``) leading: what
    the engine expands for that corner. Identical corners appear once, in
    declaration order; a request without a process axis has none."""
    models = request.get("models") or {}
    default = models.get("lib")
    param_file = models.get("param_file")
    lead: list[tuple[str, str | None]] = [(param_file, None)] if param_file else []
    explicit = request.get("_explicit_points")
    corners = request.get("corners") or {}
    entries = (
        explicit
        if isinstance(explicit, list)
        else [
            *(corners.get("process") or []),
            *(
                unit.get("process")
                for unit in corners.get("units") or []
                if isinstance(unit, dict)
            ),
        ]
    )
    selections: list[list[tuple[str, str | None]]] = []
    for entry in entries:
        cards: list[tuple[str, str | None]] = list(lead)
        for lib, section in _process_cards(entry, default):
            ref = lib or default
            if ref:
                cards.append((ref, section.lower()))
        if len(cards) > len(lead) and cards not in selections:
            selections.append(cards)
    return selections


def refuse_shadowed_targets(
    targets: Sequence[tuple[str, str]], param_dirs: Sequence[str]
) -> None:
    """The netlist was staged on its own, possibly by an earlier capture.
    Refuse a relative target of it that the deck would find in a directory
    the parameter file put on the search list first (issue #10637). Each
    directory is searched as the words ngspice makes of it (issue #10634)."""
    for target, staged in targets:
        try:
            words = [w for d in param_dirs for w in _sourcepath_words(d)]
        except _UnsupportedDirectory as exc:
            raise ModelStagingError(
                "models.param_file: cannot reproduce ngspice's search through "
                f"directory {str(exc)!r} for the netlist target {target!r}"
            ) from exc
        for directory in words:
            loaded = os.path.join(directory, target)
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
