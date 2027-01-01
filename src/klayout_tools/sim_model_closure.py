"""Pre-dispatch observation of the ngspice corner deck's model libraries."""

from __future__ import annotations

import hashlib
import io
import ntpath
import os
import re
import tempfile
from collections import deque
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from . import sim_spiceinit
from ._digest import normalize_sha256
from .sim_include_reader import ClosureReader
from .sim_model_closure_requirement import refuse_unobservable_backend
from .sim_staging_data import data_file_links
from .sim_staging_worker_libs import (
    _INCLUDE,
    _include_target,
    _IncompleteScan,
    _join_backslash_lines,
    _library_calls,
    init_commands,
)

if TYPE_CHECKING:
    from .sim import _ResolvedSimRequest
    from .sim_corner_point import CornerPoint

# Bound the observation independently of simulator or transport limits.
_MAX_BYTES = 256 << 20
_MAX_READS = 4096
_MAX_DEPTH = 64
_MAX_ENTRIES = 65536
# Init settings common on the fleet that preserve ordinary section/search rules.
_SIMPLE_INIT = re.compile(
    r"\s*set\s+(?:(?:num_threads|numdgt|wnflag)\s*=\s*\d+|ngbehavior\s*=\s*hsa?)\s*",
    re.I,
)


@dataclass
class _Source:
    digest: str
    data: bytes
    lines: int


class _Sources:
    """Share a single read of each file's raw bytes across corner selections."""

    def __init__(self) -> None:
        self.files: dict[str, _Source] = {}
        self.remaining = _MAX_BYTES
        self.remaining_lines = 2_000_000
        self.reads = 0

    def charge(self, depth: int) -> None:
        self.reads += 1
        if depth > _MAX_DEPTH or self.reads > _MAX_READS:
            raise _IncompleteScan

    def read(self, real: str) -> _Source:
        if real not in self.files:
            if not os.path.isfile(real):
                raise _IncompleteScan
            with open(real, "rb") as stream:
                size = os.fstat(stream.fileno()).st_size
                if size > self.remaining:
                    raise _IncompleteScan
                data = stream.read(size + 1)
            if len(data) != size or b"\x00" in data:
                raise _IncompleteScan
            self.files[real] = _Source(
                hashlib.sha256(data).hexdigest(), data, data.count(b"\n") + 1
            )
        source = self.files[real]
        self.remaining -= len(source.data)
        self.remaining_lines -= source.lines
        if self.remaining < 0 or self.remaining_lines < 0:
            raise _IncompleteScan
        return source


_Calls = dict[str | None, list[tuple[str, str | None]]]


