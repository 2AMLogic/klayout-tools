"""``klt artifact test-store`` as a consumer runs it (issue #12467): the store
is one process, and ``put``, ``get``, ``get --all`` and ``verify`` are others,
started outside any checkout with nothing but the broker URL in common.

Two things are pinned here that the in-process tests cannot show:

- the worked consumer test in ``docs/cli/artifact.md`` is run as written, with
  ``klt`` on ``PATH`` and no import of this repo;
- a vendored ``artifact_verify.py``, under ``python -I -S`` with no
  ``klayout_tools`` importable, reports what ``klt artifact verify`` reports
  against the test store, and a copy that predates the test store is refused
  instead of making a report that does not say where it came from.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from klayout_tools import artifact_test_store as ts
from klayout_tools import artifact_verify as av

REPO = "acme/widgets"
PAYLOAD = b'{"status": "clean"}\n'
TAMPERED = b'{"status": "dirty"}\n'
KLT = [sys.executable, "-m", "klayout_tools.cli"]
DOC = Path(__file__).resolve().parent.parent / "docs" / "cli" / "artifact.md"
TIMEOUT = 120


def _env(**extra: str) -> dict[str, str]:
    """The caller's environment without its own broker, repo or sweep."""
    dropped = (av.ENV_BROKER, "KLT_ARTIFACT_REPO", "LOOM_SWEEP_ID", "LOOM_REPO")
    env = {k: v for k, v in os.environ.items() if k not in dropped}
    return {**env, **extra}


class Store:
    """The test store as its own process, and every byte any process wrote."""

    def __init__(
        self, tmp_path: Path, process: subprocess.Popen[str], line: str
    ) -> None:
        self.cwd = tmp_path
        self.process = process
        self.seen = line
        self.report = json.loads(line)
        self.broker: str = self.report["broker"]

    def stop(self) -> int:
        """SIGTERM, as a test harness sends it; the exit code."""
        self.process.terminate()
        out, err = self.process.communicate(timeout=TIMEOUT)
        self.seen += out + err
        assert (out, err) == ("", "")  # one report, then silence
        return self.process.returncode

    def run(self, command: list[str]) -> tuple[int, dict[str, Any]]:
        """One client process, told of the store by the environment alone."""
        done = subprocess.run(
            [*command, "--format", "json"],
            capture_output=True,
            text=True,
            cwd=self.cwd,
            env=_env(**{av.ENV_BROKER: self.broker}),
            timeout=TIMEOUT,
        )
        self.seen += done.stdout + done.stderr
        assert bool(done.stdout) != bool(done.stderr), done
        return done.returncode, json.loads(done.stdout or done.stderr)

    def klt(self, *argv: str) -> tuple[int, dict[str, Any]]:
        return self.run([*KLT, "artifact", *argv])


