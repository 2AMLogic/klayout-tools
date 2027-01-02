"""Make a kept ``batch`` artifact tree usable on the submitting host (#7905).

``options.keep_artifacts`` on ``--backend batch`` brings the job's
``artifacts/`` tree home (``sim_batch._install_batch_artifacts``). Two things
in it still describe the job instance rather than the host that asked:

* A corner deck can include the staged input netlist or a copy generated
  for that corner. Local replay needs the submitted netlist or the collected
  copy, with staged includes in the copy pointing to their original files.
* A worker can report a log path even when collection omits the log.
  :func:`note_unretained_logs` checks each corner against the files copied
  from this job.

Neither changes an existing JSON field: the rewrite touches file contents
only, and the note is one additive ``info`` diagnostic (``info`` never changes
a corner's ``status``).

The tree also holds the worker's own ``report.json``: the corner job runs
``klt sim --backend local-parallel --outdir "$EDA_OUTPUT_DIR/artifacts"``, so
the worker's implicit ``<outdir>/report.json`` (issue #5776) lands at the
tree's root. It is never installed (issue #11407). It describes the job
instance -- ``local-parallel``, ``engine_host: local``, no
``environment.remote`` -- and the client has already read the same envelope
off the job's stdout and re-formed it as its own ``batch`` report. Installing
it put a file at ``<artifacts_dir>/report.json`` that misstated where the
units ran whenever the client's report did not overwrite it: a
``--batch-set`` member whose ``run`` raised or that the scheduler abandoned,
or a single-request run whose ``--report-out`` named another file.
"""

from __future__ import annotations

import os
import posixpath
import re
import shutil
from collections.abc import Callable, Collection, Mapping
from pathlib import Path
from typing import Any

from . import sim_values_artifact
from .sim_artifact_paths import reported_paths
from .sim_batch_contract import (
    BATCH_ARTIFACTS_DIRNAME,
    BATCH_NETLIST_FILENAME,
    BATCH_REPORT_FILENAME,
    BatchError,
)
from .sim_batch_hints import artifact_not_retained, engine_log_not_retained
from .sim_batch_kept_reuse import JobDir, job_root
from .sim_remote import _rewrite_remote_artifact_paths

#: Top-level entries of a collected ``artifacts/`` tree that stay behind.
_NOT_INSTALLED: frozenset[str] = frozenset({BATCH_REPORT_FILENAME})

_GENERATED_NETLISTS = ("netlist.expanded.cir", "netlist.supply_waveforms.cir")

# Match only the directive and its argument, preserving trailing SPICE comments.
_INCLUDE = re.compile(
    r"""^(?P<lead>[ \t]*\.inc(?:lude)?[ \t]+)"""
    r"""(?P<arg>"[^"\r\n]*"|'[^'\r\n]*'|[^\s;]+)""",
    re.IGNORECASE | re.MULTILINE,
)


def recover_remote_root(corners: list[dict[str, Any]], marker: str) -> str | None:
    """``<$EDA_OUTPUT_DIR>/artifacts`` as the job instance spelled it, read
    off the first path a corner reports that contains ``marker``
    (``"/artifacts/"``). A corner can report only its ``passes[].raw`` files,
    so those count too. The harness picks ``$EDA_OUTPUT_DIR`` at boot and
    never reports it, but every reported path lies under it."""
    for corner in corners:
        for _name, entry, key in reported_paths(corner):
            if marker in (value := entry[key]):
                return value[: value.rindex(marker) + len(marker) - 1]
    return None


def copy_collected_tree(
    source: str, root: Path, *, skip: Collection[str] = ()
) -> dict[Path, Path]:
    """Copy a collected tree to ``root`` and map its relative paths to the files there.

    The caller resolves ``root``: a symlink there, or at any entry below it, is
    refused, including directory links encountered during copying.

    A top-level entry of ``source`` whose name is in ``skip`` is not copied,
    so whatever already sits at its destination is left alone."""
    source_root = Path(source)
    installed: dict[Path, Path] = {}
    root.parent.mkdir(parents=True, exist_ok=True)

    def copy_entry(src: Path, dest: Path) -> None:
        if src.parent == source_root and src.name in skip:
            return
        if src.is_symlink() or dest.is_symlink():
            raise BatchError(
                f"cannot install a batch artifact through a symlink: {src} -> {dest}"
            )
        if src.is_dir():
            dest.mkdir(exist_ok=True)
            for child in src.iterdir():
                copy_entry(child, dest / child.name)
            shutil.copystat(src, dest)
        else:
            if dest.exists() and (not dest.is_file() or dest.stat().st_nlink > 1):
                raise BatchError(
                    f"cannot overwrite a special or multiply linked artifact: {dest}"
                )
            shutil.copy2(src, dest)
            installed[src.relative_to(source_root)] = dest

    copy_entry(source_root, root)
    return installed


