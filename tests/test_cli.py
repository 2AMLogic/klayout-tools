import json
import os
import subprocess
import sys
from importlib.metadata import version

import pytest

from klayout_tools import __version__, gen_compose
from klayout_tools.build_identity import build_version
from klayout_tools.cli import main
from klayout_tools.cli.parser import create_parser


def test_version_matches_package():
    assert __version__ == version("klayout-tools")


def test_cli_no_subcommand_prints_scaffold(capsys):
    assert main([]) == 0
    assert "scaffold" in capsys.readouterr().out


def test_cli_version_flag(capsys):
    # argparse's `action="version"` prints and raises SystemExit(0).
    with pytest.raises(SystemExit) as exc_info:
        main(["--version"])
    assert exc_info.value.code == 0
    # The live build identity: for an editable install it can be ahead of
    # the metadata `__version__` recorded at install time (issue #2823).
    assert build_version() in capsys.readouterr().out


# Regression coverage for #2395: `jsonschema` -> `referencing` -> `rpds-py`'s
# compiled extension can fail to load (macOS arm64 / Python 3.14 rejects its
# code signature). Because `cli/parser.py` imports every `<verb>_cmd` module
# at startup, a module-scope `import jsonschema` in `kb.py` used to take down
# *every* `klt` invocation. These run in a fresh interpreter (the test
# process has long since imported `klayout_tools.kb` / `jsonschema`) with
# those modules poisoned in `sys.modules`, so any attempt to import them
# raises ImportError exactly as the broken native extension would.
_BROKEN_JSONSCHEMA_PRELUDE = (
    "import sys\n"
    "for _name in ('jsonschema', 'referencing', 'rpds'):\n"
    "    sys.modules[_name] = None\n"
    "from klayout_tools.cli import main\n"
)


def run_klt_with_broken_jsonschema(argv: list[str]) -> subprocess.CompletedProcess:
    """Run ``klt <argv>`` in a subprocess where ``jsonschema`` (and its
    ``referencing``/``rpds`` dependency chain) cannot be imported."""
    code = _BROKEN_JSONSCHEMA_PRELUDE + f"raise SystemExit(main({argv!r}))\n"
    return subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        timeout=120,
    )


def test_cli_version_flag_survives_broken_jsonschema_import():
    result = run_klt_with_broken_jsonschema(["--version"])
    assert result.returncode == 0, result.stderr
    assert build_version() in result.stdout
    assert "jsonschema" not in result.stderr


@pytest.mark.parametrize(
    ("argv", "payload_key"),
    [
        (["kb", "list", "--format", "json"], "entries"),
        (["kb", "search", "mirror", "--format", "json"], "entries"),
        (["kb", "show", "beta-multiplier-bias-cell", "--format", "json"], "entry"),
    ],
)
def test_cli_kb_read_verbs_survive_broken_jsonschema_import(argv, payload_key):
    # Only `kb validate` needs jsonschema; the read-only `kb` verbs (served
    # from the same `kb.py` module) must keep working without it -- the fix
    # must not be narrower than "`--version` happens to work".
    result = run_klt_with_broken_jsonschema(argv)
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert "error" not in payload
    assert payload_key in payload


def test_cli_kb_validate_reports_broken_jsonschema_as_structured_error():
    # `kb validate` genuinely needs jsonschema, so it must still fail -- but
    # loudly and attributably through the shared JSON error envelope, not a
    # raw traceback or a silent pass.
    result = run_klt_with_broken_jsonschema(["kb", "validate", "--format", "json"])
    assert result.returncode == 1, result.stderr
    # `emit_error` writes the JSON error envelope to stderr.
    payload = json.loads(result.stderr)
    assert payload["error"]["command"] == "kb validate"
    assert "jsonschema" in payload["error"]["message"]


def run_with_and_without_a_stderr_reader(
    cmd: list[str], cwd, env: dict[str, str] | None = None
) -> tuple[subprocess.CompletedProcess, subprocess.CompletedProcess]:
    """Run ``cmd`` twice, each in a fresh process: once with its stderr read
    to the end, once with a stderr whose reader closed before launch. Returns
    ``(connected, deserted)``.

    Only a process shows the exit status the interpreter's shutdown flush of
    stderr leaves behind; an in-process ``main()`` return value cannot."""
    connected = subprocess.run(cmd, capture_output=True, cwd=cwd, env=env, timeout=120)
    read_end, write_end = os.pipe()
    os.close(read_end)  # whoever read klt's stderr has gone away
    try:
        deserted = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=write_end,
            cwd=cwd,
            env=env,
            timeout=120,
        )
    finally:
        os.close(write_end)
    return connected, deserted


