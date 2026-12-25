"""The ``{klt_scratch}`` argv token of declared commands (issue #11139).

A declared ``argv`` runs with no shell, so a program that requires its output
directory not to exist cannot be given one: a fixed path works at mint time
and fails when ``--check`` reruns it. The token names a directory made for one
launch and removed after it, while every record keeps the token itself.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.signoff_attest import build_attestation, render_envelope
from klayout_tools.signoff_attest_env import SCRATCH_TOKEN, scratch_argv
from klayout_tools.signoff_attest_ledger import LEDGER_ENV
from test_signoff_attest_command_dedupe import (
    _attest,
    _commands,
    _inv,
    _repo,
)
from test_signoff_attest_ledger import _attest as _ledger_attest
from test_signoff_attest_ledger import _commands as _ledger_commands
from test_signoff_attest_ledger import _inside, _ledger
from test_signoff_attest_ledger import _inv as _ledger_inv
from test_signoff_attest_ledger import _repo as _ledger_repo

# Keep the build-identity git probes real while a test wraps subprocess.run.
pytestmark = pytest.mark.usefixtures("real_build_identity_git")


@pytest.fixture(autouse=True)
def _no_ledger_by_default(monkeypatch):
    """Keep the suite hermetic on a host that sets the variable."""
    monkeypatch.delenv(LEDGER_ENV, raising=False)


@pytest.fixture
def scratch_root(tmp_path, monkeypatch) -> Path:
    """A private system temp directory, so leftovers are observable."""
    root = tmp_path / "systmp"
    root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(root))
    return root


def _leftovers(scratch_root: Path) -> list[Path]:
    return list(scratch_root.glob("klt-attest-scratch-*"))


def _python(source: str, *args: str) -> list[str]:
    return [sys.executable, "-c", source, *args]


#: Exits non-zero when its output directory already exists -- the reported case.
_MKDIR = "import os, sys; os.mkdir(sys.argv[1])"

#: Appends what one launch saw to the trace file named by ``argv[1]``.
_PROBE = (
    "import json, os, sys\n"
    "trace, bare, embedded = sys.argv[1:4]\n"
    "seen = [bare, embedded, os.path.isabs(bare), os.listdir(bare)]\n"
    "open(os.path.join(bare, 'left-behind'), 'w').close()\n"
    "open(trace, 'a').write(json.dumps(seen) + '\\n')\n"
)

#: Fills the scratch directory, read-only subdirectory included.
_FILL = (
    "import os, sys\n"
    "nested = os.path.join(sys.argv[1], 'out', 'locked')\n"
    "os.makedirs(nested)\n"
    "open(os.path.join(nested, 'file'), 'w').close()\n"
    "os.chmod(nested, 0o500)\n"
)


def test_a_must_not_exist_output_directory_mints_and_then_checks(
    tmp_path, capsys, scratch_root
):
    repo = _repo(tmp_path)
    argv = _python(_MKDIR, f"{SCRATCH_TOKEN}/out")
    inventory = _inv(repo, [{"name": "ac", "argv": argv}])
    out = repo / "evidence" / "item9.json"

    assert _attest(inventory, "-o", str(out)) == 0
    capsys.readouterr()
    assert _attest(inventory, "--check", str(out)) == 0

    live = json.loads(capsys.readouterr().out)
    assert (live["status"], live["fresh_status"]) == ("match", "pass")
    written = out.read_text()
    assert _commands(json.loads(written))[0]["argv"] == argv  # token verbatim
    assert "klt-attest-scratch-" not in written
    assert _leftovers(scratch_root) == []


def test_every_launch_gets_a_new_empty_directory_outside_the_repository(
    tmp_path, scratch_root
):
    repo = _repo(tmp_path)
    trace = repo / "trace.txt"
    argv = _python(_PROBE, str(trace), SCRATCH_TOKEN, f"--out={SCRATCH_TOKEN}/a")
    # A different timeout keeps the two declarations from sharing one launch.
    cold_start = [
        {"name": "ac", "argv": argv},
        {"name": "tran", "argv": argv, "timeout_s": 60},
    ]
    inventory = _inv(repo, cold_start)

    first = render_envelope(build_attestation(9, inventory))
    second = render_envelope(build_attestation(9, inventory))

    assert first == second
    seen = [json.loads(line) for line in trace.read_text().splitlines()]
    assert len(seen) == 4
    for bare, embedded, is_absolute, entries in seen:
        assert embedded == f"--out={bare}/a"  # one directory per launch
        assert (is_absolute, entries) == (True, [])
        assert not Path(bare).is_relative_to(repo)
        assert not Path(bare).exists()
    assert len({launch[0] for launch in seen}) == 4
    assert _leftovers(scratch_root) == []


@pytest.mark.parametrize(
    "spec,expected",
    [
        pytest.param(
            {"argv": _python(_FILL, SCRATCH_TOKEN)}, (0, None, True), id="success"
        ),
        pytest.param(
            {"argv": _python(_FILL + "sys.exit(7)\n", SCRATCH_TOKEN)},
            (7, None, False),
            id="non-zero-exit",
        ),
        pytest.param(
            {
                "argv": _python(_FILL + "import time\ntime.sleep(60)\n", SCRATCH_TOKEN),
                "timeout_s": 2,
            },
            (None, "timeout", False),
            id="timeout",
        ),
        pytest.param(
            {"argv": [f"{SCRATCH_TOKEN}/no-such-program"]},
            (None, "launch_failed", False),
            id="launch-failure",
        ),
    ],
)
def test_the_directory_is_removed_however_the_launch_ends(
    tmp_path, monkeypatch, scratch_root, spec, expected
):
    repo = _repo(tmp_path)
    launched: list[str] = []
    real_run = subprocess.run

    def spy(argv, **kwargs):
        launched.extend(argv)
        return real_run(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", spy)

    envelope = build_attestation(9, _inv(repo, [{"name": "ac", **spec}]))

    (check,) = _commands(envelope)
    assert (check["exit_status"], check.get("error"), check["passed"]) == expected
    # The launch really was handed a directory there, and it is gone.
    assert [arg for arg in launched if arg.startswith(str(scratch_root))]
    assert _leftovers(scratch_root) == []


def test_an_argv_without_the_token_is_unchanged_and_makes_no_directory(
    tmp_path, scratch_root
):
    argv = ["prog", "{other}", "$KLT_SCRATCH", "klt_scratch"]

    with scratch_argv(str(tmp_path), argv) as launched:
        assert launched == argv
        assert list(scratch_root.iterdir()) == []


def test_a_temp_directory_inside_the_repository_refuses_the_launch(
    tmp_path, capsys, monkeypatch
):
    repo = _repo(tmp_path)
    inside = repo / "tmp"
    inside.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(inside))
    argv = _python(_MKDIR, f"{SCRATCH_TOKEN}/out")

    assert _attest(_inv(repo, [{"name": "ac", "argv": argv}])) == 3

    captured = capsys.readouterr()
    (check,) = _commands(json.loads(captured.out))
    assert check["error"] == "launch_failed"
    assert "point TMPDIR elsewhere" in captured.err
    assert _leftovers(inside) == []


def test_record_run_and_the_ledger_key_keep_the_token(tmp_path, capsys, monkeypatch):
    repo = _ledger_repo(tmp_path)
    ledger = _ledger(tmp_path, monkeypatch)
    argv = _python(_MKDIR, f"{SCRATCH_TOKEN}/out")
    # Written before the record: the ledger binds the whole tree.
    inventory = _ledger_inv(repo, [{"name": "ac", "argv": argv}])
    with _inside(repo):
        assert main(["signoff", "--record-run", "--format", "json", "--", *argv]) == 0
    recorded = json.loads(capsys.readouterr().out)
    entry = ledger / (recorded["ledger_entry"]["entry"] + ".json")
    assert (recorded["argv"], json.loads(entry.read_text())["argv"]) == (argv, argv)

    assert _ledger_attest(inventory) == 0

    (check,) = _ledger_commands(json.loads(capsys.readouterr().out))
    assert (check["argv"], check["ledger_sourced"]) == (argv, True)
