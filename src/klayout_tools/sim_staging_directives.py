"""Reading and rewriting one directive line of a staged file.

:mod:`klayout_tools.sim_staging` walks a netlist's include closure; this
module decides what each ``.include``/``.inc``/``.lib`` line of it means and
how it is rewritten. It holds the directive patterns, the rule for a trailing
``;``/``$`` comment and a ``+`` continuation (issue #10268), the card parsers
and the rewrite methods ``sim_staging._Stager`` inherits from
:class:`_DirectiveRewriter`.
The staging errors and the queued-file record live here too, so the
dependency runs one way only: ``sim_staging`` imports this module.
"""

from __future__ import annotations

import os
import re
import shlex
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ._spice_text import spice_directive_text
from .sim_netlist_includes import (
    _NETLIST_INCLUDE_RE,
    IncludeSearchPath,
    _split_include_target,
)

#: A ``.include``/``.inc`` directive line -- ngspice's two spellings, target
#: either quoted or bare. Deliberately the same shape ``pex.py``'s own
#: ``_INCLUDE_RE`` matches (the directive `klt pex` re-points for its
#: extracted-side leg), so the file `klt pex` rewrites and the file this
#: module stages are recognized by one convention, not two. Matched against
#: the line without its trailing comment (:func:`spice_directive_text`).
_INCLUDE_RE = re.compile(
    r"^(?P<prefix>\s*\.(?:include|inc)\s+)(?P<target>\S.*?)\s*$", re.IGNORECASE
)

#: A ``.lib`` directive line (issue #2668, followed only inside a staged
#: *model* closure). ``rest`` -- the arguments after the keyword -- is
#: tokenized by :meth:`_DirectiveRewriter._parse_lib`: one token is a section
#: *definition* (``.lib tt`` ... ``.endl``), left verbatim; two tokens are a
#: file-bearing ``.lib <file> <section>`` reference, staged and rewritten;
#: anything else is refused by name. ``sim_deck_expand`` reads both groups
#: for the deck writer's own closure scan, so the shape is shared.
_PDK_ROOT_VAR_RE = re.compile(r"\$\{?PDK_ROOT\b")
_LIB_RE = re.compile(r"^(?P<prefix>\s*\.lib)(?P<rest>(?:\s.*)?)$", re.IGNORECASE)

_MODE_NETLIST = "netlist"
_MODE_LIBRARY = "netlist_library"
_MODE_MODEL = "model"
_MODE_BINARY = "binary"


class IncludeStagingError(Exception):
    """Raised when a netlist's ``.include``/``.inc`` closure cannot be
    staged for an off-host job: a target that resolves nowhere on this host,
    a non-UTF-8 file whose directives cannot be rewritten, or a closure past
    ``sim_staging``'s ``MAX_STAGED_INCLUDES``/``MAX_STAGED_BYTES``.

    Both backends re-raise this as ``sim.SimError`` (see
    :func:`~klayout_tools.sim_staging.stage_sim_job`), so it surfaces as
    `klt sim`'s documented "could not run" exit 1 with a named message --
    never as a job that is submitted, billed, and comes back as undiagnosable
    ``unavailable_measurement`` rows.
    """


class ModelStagingError(IncludeStagingError):
    """Raised when ``options.stage_model_inputs`` (issue #2668) cannot build
    a self-contained model closure: a declared model input or one of its
    dependencies is missing or unresolvable here, a directive has an
    unsupported form, or the complete closure exceeds
    ``MAX_STAGED_MODEL_FILES``/``MAX_STAGED_MODEL_BYTES``. The
    message always names the request field the failing file was reached
    from. Re-raised as ``sim.SimError`` exactly like its base class."""


@dataclass(frozen=True)
class _Pending:
    """One queued file: where it lives here, the name it ships under, how
    its directives are treated (``mode``), and the request field it was
    reached from (for error messages and provenance)."""

    local_path: str
    staged_name: str
    mode: str
    field: str
    depth: int = 0


@dataclass(frozen=True)
class _ModelHit:
    """A rewritten model directive (issue #10324): its ``target`` as written,
    the file it first ``resolved`` to for some corner, and its ``staged`` name."""

    target: str
    resolved: str
    staged: str