def run_klt_with_and_without_a_stderr_reader(
    argv: list[str], cwd, env: dict[str, str] | None = None
) -> tuple[subprocess.CompletedProcess, subprocess.CompletedProcess]:
    """:func:`run_with_and_without_a_stderr_reader` for ``klt <argv>``."""
    return run_with_and_without_a_stderr_reader(
        [sys.executable, "-m", "klayout_tools.cli", *argv], cwd, env
    )


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX pipe semantics")
@pytest.mark.parametrize(
    ("argv", "exit_code"),
    [
        (["pex", "missing.gds", "--deck", "sky130", "-o", "x.spice"], 1),
        (["pex"], 2),
        (["layers"], 2),  # argparse rejects the missing layout before dispatch.
    ],
)
def test_cli_failing_command_keeps_its_exit_code_without_a_stderr_reader(
    tmp_path, argv, exit_code
):
    # Regression test for #10317: `klt pex ... 2>&1 | head -1`, or a
    # supervisor that stops reading, closes klt's stderr ahead of the error.
    # The envelope is then undeliverable, but the exit code -- which the JSON
    # contract makes authoritative -- must be the one a connected reader gets.
    # Before the fix the write raised BrokenPipeError and the interpreter's
    # shutdown flush failed in turn, which CPython reports as exit 120.
    connected, deserted = run_klt_with_and_without_a_stderr_reader(
        [*argv, "--format", "json"], tmp_path
    )

    assert deserted.returncode == connected.returncode == exit_code
    assert deserted.stdout == connected.stdout == b""
    if argv[0] == "layers":
        assert connected.stderr.startswith(b"usage: klt layers")
        assert b"klt layers: error:" in connected.stderr
    else:
        assert json.loads(connected.stderr)["error"]["command"] == "pex"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX pipe semantics")