def _read(path: Path) -> str | None:
    try:
        with open(path, encoding="utf-8", errors="surrogateescape", newline="") as fh:
            return fh.read()
    except OSError:
        return None


def _include_path(match: re.Match[str]) -> str:
    arg = match["arg"]
    return arg[1:-1] if arg[0] in "\"'" else arg


def _job_netlist_path(deck: str, generated: dict[str, Path]) -> str | None:
    for match in _INCLUDE.finditer(deck):
        path = _include_path(match)
        if path in generated or (
            posixpath.isabs(path) and posixpath.basename(path) == BATCH_NETLIST_FILENAME
        ):
            return path
    return None


def _quote_target(target: str, original_quote: str) -> str:
    """Preserve the source delimiter when possible and protect spaces and comments."""
    if original_quote and original_quote not in target:
        return f"{original_quote}{target}{original_quote}"
    if not any(c.isspace() or c == ";" for c in target):
        return target
    quote = "'" if '"' in target else '"'
    return f"{quote}{target}{quote}"


def _localize_staged_includes(
    text: str, remote_inputs: str, sources: Callable[[], dict[str, str]]
) -> str:
    def replace(match: re.Match[str]) -> str:
        arg = match["arg"]
        directory, name = posixpath.split(_include_path(match))
        if directory != remote_inputs:
            return match[0]
        original = sources().get(name)
        if original is None:
            return match[0]
        quote = arg[0] if arg[0] in "\"'" else ""
        return match["lead"] + _quote_target(original, quote)

    return _INCLUDE.sub(replace, text)


def _rewrite_corner(
    deck: Path,
    reported: str,
    companions: dict[str, Path],
    client_netlist: str,
    remote_inputs: str,
    include_sources: Callable[[], dict[str, str]] | None,
) -> int:
    deck_text = _read(deck)
    if deck_text is None:
        return 0
    generated = {
        posixpath.join(posixpath.dirname(reported), name): companions[name]
        for name in _GENERATED_NETLISTS
        if name in companions
    }
    job_path = _job_netlist_path(deck_text, generated)
    if job_path is None:
        return 0  # Includes portable token decks and absent generated siblings.
    target = str(generated[job_path]) if job_path in generated else client_netlist
    exact = re.compile(
        r"""(?P<quote>["']?)""" + re.escape(job_path) + r"(?P=quote)(?![\w./-])"
    )

    rewritten = 0
    for path in (deck, *companions.values()):
        text = deck_text if path == deck else _read(path)
        if text is None:
            continue
        updated = exact.sub(lambda m: _quote_target(target, m["quote"]), text)
        if path.name in _GENERATED_NETLISTS and include_sources is not None:
            updated = _localize_staged_includes(updated, remote_inputs, include_sources)
        if updated != text:
            with open(
                path, "w", encoding="utf-8", errors="surrogateescape", newline=""
            ) as fh:
                fh.write(updated)
            rewritten += 1
    return rewritten


def rewrite_job_input_includes(
    corners: list[dict[str, Any]],
    client_netlist: str,
    installed: dict[Path, Path],
    *,
    remote_root: str,
    include_sources: Callable[[], dict[str, str]] | None = None,
) -> int:
    """Localize kept inputs using only files copied from this collection."""
    # The batch harness stages flat inputs beside outputs/artifacts.
    remote_inputs = posixpath.join(
        posixpath.dirname(posixpath.dirname(remote_root)), "inputs"
    )
    rewritten = 0
    for corner in corners:
        reported = (corner.get("artifacts") or {}).get("deck")
        if not isinstance(reported, str) or not posixpath.isabs(reported):
            continue
        relative = Path(posixpath.relpath(reported, remote_root))
        deck = installed.get(relative)
        if deck is None:
            continue
        companions = {
            name: path
            for name in (*_GENERATED_NETLISTS, ".spiceinit")
            if (path := installed.get(relative.with_name(name))) is not None
        }
        rewritten += _rewrite_corner(
            deck,
            reported,
            companions,
            os.path.abspath(client_netlist),
            remote_inputs,
            include_sources,
        )
    return rewritten