class _DirectiveRewriter:
    """The per-line half of ``sim_staging._Stager``, which supplies the
    closure bookkeeping and the host-resolution rules declared below."""

    if TYPE_CHECKING:
        host_directives: list[tuple[str, str, str]]
        search: IncludeSearchPath
        design_only: bool
        local_libraries: bool
        resolve_host: bool

        def _read_include(
            self, item: _Pending, path: str, *, mode: str, where: str
        ) -> str: ...

        def _client_pdk_root_form(self, target: str, *, origin: str) -> str | None: ...

        def _resolve(self, target: str, *, origin: str) -> str | None: ...

    def _rewrite_line(
        self,
        body: str,
        item: _Pending,
        index: int,
        decodable: bool,
        *,
        lines: Sequence[str],
    ) -> tuple[str | None, _ModelHit | None]:
        """The rewritten directive line (``None`` keeps it verbatim) and the
        model dependency it resolved to (``None`` for a netlist file)."""
        if _INCLUDE_RE.match(body) is not None:
            match, comment = self._include_card(body, item, index)
            if match is None:
                return None, None
            if item.mode == _MODE_MODEL:
                return self._model_include(match, comment, item, index, decodable)
            return self._rewrite_include(match, comment, item, index, decodable), None
        if item.mode != _MODE_MODEL or _LIB_RE.match(body) is None:
            return None, None  # a netlist's libraries expand after its inline includes
        return self._model_lib(body, item, index, decodable, lines=lines)

    @staticmethod
    def _include_card(
        body: str, item: _Pending, index: int
    ) -> tuple[re.Match[str] | None, str]:
        """``(match over an ``.include``/``.inc`` line's directive text, its
        trailing comment)``; the match is ``None`` when no file is named."""
        directive = spice_directive_text(body)
        match = _NETLIST_INCLUDE_RE.match(directive)
        if match is None and item.mode == _MODE_MODEL:
            raise ModelStagingError(
                f"{item.field}: `.include` in '{item.local_path}' line {index} "
                "names no file"
            )
        return match, body[len(directive) :]

    def _lib_card(
        self, body: str, item: _Pending, index: int, *, lines: Sequence[str]
    ) -> tuple[str, str, list[str]]:
        """``(prefix, trailing comment, arguments)`` of a model file's ``.lib``
        line: one argument is a section definition, two a file reference."""
        directive = spice_directive_text(body)
        lib = _LIB_RE.match(directive)
        assert lib is not None  # the caller matched the line
        prefix = lib.group("prefix")
        rest = directive[len(prefix) :]
        if not rest.strip():
            continuation = _continuation(lines, index)
            if continuation is not None:
                self._refuse_split_model_lib(
                    self._parse_lib(continuation, item=item, index=index)[0],
                    item=item,
                    index=index,
                    lines=lines,
                )
        tokens = self._parse_lib(rest, item=item, index=index)
        if len(tokens) == 1:
            self._refuse_split_model_lib(tokens[0], item=item, index=index, lines=lines)
        return prefix, body[len(directive) :], tokens

    def _model_include(
        self,
        match: re.Match[str],
        comment: str,
        item: _Pending,
        index: int,
        decodable: bool,
    ) -> tuple[str, _ModelHit]:
        """A model file's ``.include``: resolved here, staged and rewritten."""
        name, hit = self._stage_model_target(
            _split_include_target(match)[1],
            item=item,
            index=index,
            decodable=decodable,
            directive="`.include`",
            where=f"included from '{item.local_path}' line {index}",
        )
        return f'{match.group("lead")}"{name}"{match.group("tail") + comment}', hit

    def _model_lib(
        self,
        body: str,
        item: _Pending,
        index: int,
        decodable: bool,
        *,
        lines: Sequence[str],
    ) -> tuple[str | None, _ModelHit | None]:
        """A model file's ``.lib`` line: a section definition stays intact;
        a file-bearing reference is resolved here, staged and rewritten."""
        prefix, comment, tokens = self._lib_card(body, item, index, lines=lines)
        if len(tokens) == 1:
            return None, None  # `.lib <section>` -- a section definition, kept intact
        name, hit = self._stage_model_target(
            tokens[0],
            item=item,
            index=index,
            decodable=decodable,
            directive="`.lib`",
            where=f"referenced by `.lib` in '{item.local_path}' line {index}",
        )
        return f'{prefix} "{name}" {tokens[1]}{comment}', hit

    def _stage_model_target(
        self,
        target: str,
        *,
        item: _Pending,
        index: int,
        decodable: bool,
        directive: str,
        where: str,
    ) -> tuple[str, _ModelHit]:
        """Resolve one model dependency in the current search state and stage it."""
        resolved = self._resolve_model_target(
            target, item=item, index=index, directive=directive
        )
        self._require_decodable(item, index, decodable)
        name = self._read_include(item, resolved, mode=_MODE_MODEL, where=where)
        return name, _ModelHit(target, resolved, name)

    def _rewrite_include(
        self,
        match: re.Match[str],
        comment: str,
        item: _Pending,
        index: int,
        decodable: bool,
    ) -> str | None:
        local_path = item.local_path
        _, written = _split_include_target(match)
        tail = match.group("tail") + comment
        target = self._include_spelling(written, item, index)
        env_form = self._client_pdk_root_form(target, origin=local_path)
        if env_form is not None:
            self._require_decodable(item, index, decodable)
            self.host_directives.append(("include", env_form, "env_var"))
            return f'{match.group("lead")}"{env_form}"{tail}'
        resolved = self._resolve(target, origin=local_path)
        if resolved is None:
            reason = "env_var" if "$" in target else "pdk_root"
            self.host_directives.append(("include", target, reason))
            if target != written:
                self._require_decodable(item, index, decodable)
                return f'{match.group("lead")}"{target}"{tail}'
            return None
        if not os.path.isfile(resolved):
            raise IncludeStagingError(
                f"netlist '{local_path}' line {index}: `.include` target "
                f"{target!r} does not resolve to a readable file on this "
                f"host (looked for '{resolved}'). An off-host backend "
                "stages the netlist's whole include closure, so it cannot "
                "ship a file it cannot read -- fix the path, inline the "
                "file into the netlist, or, if the target is meant to be "
                "resolved by the executing host, name it under the PDK "
                "root or through an environment variable (e.g. "
                "`$PDK_ROOT/...`)"
            )
        self._require_decodable(item, index, decodable)
        name = self._read_include(
            item,
            resolved,
            mode=_MODE_NETLIST,
            where=f"included from '{local_path}' line {index}",
        )
        return f'{match.group("lead")}"{name}"{tail}'

    def _include_spelling(self, target: str, item: _Pending, index: int) -> str:
        if self.design_only or "$" not in target or _PDK_ROOT_VAR_RE.search(target):
            return target
        expanded = os.path.expandvars(target)
        if item.depth or "$" in expanded:
            if self.local_libraries and not self.resolve_host:
                return target  # report an unverifiable dependency
            raise IncludeStagingError(
                f"netlist '{item.local_path}' line {index}: cannot resolve "
                f"environment include {target!r} in the submitting netlist body"
            )
        return expanded

    def netlist_library(
        self, target: str, item: _Pending, index: int
    ) -> tuple[str | None, str | None]:
        """Return the local library path, or the spelling owned by the worker."""
        env_form = self._client_pdk_root_form(target, origin=item.local_path)
        if env_form is not None:
            self.host_directives.append(("lib", env_form, "env_var"))
            return None, env_form
        if _PDK_ROOT_VAR_RE.search(target) and not self.resolve_host:
            raise IncludeStagingError(
                f"netlist '{item.local_path}' line {index}: `.lib` target "
                f"{target!r} names `$PDK_ROOT` literally, which the runner "
                "does not expand in a netlist body (every corner would end "
                "`unknown subckt`). Write the absolute path under the "
                "submitting host's `$PDK_ROOT` (with PDK_ROOT exported for "
                "klt) and klt rewrites it for the runner, or add the section "
                "via corners.process[].sections[]"
            )
        if self.design_only and (
            "$" in target or not os.path.isabs(os.path.expanduser(target))
        ):
            return None, None
        resolved = self._resolve(target, origin=item.local_path)
        if resolved is None:
            reason = "env_var" if "$" in target else "pdk_root"
            if self.local_libraries:
                self.host_directives.append(("lib", target, reason))
            return None, None
        if self.local_libraries or not os.path.isabs(os.path.expanduser(target)):
            if not os.path.isfile(resolved):
                raise IncludeStagingError(
                    f"netlist '{item.local_path}' line {index}: library {target!r} "
                    "does not resolve to a readable file"
                )
            return resolved, None
        raise IncludeStagingError(
            f"netlist '{item.local_path}' line {index}: `.lib` target "
            f"{target!r} is an absolute path on this host that is not under "
            "$PDK_ROOT, so the runner cannot read it (the job would die with "
            "`Could not find library file`). Name it by an absolute path under "
            "this host's `$PDK_ROOT` (exported for klt, which rewrites it for "
            "the runner), or add the section via corners.process[].sections[]"
        )

    def _refuse_split_lib(
        self,
        tokens: Sequence[str],
        *,
        item: _Pending,
        index: int,
        lines: Sequence[str],
    ) -> None:
        """Refuse a netlist's file-bearing ``.lib`` split across ``+`` lines
        (issue #10268), at the line the directive starts on. ``tokens`` are
        the arguments on that line.

        The physical line alone cannot tell a section definition from a file
        whose ``<section>`` follows on a ``+`` line, or show a file that is
        itself on the ``+`` line. Only the one-line form is rewritten or
        refused, so the split form would otherwise ship with the submitting
        host's path and die on the runner (ngspice does not load a ``.lib``
        written this way either -- verified on ngspice 47). A path the
        executing host owns -- under a forwarded root, or ``$VAR`` for it to
        expand -- is left alone exactly as its one-line form is."""
        continuation = _continuation(lines, index)
        if continuation is None:
            return
        try:
            card = [*tokens, *shlex.split(continuation)]
        except ValueError:
            card = list(tokens)
        if not card or not os.path.isabs(os.path.expanduser(card[0])):
            return
        if self._resolve(card[0], origin=item.local_path) is None:
            return
        raise IncludeStagingError(
            f"netlist '{item.local_path}' line {index}: `.lib` names the file "
            f"{card[0]!r} on a card split by a `+` continuation line. An "
            "off-host backend rewrites or refuses only a one-line "
            "`.lib <file> <section>`, and ngspice does not load a `.lib` split "
            "across lines -- write the directive on one line"
        )

    @staticmethod
    def _refuse_split_model_lib(
        target: str, *, item: _Pending, index: int, lines: Sequence[str]
    ) -> None:
        """Refuse a split file reference in a staged model closure.

        ngspice also accepts continuations on section definitions. Preserve
        those unless the first argument is an absolute path or resolves to
        a file relative to the carrying model.
        """
        if _continuation(lines, index) is None:
            return
        expanded = os.path.expanduser(os.path.expandvars(target))
        if not os.path.isabs(expanded) and not os.path.isfile(
            os.path.join(os.path.dirname(item.local_path), expanded)
        ):
            return
        raise ModelStagingError(
            f"{item.field}: `.lib` in '{item.local_path}' line {index} names "
            f"{target!r} and is continued by a `+` line. "
            "options.stage_model_inputs stages only the one-line "
            "`.lib <file> <section>` form -- write the directive on one line"
        )

    @staticmethod
    def _require_decodable(item: _Pending, index: int, decodable: bool) -> None:
        if decodable:
            return
        kind = "model file" if item.mode == _MODE_MODEL else "netlist"
        raise IncludeStagingError(
            f"{kind} '{item.local_path}' is not valid UTF-8, so its "
            f"directive on line {index} cannot be rewritten for an off-host "
            "job -- re-save the file as UTF-8, or inline the referenced file"
        )

    @staticmethod
    def _parse_lib(rest: str, *, item: _Pending, index: int) -> list[str]:
        """Tokenize a ``.lib`` line's arguments: one token (a section
        definition) or two (``<file> <section>``); anything else is refused
        by name rather than guessed at."""
        try:
            tokens = shlex.split(rest)
        except ValueError as exc:
            tokens = []
            problem = str(exc)
        else:
            problem = f"{len(tokens)} argument(s)"
        if len(tokens) in (1, 2):
            return tokens
        raise ModelStagingError(
            f"{item.field}: unsupported `.lib` directive form in "
            f"'{item.local_path}' line {index} ({problem}) -- "
            "options.stage_model_inputs understands `.lib <section>` "
            "definitions and `.lib <file> <section>` references only"
        )

    def _model_target_path(self, target: str, item: _Pending) -> str:
        """The file a model dependency ``target`` carried by ``item`` names
        in the current search state (no existence check)."""
        return self.search.resolve(os.path.expandvars(target), item.local_path)

    def _resolve_model_target(
        self, target: str, *, item: _Pending, index: int, directive: str
    ) -> str:
        """Resolve a dependency of a staged model file on *this* host. A
        staged model closure is self-contained, so ``$VAR`` targets are
        expanded here and PDK-rooted targets are staged like any other;
        anything that does not resolve to a readable file is an error."""
        where = f"'{item.local_path}' line {index}"
        if not target:
            raise ModelStagingError(
                f"{item.field}: {directive} in {where} names no file"
            )
        if "$" in os.path.expandvars(target):
            raise ModelStagingError(
                f"{item.field}: {directive} target {target!r} in {where} names "
                "an environment variable that is not set on this host -- "
                "options.stage_model_inputs resolves the model closure on the "
                "submitting host, so set the variable or use a literal path"
            )
        resolved = self._model_target_path(target, item)
        if not os.path.isfile(resolved):
            raise ModelStagingError(
                f"{item.field}: {directive} target {target!r} in {where} does "
                f"not resolve to a readable file on this host (looked for "
                f"'{resolved}') -- options.stage_model_inputs ships a "
                "self-contained model closure, so every dependency must exist "
                "here"
            )
        return resolved


def _unquote(target: str) -> str:
    text = target.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in "\"'":
        text = text[1:-1].strip()
    return text


def _continuation(lines: Sequence[str], index: int) -> str | None:
    """Return the arguments added to the card at 1-based line ``index``.

    Skip blank and comment lines and keep scanning after a ``+`` line that
    contributes only whitespace or a comment. Return ``None`` if the whole
    continuation supplies no arguments.
    """
    added: list[str] = []
    for line_index in range(index, len(lines)):
        line = lines[line_index].lstrip()
        if line.startswith("+"):
            arguments = spice_directive_text(line[1:]).strip()
            if arguments:
                added.append(arguments)
        elif not line.startswith("*") and spice_directive_text(line).strip():
            break
    return " ".join(added) if added else None
