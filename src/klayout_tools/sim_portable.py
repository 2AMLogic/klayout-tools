"""Portable per-corner deck and log for ``klt sim`` (issue #3052).

With ``options.keep_artifacts`` a corner's generated deck (``corner.cir``)
and the engine log carry the absolute paths of the machine that ran them --
the PDK model directory, the checkout, the per-corner scratch directory. A
project committing those files as the raw record of a run would have to
rewrite them, so the committed bytes would differ from what the tool wrote.

``options.portable_artifacts: true`` (default off; a no-op without
``keep_artifacts``) makes ``klt sim`` do that rewrite itself, once the corner
has finished: every host root is replaced by a stable ``$TOKEN``,
most specific root first, in the deck, the engine log, the rewritten netlist
copies (``netlist.expanded.cir``, ``netlist.supply_waveforms.cir`` and any
closure file copied beside them) and ``.spiceinit``. The engine always *executes*
the real-path deck -- ngspice does not expand ``$VAR`` in include paths -- so
the portable file is the persisted record, not a re-runnable input.

The substitution map (token -> what it stood for) is echoed in
``environment.portable_artifacts``; the inputs themselves stay identified by
``environment.models_lib_sha256`` and ``environment.netlist_closure``.

The CLI flag ``--portable-paths`` (issues #10937, #10968) is the report's own
counterpart, applied once the run has returned (:func:`portable_report`): the
kept-artifact paths are written relative to an ``outdir`` the report names,
and the free-text fields that quote a host path -- include errors, diagnostic
messages, a dry run's paths -- are made checkout-relative.
"""

from __future__ import annotations

import glob
import ntpath
import os
import re
from collections.abc import Iterable
from typing import Any

from . import env_provenance
from .sim_artifact_paths import portable_artifact_paths
from .sim_batch_worker_engine_build import portable_batch_report
from .sim_errors import SimError

#: Token for the per-corner scratch directory (varies per corner, so it is
#: added per corner rather than to the run-wide root list).
CORNER_DIR_TOKEN = "$CORNER_DIR"

#: Per-corner files rewritten besides the deck and the log: ``.spiceinit``, and
#: every netlist copy klt wrote, with the closure files copied beside it.
_EXTRA_FILES = (".spiceinit",)
_NETLIST_COPIES = ("netlist.expanded.*", "netlist.supply_waveforms.*")

Roots = tuple[tuple[str, str], ...]


def _variants(path: str) -> list[str]:
    """``path`` as given (absolute, normalised) and its symlink-resolved form."""
    out = []
    for candidate in (os.path.abspath(path), os.path.realpath(path)):
        candidate = candidate.rstrip(os.sep)
        if candidate and candidate not in out:
            out.append(candidate)
    return out


def build_roots(
    *,
    request_dir: str,
    artifacts_dir: str,
    models_lib: str | None,
    section_libs: Iterable[str | None] = (),
    osdi_preload: Iterable[str] = (),
    environ: dict[str, str] | None = None,
) -> Roots:
    """The run-wide ``(token, root)`` pairs, in declaration order.

    ``$PDK_ROOT`` (when the environment sets it), ``$MODELS_DIR`` (the
    directory of ``models.lib``), one ``$SECTION_LIB_DIR_<n>`` /
    ``$OSDI_DIR_<n>`` per further model-input directory, ``$REQUEST_DIR``,
    ``$ARTIFACTS_DIR`` and finally ``$HOME``. A symlink-resolved variant of
    each root is substituted too, so the result does not depend on whether
    the host reached a tree through a link.
    """
    env = os.environ if environ is None else environ
    raw: list[tuple[str, str]] = []
    pdk_root = env.get("PDK_ROOT")
    if pdk_root:
        raw.append(("$PDK_ROOT", pdk_root))
    if models_lib:
        raw.append(("$MODELS_DIR", os.path.dirname(os.path.abspath(models_lib))))
    for index, lib in enumerate(dict.fromkeys(p for p in section_libs if p)):
        raw.append((f"$SECTION_LIB_DIR_{index}", os.path.dirname(os.path.abspath(lib))))
    for index, lib in enumerate(dict.fromkeys(osdi_preload)):
        raw.append((f"$OSDI_DIR_{index}", os.path.dirname(os.path.abspath(lib))))
    raw.append(("$REQUEST_DIR", request_dir))
    raw.append(("$ARTIFACTS_DIR", artifacts_dir))
    home = env.get("HOME") or os.path.expanduser("~")
    if home and home != "~":
        raw.append(("$HOME", home))
    roots: list[tuple[str, str]] = []
    seen: set[str] = set()
    for token, path in raw:
        for variant in _variants(path):
            if variant in seen:
                continue
            seen.add(variant)
            roots.append((token, variant))
    return tuple(roots)


