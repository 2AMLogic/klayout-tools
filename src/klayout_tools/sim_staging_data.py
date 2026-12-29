"""Stage the data file an XSPICE ``filesource`` model reads (issue #11656).

A netlist that replays a precomputed stimulus -- a noise record with a
flicker component, say, too large to expand into inline ``PWL`` -- names it
with a ``filesource`` model:

    .model filesrc filesource (file="noise.dat" amploffset=[0] amplscale=[1]
    + timescale=1)
    a1 %vd([n 0]) filesrc

ngspice opens ``file`` relative to the *top-level deck's* directory, never
to the working directory or to the directory of the file that carries the
``.model`` (measured on ngspice 47, from any cwd). `klt sim` runs the engine
on the deck it writes into a per-corner directory (``cwd=corner_dir``), so a
relative name looks there and ends the run with ``cannot open file``; and
off-host the data file was not uploaded at all, since
:mod:`klayout_tools.sim_staging` followed only the ``.include``/``.lib``
closure.

This module closes both gaps with one rule -- *a relative ``file`` name is
beside the request's ``netlist``*, the directory ngspice itself searches
when the netlist is the top deck:

- **Submitting host** (:func:`stage_data_files`, run by the stager's reader
  over the netlist and every file of its include closure): the quoted value
  is resolved -- absolute as written, relative beside ``netlist`` --
  uploaded under a flat job-relative name like an include, and the
  reference rewritten to that name. A missing file is a named
  :class:`~klayout_tools.sim_staging.IncludeStagingError` before any
  upload. The file rides in ``StagedNetlist.includes``, so it is hashed
  into ``environment.netlist_closure`` and the ``--resume`` key like any
  include: other bytes are another run.
- **Executing host** (:func:`data_file_links` once per sweep, then
  :func:`link_data_files` before each launch, local and worker alike):
  every relative reference of the closure is
  linked -- copied where a symlink cannot be made -- into the corner
  directory the engine runs in, so the name resolves to the staged file
  off-host and to the submitter's file locally. Same rule, same meaning.

Only a double-quoted literal is a file name: ngspice's parameter reader
takes a bare or single-quoted ``file=NAME`` as a ``.param`` expression
(measured), so that form is left as written. So is an absolute name under a
forwarded PDK root (``models.pdk_root``), which the runner reads in place
like a model library there: a local run hashes it, and off-host it is a
runner-resolved dependency no earlier result is reused across. A ``$VAR`` is
refused by name: ngspice expands none in a ``.model`` parameter. So is a name
klt writes its own corner outputs under. A ``filesource`` model inside a *model*
library staged under ``options.stage_model_inputs`` is not followed, and a
deck of a ``decks`` request declares its data files in its own ``inputs[]``.

Bounds: data files share :data:`~klayout_tools.sim_staging.MAX_STAGED_INCLUDES`
with the includes (one closure, one count -- and a collected report's
closure is read to that length) and have :data:`MAX_STAGED_DATA_BYTES` of
their own; they also count toward the complete-closure caps that
``options.stage_model_inputs`` is held to.
"""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import sim_staging
from ._spice_text import strip_spice_inline_comment
from .sim_echo_checks import OFFHOST_BACKENDS
from .sim_errors import SimError
from .sim_local_closure import _LocalIdentityStager
from .sim_staging import IncludeStagingError, StagedFile, _is_under

if TYPE_CHECKING:
    from .sim_staging import _Pending, _Stager
    from .sim_staging_read import _FileRead

#: Byte cap on the ``filesource`` data files one job stages. Separate from
#: the include closure's 32 MiB because a stimulus record is data, not a
#: deck: a few dozen sources at 1e5 samples each run to a few hundred MB.
MAX_STAGED_DATA_BYTES = 256 * 1024 * 1024

#: Queued-file mode of a data file: never read for directives, never charged
#: to the include byte budget.
MODE_DATA = "data"

_BOM = "\ufeff?"
_FILESOURCE_MODEL_RE = re.compile(
    rf"^{_BOM}\s*\.model\s+(?P<name>\S+)\s+filesource(?![\w.])", re.IGNORECASE
)
_FILE_PARAM_RE = re.compile(r'(?<![\w.])file\s*=\s*"(?P<value>[^"\n]*)"', re.IGNORECASE)
_CONTINUATION_RE = re.compile(rf"^{_BOM}\s*\+")
#: Lines ngspice reads through without ending the card being continued.
_TRANSPARENT_RE = re.compile(rf"^{_BOM}\s*($|\*|\$|//)")

#: Marker on a forwarded worker request whose job ships data files: the
#: executing host has to link them (the ``filesource_data`` runner feature).
STAGED_DATA_FILES_FIELD = "_staged_data_files"

