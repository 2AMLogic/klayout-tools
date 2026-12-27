"""``klt version --require-option``: option-level feature detection (issue #10459).

A script that drives ``klt`` sometimes depends on an option a later release
added. Before it starts expensive work it asks the installed ``klt`` "does
``<verb> <subverb>`` accept ``--<option>``?" and stops early if not. Before
this flag the only signal was ``--help`` text -- argparse output written for
people, which a re-wrap, a renamed metavar or an option hidden from help
changes without the capability moving -- and comparing versions cannot stand
in: a dev build sorts before the release whose option it already carries.

The gate is the ``--require`` flag's option-level counterpart
(``tests/test_version_commands.py``): the normal payload plus an additive
``required_options`` field, exit ``3`` when a query is not accepted. The
answer comes from the live parser's registered option strings.

``artifact put --name-prefix`` is the positive control and ``artifact get
--name-prefix`` the negative one for the same flag: ``get`` registers
``--prefix``, not ``--name-prefix`` (``cli/parser_artifact.py``).
"""

from __future__ import annotations

import argparse
import json

import pytest

from klayout_tools import build_identity
from klayout_tools.cli import main, version_cmd
from klayout_tools.cli.parser import create_parser


def _subparsers_of(parser: argparse.ArgumentParser) -> argparse._SubParsersAction:
    """``parser``'s ``<command>`` (or ``<subcommand>``) action -- the accept-set
    ``klt <cmd>`` actually dispatches on."""
    return next(
        action
        for action in parser._actions
        if isinstance(action, argparse._SubParsersAction)
    )


def _supports(path: list[str], option: str) -> bool:
    """Whether the live parser -- the one under test, monkeypatch included --
    accepts ``option`` on ``path``."""
    from klayout_tools.cli import parser as parser_module

    return version_cmd._accepts_option(parser_module.create_parser(), path, option)


def _pin_reinstall_spec(monkeypatch, reinstall_spec: str | None) -> str:
    """Make ``klt version`` report a fixed ``reinstall_spec`` and return the
    version string it reports, so a test does not depend on whether the
    checkout running it is clean."""
    report = {**build_identity.version_report(), "reinstall_spec": reinstall_spec}
    monkeypatch.setattr(version_cmd, "version_report", lambda: report)
    return report["version"]


def _version_json(capsys) -> dict:
    assert main(["version", "--format", "json"]) == 0
    return json.loads(capsys.readouterr().out)


NAME_PREFIX_ON_ARTIFACT_PUT = "artifact put --name-prefix"
NAME_PREFIX_ON_ARTIFACT_GET = "artifact get --name-prefix"


def _require_option_json(capsys, *values: str) -> tuple[int, dict, str]:
    """``(exit code, JSON payload, stderr)`` of ``klt version --format json``
    with one ``--require-option`` per value."""
    argv = ["version", "--format", "json"]
    for value in values:
        argv += ["--require-option", value]
    code = main(argv)
    captured = capsys.readouterr()
    return code, json.loads(captured.out), captured.err


def test_require_option_supported_exits_zero_with_nothing_missing(capsys):
    """AC: for a build whose ``artifact put`` has ``--name-prefix`` the probe
    answers yes -- exit 0, an additive ``required_options`` with ``missing:
    []``, and a passing gate is silent. Nothing is executed and no input file
    is supplied."""
    code, payload, err = _require_option_json(capsys, NAME_PREFIX_ON_ARTIFACT_PUT)

    assert code == 0
    assert payload["schema_version"] == 1
    assert payload["required_options"] == {
        "required": [NAME_PREFIX_ON_ARTIFACT_PUT],
        "missing": [],
    }
    assert err == ""


def test_require_option_unsupported_exits_three_and_names_it(capsys, monkeypatch):
    """AC: for a parser without the option the probe answers no -- exit 3, the
    full normal payload still on stdout with the query in ``missing``, and a
    stderr line naming it followed by the ``reinstall_spec`` install line.
    ``artifact get`` is the negative control for the same flag: it registers
    ``--prefix``, not ``--name-prefix``."""
    _pin_reinstall_spec(monkeypatch, "klayout-tools==9.9.9")
    code, payload, err = _require_option_json(capsys, NAME_PREFIX_ON_ARTIFACT_GET)
    assert main(["version", "--format", "json"]) == 0
    normal = json.loads(capsys.readouterr().out)

    assert code == 3
    assert payload.pop("required_options") == {
        "required": [NAME_PREFIX_ON_ARTIFACT_GET],
        "missing": [NAME_PREFIX_ON_ARTIFACT_GET],
    }
    assert payload == normal
    assert err.splitlines() == [
        "klt: missing required option(s): artifact get --name-prefix",
        "klt: this build can be reinstalled with: "
        'uvx --from "klayout-tools==9.9.9" klt ...',
    ]


