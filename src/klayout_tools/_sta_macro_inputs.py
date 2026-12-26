"""Pin the macro files each ``klt sta`` session reads by digest (issue #11038).

``provenance.deck.content_hash`` pins the standard-cell liberty and
``provenance.input.content_hash`` the layout, but a report named the macro
views only by path: ``macros[].lef`` and the per-corner ``macros[].lib``
map. A flow that edits a macro liberty copy before timing -- to add an
assumed pin capacitance, say -- therefore produced reports with identical
provenance for different timing models.

This module prepares the macro files of a corner session and gives the
report two additive fields (``docs/cli/sta.md``, "Macro input digests"):

- ``macros[].lef_content_hash`` -- the ``sha256:`` digest of the file
  ``macros[].lef`` names: the request's own LEF, also when a derived LEF was
  bound to the netlist cell name. ``None`` for an untimed black box, which
  declares no LEF; no digest is invented for the stub LEF written for it.
- ``macro_liberties`` -- per analyzed corner, one ``{cell, lib_key, path,
  content_hash}`` record per macro liberty that corner's session
  ``read_liberty``'d, in request order. ``lib_key`` is the ``macros[].lib``
  entry the liberty came through (the corner's own name, or ``default``),
  ``path`` its ``{path, scope}`` envelope and ``content_hash`` the digest of
  the bytes read. ``[]`` when the corner read none.

:class:`MacroInputDigests` is the ledger behind both, one per ``run_sta``
call: a file is hashed once, before the first session that reads it starts,
and :meth:`~MacroInputDigests.stable` re-checks every hashed file when the
last session exits, so no report carries a digest for bytes the engine did
not read. The stat tuple is only the cheap trigger for the re-read; the
digest decides -- the same predicate as the SPEF guard in
:mod:`klayout_tools._sta_spef_inputs`. Only files a session reads are
hashed: a ``lib`` entry for a corner the request does not analyze is not
read, so it is neither digested nor guarded.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, NamedTuple, Protocol

from . import _macros_blackbox as macro_blackbox
from . import macros as macro_spec
from ._digest import content_hash_required
from ._sta_spef_inputs import _file_state
from .post_route_sta_errors import PostRouteStaError


class _Envelopes(Protocol):
    """The path operation that makes an engine path a report identity."""

    def output_envelope(self, engine_path: str, /) -> dict[str, Any]: ...


class _StaRun(Protocol):
    """The run-configuration fields a session's macro files come from,
    read-only as on ``post_route_sta``'s frozen configuration."""

    @property
    def macros(self) -> list[dict[str, Any]]: ...

    @property
    def output_dir(self) -> str: ...

    @property
    def report_paths(self) -> _Envelopes: ...

    @property
    def macro_digests(self) -> MacroInputDigests: ...


class SessionMacroFiles(NamedTuple):
    """The macro files one corner session reads."""

    #: Declared LEFs (a bound entry's derived copy) and the stub LEFs, for
    #: the session's ``read_lef`` lines.
    lefs: list[str]
    #: The liberties to ``read_liberty``, as engine paths.
    liberty_paths: list[str]
    #: Those liberties as the report's ``macro_liberties`` records.
    liberties: list[dict[str, Any]]


def _lef_label(index: int) -> str:
    return f"request.macros[{index}].lef"


def _unreadable(action: str, label: str, exc: OSError) -> PostRouteStaError:
    # `str(exc)` would quote the host path; the request field names the file.
    reason = exc.strerror or type(exc).__name__
    return PostRouteStaError(f"could not {action} macro input '{label}': {reason}")


def source_lef(macro: dict[str, Any]) -> str | None:
    """The file ``macros[].lef`` names in a report: the request's own LEF,
    which :func:`klayout_tools.macro_lef_binding.bind_macro_lefs` moves to
    ``source_lef`` when it repoints ``lef`` at the derived copy."""
    return macro.get("source_lef", macro["lef"])


