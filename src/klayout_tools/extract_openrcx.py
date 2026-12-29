"""``klt extract`` with ``"engine": "openrcx"`` (issue #12076): one SPEF per
interconnect corner from a routed DEF, through OpenROAD's OpenRCX and the
PDK's own rules files.

Request-document only. It is a different parasitic model from ``klt extract
--parasitics``, which reads GDSII/OASIS and applies klt's curated R/C tables:
here OpenRCX reads the DEF, takes capacitance from the rules file and (with
``-lef_res``) resistance from the tech LEF, so each corner names both. See
"OpenRCX engine" in docs/cli/extract.md.
"""

from __future__ import annotations

import contextlib
import os
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any

from ._artifact_envelope import (
    hashed_output_envelope,
    path_envelope,
    request_dir_locator,
)
from ._digest import content_hash_required
from ._openroad_engine import container_runtime_hint, openroad_version, run_openroad
from ._openroad_io import (
    format_engine_error,
    openroad_banner_version,
    script_stem,
    write_script,
)
from ._openroad_mount_hint import mount_namespace_hint
from ._paths import resolve_relative
from ._provenance import INPUT_ROLE_LAYOUT, build_provenance
from ._report_verify import load_committed_report
from ._request_fields import check_known_fields
from ._tcl import tcl_literal
from .env_provenance import find_checkout_root
from .env_provenance_repo import output_root
from .extract_base import SCHEMA_VERSION, ExtractError
from .output_lock import hold_output_dir

#: The request document's ``engine`` value that selects this module.
OPENRCX_ENGINE = "openrcx"

#: Interconnect corners, in report order -- the keys ``klt sta``'s map-form
#: ``spef`` accepts.
CORNERS = ("min", "nom", "max")

_REQUEST_FIELDS = (
    "engine",
    "file",
    "lefs",
    "corners",
    "output_dir",
    "merge_via_res",
)
_CORNER_FIELDS = ("rules", "tech_lef")

#: A quoted string, ``;``, or any other whitespace-delimited DEF word.
_DEF_TOKEN_RE = re.compile(r'"(?:\\.|[^"\\])*"|;|[^\s;]+')

_RCX_WARNING = "[WARNING RCX-"
#: ``-ext_model_file`` is deprecated in current OpenRCX. klt chose the option
#: (it is the one older builds also accept), so a caller cannot act on this.
_OWN_DEPRECATION = "[WARNING RCX-0514]"


@dataclass(frozen=True)
class _Request:
    """A validated request: every path absolute, readable and hashed later."""

    def_path: str
    lefs: tuple[str, ...]
    #: ``{corner: {"tech_lef": path, "rules": path}}`` in :data:`CORNERS` order.
    corners: dict[str, dict[str, str]]
    output_dir: str
    merge_via_res: bool


def _fail(field: str, problem: str) -> ExtractError:
    return ExtractError(f"`klt extract` request field '{field}' {problem}")


def _absolute(path: str) -> str:
    """``path`` made absolute the way the filesystem reads it: ``..`` after a
    symlinked directory leaves the link's *target*, so it must not be folded
    textually (``os.path.abspath``). The final name is kept, link or not."""
    head, tail = os.path.split(path)
    if tail in ("", os.curdir, os.pardir):
        return os.path.realpath(path)
    return os.path.join(os.path.realpath(head or os.curdir), tail)


def _input_file(value: Any, field: str, base_dir: str) -> str:
    """``value`` as the absolute path of a readable input file."""
    if not isinstance(value, str) or not value:
        raise _fail(field, "must be a non-empty string")
    path = resolve_relative(value, base_dir)
    # Tested as written: resolution would fold `missing/..` away.
    if not os.path.isfile(path):
        raise _fail(field, f"names a file that was not found: {value}")
    path = _absolute(path)
    try:
        with open(path, "rb") as handle:
            handle.read(1)
    except OSError as exc:
        raise _fail(field, f"names a file that cannot be read: {exc}") from exc
    return path