def substitute(text: str, roots: Roots) -> str:
    """Replace every root in ``text`` by its token; where roots nest, the
    earlier one in ``roots`` wins (:func:`build_roots` lists the most
    specific first, ``$HOME`` last).

    A root only matches as a whole path prefix (not preceded or followed by a
    path character), so ``/home/u`` never rewrites part of ``/home/user2``.
    """
    ordered = roots
    if not ordered:
        return text
    lookup = {root: token for token, root in ordered}
    pattern = re.compile(
        r"(?<![\w.\-/])(?:"
        + "|".join(re.escape(root) for _token, root in ordered)
        + r")(?![\w.\-])"
    )
    return pattern.sub(lambda match: lookup[match.group(0)], text)


def corner_roots(roots: Roots, corner_dir: str) -> Roots:
    """``roots`` plus this corner's scratch directory as ``$CORNER_DIR``."""
    extra = tuple((CORNER_DIR_TOKEN, v) for v in _variants(corner_dir))
    return extra + roots


def rewrite_corner_files(
    corner_dir: str, deck_path: str, log_path: str, roots: Roots
) -> None:
    """Rewrite the corner's deck, log and companion text files in place.

    Call after the engine has exited and its log has been read. Missing
    files are skipped; an unreadable or unwritable one raises ``OSError``.
    """
    full = corner_roots(roots, corner_dir)
    targets = [deck_path, log_path] + [
        os.path.join(corner_dir, n) for n in _EXTRA_FILES
    ]
    for pattern in _NETLIST_COPIES:
        targets += glob.glob(os.path.join(glob.escape(corner_dir), pattern))
    for path in targets:
        if not os.path.isfile(path):
            continue
        with open(path, encoding="utf-8", errors="surrogateescape", newline="") as fh:
            text = fh.read()
        rewritten = substitute(text, full)
        if rewritten != text:
            with open(
                path, "w", encoding="utf-8", errors="surrogateescape", newline=""
            ) as fh:
                fh.write(rewritten)


def rewrite_corner_artifacts(
    corner_dir: str, deck_path: str, log_path: str, roots: Roots | None
) -> list[dict[str, str]]:
    """:func:`rewrite_corner_files`, as a ``diagnostics`` fragment for the caller.

    ``roots=None`` (``options.portable_artifacts`` off) is a no-op. A failed
    rewrite is a warning, not an error: the host paths simply remain.
    """
    if roots is None:
        return []
    try:
        rewrite_corner_files(corner_dir, deck_path, log_path, roots)
    except OSError as exc:
        return [
            {
                "severity": "warning",
                "code": "unknown",
                "message": (
                    "options.portable_artifacts: could not rewrite the "
                    f"persisted deck/log (host paths remain): {exc}"
                ),
            }
        ]
    return []


# --------------------------------------------------------------------------- #
# Driver entry points: option validation, run-wide roots and the report fragment
# --------------------------------------------------------------------------- #


def portable_artifacts_option(options: dict[str, Any]) -> bool:
    """Validate ``options.portable_artifacts`` (issue #3052): a boolean, default off."""
    value = options.get("portable_artifacts", False)
    if not isinstance(value, bool):
        raise SimError("request.options.portable_artifacts must be a boolean")
    return value


