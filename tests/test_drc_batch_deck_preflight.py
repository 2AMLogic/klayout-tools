"""The batch DRC job's runner-side deck-pin checks (issues #11120, #11421).

The generated job command is run here as real ``bash``, against a stub
``klt`` on ``PATH`` that stands for the runner's install: it answers
``--version``, ``deck hash`` and ``drc --print-deck-hash``, and records
whether a DRC run was ever started. No ``aws``, no launch script, no fleet.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tarfile
from pathlib import Path

import pytest

from helpers.fake_s3_batch import FakeS3BatchRunner
from klayout_tools import _provenance, sim_batch
from klayout_tools import drc_batch as db
from klayout_tools.cli import main

CLIENT_VERSION = "0.7.0"
PINNED = "sha256:" + "a" * 64
RUNNER_HASH = "sha256:" + "b" * 64
CORPUS = (
    Path(__file__).resolve().parent.parent
    / "benchmarks"
    / "design-agent"
    / "layout-corpus"
    / "nfet-unit"
)

#: The stub's ``deck hash`` / ``drc --print-deck-hash`` behaviour comes from
#: ``STUB_DECK_HASH_OUT`` (``STUB_PRINT_DECK_HASH_RC`` for the latter's
#: status: a runner without the flag answers 2); ``drc`` leaves a marker and
#: prints a clean report.
STUB_KLT = """#!/usr/bin/env bash
case "$1" in
  --version) echo "klt ${STUB_KLT_VERSION-0.7.0}" ;;
  deck)
    printf '%s\\n' "$*" >>"$STUB_LOG"
    printf '%s\\n' "$STUB_DECK_HASH_OUT"
    exit "${STUB_DECK_HASH_RC:-0}" ;;
  drc)
    case " $* " in
      *" --print-deck-hash "*)
        printf '%s\\n' "$*" >>"$STUB_LOG"
        printf '%s\\n' "$STUB_DECK_HASH_OUT"
        exit "${STUB_PRINT_DECK_HASH_RC:-0}" ;;
    esac
    echo drc >>"$STUB_LOG"; echo '{"status": "clean"}' ;;
esac
"""


def _hash_payload(content_hash: str) -> str:
    return json.dumps(
        {"schema_version": 1, "deck": "sky130", "content_hash": content_hash},
        indent=2,
    )


def _spec(tmp_path: Path, request: dict) -> sim_batch.BatchJobSpec:
    return db.build_job_spec(
        tarball_path=str(tmp_path / db.BATCH_TREE_FILENAME),
        pdk="sky130A",
        timeout_s=60,
        client_version=CLIENT_VERSION,
        request=request,
    )


def _execute(tmp_path: Path, cmd: str, **stub: str) -> tuple[int, Path, list[str]]:
    """Run ``cmd`` as the runner would; return ``(exit, outputs, stub calls)``."""
    bindir, inputs, outputs = (tmp_path / n for n in ("bin", "inputs", "outputs"))
    for path in (bindir, inputs, outputs):
        path.mkdir()
    klt = bindir / "klt"
    klt.write_text(STUB_KLT, encoding="utf-8")
    klt.chmod(0o755)
    member = tmp_path / db.BATCH_REQUEST_FILENAME
    member.write_text("{}", encoding="utf-8")
    with tarfile.open(inputs / db.BATCH_TREE_FILENAME, "w:gz") as archive:
        archive.add(member, arcname=db.BATCH_REQUEST_FILENAME)
    log = tmp_path / "stub.log"
    log.touch()
    env = {
        **os.environ,
        "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
        "EDA_INPUT_DIR": str(inputs),
        "EDA_OUTPUT_DIR": str(outputs),
        "TMPDIR": str(tmp_path),
        "STUB_LOG": str(log),
        **stub,
    }
    done = subprocess.run(
        ["bash", "-c", cmd], env=env, cwd=tmp_path, capture_output=True, timeout=60
    )
    return done.returncode, outputs, log.read_text(encoding="utf-8").splitlines()


def test_mismatch_fails_before_klt_drc(tmp_path) -> None:
    cmd = _spec(tmp_path, {"deck": "sky130", "expect_deck_hash": PINNED}).cmd
    rc, outputs, calls = _execute(
        tmp_path, cmd, STUB_DECK_HASH_OUT=_hash_payload(RUNNER_HASH)
    )
    assert rc == 1
    assert calls == ["deck hash --deck sky130 --format json"]  # no `drc`
    envelope = json.loads((outputs / "report.json").read_text(encoding="utf-8"))
    assert envelope["schema_version"] == 1
    assert envelope["error"]["command"] == "drc"
    message = envelope["error"]["message"]
    assert message.startswith("deck-hash assertion failed")
    for part in ("'sky130'", PINNED, RUNNER_HASH):
        assert part in message


def test_match_runs_drc(tmp_path) -> None:
    cmd = _spec(tmp_path, {"deck": "sky130", "expect_deck_hash": PINNED}).cmd
    rc, outputs, calls = _execute(
        tmp_path, cmd, STUB_DECK_HASH_OUT=_hash_payload(PINNED)
    )
    assert rc == 0
    assert calls[-1] == "drc"
    report = json.loads((outputs / "report.json").read_text(encoding="utf-8"))
    assert report == {"status": "clean"}


@pytest.mark.parametrize(
    ("out", "hash_rc"),
    [
        ("", "1"),  # the command fails (unknown deck, or no `klt deck hash`)
        (_hash_payload(RUNNER_HASH), "1"),  # fails, whatever it printed
        ('{"schema_version": 1, "content_hash": null}', "0"),
        ("not json", "0"),
    ],
)
def test_unreadable_runner_hash_runs_drc(tmp_path, out, hash_rc) -> None:
    cmd = _spec(tmp_path, {"deck": "sky130", "expect_deck_hash": PINNED}).cmd
    rc, _, calls = _execute(
        tmp_path, cmd, STUB_DECK_HASH_OUT=out, STUB_DECK_HASH_RC=hash_rc
    )
    assert rc == 0
    assert calls[-1] == "drc"


def test_real_deck_hash_output_is_readable(tmp_path, capsys) -> None:
    """A changed ``klt deck hash`` payload would make the check skip itself
    silently, so feed it the real command's output, not a hand-written one."""
    assert main(["deck", "hash", "--deck", "sky130", "--format", "json"]) == 0
    out = capsys.readouterr().out
    cmd = _spec(tmp_path, {"deck": "sky130", "expect_deck_hash": PINNED}).cmd
    rc, outputs, _ = _execute(tmp_path, cmd, STUB_DECK_HASH_OUT=out)
    assert rc == 1
    envelope = json.loads((outputs / "report.json").read_text(encoding="utf-8"))
    assert json.loads(out)["content_hash"] in envelope["error"]["message"]


