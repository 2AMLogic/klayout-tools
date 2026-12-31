"""``klt drc --backend batch`` with a release layout named by URL and SHA-256
(issue #12363).

Hermetic: no ``aws``, no fleet, no network beyond loopback. The fake fleet
runner here runs the generated job command as real ``bash`` -- unpack the
tree, fetch with ``curl`` from a local HTTP server, compare the digest, run
the real ``klt drc request.json`` -- against a stand-in ``klayout`` that
records the digest of whatever layout the deck was handed.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from helpers.drc_portable_fixtures import lint, write_deck
from helpers.fake_s3_batch import FakeS3BatchRunner
from klayout_tools import _batch_tree, sim_batch
from klayout_tools import _drc_batch_release_input as release_input
from klayout_tools import drc_batch as db
from klayout_tools.cli import main
from klayout_tools.drc import REQUEST_SCHEMA
from test_drc_batch import CORPUS, FAKE_BUCKET, _git, _run
from test_drc_klayout_engine import _EDGE_PAIR_RDB

#: The served release bytes: a gzip wrapper, which the pin must cover.
RELEASE = gzip.compress((CORPUS / "reference.gds").read_bytes(), mtime=0)
PIN = "sha256:" + hashlib.sha256(RELEASE).hexdigest()
WRONG_PIN = "sha256:" + "0" * 64
ASSET = "/assets/top.gds.gz"
#: A release-download URL that redirects to the asset, as forge releases do.
LINK = "/releases/v1/top.gds.gz"

_STUB_KLAYOUT = """#!{python}
import hashlib, json, sys
if sys.argv[1:] == ['-v']:
    print('KLayout 0.30.12')
    sys.exit(0)
args = dict(a.split('=', 1) for a in sys.argv[1:] if '=' in a)
with open(args['input'], 'rb') as handle:
    digest = 'sha256:' + hashlib.sha256(handle.read()).hexdigest()
with open({log!r}, 'a') as log:
    log.write(json.dumps({{**args, 'digest': digest}}) + '\\n')
with open(args['report'], 'w') as report:
    report.write({rdb!r})