def portable_roots_for_run(
    *,
    portable_artifacts: bool,
    keep_artifacts: bool,
    request_dir: str,
    artifacts_dir: str,
    models_lib: str | None,
    corner_points: list[Any],
    osdi_preload: Any,
) -> Roots | None:
    """Run-wide substitution roots for ``options.portable_artifacts``, or ``None``.

    Only active alongside ``keep_artifacts``: nothing is persisted otherwise.
    """
    if not (portable_artifacts and keep_artifacts):
        return None
    return build_roots(
        request_dir=request_dir,
        artifacts_dir=artifacts_dir,
        models_lib=models_lib,
        section_libs=[
            lib
            for point in corner_points
            if point.process_sections is not None
            for lib in (
                point.section_lib(i, models_lib)
                for i in range(len(point.process_sections))
            )
            if lib != models_lib
        ],
        osdi_preload=osdi_preload,
    )


def portable_environment(
    roots: Roots | None,
    *,
    repo_root: str | None,
    models_lib_sha256: str | None,
) -> dict[str, Any]:
    """``environment.portable_artifacts`` (additive/optional, issue #3052).

    Only present when ``options.portable_artifacts`` rewrote the persisted
    deck/log. Names what each token stood for; the inputs themselves stay
    pinned by ``models_lib_sha256`` / ``netlist_closure``.
    """
    if roots is None:
        return {}
    return {
        "portable_artifacts": {
            "substitutions": _portable_substitutions(
                roots, repo_root=repo_root, models_lib_sha256=models_lib_sha256
            )
        }
    }


def _portable_substitutions(
    roots: Roots, *, repo_root: str | None, models_lib_sha256: str | None
) -> list[dict[str, Any]]:
    """``environment.portable_artifacts.substitutions``: one entry per token
    (issue #3052), with the root it stood for normalised like every other
    path this report echoes (so the report itself carries no host path),
    plus ``$CORNER_DIR``, the per-corner scratch directory."""
    out: list[dict[str, Any]] = [
        {
            "token": CORNER_DIR_TOKEN,
            "stands_for": "per-corner artifact directory",
        }
    ]
    seen: set[str] = set()
    for token, root in roots:
        if token in seen:
            continue
        seen.add(token)
        entry: dict[str, Any] = {
            "token": token,
            "stands_for": env_provenance.repo_relative_path(root, repo_root=repo_root),
        }
        if token == "$MODELS_DIR" and models_lib_sha256 is not None:
            entry["models_lib_sha256"] = models_lib_sha256
        out.append(entry)
    return out


# --------------------------------------------------------------------------- #
# ``--portable-paths``: the paths of the report itself (issues #10937, #10968)
# --------------------------------------------------------------------------- #

#: The two strings an unresolved ``.include`` leaves in ``environment``
#: (issue #2799 / #3074); both quote the netlist and the path looked for.
_INCLUDE_ERROR_KEYS = ("netlist_closure_error", "netlist_identity_error")

# An unresolved Windows target on POSIX can also appear in the attempted
# filename as "<netlist directory>/C:/...". Neither spelling is a repo path.
_WINDOWS_ROOT = r"(?:[A-Za-z]:[\\/]|\\\\)"
_FOREIGN_WINDOWS_PATH = re.compile(r"(?:^|/)" + _WINDOWS_ROOT)
_PATH_START = rf"(?:/|{_WINDOWS_ROOT})"

# Complete fields in the producer's diagnostic formats. Whitespace is legal
# inside every one. Only the remaining free prose needs the envelope scanner.
# A directory name may hold the delimiting quote, so a quote closes a field
# where the producer's own text resumes; other prose ends it at the first one.
_AFTER_QUOTE = r"(?=$|[):,;]|\.(?:\s|$)| (?:line \d|is |does |names |resolves |\(|--))"
_MESSAGE_PATH = re.compile(
    rf"""(?P<open>['"`])(?P<quoted>{_PATH_START}(?:(?!\s(?P=open))[^\r\n])*?)"""
    rf"(?P=open){_AFTER_QUOTE}"
    rf"""|(?P<quote>['"`])(?P<other>{_PATH_START}[^\r\n]*?)(?P=quote)"""
    rf"|(?<= -- )(?P<location>{_PATH_START}[^\r\n]+?)(?=:\d+ reads )"
    rf"|^(?P<source>{_PATH_START}[^\r\n]+?)(?= line \d+: )"
    rf"|(?<=include file )(?P<missing>{_PATH_START}[^\r\n]*?)"
    r"(?=; no analysis started|$)"
    r"|(?<=ngspice splits or transforms: )(?P<directories>[^)\r\n]+)"
)