@pytest.fixture
def test_store(tmp_path: Path):
    with (
        subprocess.Popen(
            [*KLT, "artifact", "test-store", "--dir", "store", "--format", "json"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=tmp_path,
            env=_env(),
        ) as process,
        ThreadPoolExecutor(max_workers=1) as reader,
    ):
        try:
            assert process.stdout is not None
            line = reader.submit(process.stdout.readline).result(timeout=TIMEOUT)
            running = Store(tmp_path, process, line)
            yield running
            assert ts.SIGNATURE_PARAM not in running.seen
        finally:
            # Kill before joining the reader, even on a partial line or bad JSON.
            if process.poll() is None:
                process.kill()


def _vendored(tmp_path: Path, source: str) -> list[str]:
    """``source`` as a vendored ``artifact_verify.py``: run from an empty
    directory under ``-I -S``, so only the stdlib can satisfy its imports."""
    directory = tmp_path / "vendor"
    directory.mkdir()
    (directory / "artifact_verify.py").write_text(source)
    return [sys.executable, "-I", "-S", str(directory / "artifact_verify.py")]


def test_put_get_restore_and_verify_as_separate_processes(test_store, tmp_path):
    assert test_store.report["test_store"] is True
    assert test_store.report["dir"] == str(tmp_path / "store")
    assert test_store.report["pid"] == test_store.process.pid
    (tmp_path / "report.json").write_bytes(PAYLOAD)
    standalone = _vendored(tmp_path, Path(av.__file__).read_text())

    code, put = test_store.klt(
        "put", "report.json", "--manifest", "m.json", "--repo", REPO
    )
    assert (code, put["status"]) == (0, "stored")
    code, verified = test_store.klt("verify", "m.json")
    assert (code, verified["status"], verified["mode"]) == (0, "ok", "test_store")
    assert test_store.run([*standalone, "m.json"]) == (0, verified)
    code, fetched = test_store.klt("get", "m.json", "-o", "fetched.json")
    assert (code, fetched["status"]) == (0, "verified")
    assert (tmp_path / "fetched.json").read_bytes() == PAYLOAD
    code, restored = test_store.klt("get", "m.json", "--all", "-o", "restored")
    assert (code, restored["entries"][0]["status"]) == (0, "restored")
    assert (tmp_path / "restored" / "report.json").read_bytes() == PAYLOAD

    # A forced failure: the stored bytes change, their length does not.
    stored = tmp_path / "store" / "objects" / put["objects"][0]["key"]
    assert stored.read_bytes() == PAYLOAD
    stored.write_bytes(TAMPERED)
    code, failed = test_store.klt("verify", "m.json")
    assert (code, failed["entries"][0]["status"]) == (3, "hash_mismatch")
    assert test_store.run([*standalone, "m.json"]) == (3, failed)
    code, refused = test_store.klt("get", "m.json", "-o", "again.json")
    assert (code, refused["error"]["code"]) == (1, "hash_mismatch")
    assert not (tmp_path / "again.json").exists()

    assert test_store.stop() == 0
    # Nothing is listening now, and the run still says what it was pointed at.
    code, unreachable = test_store.klt("verify", "m.json")
    assert (code, unreachable["error"]["code"]) == (1, "broker_unreachable")
    assert test_store.run([*standalone, "m.json"]) == (1, unreachable)

    for document in (put, verified, fetched, restored, failed, refused, unreachable):
        assert document.get("error", document)["test_store"] is True
        assert document["schema_version"] == 1
        assert document.get("mode") != "store"


def test_a_verifier_vendored_before_the_test_store_is_refused(test_store, tmp_path):
    """An older copy knows no test store: it would report ``ok`` with no
    marker. The store refuses it, so that report cannot be made."""
    (tmp_path / "report.json").write_bytes(PAYLOAD)
    assert (
        test_store.klt("put", "report.json", "--manifest", "m.json", "--repo", REPO)[0]
        == 0
    )
    current = Path(av.__file__).read_text()
    marked = f'TEST_STORE_PATH = "{av.TEST_STORE_PATH}"'
    assert current.count(marked) == 1
    older = _vendored(tmp_path, current.replace(marked, 'TEST_STORE_PATH = "/none"'))

    code, document = test_store.run([*older, "m.json"])

    assert code == 1
    assert document["error"]["code"] == "broker_refused"
    assert document["error"]["broker_error"] == "test_store_undeclared"
    assert "test_store" not in document["error"]


def test_the_worked_consumer_test_in_the_docs_passes(tmp_path):
    """The example is run as a consumer would run it: its own directory, its
    own pytest session, ``klt`` found on ``PATH``, this repo not imported."""
    text = DOC.read_text()
    blocks = re.findall(
        r"<!-- worked-consumer-test:[^\n]*-->\n```python\n(.*?)```", text, re.S
    )
    assert len(blocks) == 1
    assert "klayout_tools" not in blocks[0]
    project = tmp_path / "consumer"
    project.mkdir()
    (project / "test_artifacts.py").write_text(blocks[0])
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    shim = bin_dir / "klt"
    shim.write_text(f'#!/bin/sh\nexec "{sys.executable}" -m klayout_tools.cli "$@"\n')
    shim.chmod(0o755)

    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "--rootdir",
            ".",
        ],
        capture_output=True,
        text=True,
        cwd=project,
        env=_env(PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}"),
        timeout=TIMEOUT,
    )

    assert done.returncode == 0, done.stdout + done.stderr
    assert "2 passed" in done.stdout
    assert ts.SIGNATURE_PARAM not in done.stdout + done.stderr