"""


class _Server(ThreadingHTTPServer):
    hits: list[str]


class _Handler(BaseHTTPRequestHandler):
    server: _Server

    def do_GET(self) -> None:
        self.server.hits.append(self.path)
        if self.path == LINK:
            self.send_response(302)
            self.send_header("Location", ASSET)
            self.end_headers()
            return
        if self.path != ASSET:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(RELEASE)))
        self.end_headers()
        self.wfile.write(RELEASE)

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def server(monkeypatch):
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.setenv(name, "127.0.0.1")
    httpd = _Server(("127.0.0.1", 0), _Handler)
    httpd.hits = []
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield httpd
    httpd.shutdown()
    httpd.server_close()


def _url(server: _Server, path: str = LINK) -> str:
    return f"http://127.0.0.1:{server.server_address[1]}{path}"


class _ShellRunner(FakeS3BatchRunner):
    """Runs the uploaded job's ``cmd`` in ``bash`` at launch and answers
    status/collect from what it left in ``$EDA_OUTPUT_DIR``."""

    def __init__(self, keep_dir: Path, work: Path) -> None:
        super().__init__(keep_dir)
        self.work = work
        self.klayout_log = work / "klayout.log"
        self.executed = 0

    def __call__(self, argv: list[str], timeout_s: float) -> object:
        if "launch" in argv and "--apply" in argv:
            self._execute()
        return super().__call__(argv, timeout_s)

    def klayout_runs(self) -> list[dict]:
        if not self.klayout_log.exists():
            return []
        return [json.loads(line) for line in self.klayout_log.read_text().splitlines()]

    def _execute(self) -> None:
        self.executed += 1
        run = self.work / f"job-{self.executed}"
        bindir, inputs, outputs, scratch = (
            run / name for name in ("bin", "inputs", "outputs", "scratch")
        )
        for path in (bindir, inputs, outputs, scratch):
            path.mkdir(parents=True)
        klt = bindir / "klt"
        klt.write_text(f'#!/bin/sh\nexec {sys.executable} -m klayout_tools.cli "$@"\n')
        klayout = bindir / "klayout"
        klayout.write_text(
            _STUB_KLAYOUT.format(
                python=sys.executable, log=str(self.klayout_log), rdb=_EDGE_PAIR_RDB
            )
        )
        for exe in (klt, klayout):
            exe.chmod(0o755)
        shutil.copyfile(
            self.uploads[db.BATCH_TREE_FILENAME], inputs / db.BATCH_TREE_FILENAME
        )
        env = {
            **os.environ,
            "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}",
            "EDA_INPUT_DIR": str(inputs),
            "EDA_OUTPUT_DIR": str(outputs),
            "TMPDIR": str(scratch),
            "KLT_KLAYOUT_BINARY": str(klayout),
        }
        done = subprocess.run(
            ["bash", "-c", self.job_json["cmd"]],
            env=env,
            cwd=run,
            capture_output=True,
            timeout=120,
        )
        self.statuses = [
            json.dumps(
                {
                    "job_id": "klt-drc-fake",
                    "state": "done" if done.returncode == 0 else "failed",
                    "exit_code": str(done.returncode),
                    "instance_id": "i-0fake",
                    "region": "us-east-1",
                }
            )
        ]
        self.outputs = {path.name: path.read_bytes() for path in outputs.iterdir()}


@pytest.fixture
def fleet(tmp_path, monkeypatch) -> _ShellRunner:
    script = tmp_path / "batch-fleet-provision.sh"
    script.write_text("#!/usr/bin/env bash\nexit 0\n")
    script.chmod(0o755)
    monkeypatch.setenv(sim_batch.PROVISION_SCRIPT_ENV, str(script))
    monkeypatch.setenv(sim_batch.BUCKET_ENV, FAKE_BUCKET)
    monkeypatch.setenv(sim_batch.REGION_ENV, "us-east-1")
    for name in (db.BACKEND_ENV, sim_batch.PROFILE_ENV, sim_batch.MAX_JOB_SECONDS_ENV):
        monkeypatch.delenv(name, raising=False)
    keep = tmp_path / "uploads"
    keep.mkdir()
    runner = _ShellRunner(keep, tmp_path / "runner")
    monkeypatch.setattr(sim_batch, "_run_subprocess", runner)
    return runner


@pytest.fixture
def repo(tmp_path, monkeypatch) -> Path:
    """A checkout tracking only the deck: the layout exists nowhere in it."""
    root = tmp_path / "repo"
    write_deck(root / "decks" / "rules.drc")
    _git(root, "init", "-q")
    _git(root, "add", "decks/rules.drc")
    monkeypatch.chdir(root)
    return root


def _argv(layout: str, *extra: str, pin: str | None = PIN) -> list[str]:
    return [
        *("drc", layout, "--backend", "batch", "--engine", "klayout"),
        *("--pdk", "sky130A", "--deck-file", "decks/rules.drc"),
        *(() if pin is None else ("--expect-input-hash", pin)),
        *extra,
        *("--format", "json"),
    ]


def _document(url: str, **fields: object) -> str:
    return json.dumps(
        {
            "schema": REQUEST_SCHEMA,
            "file": url,
            "engine": "klayout",
            "pdk": "sky130A",
            "deck_file": "decks/rules.drc",
            "expect_input_hash": PIN,
            **fields,
        }
    )


# --------------------------------------------------------------------------- #
# Matching pin
# --------------------------------------------------------------------------- #


def test_over_cap_release_is_verified_then_given_to_the_deck(
    repo, fleet, server, capsys, monkeypatch
) -> None:
    """The acceptance case: the artifact is above the tree cap, which a
    tracked copy of it trips; by URL it reaches the deck and is not uploaded."""
    monkeypatch.setattr(_batch_tree, "MAX_BATCH_TREE_BYTES", len(RELEASE) - 1)
    tracked = repo / "top.gds.gz"
    tracked.write_bytes(RELEASE)
    _git(repo, "add", "top.gds.gz")
    rc, error = _run(capsys, _argv("top.gds.gz", pin=None))
    assert (rc, error["error"]["code"]) == (1, "batch_input_too_large")
    assert fleet.calls == []
    _git(repo, "rm", "-q", "-f", "top.gds.gz")

    rc, report = _run(capsys, _argv(_url(server)))

    assert rc == 3, report  # the stub deck's violation is an ordinary verdict
    assert report["violation_count"] == 1
    assert server.hits == [LINK, ASSET]  # the redirect was followed
    (deck_run,) = fleet.klayout_runs()
    assert deck_run["digest"] == PIN  # the exact gzip bytes, verified
    assert deck_run["input"].endswith(f"/{release_input.STAGE_DIR}/top.gds.gz")
    assert report["provenance"]["input"]["content_hash"] == PIN
    remote = report["environment"]["remote"]
    assert remote["release_input"] == {"url": _url(server), "content_hash": PIN}
    assert remote["batch_root"] == str(repo)
    assert remote["input_files"] == 1 and remote["input_bytes"] < len(RELEASE)
    with tarfile.open(fleet.uploads[db.BATCH_TREE_FILENAME]) as archive:
        assert sorted(archive.getnames()) == ["decks/rules.drc", "request.json"]
        request = json.load(archive.extractfile("request.json"))
    assert request["file"] == f"{release_input.STAGE_DIR}/top.gds.gz"
    assert "expect_input_hash" not in request  # any runner klt reads it


def test_request_document_keeps_deck_options_and_deck_pin(
    repo, fleet, server, capsys
) -> None:
    """The document form, with a ``--deck-var`` and the runner-side deck pin
    (which asks the runner's klt about a layout not yet fetched)."""
    deck = hashlib.sha256((repo / "decks" / "rules.drc").read_bytes()).hexdigest()
    body = _document(
        _url(server, ASSET),
        deck_vars={"feol": "true"},
        expect_deck_hash=f"sha256:{deck}",
    )
    rc, report = _run(capsys, ["drc", body, "--backend", "batch", "--format", "json"])
    assert rc == 3, report
    (deck_run,) = fleet.klayout_runs()
    assert (deck_run["feol"], deck_run["digest"]) == ("true", PIN)
    assert report["provenance"]["deck"]["content_hash"] == f"sha256:{deck}"


def test_wrong_deck_pin_stops_before_the_fetch(repo, fleet, server, capsys) -> None:
    rc, error = _run(
        capsys, _argv(_url(server), "--expect-deck-hash", "sha256:" + "1" * 64)
    )
    assert rc == 1
    assert "deck-hash assertion failed" in error["error"]["message"]
    assert server.hits == [] and fleet.klayout_runs() == []


def test_portable_paths_keeps_the_url(repo, fleet, server, capsys, tmp_path) -> None:
    out = tmp_path / "drc.json"
    rc, report = _run(capsys, _argv(_url(server), "--portable-paths", "-o", str(out)))
    assert rc == 3, report
    remote = report["environment"]["remote"]
    assert remote["release_input"]["url"] == _url(server)
    assert remote["batch_root"] == {"path": ".", "scope": "repo"}
    assert report["deck"] == "decks/rules.drc"
    code, linted = lint(capsys, str(out))
    assert code == 0, linted


# --------------------------------------------------------------------------- #
# Runner-side failures: the error reaches the caller and no deck runs
# --------------------------------------------------------------------------- #


def test_digest_mismatch_is_an_error_and_drc_never_runs(
    repo, fleet, server, capsys
) -> None:
    rc, error = _run(capsys, _argv(_url(server), pin=WRONG_PIN))
    assert rc == 1
    body = error["error"]
    assert body["code"] == "batch_input_digest_mismatch"
    assert body["job_id"].startswith("klt-drc-")
    for part in (WRONG_PIN, PIN, _url(server), "DRC was not run", "no local fallback"):
        assert part in body["message"]
    assert fleet.executed == 1 and fleet.klayout_runs() == []


def test_fetch_failure_is_an_error_and_drc_never_runs(
    repo, fleet, server, capsys
) -> None:
    rc, error = _run(capsys, _argv(_url(server, "/missing.gds")))
    assert rc == 1
    body = error["error"]
    assert body["code"] == "batch_input_fetch_failed"
    assert "curl exit 22" in body["message"] and "HTTP status 404" in body["message"]
    assert fleet.klayout_runs() == []


def test_url_is_shell_data(repo, fleet, server, capsys, tmp_path) -> None:
    url = _url(server, "/$(touch${IFS}pwned)';`touch${IFS}pwned2`.gds")
    rc, error = _run(capsys, _argv(url))
    assert error["error"]["code"] == "batch_input_fetch_failed", error
    assert url in error["error"]["message"]
    assert not list(tmp_path.rglob("pwned*"))


def test_report_digest_other_than_the_pin_is_refused() -> None:
    reference = release_input.ReleaseInput("https://example.test/a.gds", PIN)
    report = {"provenance": {"input": {"content_hash": WRONG_PIN}}}
    with pytest.raises(db.DrcBatchError) as caught:
        release_input.record(reference, report, {}, "klt-drc-x")
    assert caught.value.code == "batch_input_digest_mismatch"


# --------------------------------------------------------------------------- #
# Refused before anything is uploaded
# --------------------------------------------------------------------------- #

URL = "https://example.test/releases/v1/top.gds.gz"


@pytest.mark.parametrize(
    ("argv", "needle"),
    [
        (_argv(URL, pin=None), "requires --expect-input-hash"),
        (_argv(URL, "--engine", "curated"), "requires --engine klayout"),
        (_argv(URL, "--engine", "both"), "requires --engine klayout"),
        (_argv(URL + "?token=s3cret"), "no user info, query or fragment"),
        (_argv("https://me:pw@example.test/a.gds"), "no user info"),
        (_argv("https:///a.gds"), "no user info"),
        (_argv("https://[abc/a.gds"), "no user info"),
        (_argv("https://example.test/a b.gds"), "percent-encoded"),
        (_argv("decks/rules.drc"), "applies only to a layout given as"),
        (_argv(URL, "--backend", "local"), "requires --backend batch"),
        (_argv(URL, "--backend", "local", pin=None), "require --backend batch"),
    ],
)
def test_refused_before_any_s3_write(repo, fleet, capsys, argv, needle) -> None:
    rc, error = _run(capsys, argv)
    assert rc == 1
    assert needle in error["error"]["message"]
    assert fleet.calls == []


@pytest.mark.parametrize("pin", ["0" * 64, "sha256:" + "A" * 64, "sha1:abc"])
def test_malformed_pin_is_refused(repo, fleet, capsys, pin) -> None:
    with pytest.raises(SystemExit) as usage:
        main(_argv(URL, pin=pin))
    assert usage.value.code == 2
    assert "sha256:<64 hex>" in capsys.readouterr().err
    body = _document(URL, expect_input_hash=pin)
    rc, error = _run(capsys, ["drc", body, "--backend", "batch", "--format", "json"])
    assert rc == 1 and "expect_input_hash" in error["error"]["message"]
    assert fleet.calls == []


@pytest.mark.parametrize(
    "fields",
    [{"expect_input_hash": None}, {"file": "decks/rules.drc"}],
    ids=["url-without-backend", "pin-without-backend"],
)
def test_local_request_document_refused(repo, fleet, capsys, fields) -> None:
    rc, error = _run(capsys, ["drc", _document(URL, **fields), "--format", "json"])
    assert rc == 1
    assert "require --backend batch" in error["error"]["message"]
    assert fleet.calls == []


def test_tree_cap_still_applies_to_a_referenced_run(
    repo, fleet, capsys, monkeypatch
) -> None:
    monkeypatch.setattr(_batch_tree, "MAX_BATCH_TREE_BYTES", 4)
    rc, error = _run(capsys, _argv(URL))
    assert (rc, error["error"]["code"]) == (1, "batch_input_too_large")
    assert fleet.calls == []


@pytest.mark.parametrize(
    ("path", "staged"),
    [
        ("/d/top.gds.gz", "top.gds.gz"),
        ("/d/a%20b.oas", "a_20b.oas"),
        ("/d/..", "layout"),
        ("/d/", "layout"),
        ("", "layout"),
    ],
)
def test_staged_name_is_safe_and_keeps_the_suffix(path, staged) -> None:
    reference = release_input.ReleaseInput(f"https://example.test{path}", PIN)
    assert reference.staged_path == f"{release_input.STAGE_DIR}/{staged}"
