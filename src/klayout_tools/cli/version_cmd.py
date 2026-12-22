"""``klt version``: the running build's identity (issue #1202).

``klt --version`` prints the same one-line string this command's ``--format
text`` prints; ``--format json`` adds the machine-readable payload a consumer
gating on "am I on a release?" needs (``{version, package_version, git_commit,
git_tag, dirty, is_release}``). The payload itself is built by
:func:`klayout_tools.build_identity.version_report` so it travels with the
library, not the CLI layer (see ``docs/json-contract.md``, "Adding a new
command"). The CLI layer adds fields of its own on top of that payload:

* ``commands`` (issue #7324), the top-level verbs this build accepts -- built
  from the live parser, which only the CLI layer may import (see
  :func:`_list_commands`);
* ``required_commands`` (issue #7331), present only with ``--require``: the
  verbs the caller asked for and the ones this build lacks (see
  :func:`_require_gate`);
* ``required_options`` (issue #10459), present only with ``--require-option``:
  the ``<verb> [<subverb>] --<option>`` queries the caller asked for and the
  ones this build does not accept.

Identifying the running build cannot fail -- an unrecoverable identity is
reported as ``X.Y.Z.dev0+unknown`` with ``is_release: null``, never as an
error -- so without ``--require``/``--require-option`` the exit is always 0.
Either flag is a gate on top of that report: it still emits the normal
payload, then exits :data:`EXIT_MISSING_COMMANDS` when a required verb, or a
required option on its command path, is missing.
"""

from __future__ import annotations

import argparse
import sys

from ..build_identity import version_report
from .output import EXIT_USAGE_ERROR, emit_error, emit_success

#: `klt version --require` / `--require-option` exit code when a required
#: top-level verb, or a required option on its command path, is missing -- the
#: build was identified and its report emitted, the answer is just "no" (the
#: convention `klt pdk cells --supply` and `klt drc` finding violations use).
#: Distinct from 1 (application error) and 2 (usage error, including a
#: `--require` that names no command). See docs/cli/version.md.
EXIT_MISSING_COMMANDS = 3

_REQUIRE_NAMES_NOTHING = "--require names no command"
_REQUIRE_OPTION_NAMES_NO_OPTION = "--require-option names no option"
_REQUIRE_OPTION_NAMES_NO_COMMAND = "--require-option names no command"
_REQUIRE_OPTION_TAKES_ONE_OPTION = "--require-option takes one option"


class _OptionQueryError(ValueError):
    """A ``--require-option`` value that is not a command path followed by
    exactly one option."""


def run(args: argparse.Namespace) -> int:
    report = {**version_report(), "commands": _list_commands()}
    if args.require is None and args.require_option is None:
        emit_success(report, args.format, _print_text)
        return 0
    return _require_gate(report, args)


def _require_gate(report: dict, args: argparse.Namespace) -> int:
    """``--require`` (issue #7331) and ``--require-option`` (issue #10459):
    emit the report with the ``required_*`` field of each flag passed added,
    and return 0 or :data:`EXIT_MISSING_COMMANDS` once a stderr line has named
    each missing verb and option.

    An unknown name is the signal, not a usage error -- "this install lacks
    that verb" / "that option" is exactly what the flags exist to report -- so
    the report is emitted first and the exit code follows. Only a value that
    names nothing at all is rejected (exit 2): a gate that checks nothing must
    not pass silently.
    """
    required = _required_names(args.require or [])
    if args.require is not None and not required:
        return emit_error(
            "version", _REQUIRE_NAMES_NOTHING, args.format, exit_code=EXIT_USAGE_ERROR
        )
    try:
        queries = _required_option_queries(args.require_option or [])
    except _OptionQueryError as error:
        return emit_error(
            "version", str(error), args.format, exit_code=EXIT_USAGE_ERROR
        )
    missing_commands = _missing_commands(required, report["commands"])
    if args.require is not None:
        report["required_commands"] = {
            "required": required,
            "missing": missing_commands,
        }
    missing_options = _missing_options(queries)
    if args.require_option is not None:
        report["required_options"] = {
            "required": [_query_label(path, option) for path, option in queries],
            "missing": missing_options,
        }
    emit_success(report, args.format, _print_text)
    if missing_commands or missing_options:
        _warn_missing(missing_commands, missing_options, report["reinstall_spec"])
        return EXIT_MISSING_COMMANDS
    return 0