class MacroInputDigests:
    """The macro files one ``klt sta`` run reads, each pinned to the digest
    taken before the first session that reads it (issue #11038)."""

    def __init__(self) -> None:
        self._before: dict[str, tuple[int, ...]] = {}
        self._digests: dict[str, str] = {}
        self._labels: dict[str, str] = {}

    def digest(self, path: str, label: str) -> str:
        """The ``sha256:`` digest of ``path``'s bytes, read now when no
        earlier session pinned it. ``label`` names the request field in errors."""
        if path not in self._digests:
            try:
                before = _file_state(path)
                digest = content_hash_required(path)
            except OSError as exc:
                raise _unreadable("read", label, exc) from exc
            self._before[path] = before
            self._digests[path] = digest
            self._labels[path] = label
        return self._digests[path]

    @contextmanager
    def stable(self) -> Iterator[None]:
        """Reject the run if a pinned file holds other bytes once the last
        session has exited. A run that raised is not re-checked: its own
        error stands, and there is no report to protect."""
        yield
        for path, initial in self._before.items():
            label = self._labels[path]
            try:
                # An untouched file costs one stat, not a re-read.
                changed = _file_state(path) != initial and (
                    content_hash_required(path) != self._digests[path]
                )
            except OSError as exc:
                raise _unreadable("recheck", label, exc) from exc
            if changed:
                raise PostRouteStaError(f"macro input '{label}' changed during STA")


def session_macro_files(
    run: _StaRun, corner: str, script_tag: str
) -> SessionMacroFiles:
    """Pin every macro file the session at ``corner`` reads, and collect
    them for its script and its report.

    ``run`` supplies the macros, the run directory, the report's path
    envelopes and the run's ledger. Each declared source LEF is pinned first
    -- every corner reads it, so the first session's digest is the one
    :func:`macros_echo` reports. Then, per macro whose ``lib`` map resolves
    at ``corner``, one ``macro_liberties`` record: ``{cell, lib_key, path,
    content_hash}``, with ``path`` the ``{path, scope}`` envelope of the
    engine path. A macro with no ``lib`` adds no record. The stub LEFs of
    untimed black boxes are written for the script but not pinned: the run
    writes them, they are not inputs.
    """
    macros = run.macros
    digests = run.macro_digests
    for index, macro in enumerate(macros):
        if (lef := source_lef(macro)) is not None:
            digests.digest(lef, _lef_label(index))
    lefs = [macro["lef"] for macro in macros if macro["lef"] is not None]
    lefs.extend(macro_blackbox.write_stub_lefs(macros, run.output_dir, script_tag))
    liberties: list[dict[str, Any]] = []
    paths: list[str] = []
    for index, macro, key, path in macro_blackbox.macro_liberty_selections(
        macros, corner, error_cls=PostRouteStaError
    ):
        liberties.append(
            {
                "cell": macro["cell"],
                "lib_key": key,
                "path": run.report_paths.output_envelope(path),
                "content_hash": digests.digest(
                    path, f"request.macros[{index}].lib['{key}']"
                ),
            }
        )
        paths.append(path)
    return SessionMacroFiles(lefs, paths, liberties)


def macros_echo(
    macros: list[dict[str, Any]], digests: MacroInputDigests
) -> list[dict[str, Any]]:
    """:func:`klayout_tools.macros.macros_response` with each entry's
    ``lef_content_hash``: the digest of the file its ``lef`` names -- the
    source LEF, also when a derived LEF was bound -- or ``None`` for an
    untimed black box, which declares no LEF."""
    echo = macro_spec.macros_response(macros)
    for index, (entry, macro) in enumerate(zip(echo, macros, strict=True)):
        lef = source_lef(macro)
        entry["lef_content_hash"] = (
            None if lef is None else digests.digest(lef, _lef_label(index))
        )
    return echo