def _corners(value: Any, base_dir: str) -> dict[str, dict[str, str]]:
    if not isinstance(value, dict) or not value:
        raise _fail("corners", "must be a non-empty object")
    unknown = [key for key in value if key not in CORNERS]
    if unknown:
        raise _fail(
            "corners",
            f"has unknown interconnect corner '{unknown[0]}' -- allowed keys "
            f"are {', '.join(CORNERS)}",
        )
    resolved: dict[str, dict[str, str]] = {}
    for corner in CORNERS:
        if corner not in value:
            continue
        entry = value[corner]
        name = f"corners.{corner}"
        if not isinstance(entry, dict) or set(entry) != set(_CORNER_FIELDS):
            raise _fail(name, "must be an object with exactly 'rules' and 'tech_lef'")
        resolved[corner] = {
            key: _input_file(entry[key], f"{name}.{key}", base_dir)
            for key in _CORNER_FIELDS
        }
    return resolved


def _parse_request(request: dict[str, Any], base_dir: str) -> _Request:
    check_known_fields(request, _REQUEST_FIELDS, verb="extract", error_cls=ExtractError)
    lefs = request.get("lefs")
    if not isinstance(lefs, list) or not lefs:
        raise _fail("lefs", "must be a non-empty array of cell and macro LEF paths")
    merge_via_res = request.get("merge_via_res")
    if merge_via_res is None:  # absent or `null`, as for other request fields
        merge_via_res = True
    if not isinstance(merge_via_res, bool):
        raise _fail("merge_via_res", "must be a boolean")
    output_dir = request.get("output_dir")
    if output_dir is None:
        output_dir = os.path.join(".klt", "openrcx")
    elif not isinstance(output_dir, str) or not output_dir:
        raise _fail("output_dir", "must be a non-empty string")
    return _Request(
        def_path=_input_file(request.get("file"), "file", base_dir),
        lefs=tuple(
            _input_file(lef, f"lefs[{index}]", base_dir)
            for index, lef in enumerate(lefs)
        ),
        corners=_corners(request.get("corners"), base_dir),
        output_dir=os.path.realpath(resolve_relative(output_dir, base_dir)),
        merge_via_res=merge_via_res,
    )


def _def_statements(lines: Iterable[str]) -> Iterator[list[str]]:
    """The DEF's ``;``-terminated statements as word lists, wherever the file
    breaks its lines. The ``PROPERTYDEFINITIONS`` header and ``END <section>``
    have no ``;``."""
    words: list[str] = []
    for line in lines:
        for word in _DEF_TOKEN_RE.findall(line):
            if word.startswith("#"):
                break
            if word == ";":
                yield words
                words = []
                continue
            words.append(word)
            if words == ["PROPERTYDEFINITIONS"] or (
                len(words) == 2 and words[0] == "END"
            ):
                words = []


def _def_header(path: str) -> tuple[str, int | None]:
    """The DEF's ``DESIGN`` name and declared ``NETS`` count (``None`` when it
    has no ``NETS`` section)."""
    design: str | None = None
    nets: int | None = None
    with open(path, encoding="utf-8", errors="replace") as handle:
        for words in _def_statements(handle):
            if len(words) != 2:
                continue
            keyword, value = words
            if keyword == "DESIGN" and design is None:
                design = value
            elif keyword == "NETS" and value.isdigit():
                nets = int(value)
                break
    if design is None:
        raise _fail("file", "is not a DEF: it has no 'DESIGN <name> ;' statement")
    return design, nets


def script_lines(
    *,
    tech_lef: str,
    lefs: Iterable[str],
    def_path: str,
    rules: str,
    spef_path: str,
    merge_via_res: bool,
) -> list[str]:
    """One corner's OpenROAD session (LibreLane's ``rcx.tcl`` recipe). The
    tech LEF must be read first."""
    extract = f"extract_parasitics -ext_model_file {tcl_literal(rules)} -lef_res"
    if not merge_via_res:
        extract += " -no_merge_via_res"
    return [
        *(f"read_lef {tcl_literal(lef)}" for lef in (tech_lef, *lefs)),
        f"read_def {tcl_literal(def_path)}",
        "define_process_corner -ext_model_index 0 X",
        extract,
        f"write_spef {tcl_literal(spef_path)}",
    ]


def _digests(paths: Iterable[str]) -> dict[str, str]:
    try:
        return {path: content_hash_required(path) for path in dict.fromkeys(paths)}
    except OSError as exc:
        raise ExtractError(f"could not hash an OpenRCX input: {exc}") from exc


def _spef_net_count(path: str) -> int:
    """``*D_NET`` sections in ``path``; ``0`` when OpenRCX wrote no file, which
    is what it does (with exit status 0) for a DEF holding no routed wire."""
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return sum(line.startswith("*D_NET") for line in handle)
    except FileNotFoundError:
        return 0
    except OSError as exc:
        raise ExtractError(f"could not read the SPEF '{path}': {exc}") from exc