def _never_ran(corner: dict[str, Any]) -> bool:
    """A unit that never started an engine (budget, orphan, lost shard...)
    has no log to retain, so "not retained" would mislead."""
    from .sim_batch_resume import NEVER_RAN_CODES  # sim_batch_resume imports sim_batch

    return any(
        isinstance(d, dict) and d.get("code") in NEVER_RAN_CODES
        for d in corner.get("diagnostics") or []
    )


def note_unretained_logs(
    corners: list[dict[str, Any]],
    installed: dict[Path, Path],
    *,
    remote_root: str | None,
    job_id: str | None = None,
) -> int:
    """Flag and count corners whose reported log is absent from this collection.

    Match worker paths before the installer localizes the report. An earlier
    job may already have placed a log at the same destination.
    """
    noted = 0
    for corner in corners:
        if _never_ran(corner):
            continue
        log = (corner.get("artifacts") or {}).get("log")
        if (
            remote_root is not None
            and isinstance(log, str)
            and posixpath.isabs(log)
            and Path(posixpath.relpath(log, remote_root)) in installed
        ):
            continue
        diagnostics = corner.get("diagnostics")
        if not isinstance(diagnostics, list):
            diagnostics = corner["diagnostics"] = []
        diagnostics.append(engine_log_not_retained(job_id))
        noted += 1
    return noted


def withhold_uncollected_paths(
    corners: list[dict[str, Any]],
    installed_here: Callable[[str], bool],
    *,
    job_id: str | None = None,
) -> None:
    """Clear each reported path whose file this collection neither copied nor
    verified, and say so on the corner (#12551).

    Localizing such a path would only change its prefix, and the file at the
    local destination can be anything: an edit the user made, or another run's
    output. That file stays as it is; the report does not call it the job's.
    The engine log keeps its path and has its own note
    (:func:`note_unretained_logs`).
    """
    for corner in corners:
        withheld = []
        for name, entry, key in reported_paths(corner):
            if name != "artifacts.log" and not installed_here(entry[key]):
                entry[key] = None
                withheld.append(name)
        if withheld:
            diagnostics = corner.get("diagnostics")
            if not isinstance(diagnostics, list):
                diagnostics = corner["diagnostics"] = []
            diagnostics.append(artifact_not_retained(job_id, withheld))


def install_batch_artifacts(
    corners: list[dict[str, Any]],
    *,
    collected_dir: str,
    artifacts_dir: str | None,
    client_netlist: str | None = None,
    include_sources: Callable[[], dict[str, str]] | None = None,
    job_id: str | None = None,
    reused: Mapping[Path, Path] | None = None,
) -> None:
    """Install kept worker files and localize their report and deck paths (#7905).

    The worker's own ``report.json`` at the tree's root stays behind
    (#11407); see :data:`_NOT_INSTALLED`. ``reused`` maps the files of this
    job that were verified in ``artifacts_dir`` and so were not collected
    (#12551, :mod:`.sim_batch_kept_reuse`): they count as installed, exactly
    as if the same bytes had been copied there again. A symlink at
    ``artifacts_dir`` is followed when the user chose that directory and refused
    when klt generated it for the job (:class:`.JobDir`)."""
    source = os.path.join(collected_dir, BATCH_ARTIFACTS_DIRNAME)
    collected = os.path.isdir(source)
    installed = dict(reused or {}) if artifacts_dir is not None else {}
    root = None
    if artifacts_dir is not None and (collected or installed):
        generated = isinstance(artifacts_dir, JobDir)
        local = job_root(artifacts_dir) if generated else Path(artifacts_dir).resolve()
        if collected:
            copied = copy_collected_tree(source, local, skip=_NOT_INSTALLED)
            installed.update(copied)
        root = recover_remote_root(corners, f"/{BATCH_ARTIFACTS_DIRNAME}/")

    def installed_here(path: str) -> bool:
        return (
            root is not None
            and posixpath.isabs(path)
            and Path(posixpath.relpath(path, root)) in installed
        )

    # Even on an attach without retention, the worker may have kept values.
    sim_values_artifact.retain_available(corners, installed_here)
    if artifacts_dir is None:
        return
    note_unretained_logs(corners, installed, remote_root=root, job_id=job_id)
    withhold_uncollected_paths(corners, installed_here, job_id=job_id)
    if root is not None:
        if client_netlist is not None:
            rewrite_job_input_includes(
                corners,
                client_netlist,
                installed,
                remote_root=root,
                include_sources=include_sources,
            )
        _rewrite_remote_artifact_paths(
            corners, remote_root=root, local_root=artifacts_dir
        )
