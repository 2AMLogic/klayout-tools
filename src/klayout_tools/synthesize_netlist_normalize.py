"""Normalize a Yosys-written gate-level netlist: host source paths out
(issue #4872, extended for the repo-relative spelling by issue #5594), and
``signed`` qualifiers off (issue #1973).

Yosys names some internal nets after the path it was given for the source
file, e.g. ``\\f$func$/abs/dir/f.v:3$2.x`` (seen with sv2v output that has
functions with casts). ``klt synthesize`` hands Yosys each source in the
spelling :func:`~klayout_tools.synthesize._script_path_text` embedded in
the script: absolute when the source lies outside the run's repo root,
repo-relative (issue #1844) when it lies inside -- and Yosys records that
text verbatim. Either way the written netlist would embed a host- or
repo-dependent directory, so identical requests from different build
roots (or, with a defaulted ``run_id``, even from the same directory)
would differ byte for byte and leak host paths.

:func:`normalize_source_paths` is a pure text transform: it drops each
source's directory prefix in *both* spellings -- the absolute directory
and, when ``repo_root`` is given and the source resolves inside it, the
repo-relative directory -- leaving ``f.v:3`` in the name. Both branches
collapse to the same bare basename, so a netlist built inside a repo is
byte-identical to one built outside it.

:func:`strip_signed_qualifiers` is the other post-write rewrite
``run_synthesize`` applies to the same netlist (issue #1973): it drops the
``signed`` qualifier OpenSTA's Verilog reader rejects, which Yosys preserves
verbatim and offers no flag to suppress.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterable

from . import env_provenance, env_provenance_repo
from ._verilog_text import VERILOG_TOKEN_RE


def _source_spellings(source_paths: Iterable[str], repo_root: str | None) -> set[str]:
    paths = list(source_paths)
    spellings = {os.path.abspath(path) for path in paths}
    if repo_root is not None:
        for path in paths:
            normalized = env_provenance.repo_relative_path(
                path, repo_root=env_provenance_repo.plain_root(repo_root)
            )
            if normalized["scope"] == "repo" and isinstance(normalized["path"], str):
                spellings.add(normalized["path"])
    return spellings


def normalize_source_paths(
    netlist_text: str,
    source_paths: Iterable[str],
    *,
    repo_root: str | None = None,
) -> str:
    """Return ``netlist_text`` with each source's directory prefix removed
    (``<dir>/file.v`` -> ``file.v``), in whichever spelling Yosys recorded:
    the absolute directory always, and the ``repo_root``-relative directory
    as well when the source resolves inside ``repo_root`` (via the same
    :func:`~klayout_tools.env_provenance.repo_relative_path`
    ``_script_path_text`` embeds -- one normalizer, not two).

    Returns the input unchanged (same object) when no prefix occurs, so a
    caller can rewrite the file only when something actually changed.
    """
    dirs = {
        os.path.dirname(p).rstrip("/")
        for p in _source_spellings(source_paths, repo_root)
    }
    # Longest first so a nested directory is not half-stripped by its parent.
    for directory in sorted((d for d in dirs if d), key=len, reverse=True):
        netlist_text = netlist_text.replace(directory + "/", "")
    return netlist_text


def _portable_paths(
    source_paths: list[str], repo_root: str | None, request_dir: str | None
) -> Callable[[str], str]:
    """Return a function that spells a path Yosys recorded without any host
    directory, because the name map goes into a committed report.

    A relative spelling is kept. An absolute one becomes relative to
    ``repo_root``, else to ``request_dir``, when it lies inside; else it is
    ``external-N/<file>``, with ``N`` numbering those directories in
    ``source_paths`` order, then in the order included headers turn up.
    """
    roots = [
        os.path.abspath(root) for root in (repo_root, request_dir) if root is not None
    ]
    external: dict[str, str] = {}

    def portable(path: str) -> str:
        if not os.path.isabs(path):
            return path
        for root in roots:
            relative = os.path.relpath(path, root)
            if relative.split(os.sep)[0] != os.pardir:
                return relative
        directory, name = os.path.split(os.path.normpath(path))
        label = external.setdefault(directory, f"external-{len(external) + 1}")
        return f"{label}/{name}"

    for path in source_paths:
        portable(os.path.abspath(path))
    return portable


def _normalize_identifiers(
    text: str,
    source_paths: list[str],
    repo_root: str | None,
    request_dir: str | None,
) -> tuple[str, dict[str, str]]:
    """Rewrite source locations in escaped identifiers and record the inverse,
    with each original directory made portable."""
    sources = _source_spellings(source_paths, repo_root)
    # An included header may live elsewhere. The function/task call site
    # itself delimits its filename, even when it is absent from the request.
    locations = [
        re.escape(p) + r"(?=:\d+)"
        for p in sorted(sources, key=len, reverse=True)
        if "/" in p
    ]
    locations.append(r"(?<=\$func\$)\S+?(?=:\d+\$\d+)")
    location = re.compile("|".join(locations))
    occupied = {t[0] for t in VERILOG_TOKEN_RE.finditer(text) if t[0].startswith("\\")}
    stems = {
        name: location.sub(lambda m: os.path.basename(m[0]), name)
        for name in occupied
        if "/" in name
    }
    # Yosys runs in ``repo_root``. Colliding names are ordered by where each
    # file sits relative to the request, so the build root cannot reorder them.
    cwd = repo_root or request_dir or os.sep
    base = request_dir or cwd

    def order(name: str) -> tuple[str, str]:
        return stems[name], location.sub(
            lambda m: os.path.relpath(os.path.join(cwd, m[0]), base), name
        )

    renames: dict[str, str] = {}
    for name in sorted(stems, key=order):
        stem = stems[name]
        if stem == name:
            continue
        # The line number's colon makes the new name an escaped identifier
        # too. Reserve every original spelling before assigning any new one.
        normalized = stem
        suffix = 0
        while normalized in occupied:
            suffix += 1
            normalized = f"{stem}$klt${suffix}"
        occupied.add(normalized)
        renames[name] = normalized

    if renames:
        text = VERILOG_TOKEN_RE.sub(lambda token: renames.get(token[0], token[0]), text)
    portable = _portable_paths(source_paths, repo_root, request_dir)
    return text, {
        new[1:]: location.sub(lambda m: portable(m[0]), old)[1:]
        for old, new in renames.items()
    }


def rewrite_netlist(
    netlist_path: str,
    original_text: str,
    new_text: str,
    source_paths: Iterable[str],
    *,
    repo_root: str | None = None,
    request_dir: str | None = None,
    preserve_state: bool = False,
) -> dict[str, dict[str, str]]:
    """Write ``new_text`` (already post-processed by the caller) to
    ``netlist_path`` with source paths normalized out, only if the result
    differs from ``original_text`` -- an unaffected netlist is never touched,
    mtime included. Return the reverse name map for a state-preserving run.
    """
    fields = {}
    if preserve_state:
        final_text, fields["netlist_name_map"] = _normalize_identifiers(
            new_text, list(source_paths), repo_root, request_dir
        )
    else:
        final_text = normalize_source_paths(new_text, source_paths, repo_root=repo_root)
    if final_text != original_text:
        with open(netlist_path, "w", encoding="utf-8") as handle:
            handle.write(final_text)
    return fields


#: Matches a Verilog ``signed`` qualifier immediately following a
#: declaration keyword (``input``/``output``/``inout``/``wire``/``reg``/
#: ``logic``) -- ``output signed [15:0] sample;``, ``wire signed [7:0]
#: mid;``, ``input wire signed [3:0] a;`` -- issue #1973's Failure 1.
#:
#: Yosys's own ``write_verilog`` (`synthesize._write_script`'s final line)
#: preserves every port/wire's ``signed`` attribute verbatim and has no flag
#: to suppress it, but OpenSTA's Verilog reader (used by ``klt
#: place-and-route`` at the floorplan stage) rejects the keyword outright
#: with a bare syntax error. :func:`strip_signed_qualifiers` runs a
#: post-write text rewrite -- the cleanest option Yosys's own pass set
#: offers (there is no ``nosigned``-style ``write_verilog`` flag, and no
#: separate pass clears a wire's ``is_signed`` attribute) -- so the emitted
#: netlist never carries the keyword at all.
#:
#: Anchored to a declaration keyword (never a bare ``\bsigned\b``) so a
#: ``$signed(...)`` cast used in an expression -- fully supported by every
#: downstream reader, and RTL's own recommended replacement for a ``signed``
#: port/wire (see ``docs/guides/digital-review/rtl-style-guide.md``) -- is
#: never touched: `$signed(` is never immediately preceded by one of these
#: keywords plus whitespace.
_SIGNED_DECL_RE = re.compile(r"\b(input|output|inout|wire|reg|logic)(\s+)signed(\s+)")


def strip_signed_qualifiers(netlist_text: str) -> str:
    """Rewrite every ``<decl-keyword> signed`` in ``netlist_text`` to just
    ``<decl-keyword>``, dropping the ``signed`` qualifier and the single run
    of whitespace that followed it while keeping the whitespace that
    preceded it -- ``"output signed [15:0] sample;"`` becomes ``"output
    [15:0] sample;"`` (issue #1973's Failure 1; see :data:`_SIGNED_DECL_RE`).

    A pure text transform (no dependency on the writing Yosys version) so it
    is safe to run over anything ``synthesize._run_yosys`` produced -- and
    cheap enough to always run, matching ``run_synthesize``'s existing
    unconditional netlist-normalization posture (``-noattr`` itself is
    unconditional). It moved here from ``synthesize.py`` under that file's
    size ratchet (issue #11250); ``synthesize._strip_signed_qualifiers``
    re-exports it.
    """
    return _SIGNED_DECL_RE.sub(r"\1\2", netlist_text)