def _rcx_warnings(stdout: str) -> list[str]:
    return [
        line.strip()
        for line in stdout.splitlines()
        if line.strip().startswith(_RCX_WARNING)
        and not line.strip().startswith(_OWN_DEPRECATION)
    ]


def _remove(path: str) -> None:
    with contextlib.suppress(FileNotFoundError):
        os.remove(path)


def _run_corner(
    req: _Request, corner: str, *, partial: str, stem: str, checkout: Any
) -> dict[str, Any]:
    """Extract one corner into ``partial``; raise unless it holds nets."""
    script = os.path.join(req.output_dir, f"openrcx_{stem}_{corner}.tcl")
    metrics = os.path.join(req.output_dir, f"openrcx_{stem}_{corner}.metrics.json")
    files = req.corners[corner]
    _remove(partial)
    write_script(
        script,
        script_lines(
            tech_lef=files["tech_lef"],
            lefs=req.lefs,
            def_path=req.def_path,
            rules=files["rules"],
            spef_path=partial,
            merge_via_res=req.merge_via_res,
        ),
        label="extract openrcx",
        error_cls=ExtractError,
    )
    completed = run_openroad(
        script, metrics, error_cls=ExtractError, repo_root=output_root(checkout)
    )
    with completed.diagnostics(ExtractError):
        if completed.returncode != 0:
            raise ExtractError(
                format_engine_error(
                    completed,
                    context=f"OpenRCX run for the {corner} corner",
                    hints=(
                        container_runtime_hint(completed),
                        mount_namespace_hint(completed, None),
                    ),
                )
            )
        warnings = _rcx_warnings(completed.stdout)
        net_count = _spef_net_count(partial)
        if net_count == 0:
            raise ExtractError(
                " -- ".join(
                    [
                        f"OpenRCX wrote no nets for the {corner} corner "
                        "(is the DEF routed?)",
                        *warnings,
                    ]
                )
            )
    return {
        "net_count": net_count,
        "version": openroad_banner_version(completed.stdout),
        "warnings": warnings,
        "engine_log": completed.engine_log,
    }


def _spef_envelope(path: str, *, checkout: Any, base_dir: str) -> dict[str, Any]:
    """The written SPEF as ``{path, scope, sha256}``. A withheld path (no
    checkout, say) still gets the request-relative ``request_dir_path``, so the
    caller can find the file it has to hand to ``klt sta``."""
    envelope = hashed_output_envelope(path, checkout=checkout)
    if envelope["path"] is None and "request_dir_path" not in envelope:
        envelope["request_dir_path"] = request_dir_locator(path, request_dir=base_dir)
    return envelope


def _engine_version(runs: dict[str, dict[str, Any]]) -> tuple[str | None, list[str]]:
    """The one OpenROAD build the corners' own banners name, and the warnings.

    Corners that ran different builds have no single version, so it is
    ``None``. ``openroad -version`` is probed only when no run had a banner.
    """
    builds = {corner: run["version"] for corner, run in runs.items()}
    named = {build for build in builds.values() if build}
    if len(named) > 1:
        each = ", ".join(f"{c}: {b or 'unresolved'}" for c, b in builds.items())
        return None, [
            "engine version mixed: engine_version is null because the corners "
            f"ran different OpenROAD builds ({each})"
        ]
    version = named.pop() if named else openroad_version()
    if version is None:
        return None, ["engine version unresolved: engine_version is null"]
    return version, []


@contextlib.contextmanager
def _published(partials: dict[str, str], finals: dict[str, str]) -> Iterator[None]:
    """Rename every partial SPEF to its final name, all or none.

    The files being replaced are set aside until the ``with`` body succeeds;
    on any failure they are put back and the newly published files removed.
    """
    previous: dict[str, str] = {}
    created: list[str] = []
    try:
        for corner, final in finals.items():
            if os.path.islink(final) or os.path.isfile(final):
                os.replace(final, f"{final}.previous")
                previous[final] = f"{final}.previous"
            os.replace(partials[corner], final)
            if final not in previous:
                created.append(final)
        yield
    except BaseException:
        for final in created:
            with contextlib.suppress(OSError):
                _remove(final)
        for final, saved in previous.items():
            # A failed restore leaves the old SPEF under its `.previous` name.
            with contextlib.suppress(OSError):
                os.replace(saved, final)
        raise
    for saved in previous.values():
        with contextlib.suppress(OSError):
            _remove(saved)