def _required_names(values: list[str]) -> list[str]:
    """``--require`` values as unique verb names in input order: each value is
    one name or a comma-separated list, whitespace around a name is ignored,
    and a duplicate keeps its first position."""
    names: dict[str, None] = {}
    for value in values:
        for token in value.split(","):
            if token.strip():
                names.setdefault(token.strip(), None)
    return list(names)


def _missing_commands(required: list[str], commands: list[dict[str, str]]) -> list[str]:
    """The required names this build does not provide, in ``required`` order.

    A name is looked up in ``commands``, so only a listed top-level verb
    satisfies it: a nested subcommand (``pdk find``) or a verb hidden from
    ``klt --help`` counts as missing.
    """
    provided = {command["name"] for command in commands}
    return [name for name in required if name not in provided]


def _required_option_queries(values: list[str]) -> list[tuple[list[str], str]]:
    """``--require-option`` values as ``(command path, option)`` pairs, unique
    in input order: a query that differs from an earlier one only in whitespace
    keeps its first position. Raises :class:`_OptionQueryError` for a value
    that is not a command path followed by exactly one option."""
    queries: dict[tuple[tuple[str, ...], str], None] = {}
    for value in values:
        path, option = _parse_option_query(value)
        queries.setdefault((tuple(path), option), None)
    return [(list(path), option) for path, option in queries]


def _parse_option_query(value: str) -> tuple[list[str], str]:
    """One ``--require-option`` value as ``(command path, option)``.

    A query is the command path -- one word per parser level, ``verb`` or
    ``verb subcommand`` -- followed by the option under test, as in
    ``"artifact put --name-prefix"``. The first word starting with ``-`` is
    that option: a command name never does, so the two halves split without
    quoting either.
    """
    words = value.split()
    split = next(
        (index for index, word in enumerate(words) if word.startswith("-")),
        len(words),
    )
    if split == len(words):
        raise _OptionQueryError(_REQUIRE_OPTION_NAMES_NO_OPTION)
    if split == 0:
        raise _OptionQueryError(_REQUIRE_OPTION_NAMES_NO_COMMAND)
    if split < len(words) - 1:
        raise _OptionQueryError(_REQUIRE_OPTION_TAKES_ONE_OPTION)
    return words[:split], words[split]


def _query_label(path: list[str], option: str) -> str:
    """The ``required_options`` string for a query: its words, single-spaced."""
    return " ".join([*path, option])


def _missing_options(queries: list[tuple[list[str], str]]) -> list[str]:
    """The queries this build does not satisfy, as labels in ``required``
    order (:func:`_accepts_option` says which those are)."""
    from .parser import create_parser

    parser = create_parser()
    return [
        _query_label(path, option)
        for path, option in queries
        if not _accepts_option(parser, path, option)
    ]


def _accepts_option(
    parser: argparse.ArgumentParser, path: list[str], option: str
) -> bool:
    """Whether the live parser accepts ``option`` on ``path`` (issue #10459).

    The supported way to feature-detect an option: a script that depends on
    one a later release added asks this before it starts expensive work,
    instead of comparing version strings (a dev build sorts before the release
    it already carries the option in) or searching ``--help`` text, which a
    re-wrap, a renamed metavar or an option hidden from help changes without
    the capability moving. The answer is membership in the leaf parser's
    ``option_strings``, so it cannot drift from what ``klt <path> --<option>``
    actually accepts.

    The match is exact. An abbreviation is not a registered option even though
    argparse happens to accept one: it resolves against whatever options
    exist, so a later option can rebind or disambiguate it, which is the kind
    of drifting signal the gate exists to replace. A single-dash misspelling
    of a long option is rejected by ``klt`` itself. An option hidden from
    ``--help`` still counts, since it is accepted.
    """
    leaf = _descend(parser, path)
    return leaf is not None and any(
        option in action.option_strings for action in leaf._actions
    )