def test_deck_name_is_shell_quoted(tmp_path) -> None:
    deck = "sk y\"; touch pwned; '$(touch pwned2)"
    cmd = _spec(tmp_path, {"deck": deck, "expect_deck_hash": PINNED}).cmd
    rc, outputs, calls = _execute(
        tmp_path, cmd, STUB_DECK_HASH_OUT=_hash_payload(RUNNER_HASH)
    )
    assert rc == 1
    assert calls == [f"deck hash --deck {deck} --format json"]
    assert not list(tmp_path.glob("pwned*"))
    envelope = json.loads((outputs / "report.json").read_text(encoding="utf-8"))
    assert repr(deck) in envelope["error"]["message"]


@pytest.mark.parametrize(
    "request_body",
    [
        {"deck": "sky130"},
        {"expect_deck_hash": PINNED},
        {"deck": "sky130", "expect_deck_hash": PINNED, "engine": "both"},
    ],
)
def test_job_command_unchanged_when_the_check_does_not_apply(
    tmp_path, request_body
) -> None:
    assert _spec(tmp_path, request_body).cmd == _spec(tmp_path, {}).cmd
    assert "deck hash" not in _spec(tmp_path, request_body).cmd


def test_explicit_curated_engine_is_checked(tmp_path) -> None:
    body = {"deck": "sky130", "expect_deck_hash": PINNED, "engine": "curated"}
    assert "klt deck hash --deck sky130" in _spec(tmp_path, body).cmd


# --------------------------------------------------------------------------- #
# --engine klayout: the runner's own resolution, asked before the deck runs
# (issue #11421)
# --------------------------------------------------------------------------- #

KLAYOUT = {"pdk": "sky130A", "engine": "klayout"}


def test_klayout_pin_is_checked_from_the_tree_before_klt_drc(tmp_path) -> None:
    cmd = _spec(tmp_path, {**KLAYOUT, "expect_deck_hash": PINNED}).cmd
    assert "klt deck hash" not in cmd
    assert "klt drc request.json --print-deck-hash --format json" in cmd
    assert (
        cmd.index('tar -xzf "$EDA_INPUT_DIR/tree.tar.gz"')
        < cmd.index("--print-deck-hash")
        < cmd.index("klt drc request.json --format json")
    )


@pytest.mark.parametrize(
    "request_body",
    [
        KLAYOUT,
        {**KLAYOUT, "deck": "sky130"},
        {**KLAYOUT, "expect_deck_hash": PINNED, "engine": "both"},
    ],
)
def test_klayout_without_a_pin_adds_nothing(tmp_path, request_body) -> None:
    assert _spec(tmp_path, request_body).cmd == _spec(tmp_path, {}).cmd


def test_klayout_explicit_deck_file_is_checked_too(tmp_path) -> None:
    body = {**KLAYOUT, "expect_deck_hash": PINNED, "deck_file": "decks/x.drc"}
    assert (
        "klt drc request.json --print-deck-hash --format json"
        in _spec(tmp_path, body).cmd
    )