def load_committed_extract_report(
    path: str, error_cls: type[Exception]
) -> dict[str, Any]:
    """:func:`~klayout_tools._report_verify.load_committed_report` for ``klt
    extract``'s ``--check``/``--rerun`` verifiers, refusing this engine: they
    re-hash a deck and a netlist, which an OpenRCX report has neither of, so
    they would call an unchanged report drifted."""
    report = load_committed_report(path, error_cls)
    if report.get("engine") == OPENRCX_ENGINE:
        raise error_cls(
            f"--check does not support engine '{OPENRCX_ENGINE}' reports; re-run "
            "the request and compare the input digests"
        )
    return report


def run_openrcx_extract(request: dict[str, Any], base_dir: str) -> dict[str, Any]:
    """Run OpenRCX once per requested corner and return the report.

    ``base_dir`` anchors the request's relative paths. SPEFs take their final
    names only once every corner has produced one, and all together, so a
    failed run leaves the previous files in place. Raises :class:`ExtractError`
    (or :class:`~klayout_tools.output_lock.OutputLockError` when another run
    owns ``output_dir``).
    """
    req = _parse_request(request, base_dir)
    inputs = (
        req.def_path,
        *req.lefs,
        *(path for files in req.corners.values() for path in files.values()),
    )
    digests = _digests(inputs)
    # Read after hashing, so the re-hash below covers what it saw.
    design, def_net_count = _def_header(req.def_path)
    checkout = find_checkout_root(base_dir)
    stem = script_stem(os.path.splitext(os.path.basename(req.def_path))[0])
    finals = {
        corner: os.path.join(req.output_dir, f"{stem}.{corner}.spef")
        for corner in req.corners
    }
    partials = {corner: f"{path}.partial" for corner, path in finals.items()}

    with hold_output_dir(req.output_dir):
        try:
            os.makedirs(req.output_dir, exist_ok=True)
            runs = {
                corner: _run_corner(
                    req,
                    corner,
                    partial=partials[corner],
                    stem=stem,
                    checkout=checkout,
                )
                for corner in req.corners
            }
            if _digests(inputs) != digests:
                raise ExtractError("an OpenRCX input changed during extraction")
            with _published(partials, finals):
                # Hashed while the directory is still this run's.
                spefs = {
                    corner: _spef_envelope(path, checkout=checkout, base_dir=base_dir)
                    for corner, path in finals.items()
                }
        except OSError as exc:
            raise ExtractError(
                f"could not write to output directory '{req.output_dir}': {exc}"
            ) from exc
        finally:
            for partial in partials.values():
                with contextlib.suppress(OSError):
                    _remove(partial)

    def envelope(path: str) -> dict[str, Any]:
        return {
            **path_envelope(path, repo_root=checkout),
            "sha256": digests[path],
        }

    warnings = [
        f"{corner}: {line}" for corner, run in runs.items() for line in run["warnings"]
    ]
    warnings += [
        f"{corner}: the SPEF has {run['net_count']} nets but the DEF declares "
        f"{def_net_count}; the others have no parasitics"
        for corner, run in runs.items()
        if def_net_count is not None and run["net_count"] < def_net_count
    ]
    version, version_warnings = _engine_version(runs)
    warnings += version_warnings
    provenance = build_provenance(input_path=None)
    # The verified digest, not a re-read: the DEF may have changed since.
    provenance["input"] = {
        "content_hash": digests[req.def_path],
        "role": INPUT_ROLE_LAYOUT,
    }
    provenance["engine"] = {"name": "openroad", "version": version}
    return {
        "schema_version": SCHEMA_VERSION,
        "engine": OPENRCX_ENGINE,
        "engine_version": version,
        "design": design,
        "def": envelope(req.def_path),
        "lefs": [envelope(lef) for lef in req.lefs],
        "merge_via_res": req.merge_via_res,
        "def_net_count": def_net_count,
        "corners": {
            corner: {
                "spef": spefs[corner],
                "rules": envelope(req.corners[corner]["rules"]),
                "tech_lef": envelope(req.corners[corner]["tech_lef"]),
                "net_count": run["net_count"],
                "engine_version": run["version"],
                "engine_log": run["engine_log"],
            }
            for corner, run in runs.items()
        },
        "warnings": warnings,
        "provenance": provenance,
    }