def portable_report(
    report: dict[str, Any],
    *,
    enabled: bool,
    request: str,
    backend: str | None = None,
    outdir: str | None = None,
) -> dict[str, Any]:
    """The ``--portable-paths`` report, rewritten in place; ``report`` itself
    without the flag (issue #10968).

    First the engine-path rewrite of :func:`portable_batch_report` (issue
    #10937). Then, measured against the checkout containing ``request``:

    - every absolute path in the include-error strings and in each
      ``diagnostics[].message`` (the report's, its corners' and its units')
      is made checkout-relative, or a basename outside the checkout
      (:func:`_portable_text`);
    - a dry run's ``netlist``, ``models_lib``, staged ``source_path`` and
      ``warnings[]`` the same way, so a plan that would not stage reads
      clean too (:func:`_portable_dry_run`);
    - a corner report gains the top-level ``outdir`` the list reports carry
      (:func:`klayout_tools.sim_list_report.scoped_outdir`), and every kept
      artifact path -- ``corners[].artifacts.*``, the plot paths
      (``corners[].artifacts.plots[].path``, top-level ``plots[].path`` and
      ``measurements[].plot``) -- is written relative to it as a POSIX path.
      A named base only exposes paths inside its checkout
      (:func:`portable_artifact_paths`).

    ``outdir`` is the artifacts directory the run resolved (``--outdir``,
    else ``.klt/sim`` beside the request); an off-host run's kept artifacts
    are installed under that same directory before its report returns, so
    one rule covers every backend. ``environment.remote`` (worker
    observations, which the envelope lint skips) is left alone, as is a
    deck- or command-list report's own ``outdir`` and unit paths, which are
    already committable.
    """
    report = portable_batch_report(report, enabled=enabled, backend=backend)
    if not enabled:
        return report
    request_dir = os.path.dirname(os.path.abspath(request))
    checkout = env_provenance.find_checkout_root(request_dir)
    _portable_messages(report, checkout)
    if report.get("dry_run"):
        _portable_dry_run(report, checkout)
    elif isinstance(report.get("corners"), list):
        portable_artifact_paths(
            report, request_dir=request_dir, outdir=outdir, checkout=checkout
        )
    return report


def _checkout_relative(path: str, checkout: Any) -> str:
    """``path`` naming no host directory: relative to ``checkout`` when inside
    it and not git-excluded (the ``netlist`` field's rule), else its basename."""
    if os.name != "nt" and _FOREIGN_WINDOWS_PATH.search(path):
        return ntpath.basename(path.rstrip("/\\")) or "<external>"
    if checkout is not None:
        scoped = env_provenance.repo_relative_path(path, repo_root=checkout)
        if scoped["path"] is not None:
            return scoped["path"]
    return os.path.basename(os.path.normpath(path)) or "<external>"


def _prose_relative(path: str, checkout: Any) -> str:
    """:func:`_checkout_relative` for free text, which the lint scans: a result
    it would read as rooted part way (``sim (rev A)/x``) becomes a basename."""
    relative = _checkout_relative(path, checkout)
    rooted = env_provenance.absolute_paths_in(relative, ())
    return os.path.basename(relative) if rooted else relative