def test_klayout_mismatch_fails_before_klt_drc(tmp_path) -> None:
    cmd = _spec(tmp_path, {**KLAYOUT, "expect_deck_hash": PINNED}).cmd
    rc, outputs, calls = _execute(
        tmp_path, cmd, STUB_DECK_HASH_OUT=_hash_payload(RUNNER_HASH)
    )
    assert rc == 1
    assert calls == ["drc request.json --print-deck-hash --format json"]
    envelope = json.loads((outputs / "report.json").read_text(encoding="utf-8"))
    assert envelope["error"]["command"] == "drc"
    message = envelope["error"]["message"]
    assert message.startswith("deck-hash assertion failed")
    for part in (PINNED, RUNNER_HASH, "DRC was not run"):
        assert part in message


def test_klayout_match_runs_drc(tmp_path) -> None:
    cmd = _spec(tmp_path, {**KLAYOUT, "expect_deck_hash": PINNED}).cmd
    rc, outputs, calls = _execute(
        tmp_path, cmd, STUB_DECK_HASH_OUT=_hash_payload(PINNED)
    )
    assert rc == 0
    assert calls[-1] == "drc"
    assert json.loads((outputs / "report.json").read_text(encoding="utf-8")) == {
        "status": "clean"
    }


@pytest.mark.parametrize("old_rc", ["2", "127"])
def test_klayout_pin_on_a_runner_without_the_flag_runs_drc(tmp_path, old_rc) -> None:
    """A klt that predates ``--print-deck-hash`` rejects the command (exit 2)
    or lacks it entirely (127): the check skips itself, and the post-run
    assertion that travels in the request is what refuses."""
    cmd = _spec(tmp_path, {**KLAYOUT, "expect_deck_hash": PINNED}).cmd
    rc, _, calls = _execute(
        tmp_path, cmd, STUB_PRINT_DECK_HASH_RC=old_rc, STUB_DECK_HASH_OUT=""
    )
    assert rc == 0
    assert calls[-1] == "drc"


class _CommandRunner(FakeS3BatchRunner):
    """At launch, runs the uploaded ``job.json`` command itself in ``bash``
    with the stub ``klt``, and answers status/collect with what it left."""

    def __init__(self, keep_dir: Path, work: Path) -> None:
        super().__init__(keep_dir, job_id="klt-drc-fake")
        self.work = work
        self.stub_calls: list[str] = []

    def __call__(self, argv: list[str], timeout_s: float) -> object:
        if "launch" in argv and "--apply" in argv:
            rc, outputs, self.stub_calls = _execute(
                self.work,
                self.job_json["cmd"],
                STUB_DECK_HASH_OUT=_hash_payload(RUNNER_HASH),
            )
            self.state = "done" if rc == 0 else "failed"
            self.exit_code = str(rc)
            self.outputs = {
                p.name: p.read_bytes() for p in outputs.iterdir() if p.is_file()
            }
        return super().__call__(argv, timeout_s)


def test_client_error_names_job_deck_and_both_hashes(
    tmp_path, monkeypatch, capsys
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    shutil.copyfile(CORPUS / "reference.gds", repo / "reference.gds")
    for args in (["init", "-q"], ["add", "reference.gds"]):
        subprocess.run(["git", "-C", str(repo), *args], check=True)
    script = tmp_path / "batch-fleet-provision.sh"
    script.write_text("#!/usr/bin/env bash\nexit 0\n")
    script.chmod(0o755)
    monkeypatch.setenv(sim_batch.PROVISION_SCRIPT_ENV, str(script))
    monkeypatch.setenv(sim_batch.BUCKET_ENV, "fake-batch-jobs-000000000000")
    monkeypatch.setenv(sim_batch.REGION_ENV, "us-east-1")
    for name in (db.BACKEND_ENV, sim_batch.PROFILE_ENV, sim_batch.MAX_JOB_SECONDS_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(_provenance, "klt_version", lambda: CLIENT_VERSION)
    (tmp_path / "uploads").mkdir()
    (tmp_path / "work").mkdir()
    runner = _CommandRunner(tmp_path / "uploads", tmp_path / "work")
    monkeypatch.setattr(sim_batch, "_run_subprocess", runner)

    rc = main(
        ["drc", str(repo / "reference.gds"), "--deck", "sky130", "--pdk", "sky130A"]
        + ["--backend", "batch", "--expect-deck-hash", PINNED, "--format", "json"]
    )
    error = json.loads(capsys.readouterr().err)["error"]
    assert rc == 1
    assert runner.stub_calls == ["deck hash --deck sky130 --format json"]
    assert error["code"] == "batch_job_failed"
    assert error["job_id"].startswith("klt-drc-")
    for part in (
        error["job_id"],
        "deck-hash assertion failed",
        "'sky130'",
        PINNED,
        RUNNER_HASH,
        "no local fallback",
    ):
        assert part in error["message"]
