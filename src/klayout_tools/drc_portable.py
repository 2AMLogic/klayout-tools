"""Opt-in ``portable_paths`` rewrite for ``klt drc`` reports (issue #8986).

A default ``klt drc --engine klayout`` report records two host paths, so a
committed envelope never lints clean as emitted and
``klt env-provenance lint-envelope`` exits 3 on every DRC envelope:

- ``deck`` -- a deck packaged with klt (``klayout_tools/decks/asap7.drc``)
  is written as the absolute path of the install that holds it. Only a deck
  inside the resolved PDK root is tokenised (``$PDK_ROOT/<relative>``,
  issue #8493).
- ``environment.klayout_binary`` -- the absolute path of the binary that ran
  the deck (issues #4950/#5844).

``--portable-paths`` / ``request.portable_paths: true`` mirrors ``klt lvs``
(#3798) and ``klt place-and-route`` (#3820): the *returned* report alone is
rewritten, after the engine has run on the real paths, and the default
report is unchanged (no ``schema_version`` bump).

A ``--backend batch`` report is rewritten the same way, but on the caller
(issue #9007), never on the runner: the extracted tree there has no
repository, so the rewrite runs once the collected report's runner paths are
re-rooted under the caller's checkout. That is also what carries
``environment.remote.batch_root`` -- the caller's own host path, which the
runner never sees -- through the walker as a ``{path, scope}`` envelope.

Some path leaves must stay *strings*: ``docs/schemas/drc-response.schema.json``
types them ``string``, and ``klt drc --check`` reads ``deck`` with
``os.path.exists``. Each becomes a portable string instead of the
``{path, scope}`` object every other absolute path becomes:

- ``environment.klayout_binary`` -> its basename. ``klayout_binary_sha256``
  stays beside it, so the binary that ran is still identified.
- an absolute ``deck`` / ``native_deck.deck_file`` -> ``klayout_tools/decks/
  <name>`` for a packaged deck (the form ``--check`` resolves by name from
  ``provenance.deck.name``, issue #5709); else the ``$PDK_ROOT/<relative>``
  token inside ``--pdk-root``; else a path relative to the layout's
  repository; else the basename.
- ``deck_artifacts.dir`` and the ``--engine both`` envelope's own ``file`` --
  repo-relative, else the basename.

Every other absolute host path is then handed to
:func:`klayout_tools.place_and_route_portable.portable_response`, the one
walker ``klt lvs`` already uses, so a path-bearing field added later is
covered without touching this module. One subtree is kept verbatim:
``provenance.deck.options`` is the ``--deck-var`` *input* echo that
``--check --rerun`` replays byte for byte.

Which repository places a path is the layout's *checkout*
(:func:`klayout_tools.env_provenance_repo.checkout_roots`, issue #9514): git
decides each input -- ``deck``, the envelope's ``file``, the negative
control, a waivers file -- so a ``.git``-less copy of a checkout staged
under an unrelated repository is a basename / ``external`` instead of
carrying that repository's sandbox prefix, while every tracked or un-ignored
path of an ordinary checkout is byte-identical. The run's one output,
``deck_artifacts.dir``, follows the layout's directory instead of asking
git (#9460), so the conventional ignored ``.klt/`` keeps its handle.

A rewritten report carries ``portable_paths: true``. That is how
``--check --rerun`` tells a portable committed report from a default one
and rewrites its own fresh report the same way, so the two are diffed in
one path convention (:func:`klayout_tools.drc.rerun_drc_report`).
"""

from __future__ import annotations

import os
from typing import Any

from .env_provenance import repo_relative_path
from .env_provenance_repo import checkout_roots
from .pdk_root_token import is_pdk_root_token, tokenise_pdk_path
from .place_and_route_portable import portable_response

#: The top-level key a rewritten report carries, and the only value it takes.
PORTABLE_PATHS_KEY = "portable_paths"

#: How a deck packaged with klt is referenced instead of its install path --
#: the package-relative spelling, the same on every install.
PACKAGED_DECKS_REFERENCE = "klayout_tools/decks"