@pytest.mark.parametrize("format", ["json", "text"])
@pytest.mark.parametrize(
    ("argv", "command", "message"),
    [
        (
            ["sim"],
            "sim",
            "the following arguments are required: request (or --batch-set REQUEST...)",
        ),
        (
            ["netlist", "x.sch", "--ignore-comments", "-o", "y.spice"],
            "netlist",
            "--ignore-comments requires --check",
        ),
    ],
)
def test_cli_usage_error_a_command_detects_itself_keeps_exit_2_without_a_stderr_reader(
    tmp_path, argv, command, message, format
):
    # Regression test for #10342: these two usage errors are found inside the
    # command's own `run()`, past argparse. They used to write a plain-text
    # line straight to stderr and raise SystemExit(2), which left the write
    # unguarded (exit 120 once the reader had gone) and skipped the envelope
    # that docs/json-contract.md owes a post-parse usage error (#2029).
    connected, deserted = run_klt_with_and_without_a_stderr_reader(
        [*argv, "--format", format], tmp_path
    )

    assert deserted.returncode == connected.returncode == 2
    assert deserted.stdout == connected.stdout == b""
    stderr = connected.stderr.decode()
    if format == "json":
        assert json.loads(stderr) == {
            "schema_version": 1,
            "error": {"command": command, "message": message},
        }
    else:
        assert stderr == f"klt {command}: {message}\n"
    assert not (tmp_path / "y.spice").exists()


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX pipe semantics")
@pytest.mark.parametrize("format", ["json", "text"])
@pytest.mark.parametrize(
    ("flag", "query", "field", "kind"),
    [
        ("--require", "nosuchverb", "required_commands", "command(s)"),
        (
            "--require-option",
            "version --nosuchoption",
            "required_options",
            "option(s)",
        ),
    ],
)
def test_cli_version_require_keeps_exit_3_without_a_stderr_reader(
    tmp_path, flag, query, field, kind, format
):
    # Regression test for #10342: the gate emits its report on stdout, names
    # the missing verb (or, for #10459's flag, option) on stderr, then exits 3.
    # With the stderr reader gone that line is undeliverable; the report and
    # the exit code are not.
    connected, deserted = run_klt_with_and_without_a_stderr_reader(
        ["version", flag, query, "--format", format], tmp_path
    )

    assert deserted.returncode == connected.returncode == 3
    assert deserted.stdout == connected.stdout
    missing = f"klt: missing required {kind}: {query}"
    diagnostics = connected.stderr.decode().splitlines()
    if format == "text":
        assert connected.stdout.decode() == f"klt {build_version()}\n"
        assert missing in diagnostics
        return
    report = json.loads(connected.stdout)
    assert report[field] == {"required": [query], "missing": [query]}
    # The hint follows only for a build that can be reinstalled.
    hint = "klt: this build can be reinstalled with: uvx --from"
    reinstall = report["reinstall_spec"]
    assert diagnostics == [missing] + (
        [] if reinstall is None else [f'{hint} "{reinstall}" klt ...']
    )


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX pipe semantics")
def test_cli_pdk_expectation_mismatch_keeps_exit_6_without_a_stderr_reader(tmp_path):
    # Issue #10342's audit of the remaining stderr diagnostics, on one of
    # them: `pdk find --expect-version` emits its report, names both versions
    # on stderr, then exits 6.
    installed = "open_pdks f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7"
    expected = "c6d73a35f524070e85faff4a6a9eef49553ebc2b"
    variant = tmp_path / "root" / "sky130A"
    (variant / "libs.tech" / "ngspice").mkdir(parents=True)
    (variant / "SOURCES").write_text(f"{installed}\n", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in ("PDK", "PDK_ROOT")}
    env["HOME"] = str(tmp_path / "home")

    connected, deserted = run_klt_with_and_without_a_stderr_reader(
        [
            "pdk",
            "find",
            "--pdk",
            "sky130A",
            "--pdk-root",
            str(tmp_path / "root"),
            "--expect-version",
            expected,
            "--format",
            "json",
        ],
        tmp_path,
        env,
    )

    assert deserted.returncode == connected.returncode == 6
    assert deserted.stdout == connected.stdout
    assert json.loads(connected.stdout)["version_expectation"]["status"] == "mismatch"
    assert connected.stderr.decode() == (
        f"klt: PDK version expectation mismatch: expected {expected!r}, "
        f"installed {installed!r}\n"
    )


def test_gen_help_does_not_claim_stale_pdk_family_restriction():
    # Regression test for #2577: `gen_parser`'s description used to claim
    # "every generator except resistor_strip only supports the sky130/
    # gf180mcu PDK families" -- stale as of sg13g2 support landing for
    # mos_array/cap_array (among others). The description must not hard-code
    # a family list that can silently go stale again; instead it should
    # point at docs/cli/gen.md's per-generator "PDK-family support" table
    # (the single source of truth) and `klt gen --list`.
    parser = create_parser()
    subparsers_action = next(
        action
        for action in parser._actions
        if getattr(action, "choices", None) and "gen" in action.choices
    )
    description = subparsers_action.choices["gen"].description
    assert description is not None
    assert "sky130/gf180mcu" not in description, (
        f"gen --help description hard-codes a stale PDK-family claim: {description!r}"
    )
    assert "docs/cli/gen.md" in description
    assert "--list" in description


def test_gen_compose_help_lists_every_supported_placement_strategy():
    # Regression test for #683: `gen_compose_parser`'s description drifted
    # from `gen_compose.SUPPORTED_PLACEMENT_STRATEGIES` (it once claimed
    # "row" was the only strategy after "explicit" landed). Assert every
    # supported strategy name is mentioned so `--help` can't silently go
    # stale again the next time a strategy is added.
    parser = create_parser()
    subparsers_action = next(
        action
        for action in parser._actions
        if getattr(action, "choices", None) and "gen-compose" in action.choices
    )
    description = subparsers_action.choices["gen-compose"].description
    assert description is not None
    for strategy in gen_compose.SUPPORTED_PLACEMENT_STRATEGIES:
        assert f'"{strategy}"' in description, (
            f"gen-compose --help description does not mention placement "
            f"strategy {strategy!r}: {description!r}"
        )