#: klt writes its own corner outputs under these names, so no data file is
#: linked under one: the write would follow the link into the source file.
_OUTPUT_SUFFIXES = (".cir", ".log", ".raw", ".json", ".s2p")
_OUTPUT_PREFIXES = (".spiceinit", "netlist.expanded.", "netlist.supply_waveforms.")


@dataclass(frozen=True)
class StagedDataFile(StagedFile):
    """A staged data file: a :class:`StagedFile` the closure walkers do not
    read as a deck. Labelled like an include, which is how the backends
    upload and the receipts digest it."""


@dataclass(frozen=True)
class DataFileRef:
    """One quoted ``file="..."`` of a ``filesource`` ``.model`` card: the
    physical line it is on, where its quotes are in that line, the value
    between them and the model that reads it."""

    line: int
    start: int
    end: int
    target: str
    model: str


@dataclass(frozen=True)
class DataFileLink:
    """A relative reference and its resolved source, shared by all corners."""

    carrier: str
    ref: DataFileRef
    path: str


def _logical_cards(lines: Sequence[str]) -> Iterator[list[tuple[int, str]]]:
    """Each card as ``(line index, text)`` parts, comments stripped and the
    ``+`` of a continuation blanked so that columns are unchanged. Blank and
    full-line comment lines neither join nor end a card."""
    card: list[tuple[int, str]] = []
    for index, line in enumerate(lines):
        if _TRANSPARENT_RE.match(line):
            continue
        text = strip_spice_inline_comment(line.rstrip("\r\n"))
        continuation = _CONTINUATION_RE.match(text)
        if continuation and card:
            end = continuation.end()
            text = text[: end - 1] + " " + text[end:]
        elif card:
            yield card
            card = []
        card.append((index, text))
    if card:
        yield card


def data_file_refs(lines: Sequence[str]) -> list[DataFileRef]:
    """Every quoted ``file=`` of every ``filesource`` ``.model`` card in
    ``lines``, in source order, read as ngspice reads the card: any case,
    with the model type or the parameter on any continuation line."""
    refs: list[DataFileRef] = []
    if not any("filesource" in line.lower() for line in lines):
        return refs  # spare a large model library the card assembly
    for card in _logical_cards(lines):
        text = "\n".join(part for _, part in card)
        match = _FILESOURCE_MODEL_RE.match(text)
        if match is None:
            continue
        for found in _FILE_PARAM_RE.finditer(text):
            opening = found.start("value") - 1
            column = opening - (text.rfind("\n", 0, opening) + 1)
            refs.append(
                DataFileRef(
                    card[text.count("\n", 0, opening)][0],
                    column,
                    column + len(found.group("value")) + 2,
                    found.group("value"),
                    match.group("name"),
                )
            )
    return refs


def resolve_data_file(target: str, netlist_dir: str) -> str:
    """The local path a quoted ``file=`` value names: absolute as written,
    else beside ``netlist_dir``. No variable is expanded -- neither does
    ngspice here."""
    path = target if os.path.isabs(target) else os.path.join(netlist_dir, target)
    return os.path.abspath(os.path.normpath(path))


def stage_data_files(stager: _Stager, frame: _FileRead, netlist_dir: str) -> None:
    """Stage every data file ``frame`` references and rewrite each reference
    to its staged name. Design-only scans upload nothing and skip this; a
    local-identity walk records the files for hashing. The executing host
    collects relative references as the reader encounters them."""
    if stager.design_only:
        return
    refs = data_file_refs(frame.lines)
    if isinstance(stager, _ClosureStager):
        stager.links.extend(
            DataFileLink(
                frame.item.local_path, ref, resolve_data_file(ref.target, netlist_dir)
            )
            for ref in refs
            if ref.target
        )
        return

    replacements: list[tuple[DataFileRef, str]] = []
    for ref in refs:
        where = _where(frame.item.local_path, ref)
        if not ref.target:
            continue
        if "$" in ref.target:
            raise IncludeStagingError(
                f"{where}: data file {ref.target!r} names a `$VAR`, which neither "
                "ngspice nor klt expands in a `.model` parameter -- write the path"
            )
        path = resolve_data_file(ref.target, netlist_dir)
        if os.path.isabs(ref.target) and any(
            _is_under(path, root) for root in stager.roots
        ):
            _keep_on_runner(stager, path, frame.item, ref)
            continue
        # A report walk (`local_libraries`) uploads and links nothing.
        if not stager.local_libraries and _is_output_name(os.path.basename(path)):
            raise IncludeStagingError(_output_name_message(where, ref.target))
        name = _stage(stager, path, frame.item, ref)
        stager._require_decodable(
            frame.item, ref.line + 1, frame.decodable, "`file=` reference"
        )
        replacements.append((ref, name))

    # Allocate names in source order, then splice right to left so that a
    # length change cannot shift another reference on the same line.
    for ref, name in reversed(replacements):
        line = frame.lines[ref.line]
        frame.lines[ref.line] = line[: ref.start] + f'"{name}"' + line[ref.end :]
        frame.changed = True