def test_require_option_follows_the_installed_build(monkeypatch, capsys):
    """AC: the answer tracks the parser, not a version comparison. Unregister
    ``--name-prefix`` from a test parser's ``artifact put`` -- the build that
    predates the option -- and the very query that just answered yes answers
    no; the untouched live parser still answers yes."""
    from klayout_tools.cli import parser as parser_module

    assert _supports(["artifact", "put"], "--name-prefix")

    def create_parser_before_name_prefix():
        parser = create_parser()
        put = _subparsers_of(_subparsers_of(parser).choices["artifact"]).choices["put"]
        for action in list(put._actions):
            if "--name-prefix" in action.option_strings:
                put._actions.remove(action)
                for option_string in action.option_strings:
                    del put._option_string_actions[option_string]
        return parser

    monkeypatch.setattr(
        parser_module, "create_parser", create_parser_before_name_prefix
    )

    assert _supports(["artifact", "put"], "--name-prefix") is False
    assert _supports(["artifact", "put"], "--name-root")
    assert _supports(["artifact", "get"], "--prefix")
    code, payload, _ = _require_option_json(capsys, NAME_PREFIX_ON_ARTIFACT_PUT)
    assert code == 3
    assert payload["required_options"]["missing"] == [NAME_PREFIX_ON_ARTIFACT_PUT]


def test_require_option_reads_registered_option_strings_not_help_text(monkeypatch):
    """AC: the answer comes from the parser, not from rendered help text -- an
    option hidden from ``--help`` still answers yes, and an option that is
    merely *named* in another option's help line answers no. Only an exact
    option string counts: an abbreviation is not a registered option, even
    though argparse happens to accept one, because it resolves against
    whatever options exist."""
    from klayout_tools.cli import parser as parser_module

    real_create_parser = parser_module.create_parser

    def create_parser_with_probe_verb():
        parser = real_create_parser()
        probe = _subparsers_of(parser).add_parser(
            "__probe__", help="probe verb for the test"
        )
        probe.add_argument("--hidden", help=argparse.SUPPRESS)
        probe.add_argument("--wrap", help="like --mentioned-in-help-only")
        return parser

    monkeypatch.setattr(parser_module, "create_parser", create_parser_with_probe_verb)

    assert _supports(["__probe__"], "--hidden") is True
    assert _supports(["__probe__"], "--wrap") is True
    assert _supports(["__probe__"], "--mentioned-in-help-only") is False
    assert _supports(["__probe__"], "--wra") is False


def test_require_option_walks_verb_and_subcommand_levels(capsys):
    """The path is one word per parser level: a bare verb answers about the
    verb's own options, a verb plus subcommand about the subcommand's. An
    option of a sibling, or of another level, does not count."""
    code, payload, _ = _require_option_json(
        capsys, "drc --pdk", "artifact get --prefix", "artifact put --name-prefix"
    )
    assert code == 0
    assert payload["required_options"]["missing"] == []

    code, payload, _ = _require_option_json(
        capsys, "artifact --name-prefix", "artifact put --prefix", "drc --name-prefix"
    )
    assert code == 3
    assert payload["required_options"]["missing"] == [
        "artifact --name-prefix",
        "artifact put --prefix",
        "drc --name-prefix",
    ]


def test_require_option_unknown_command_path_is_the_signal_not_a_usage_error(
    capsys, monkeypatch
):
    """Like ``--require``: a verb or subcommand this install lacks (hidden
    ones included) is reported as missing with exit 3, so the probe answers
    "no" for a build that predates the whole command."""
    from klayout_tools.cli import parser as parser_module

    real_create_parser = parser_module.create_parser

    def create_parser_with_hidden_verb():
        parser = real_create_parser()
        _subparsers_of(parser).add_parser("__probe_hidden__", help=argparse.SUPPRESS)
        return parser

    monkeypatch.setattr(parser_module, "create_parser", create_parser_with_hidden_verb)

    code, payload, _ = _require_option_json(
        capsys, "nonesuch --x", "artifact nonesuch --x", "__probe_hidden__ --x"
    )

    assert code == 3
    assert payload["required_options"]["missing"] == [
        "nonesuch --x",
        "artifact nonesuch --x",
        "__probe_hidden__ --x",
    ]