class _Deck:
    """One search path and library cache per distinct sequence of model cards."""

    def __init__(self, sources: _Sources) -> None:
        self.sources = sources
        self.reader = ClosureReader(strict=True, expand_variables=True)
        self.libraries: dict[str, tuple[_Calls, set[str]]] = {}
        self.design_may_link_data = False

    def inline(
        self,
        path: str,
        files: set[str],
        active: frozenset[str] = frozenset(),
        *,
        library: bool = False,
        body: bool = False,
    ) -> Iterator[str]:
        real = os.path.realpath(path)
        self.sources.charge(len(active))
        if real in active:
            raise _IncompleteScan
        source = self.sources.read(real)
        files.add(real)
        opened = self.reader.open(path, library=library)
        for raw in io.BytesIO(source.data):
            line = raw.rstrip(b"\r\n").decode("utf-8", errors="surrogateescape")
            match = _INCLUDE.match(line)
            if match is None:
                yield line
                continue
            target = _include_target(line, match, strict=True)
            if body and ("$" in target or target.startswith("~")):
                # The dispatcher can relocate this body into the corner directory.
                raise _IncompleteScan
            hit = self.reader.include(target, os.path.dirname(opened))
            if hit is None:
                raise _IncompleteScan
            yield from self.inline(hit, files, active | {real})
            self.reader.finish(hit)

    def section(
        self,
        path: str,
        selected: str,
        files: set[str],
        active: frozenset[tuple[str, str]] = frozenset(),
    ) -> None:
        real = os.path.realpath(path)
        key = (real, selected.lower())
        self.sources.charge(len(active))
        if key in active:
            raise _IncompleteScan
        if real not in self.libraries:
            inline_files: set[str] = set()
            lines = self.inline(real, inline_files, library=True)
            calls = _library_calls(
                list(_join_backslash_lines(lines)), library=True, strict=True
            )
            self.libraries[real] = calls, inline_files
        calls, inline_files = self.libraries[real]
        files.update(inline_files)
        if key[1] not in calls:
            raise _IncompleteScan
        self.expand(calls[key[1]], real, files, active | {key})

    def evidence(self, root: str, path: str, section: str) -> dict[str, Any]:
        real = os.path.realpath(path)
        files: set[str] = set()
        self.section(real, section, files)
        files.discard(real)
        base = os.path.dirname(real)
        digests = {}
        for child in sorted(files):
            relative = os.path.relpath(child, base)
            if not _relative(relative):
                raise _IncompleteScan
            digests[relative] = self.sources.files[child].digest
        return {
            "library": root,
            "name": os.path.basename(path),
            "section": section,
            "files": digests,
        }

    def expand(
        self,
        calls: Sequence[tuple[str, str | None]],
        carrier: str,
        files: set[str],
        active: frozenset[tuple[str, str]] = frozenset(),
    ) -> None:
        for target, section in calls:
            hit = self.reader.library(
                target, os.path.dirname(carrier), library=carrier if active else None
            )
            if hit is None or section is None:
                raise _IncompleteScan
            self.section(hit, section, files, active)

    def prime(self, param_file: str | None, body: str) -> None:
        """Read the parameter file and netlist before expanding any model card."""
        param_calls: _Calls = {}
        if param_file:
            param_calls = _library_calls(
                list(self.inline(param_file, set())), library=False, strict=True
            )
            self.reader.finish(param_file)
            self.reader.search.drop_empty_param_dirs()
        design_files: set[str] = set()
        deque(self.inline(body, design_files, body=True), maxlen=0)
        # A netlist .lib can itself declare a filesource. Only these designs
        # need the local runner's link discovery when a model operand could
        # also name a file in the corner's working directory.
        self.design_may_link_data = any(
            re.search(
                rb"filesource|^(?:\xef\xbb\xbf)?[ \t]*\.lib",
                self.sources.files[p].data,
                re.I | re.M,
            )
            for p in design_files
        )
        self.reader.finish(body)
        if param_file:
            self.expand(param_calls[None], param_file, set())


def _override_roots(points: Sequence[CornerPoint]) -> dict[str, str]:
    """Each per-section library ref's root name, numbered in the order of
    ``resolve_corner_section_libs`` over the request's whole expansion. A run
    that dispatches only some units (a unit slice, #12425) still names the
    positions of its own ``environment.corner_section_libs``."""
    refs = dict.fromkeys(
        ref for point in points for ref in point.process_section_libs or () if ref
    )
    return {ref: f"corner_section_libs[{index}]" for index, ref in enumerate(refs)}


def _selections(
    points: Sequence[CornerPoint],
    default: str | None,
    overrides: dict[str, str],
) -> Iterator[tuple[tuple[str, str, str], ...]]:
    seen: set[tuple[tuple[str, str, str], ...]] = set()
    for point in points:
        sections = point.process_sections or ([point.process] if point.process else [])
        cards = []
        for index, section in enumerate(sections):
            path = point.section_lib(index, default)
            if not path:
                raise _IncompleteScan
            # The generated .lib card writes both operands without quotes.
            if not _safe_word(section) or re.search(r"""[\s"']""", path):
                raise _IncompleteScan
            explicit = point.process_section_libs and point.process_section_libs[index]
            root = overrides[explicit] if explicit else "models.lib"
            cards.append((root, path, section))
        key = tuple(cards)
        if key and key not in seen:
            seen.add(key)
            yield key


def _ordinary_init(init: dict[str, Any] | None) -> bool:
    if init is None:
        return False
    lines = init["lines"] or ()
    if init["source"] == "home":
        with open(sim_spiceinit.home_spiceinit_path(), "rb") as stream:
            data = stream.read(32769)
        if (
            len(data) > 32768
            or "sha256:" + hashlib.sha256(data).hexdigest() != init["sha256"]
        ):
            return False
        lines = data.decode("utf-8").split("\n")
    return all(
        _SIMPLE_INIT.fullmatch(cmd) for cmd in init_commands(lines) if cmd.strip()
    )