def _keep_on_runner(
    stager: _Stager, path: str, item: _Pending, ref: DataFileRef
) -> None:
    """Record a data file the executing host reads in place under the PDK
    root. A local run is that host, so its identity walk hashes the bytes;
    otherwise they cannot be verified, and the runner-resolved entry keeps
    any earlier result from being reused."""
    if stager.resolve_host:
        _stage(stager, path, item, ref)
    else:
        stager.host_directives.append(("include", ref.target, "pdk_root"))


def _is_output_name(name: str) -> bool:
    name = name.lower()
    return name.endswith(_OUTPUT_SUFFIXES) or name.startswith(_OUTPUT_PREFIXES)


def _output_name_message(where: str, target: str) -> str:
    return (
        f"{where}: data file {target!r} has a name klt reserves for its own "
        f"outputs ({', '.join(_OUTPUT_SUFFIXES)}, .spiceinit, netlist.expanded.*) "
        "-- rename it, e.g. to `.dat`"
    )


def _where(local_path: str, ref: DataFileRef) -> str:
    return f"filesource model '{ref.model}' in '{local_path}' line {ref.line + 1}"


def _caps(stager: _Stager) -> bool:
    """Whether the staging caps apply: a local-identity walk
    (``data_caps = False``) is a local run's own closure, which no upload
    bounds."""
    return getattr(stager, "data_caps", True)


def _stage(stager: _Stager, path: str, item: _Pending, ref: DataFileRef) -> str:
    """``path`` staged for ``ref`` under a flat job-relative name, charged to
    the shared file count and the data byte cap, queued for no directive
    read; recorded once, in the band after its carrier's."""
    where = _where(item.local_path, ref)
    if not os.path.isfile(path):
        raise IncludeStagingError(
            f"{where}: data file {ref.target!r} not found (looked for '{path}') -- "
            "an off-host backend stages every `filesource` data file; a "
            "relative `file=` is resolved beside the request's netlist, "
            "never against the working directory or an included file's "
            "directory"
        )
    existing = stager.name_by_key.get((os.path.realpath(path), MODE_DATA))
    if existing is not None:
        return existing
    size = os.path.getsize(path)
    if _caps(stager) and stager.netlist_files >= sim_staging.MAX_STAGED_INCLUDES:
        raise IncludeStagingError(
            f"netlist include closure exceeds {sim_staging.MAX_STAGED_INCLUDES} files "
            f"(at data file '{path}', {where}) -- includes and `filesource` "
            "data files share this cap; keep a library tree on the executing "
            "host under the PDK root instead of staging it per job"
        )
    if _caps(stager) and stager.data_bytes + size > MAX_STAGED_DATA_BYTES:
        raise IncludeStagingError(
            f"`filesource` data files exceed {MAX_STAGED_DATA_BYTES // (1024 * 1024)} "
            f"MiB (at '{path}', {where}) -- decimate the record, split the run, "
            "or keep the file on the executing host and name it by an absolute "
            "path under the PDK root"
        )
    name = stager.stage(
        path, mode=MODE_DATA, field=item.field, where=where, depth=item.depth + 1
    )
    queued = stager.dequeue(name)
    assert queued is not None, name  # staged just above
    stager.netlist_files += 1
    stager.data_bytes += size
    source_bytes = None
    if stager.capture_bytes:
        with open(path, "rb") as handle:
            source_bytes = handle.read()
    stager.read.append(
        (
            item.depth + 1,
            len(stager.read),
            queued,
            StagedDataFile(
                staged_name=name,
                label=f"include {name}",
                local_path=path,
                source_path=path,
                source_bytes=source_bytes,
            ),
        )
    )
    return name


class _ClosureStager(_LocalIdentityStager):
    """Collect links from the original lines during the include walk."""

    def __init__(self, netlist_path: str) -> None:
        super().__init__(reserved_names=("netlist.cir",), roots=())
        self.netlist_path = netlist_path
        self.links: list[DataFileLink] = []