def _descend(
    parser: argparse.ArgumentParser, path: list[str]
) -> argparse.ArgumentParser | None:
    """The parser for ``path``, one word per ``<subcommand>`` level, or
    ``None`` when a word is not a choice the help lists: an unknown verb, an
    unknown subcommand, or one hidden from ``--help``, which (as for
    ``--require``) must not become discoverable through the gate."""
    for word in path:
        subparsers = next(
            (
                action
                for action in parser._actions
                if isinstance(action, argparse._SubParsersAction)
            ),
            None,
        )
        if subparsers is None or word not in {
            action.dest
            for action in subparsers._choices_actions
            if action.help != argparse.SUPPRESS
        }:
            return None
        parser = subparsers.choices[word]
    return parser


def _warn_missing(
    commands: list[str], options: list[str], reinstall_spec: str | None
) -> None:
    """One stderr line per kind naming the missing commands and the missing
    options, followed by the line that re-obtains the running build when it is
    reinstallable (a build with ``reinstall_spec: null`` gets no last line).
    Called only with something missing; an empty list of one kind prints no
    line for it."""
    if commands:
        print(
            f"klt: missing required command(s): {', '.join(commands)}",
            file=sys.stderr,
        )
    if options:
        print(f"klt: missing required option(s): {', '.join(options)}", file=sys.stderr)
    if reinstall_spec is not None:
        print(
            "klt: this build can be reinstalled with: "
            f'uvx --from "{reinstall_spec}" klt ...',
            file=sys.stderr,
        )


def _list_commands() -> list[dict[str, str]]:
    """The top-level verbs this build accepts, for ``version``'s JSON (issue
    #7324).

    A downstream toolchain pin check that records which subcommands its
    runners invoke needs "does this install provide them?" answered from the
    JSON contract, not by scraping ``klt --help``: that rendering is coupled
    to argparse's formatting, and a formatting change yields an *empty or
    short* command set -- which reads as a pin violation rather than as a
    broken probe.

    The source of truth is the live parser's ``<command>`` subparsers action
    (the same ``_choices_actions`` walk ``mcp_tools`` uses), so the list
    cannot drift from what ``klt <cmd>`` actually accepts. One
    ``{"name", "summary"}`` object per verb, sorted by ``name`` -- objects
    rather than bare strings so a later ``deprecated`` flag is additive, not
    breaking. A verb hidden from ``klt --help`` (``help=argparse.SUPPRESS``)
    stays hidden here too, and nested subcommands (``klt pdk find`` ...) are
    deliberately not listed; ``--require-option`` walks them instead (see
    :func:`_descend`).

    ``create_parser`` is imported lazily: ``parser.py`` (via
    ``parsers/version.py``) imports this module at load time, so a module-level
    import would be circular. ``build_identity.version_report`` stays free of
    it entirely -- it is library-layer, reusable by a future MCP server, and
    must not depend on the CLI parser.
    """
    from .parser import create_parser

    subparsers = next(
        action
        for action in create_parser()._actions
        if isinstance(action, argparse._SubParsersAction)
    )
    commands = [
        {"name": action.dest, "summary": action.help or ""}
        for action in subparsers._choices_actions
        if action.help != argparse.SUPPRESS
    ]
    commands.sort(key=lambda command: command["name"])
    return commands


def _print_text(report: dict) -> None:
    print(f"klt {report['version']}")
    if report["reinstall_spec"] is None:
        # stderr keeps stdout the one-line string `klt --version` shares.
        print(
            "not reinstallable: no clean, committed build to reinstall from",
            file=sys.stderr,
        )