#: Path leaves identified by their own name wherever they appear: the
#: report's ``deck``, ``native_deck.deck_file`` and
#: ``engine_deck_errors.abort.deck_file``.
_STRING_PATH_KEYS = frozenset({"deck", "deck_file"})

#: The retained-files directory (``--keep-deck-artifacts``), identified by
#: its parent because ``dir`` alone names nothing.
_ARTIFACTS_DIR_PARENT = "deck_artifacts"
_ARTIFACTS_DIR_KEY = "dir"

#: The ``--engine both`` envelope's own top-level ``file``: a plain path
#: string, where each embedded report's ``file`` is already the
#: ``{path, scope}`` object.
_CROSSCHECK_MODE = "crosscheck"
_CROSSCHECK_FILE_KEY = "file"


def packaged_deck_reference(path: str) -> str | None:
    """``klayout_tools/decks/<name>`` when ``path`` names a file packaged in
    klt's own deck directory, else ``None``. Both sides are ``realpath``
    resolved, so an editable or symlinked install reads the same as a
    regular one and a same-named copy elsewhere is not the package."""
    directory = os.path.realpath(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "decks")
    )
    resolved = os.path.realpath(path)
    if os.path.dirname(resolved) != directory:
        return None
    return f"{PACKAGED_DECKS_REFERENCE}/{os.path.basename(resolved)}"


def portable_path_string(
    path: str, *, repo_root: Any, pdk_root: str | None = None
) -> str:
    """A recorded path as a string that names no host directory.

    A ``$PDK_ROOT/<relative>`` token (issue #8493) and a path that is not
    absolute (the caller's own relative ``--deck-file`` spelling) are already
    portable and are returned as is. An absolute path becomes a packaged-deck
    reference (:func:`packaged_deck_reference`), else the ``$PDK_ROOT/``
    token when it sits inside ``pdk_root`` (``--pdk-root``: the token the
    engine itself writes and ``--check`` expands again), else -- when
    ``repo_root`` is given and holds it -- the path relative to that
    repository, else its basename. The last two name a path ``--check`` can
    only place from the repository root or not at all; ``--deck-file``
    verifies such a report. ``repo_root`` is whichever root places the leaf
    (:func:`klayout_tools.env_provenance_repo.checkout_roots`): one git
    excludes is not "held", and a path outside every repository is its
    basename as before.
    """
    if not os.path.isabs(path) or is_pdk_root_token(path):
        return path
    packaged = packaged_deck_reference(path)
    if packaged is not None:
        return packaged
    token = tokenise_pdk_path(path, pdk_root)
    if token != path:
        return str(token)
    if repo_root is not None:
        relative = repo_relative_path(path, repo_root=repo_root)
        if relative["scope"] == "repo":
            return str(relative["path"])
    return os.path.basename(path)


def _is_string_path_leaf(key: str, parent: str | None, crosscheck: bool) -> bool:
    """Whether the string at ``key`` -- a child of ``parent``, ``None`` for
    the report's own top level -- is a path leaf that stays a string."""
    if key in _STRING_PATH_KEYS:
        return True
    if parent == _ARTIFACTS_DIR_PARENT and key == _ARTIFACTS_DIR_KEY:
        return True
    return crosscheck and parent is None and key == _CROSSCHECK_FILE_KEY


def _rewrite_leaves(
    node: Any,
    roots: tuple[Any, Any],
    pdk_root: str | None,
    parent: str | None = None,
) -> Any:
    """``node`` with its string-typed path leaves made portable, at every
    depth (an ``--engine both`` envelope nests each engine's own report).
    ``roots`` is :func:`klayout_tools.env_provenance_repo.checkout_roots`'s
    ``(inputs, outputs)``: an input leaf is placed by the first, the
    retained-files directory -- an output -- by the second (issue #9514)."""
    if isinstance(node, dict):
        crosscheck = node.get("mode") == _CROSSCHECK_MODE
        return {
            key: _rewrite_leaf(key, value, roots, pdk_root, parent, crosscheck)
            for key, value in node.items()
        }
    if isinstance(node, list):
        return [_rewrite_leaves(item, roots, pdk_root) for item in node]
    return node