def test_require_option_repeats_and_deduplicates_in_input_order(capsys):
    """The flag repeats; a duplicate query (modulo whitespace) collapses to
    its first position and ``required``/``missing`` keep input order."""
    code, payload, _ = _require_option_json(
        capsys,
        NAME_PREFIX_ON_ARTIFACT_GET,
        NAME_PREFIX_ON_ARTIFACT_PUT,
        "  artifact   put    --name-prefix  ",
        "artifact get --nonesuch",
    )

    assert code == 3
    assert payload["required_options"] == {
        "required": [
            NAME_PREFIX_ON_ARTIFACT_GET,
            NAME_PREFIX_ON_ARTIFACT_PUT,
            "artifact get --nonesuch",
        ],
        "missing": [NAME_PREFIX_ON_ARTIFACT_GET, "artifact get --nonesuch"],
    }


@pytest.mark.parametrize(
    ("query", "message"),
    [
        ("", "--require-option names no option"),
        ("   ", "--require-option names no option"),
        ("artifact put name-prefix", "--require-option names no option"),
        ("--name-prefix", "--require-option names no command"),
        (
            "artifact put --name-prefix extra",
            "--require-option takes one option",
        ),
    ],
)
def test_require_option_malformed_query_is_a_usage_error(capsys, query, message):
    """A value that names no command or no option, or more than one option,
    must not pass as a gate that checks nothing: exit 2 through the
    documented error envelope, with no report on stdout. The ``=`` form
    carries a value that itself starts with ``-`` past argparse."""
    assert main(["version", f"--require-option={query}", "--format", "json"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err) == {
        "schema_version": 1,
        "error": {"command": "version", "message": message},
    }

    assert main(["version", f"--require-option={query}"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"klt version: {message}\n"


def test_require_option_in_text_format_keeps_the_one_line_string(capsys, monkeypatch):
    """``--format text`` still prints only the one-line version string; the
    gate speaks through stderr and the exit code."""
    version = _pin_reinstall_spec(monkeypatch, "klayout-tools==9.9.9")

    assert main(["version", "--require-option", NAME_PREFIX_ON_ARTIFACT_PUT]) == 0
    captured = capsys.readouterr()
    assert captured.out == f"klt {version}\n"
    assert captured.err == ""

    assert main(["version", "--require-option", NAME_PREFIX_ON_ARTIFACT_GET]) == 3
    captured = capsys.readouterr()
    assert captured.out == f"klt {version}\n"
    assert captured.err.splitlines() == [
        "klt: missing required option(s): artifact get --name-prefix",
        "klt: this build can be reinstalled with: "
        'uvx --from "klayout-tools==9.9.9" klt ...',
    ]


def test_require_option_composes_with_require(capsys, monkeypatch):
    """Both gates on one call: each adds its own field, one missing line per
    kind, the install line once, and a miss in either exits 3."""
    _pin_reinstall_spec(monkeypatch, "klayout-tools==9.9.9")
    argv = ["version", "--format", "json", "--require", "drc,nonesuch"]
    install_line = (
        "klt: this build can be reinstalled with: "
        'uvx --from "klayout-tools==9.9.9" klt ...'
    )

    assert main([*argv, "--require-option", NAME_PREFIX_ON_ARTIFACT_PUT]) == 3
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["required_commands"]["missing"] == ["nonesuch"]
    assert payload["required_options"]["missing"] == []
    assert captured.err.splitlines() == [
        "klt: missing required command(s): nonesuch",
        install_line,
    ]

    assert main([*argv, "--require-option", NAME_PREFIX_ON_ARTIFACT_GET]) == 3
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["required_commands"]["missing"] == ["nonesuch"]
    assert payload["required_options"]["missing"] == [NAME_PREFIX_ON_ARTIFACT_GET]
    assert captured.err.splitlines() == [
        "klt: missing required command(s): nonesuch",
        "klt: missing required option(s): artifact get --name-prefix",
        install_line,
    ]

    assert (
        main(
            [
                "version",
                "--format",
                "json",
                "--require",
                "drc",
                "--require-option",
                NAME_PREFIX_ON_ARTIFACT_PUT,
            ]
        )
        == 0
    )
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["required_commands"]["missing"] == []
    assert payload["required_options"]["missing"] == []
    assert captured.err == ""


def test_without_require_option_the_payload_has_no_required_options(capsys):
    """Edge: ``required_options`` is present only when ``--require-option``
    is passed, including when ``--require`` alone is."""
    payload = _version_json(capsys)
    assert "required_options" not in payload

    assert main(["version", "--require", "drc", "--format", "json"]) == 0
    assert "required_options" not in json.loads(capsys.readouterr().out)