def mark_data_files(
    request: dict[str, Any], netlist_path: str, backend: str
) -> dict[str, Any]:
    """``request``, marked when an off-host job for it would ship data files.
    The executing host then has to link them, so the marker selects the
    mandatory ``filesource_data`` runner feature: a worker without it is
    refused before the simulation instead of failing on a missing file."""
    if backend not in OFFHOST_BACKENDS:
        return request
    roots = sim_staging.host_resolved_roots(request)
    for link in data_file_links(netlist_path):
        runner_resident = os.path.isabs(link.ref.target) and any(
            _is_under(link.path, root) for root in roots
        )
        if not runner_resident:
            return {**request, STAGED_DATA_FILES_FIELD: True}
    return request


#: Worker-side probe of the ``filesource_data`` runner feature. A development
#: image can share the release segment yet predate the linking, so ask the
#: installed CLI: the replayed engine passes only if the data is beside it.
WORKER_PROBE = """(
    probe=$(mktemp -d) || exit 1
    trap 'rm -rf -- "$probe"' EXIT
    cd "$probe" || exit 1
    echo '0 0' > probe.dat || exit 1
    echo '.model m filesource (file="probe.dat")' > body.sp || exit 1
    cat > replay <<'KLT_DATA_REPLAY' || exit 1
#!/bin/sh
case "$1" in --version|-v) echo 'ngspice-47'; exit 0;; esac
[ -f probe.dat ] && : > "$(dirname -- "$0")/linked"
exit 1
KLT_DATA_REPLAY
    chmod +x replay || exit 1
    cat > request.json <<'KLT_DATA_REQUEST' || exit 1
{"netlist":"body.sp","analysis":{"kind":"op"},
 "options":{"ngspice_binary":"./replay"}}
KLT_DATA_REQUEST
    klt sim request.json --backend local --format json >/dev/null 2>&1
    [ -f linked ]
)"""


def data_file_links(netlist_path: str) -> tuple[DataFileLink, ...]:
    """Discover the relative data files once for a sweep, including models
    found only in includes. Leave unresolved includes to the engine."""
    stager = _ClosureStager(os.path.abspath(netlist_path))
    try:
        sim_staging._stage_netlist_with(stager, stager.netlist_path, "netlist.cir")
    except IncludeStagingError:
        pass
    return tuple(stager.links)


def link_data_files(
    netlist_path: str, corner_dir: str, *, links: Sequence[DataFileLink] | None = None
) -> tuple[str, ...]:
    """Make every data file the netlist closure's ``filesource`` models read
    resolvable from ``corner_dir``, the directory the engine runs in: each
    relative reference is linked there under the name it is written with
    (copied when a symlink cannot be made). An absolute name already
    resolves. A missing file, a ``$VAR`` name or a relative name klt writes
    its own outputs under is a :class:`SimError` naming it, raised before the
    launch. Reuse the sweep's ``links`` when supplied. Returns the names
    linked, in closure order."""
    if links is None:
        links = data_file_links(netlist_path)
    linked: list[str] = []
    for link in links:
        where = _where(link.carrier, link.ref)
        if "$" in link.ref.target:
            raise SimError(
                f"{where}: data file {link.ref.target!r} names a `$VAR`, which "
                "neither ngspice nor klt expands in a `.model` parameter -- "
                "write the path"
            )
        if not os.path.isfile(link.path):
            raise SimError(
                f"{where}: data file {link.ref.target!r} "
                f"not found (looked for '{link.path}') -- a relative `file=` is "
                "resolved beside the request's netlist, never against the "
                "working directory or an included file's directory"
            )
        if not os.path.isabs(link.ref.target):
            linked.append(_link(link.path, corner_dir, link.ref.target, link.carrier))
    return tuple(linked)


def _link(path: str, corner_dir: str, target: str, carrier: str) -> str:
    corner_dir = os.path.abspath(corner_dir)
    destination = os.path.abspath(os.path.join(corner_dir, target))
    if destination == corner_dir or not _is_under(destination, corner_dir):
        raise SimError(
            f"filesource model in '{carrier}': data file {target!r} resolves "
            "outside the corner directory -- name it without `..` (an off-host "
            "backend flattens the staged name; a local run keeps it as written)"
        )
    if _is_output_name(os.path.relpath(destination, corner_dir).split(os.sep)[0]):
        where = f"filesource model in '{carrier}'"
        raise SimError(_output_name_message(where, target))
    if os.path.lexists(destination):
        if os.path.exists(destination) and os.path.samefile(destination, path):
            return target
        raise SimError(
            f"filesource data file {target!r} would overwrite '{destination}', "
            "which already exists in the corner directory"
        )
    os.makedirs(os.path.dirname(destination), exist_ok=True)
    try:
        os.symlink(path, destination)
    except OSError:
        shutil.copy2(path, destination)
    return target