def capture(
    resolved: _ResolvedSimRequest,
    backend: str,
    points: Sequence[CornerPoint],
    init: dict[str, Any] | None,
    *,
    fresh: bool,
) -> list[list[dict[str, Any]]] | None:
    """Dependencies grouped by ordered deck selection, then by root library.

    A null observation covers an unsupported or incomplete walk, including
    reused results for which this invocation cannot observe the original files.
    ``backend`` is final here, so this is also where a request that requires a
    closure is refused on a backend that never observes one (#12406).
    """
    refuse_unobservable_backend(resolved.request, backend)
    if (
        backend not in ("local", "local-parallel")
        or resolved.engine != "ngspice"
        or not fresh
    ):
        return None
    if not (resolved.models_lib or resolved.corner_section_libs):
        return []
    if any(point.supply_waveforms for point in points):
        return None  # a rewritten body can change the search path
    targets: set[str] = set()
    may_link_data = False
    sources = _Sources()
    result = []
    entries = 0
    try:
        if not _ordinary_init(init):
            return None
        overrides = _override_roots(resolved.corner_points)
        for selection in _selections(points, resolved.models_lib, overrides):
            walk = _Deck(sources)
            walk.prime(resolved.param_file, resolved.dispatch_netlist_path)
            group = []
            for root, path, section in selection:
                item = walk.evidence(root, path, section)
                entries += 1 + len(item["files"])
                if entries > _MAX_ENTRIES:
                    return None
                group.append(item)
            result.append(group)
            targets.update(
                os.path.normpath(target) for target in walk.reader.search.hits
            )
            may_link_data |= walk.design_may_link_data
        if _cwd_shadows(resolved, points, targets, may_link_data):
            return None
    except (OSError, ValueError, RecursionError, _IncompleteScan):
        return None
    return result


def _cwd_shadows(
    resolved: _ResolvedSimRequest,
    points: Sequence[CornerPoint],
    targets: set[str],
    may_link_data: bool,
) -> bool:
    """The engine tries its working directory first. With a competing file
    there, a shared observation for these corners would identify the wrong tree."""
    if not targets:
        return False
    if targets & {
        "corner.cir",
        "ngspice.log",
        "corner.json",
        ".spiceinit",
        "probe.cir",
        "probe.log",
    }:
        return True
    parent = (
        resolved.artifacts_dir if resolved.keep_artifacts else tempfile.gettempdir()
    )
    if any(
        t.startswith("../") and os.path.isfile(os.path.join(parent, t[3:]))
        for t in targets
    ):
        return True
    if may_link_data and any(
        os.path.normpath(link.ref.target) in targets
        for link in data_file_links(resolved.dispatch_netlist_path)
    ):
        return True
    if resolved.keep_artifacts:
        for point in points:
            cwd = os.path.join(parent, point.slug)
            if os.path.isdir(cwd) and any(
                os.path.isfile(os.path.join(cwd, t)) for t in targets
            ):
                return True
    return False


def _safe_word(value: Any) -> bool:
    return (
        isinstance(value, str)
        and bool(value)
        and "/" not in value
        and "\\" not in value
        and not any(char.isspace() for char in value)
        and value.isprintable()
    )


def _relative(path: Any) -> bool:
    return (
        isinstance(path, str)
        and path not in ("", ".", "..")
        and path.isprintable()
        and not ntpath.splitdrive(path)[0]
        and not path.startswith("/")
        and "\\" not in path
        and path == os.path.normpath(path)
    )


def _lift_root(entry: dict[str, Any]) -> dict[str, Any] | None:
    library, name, section = (entry.get(k) for k in ("library", "name", "section"))
    files = entry["files"]
    if not (
        isinstance(library, str)
        and re.fullmatch(r"models\.lib|corner_section_libs\[(?:0|[1-9]\d*)\]", library)
        and _safe_word(name)
        and _safe_word(section)
    ):
        return None
    digests = {}
    for path, raw_digest in files.items():
        digest = normalize_sha256(raw_digest)
        if digest is None or not _relative(path):
            return None
        digests[path] = digest
    return {"library": library, "name": name, "section": section, "files": digests}


def runner_closure(report: dict[str, Any]) -> list[list[dict[str, Any]]] | None:
    """Lift one job's complete observation. A malformed member invalidates it all."""
    env = report.get("environment") if isinstance(report, dict) else None
    groups = env.get("model_library_closure") if isinstance(env, dict) else None
    if not isinstance(groups, list):
        return None
    result = []
    remaining = _MAX_ENTRIES
    for group in groups:
        if not isinstance(group, list) or not group:
            return None
        roots = []
        for entry in group:
            if not isinstance(entry, dict) or not isinstance(entry.get("files"), dict):
                return None
            remaining -= 1 + len(entry["files"])
            if remaining < 0:
                return None
            root = _lift_root(entry)
            if root is None:
                return None
            roots.append(root)
        result.append(roots)
    return result