def _portable_text(text: str, checkout: Any, known: Iterable[str] = ()) -> str:
    """Rewrite delimited filenames as whole values, including spaces; first
    any of ``known`` (:func:`_known_paths`), which needs no delimiter."""
    text = _replace_paths(text, known, checkout)
    parts = []
    end = 0
    for match in _MESSAGE_PATH.finditer(text):
        field = match.lastgroup
        assert field is not None
        start, stop = match.span(field)
        parts.append(_portable_prose(text[end:start], checkout))
        value = text[start:stop]
        if field == "directories":
            parts.append(
                ", ".join(
                    _prose_relative(d, checkout) if re.match(_PATH_START, d) else d
                    for d in value.split(", ")
                )
            )
        else:
            parts.append(_prose_relative(value, checkout))
        end = stop
    parts.append(_portable_prose(text[end:], checkout))
    return "".join(parts)


def _portable_prose(text: str, checkout: Any) -> str:
    """``text`` with every absolute host path the envelope lint would report
    (:func:`klayout_tools.env_provenance.absolute_paths_in`) passed through
    :func:`_prose_relative`."""
    return _replace_paths(text, env_provenance.absolute_paths_in(text, ()), checkout)


def _replace_paths(text: str, paths: Iterable[str], checkout: Any) -> str:
    """``text`` with each of ``paths`` passed through :func:`_prose_relative`.

    One pass over the text: a replacement is never rescanned, and a path
    that extends another (``/a/b``, ``/a/b/c``) is rewritten whole.
    """
    matches = sorted(set(paths), key=len, reverse=True)
    if not matches:
        return text
    replaced = {match: _prose_relative(match, checkout) for match in matches}
    pattern = re.compile(
        r"(?<![\w~$.-])(?:" + "|".join(re.escape(match) for match in matches) + ")"
    )
    return pattern.sub(lambda match: replaced[match.group(0)], text)


def _known_paths(report: dict[str, Any]) -> list[str]:
    """The absolute paths a dry run also carries as whole values (``netlist``,
    ``models_lib``, each staged ``source_path``). A warning may quote one
    unquoted, where a space in it would end what the prose scanner sees."""
    values = [report.get("netlist"), report.get("models_lib")]
    for key in ("staged_files", "staged_includes"):
        values += [
            entry.get("source_path")
            for entry in report.get(key) or ()
            if isinstance(entry, dict)
        ]
    return [v for v in values if isinstance(v, str) and os.path.isabs(v)]


def _portable_messages(report: dict[str, Any], checkout: Any) -> None:
    """The free text a report's own code authors: the include errors, every
    ``diagnostics[].message`` (the report's, each corner's and each deck or
    command unit's) and the ``warnings[]`` of a dry run. Call while the
    report's structured paths are still absolute (:func:`_known_paths`)."""
    known = _known_paths(report)
    environment = report.get("environment")
    if isinstance(environment, dict):
        for key in _INCLUDE_ERROR_KEYS:
            if isinstance(environment.get(key), str):
                environment[key] = _portable_text(environment[key], checkout, known)
    holders = [
        entry
        for key in ("corners", "units")
        if isinstance(report.get(key), list)
        for entry in report[key]
    ]
    for diagnostics in (
        report.get("diagnostics"),
        *(holder.get("diagnostics") for holder in holders if isinstance(holder, dict)),
    ):
        for diagnostic in diagnostics or ():
            if isinstance(diagnostic, dict) and isinstance(
                diagnostic.get("message"), str
            ):
                diagnostic["message"] = _portable_text(
                    diagnostic["message"], checkout, known
                )
    if isinstance(report.get("warnings"), list):
        report["warnings"] = [
            _portable_text(w, checkout, known) if isinstance(w, str) else w
            for w in report["warnings"]
        ]


def _portable_dry_run(report: dict[str, Any], checkout: Any) -> None:
    """A dry run's whole-value path strings, which it carries by contract
    (``docs/cli/sim.md``, "Previewing what a job would ship"): ``netlist``,
    ``models_lib`` and each staged file's ``source_path``."""
    for key in ("netlist", "models_lib"):
        if isinstance(report.get(key), str):
            report[key] = _checkout_relative(report[key], checkout)
    for key in ("staged_files", "staged_includes"):
        for entry in report.get(key) or ():
            if isinstance(entry, dict) and isinstance(entry.get("source_path"), str):
                entry["source_path"] = _checkout_relative(
                    entry["source_path"], checkout
                )
