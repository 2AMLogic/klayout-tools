"""Reading and rewriting one directive line of a staged file.

:mod:`klayout_tools.sim_staging` walks a netlist's include closure; this
module decides what each ``.include``/``.inc``/``.lib`` line of it means and
how it is rewritten. It holds the directive patterns, the rule for a trailing
``;``/``$`` comment and a ``+`` continuation (issue #10268), which token of
an unquoted target is the filename (issue #10343), and the rewrite
methods ``sim_staging._Stager`` inherits from :class:`_DirectiveRewriter`.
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

from ._spice_text import strip_spice_inline_comment

#: The characters ngspice splits a line's tokens on: C ``isspace`` in the "C"
#: locale (verified on ngspice 47), a narrower set than Python's ``\s``.
_SPICE_WS = " \t\n\v\f\r"

#: A ``.include``/``.inc`` directive line -- ngspice's two spellings, target
#: either quoted or bare. Recognizes the lines ``pex.py``'s own
#: ``_INCLUDE_RE`` recognizes (the directive `klt pex` re-points for its
#: extracted-side leg), so the file `klt pex` rewrites and the file this
#: module stages are read by one convention, not two; what it adds is the
#: split of the line into a ``target`` and the ``tail`` after it. Matched
#: against the line without its trailing comment (:func:`_directive_text`).
#:
#: An unquoted ``target`` is the first token after the keyword -- exactly
#: the filename ngspice reads, which ignores the rest of the line whatever
#: it is (verified on ngspice 47) -- and ``tail`` is the rest of the
#: directive, written back verbatim after a rewrite (issue #10343). A
#: quoted ``target`` is the whole rest of the directive. One UTF-8 BOM may
#: open the line: ngspice 47 skips it (46 stops there), so a directive
#: behind one is still a directive.
#:
#: The token is delimited as ngspice delimits it, by :data:`_SPICE_WS` on
#: both sides. Python's ``\s`` also takes U+00A0, U+2003 and the like, which
#: ngspice keeps in the filename: ``.include device<U+00A0>rev.inc`` loads
#: that file, not ``device``. A keyword followed only by such a character
#: names no file in ngspice ("filename missing"), so it is no directive here.
_INCLUDE_RE = re.compile(
    rf"^(?P<prefix>\ufeff?\s*\.(?:include|inc)[{_SPICE_WS}]+)"
    rf"(?P<target>[\"'].*|[^{_SPICE_WS}]+)(?P<tail>.*)$",
    re.IGNORECASE,
)

#: A ``.lib`` directive line (issue #2668, followed only inside a staged
#: *model* closure), a leading UTF-8 BOM allowed like ``_INCLUDE_RE``'s.
#: ``rest`` -- the arguments after the keyword -- is
#: tokenized by :meth:`_DirectiveRewriter._parse_lib`: one token is a section
#: *definition* (``.lib tt`` ... ``.endl``), left verbatim; two tokens are a
#: file-bearing ``.lib <file> <section>`` reference, staged and rewritten;
#: anything else is refused by name. ``sim_deck_expand`` reads both groups
#: for the deck writer's own closure scan, so the shape is shared.
_PDK_ROOT_VAR_RE = re.compile(r"\$\{?PDK_ROOT\b")
_LIB_RE = re.compile(r"^(?P<prefix>\ufeff?\s*\.lib)(?P<rest>(?:\s.*)?)$", re.IGNORECASE)

#: A quoted argument of a directive line: a quote that starts an argument, up
#: to the first matching quote that ends one. A quote inside a bare filename
#: (``O'Brien.inc``) opens nothing. :func:`_directive_text` masks these before
#: applying the package's shared comment rule, which is quote-blind.
_QUOTED_SPAN = re.compile(r"""(?<!\S)(["']).*?\1(?=[\s;$]|$)""")

_MODE_NETLIST = "netlist"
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


class _DirectiveRewriter:
    """The per-line half of ``sim_staging._Stager``, which supplies the
    closure bookkeeping and the host-resolution rules declared below."""

    if TYPE_CHECKING:
        host_directives: list[tuple[str, str, str]]

        def stage(
            self, local_path: str, *, mode: str, field: str, where: str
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
    ) -> str | None:
        """The rewritten directive line, or ``None`` to keep it verbatim.

        Each directive pattern is matched against the line as written, and
        the match's ``prefix`` -- leading whitespace and the keyword -- is
        kept: a trailing comment can only shorten what follows it. That
        rest is read without its comment (:func:`_directive_text`), which is
        appended again after a rewrite, so only the target ever changes: an
        unquoted one is the line's first token and what follows it stays
        (:data:`_INCLUDE_RE`). ``lines`` are the file's physical lines and
        ``index`` is this one's 1-based position in them: a netlist-body
        ``.lib`` is refused at the line it starts on even when a ``+``
        continuation carries its section.

        A line neither pattern matches as written is not a directive -- a
        comment can only shorten a line, never reveal one -- so only a
        directive line pays to have its comment read; this runs once per
        physical line of every staged file, element cards included.
        """
        local_path = item.local_path
        include = _INCLUDE_RE.match(body)
        lib = None if include is not None else _LIB_RE.match(body)
        if include is None:
            if lib is None:
                return None
            prefix = lib.group("prefix")
            directive = _directive_text(body)
            comment = body[len(directive) :]
            rest = directive[len(prefix) :]
            if item.mode != _MODE_MODEL:
                return self._rewrite_netlist_lib(
                    prefix, rest, comment, item, index, decodable, lines=lines
                )
            tokens = self._parse_lib(rest, item=item, index=index)
            if len(tokens) == 1:
                self._refuse_split_model_lib(
                    tokens[0], item=item, index=index, lines=lines
                )
                return None  # `.lib <section>` -- a section definition, kept intact
            target, section = tokens
            resolved = self._resolve_model_target(
                target, item=item, index=index, directive="`.lib`"
            )
            self._require_decodable(item, index, decodable)
            name = self.stage(
                resolved,
                mode=_MODE_MODEL,
                field=item.field,
                where=f"referenced by `.lib` in '{local_path}' line {index}",
            )
            return f'{prefix} "{name}" {section}{comment}'

        directive = _directive_text(body)
        match = _INCLUDE_RE.match(directive)
        if match is None:
            # `.include $ note`: the comment was the card's only argument.
            if item.mode == _MODE_MODEL:
                raise ModelStagingError(
                    f"{item.field}: `.include` in '{local_path}' line {index} "
                    "names no file"
                )
            return None
        return self._rewrite_include(
            match, body[len(directive) :], item, index, decodable
        )

    def _rewrite_include(
        self,
        match: re.Match[str],
        comment: str,
        item: _Pending,
        index: int,
        decodable: bool,
    ) -> str | None:
        """Resolve one ``.include``/``.inc`` directive's target, stage it and
        return the line rewritten to the staged name -- what follows the
        target on the directive and ``comment`` written back as they were
        -- or ``None`` when the executing host resolves the target. A
        netlist's include may be left to the executing host (see
        :meth:`_client_pdk_root_form` and :meth:`_resolve`); a model
        closure's is always resolved here."""
        local_path = item.local_path
        target = _unquote(match.group("target"))
        tail = match.group("tail")
        resolved: str | None
        if item.mode == _MODE_MODEL:
            resolved = self._resolve_model_target(
                target, item=item, index=index, directive="`.include`"
            )
        else:
            env_form = self._client_pdk_root_form(target, origin=local_path)
            if env_form is not None:
                self._require_decodable(item, index, decodable)
                self.host_directives.append(("include", env_form, "env_var"))
                return f'{match.group("prefix")}"{env_form}"{tail}{comment}'
            resolved = self._resolve(target, origin=local_path)
            if resolved is None:
                reason = "env_var" if "$" in target else "pdk_root"
                self.host_directives.append(("include", target, reason))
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
        name = self.stage(
            resolved,
            mode=item.mode,
            field=item.field,
            where=f"included from '{local_path}' line {index}",
        )
        return f'{match.group("prefix")}"{name}"{tail}{comment}'

    def _rewrite_netlist_lib(
        self,
        prefix: str,
        rest: str,
        comment: str,
        item: _Pending,
        index: int,
        decodable: bool,
        *,
        lines: Sequence[str],
    ) -> str | None:
        """Rewrite a netlist-body ``.lib <file> <section>`` the way ``.include``
        is (issue #4097): an absolute path under this host's ``$PDK_ROOT``
        becomes ``$PDK_ROOT/<rel>``; an absolute submitter-local path outside
        every PDK root is refused, since the runner cannot read it. One-token
        ``.lib <section>``, ``$VAR`` and relative targets stay verbatim --
        except such a path on a card split across ``+`` lines, refused where
        it starts (issue #10268). ``prefix`` is the line's ``.lib`` keyword,
        ``rest`` its arguments without a trailing comment, and ``comment`` is
        appended again after a rewrite."""
        try:
            tokens = shlex.split(rest)
        except ValueError:
            return None
        if len(tokens) != 2:
            self._refuse_split_lib(tokens, item=item, index=index, lines=lines)
            return None
        target, section = tokens
        env_form = self._client_pdk_root_form(target, origin=item.local_path)
        if env_form is not None:
            self._require_decodable(item, index, decodable)
            self.host_directives.append(("lib", env_form, "env_var"))
            return f'{prefix} "{env_form}" {section}{comment}'
        if _PDK_ROOT_VAR_RE.search(target):
            raise IncludeStagingError(
                f"netlist '{item.local_path}' line {index}: `.lib` target "
                f"{target!r} names `$PDK_ROOT` literally, which the runner "
                "does not expand in a netlist body (every corner would end "
                "`unknown subckt`). Write the absolute path under the "
                "submitting host's `$PDK_ROOT` (with PDK_ROOT exported for "
                "klt) and klt rewrites it for the runner, or add the section "
                "via corners.process[].sections[]"
            )
        expanded = os.path.expanduser(target)
        if "$" in target or not os.path.isabs(expanded):
            return None
        if self._resolve(target, origin=item.local_path) is None:
            return None  # under a forwarded root: the executing host owns it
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

    @staticmethod
    def _resolve_model_target(
        target: str, *, item: _Pending, index: int, directive: str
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
        expanded = os.path.expandvars(target)
        if "$" in expanded:
            raise ModelStagingError(
                f"{item.field}: {directive} target {target!r} in {where} names "
                "an environment variable that is not set on this host -- "
                "options.stage_model_inputs resolves the model closure on the "
                "submitting host, so set the variable or use a literal path"
            )
        expanded = os.path.expanduser(expanded)
        if not os.path.isabs(expanded):
            expanded = os.path.join(
                os.path.dirname(os.path.abspath(item.local_path)), expanded
            )
        resolved = os.path.abspath(expanded)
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
    bare = target.strip(_SPICE_WS)
    if bare[:1] not in ('"', "'"):
        return bare  # a bare token keeps any other space, as in ngspice
    text = target.strip()
    if len(text) >= 2 and text[0] == text[-1]:
        text = text[1:-1].strip()
    return text


def _directive_text(body: str) -> str:
    """``body`` up to a trailing ``;``/``$`` comment, or all of ``body``
    when it carries none (issue #10268).

    The rule is the package's shared one
    (:func:`~klayout_tools._spice_text.strip_spice_inline_comment`), read on
    ``body`` with every quoted span masked out. That rule is quote-blind, and
    a quoted ``.include``/``.lib`` filename may legitimately hold a ``;``, a
    ``$`` or whitespace. Masking keeps every character's offset, so the cut
    found on the masked line lands at the same place on ``body``; what
    follows it is the comment, appended again after a rewrite. The mask is
    only built for a line that quotes something.
    """
    masked = body
    if '"' in body or "'" in body:
        masked = _QUOTED_SPAN.sub(lambda span: "~" * len(span.group()), body)
    stripped = strip_spice_inline_comment(masked)
    if len(stripped) == len(masked.rstrip()):
        return body
    return body[: len(stripped)]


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
            arguments = _directive_text(line[1:]).strip()
            if arguments:
                added.append(arguments)
        elif not line.startswith("*") and _directive_text(line).strip():
            break
    return " ".join(added) if added else None