def _rewrite_leaf(
    key: str,
    value: Any,
    roots: tuple[Any, Any],
    pdk_root: str | None,
    parent: str | None,
    crosscheck: bool,
) -> Any:
    if isinstance(value, str) and _is_string_path_leaf(key, parent, crosscheck):
        inputs, outputs = roots
        is_output = parent == _ARTIFACTS_DIR_PARENT and key == _ARTIFACTS_DIR_KEY
        return portable_path_string(
            value, repo_root=outputs if is_output else inputs, pdk_root=pdk_root
        )
    if key == "environment" and isinstance(value, dict):
        environment = _rewrite_leaves(value, roots, pdk_root, key)
        binary = environment.get("klayout_binary")
        if not isinstance(binary, str):
            return environment
        return {**environment, "klayout_binary": os.path.basename(binary)}
    return _rewrite_leaves(value, roots, pdk_root, key)


def _with_verbatim_deck_options(original: Any, rewritten: Any) -> Any:
    """``rewritten`` with every ``provenance.deck.options`` taken from
    ``original``: the ``--deck-var`` values are inputs ``--check --rerun``
    replays as strings, so a deck var carrying a host path is left for the
    caller to fix at the request rather than rewritten into an object."""
    if not isinstance(original, dict) or not isinstance(rewritten, dict):
        return rewritten
    restored = {
        key: _with_verbatim_deck_options(value, rewritten[key])
        for key, value in original.items()
        if key in rewritten
    }
    provenance = original.get("provenance")
    deck = provenance.get("deck") if isinstance(provenance, dict) else None
    if isinstance(deck, dict) and "options" in deck:
        restored["provenance"]["deck"]["options"] = deck["options"]
    return restored


#: The artifacts directory a report that retained none still has: ``.klt/``
#: beside the layout, where a run's outputs land by convention.
_CONVENTIONAL_ARTIFACTS_DIR = ".klt"


def _artifacts_dir(report: dict[str, Any], request_dir: str) -> str:
    """The run's artifacts directory, as the walk's ``output_dir``: the
    retained deck artifacts' own directory when the report names an absolute
    one, else the conventional ``.klt/`` (issue #9514). Either switches the
    walk to the checkout rule; nothing lands in ``.klt/`` unasked, so there
    it only stands for the outputs that would follow the layout's directory."""
    artifacts = report.get("deck_artifacts")
    directory = artifacts.get("dir") if isinstance(artifacts, dict) else None
    if isinstance(directory, str) and os.path.isabs(directory):
        return directory
    return os.path.join(request_dir, _CONVENTIONAL_ARTIFACTS_DIR)


def portable_report(
    report: dict[str, Any], *, input_path: str, pdk_root: str | None = None
) -> dict[str, Any]:
    """``report`` with every host path made committable (issue #8986).

    ``input_path`` is the layout the report was produced from: its directory
    anchors the rewrite exactly as it anchors ``file`` -- the repository root
    is discovered from the input itself, never from a request document or
    the process cwd -- as the layout's *checkout*
    (:func:`klayout_tools.env_provenance_repo.checkout_roots`, issue #9514):
    git decides each input path (#9460), and an output follows the layout's
    directory. ``pdk_root`` (``--pdk-root``) is tokenised as
    ``$PDK_ROOT/<relative>`` like the engine's own deck token. The input is
    not mutated; the result carries ``portable_paths: true`` and passes
    :func:`klayout_tools.env_provenance.find_absolute_path_fields` empty
    unless a ``--deck-var`` value is itself a host path.
    """
    request_dir = os.path.dirname(os.path.abspath(input_path))
    rewritten = _rewrite_leaves(report, checkout_roots(request_dir), pdk_root)
    rewritten = portable_response(
        rewritten,
        request_dir=request_dir,
        pdk_root=pdk_root,
        output_dir=_artifacts_dir(report, request_dir),
    )
    rewritten = _with_verbatim_deck_options(report, rewritten)
    rewritten[PORTABLE_PATHS_KEY] = True
    return rewritten
