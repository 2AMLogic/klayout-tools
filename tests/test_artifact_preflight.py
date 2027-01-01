"""``klt artifact preflight``: whether the broker will take a put, asked before
the run that produces the files (issue #12545).

``put`` met a broker refusal only once it had a file to hash: an hour of
simulation, then ``403 repo_unknown`` on the first of 500 objects, for a repo
inferred from a local ``origin`` path nobody had looked at. ``preflight``
resolves the repo as ``put`` does and sends the broker ``put``'s own request
for a fixed probe digest, with no file, no upload and no manifest.

The broker is the loopback fake of ``test_artifact_store``, which also plays
the store behind its presigned URLs, so "no store transfer" is read off the
requests it recorded. Every URL it mints carries ``SECRET``: ``_run`` fails on
it in stdout or stderr and the ``no_url_leak`` fixture in any log record.
"""

from __future__ import annotations

import base64
import json
import shutil
import socket
import subprocess
from pathlib import Path
from typing import Any

import pytest

from klayout_tools import artifact_objects as store
from klayout_tools import artifact_preflight as preflight
from klayout_tools.cli import main
from test_artifact_store import (
    REPO,
    SECRET,
    _key,
    _put,
    _rate_limited_handler,
    _run,
    _sha,
)

# Fixtures pytest must find in *this* module's namespace (see test_artifact_put_retry).
from test_artifact_store import broker as broker
from test_artifact_store import no_url_leak as no_url_leak
from test_artifact_store import report as report
from test_artifact_store import sleeps as sleeps

#: The checksum header value the fake binds the probe's upload to.
PROBE_CHECKSUM = base64.b64encode(bytes.fromhex(preflight.PROBE_SHA256)).decode()

needs_git = pytest.mark.skipif(shutil.which("git") is None, reason="requires git")


def _probe_request(repo: str) -> tuple[str, str, dict[str, Any]]:
    """The one request a preflight for ``repo`` makes, as the fake records
    it: put's, for the probe's digest and size."""
    body = {
        "kind": "evidence",
        "repo": repo,
        "sha256": preflight.PROBE_SHA256,
        "size": preflight.PROBE_SIZE,
    }
    return ("POST", "put", body)


def _preflight(capsys, *extra: str) -> tuple[int, dict[str, Any], str]:
    """Run it in JSON: the exit code, the document (stdout on success, stderr
    on failure; the other stream is empty) and the stream it came from."""
    code, out, err = _run(["artifact", "preflight", "--format", "json", *extra], capsys)
    if code == 0:
        assert err == ""
        return code, json.loads(out), "stdout"
    assert out == ""
    return code, json.loads(err)["error"], "stderr"


@pytest.fixture
def checkout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The reporter's clone, as the current directory: a git checkout whose
    ``origin`` is a local path, which resolves to ``acme/local``."""
    clone = tmp_path / "clone"
    clone.mkdir()
    for argv in (["init", "-q"], ["remote", "add", "origin", "/tmp/acme/local.git"]):
        subprocess.run(["git", *argv], cwd=clone, check=True, capture_output=True)
    monkeypatch.chdir(clone)
    return clone


def _closed_port_url() -> str:
    """A loopback URL nothing listens on."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return f"http://127.0.0.1:{sock.getsockname()[1]}"


def test_the_probe_is_a_real_documents_digest_and_size():
    assert preflight.PROBE_SHA256 == _sha(preflight.PROBE)
    assert preflight.PROBE_SIZE == len(preflight.PROBE) >= 1


# --- acceptance: what is asked, and what is not done -------------------------


def test_accepted_reports_the_repo_and_sends_puts_request_only(
    broker, tmp_path, monkeypatch, capsys
):
    """The fake offers a signed upload URL and a checksum header. The check
    asks once, opens no connection to the store, stores nothing, writes
    nothing, and prints neither the URL nor the header."""
    monkeypatch.chdir(tmp_path)

    code, out, err = _run(
        ["artifact", "preflight", "--repo", REPO, "--format", "json"], capsys
    )

    assert code == 0
    assert err == ""
    assert json.loads(out) == {
        "schema_version": 1,
        "status": "accepted",
        "repo": REPO,
        "repo_source": "flag",
        "kind": "evidence",
    }
    assert broker.requests == [_probe_request(REPO)]  # no PUT, no GET, no stat
    assert broker.put_headers == []
    assert broker.objects == {}
    assert list(tmp_path.iterdir()) == []  # no manifest, no object, no temp file
    assert SECRET not in out and PROBE_CHECKSUM not in out and "amz" not in out.lower()


def test_accepted_in_text_names_the_repo_and_where_it_came_from(broker, capsys):
    code, out, err = _run(["artifact", "preflight", "--repo", REPO], capsys)

    assert code == 0
    assert err == ""
    assert out == (
        f"accepted: the broker takes evidence puts for {REPO} (repo from --repo)\n"
    )
    assert broker.requests == [_probe_request(REPO)]


def test_a_probe_the_store_already_holds_is_accepted_without_a_transfer(broker, capsys):
    """``exists: true`` is the broker taking the put, as it is for ``put``."""
    broker.objects[_key(REPO, preflight.PROBE_SHA256)] = preflight.PROBE

    code, payload, _ = _preflight(capsys, "--repo", REPO)

    assert code == 0
    assert payload["status"] == "accepted"
    assert broker.requests == [_probe_request(REPO)]


# --- which repo, which broker ------------------------------------------------


@needs_git
@pytest.mark.parametrize(
    ("flag", "env", "repo", "source", "where"),
    [
        ("acme/flagged", "acme/fromenv", "acme/flagged", "flag", "--repo"),
        (None, "acme/fromenv", "acme/fromenv", "env", "$KLT_ARTIFACT_REPO"),
        (None, None, "acme/local", "origin", "the git origin remote"),
    ],
    ids=["flag-over-env-and-origin", "env-over-origin", "origin"],
)
def test_the_repo_is_resolved_as_put_resolves_it(
    broker, checkout, monkeypatch, capsys, flag, env, repo, source, where
):
    """``--repo``, then ``$KLT_ARTIFACT_REPO``, then the git ``origin``: the
    repo the broker is asked about is the one the report names."""
    if env is not None:
        monkeypatch.setenv(store.ENV_REPO, env)
    extra = ["--repo", flag] if flag is not None else []

    code, payload, _ = _preflight(capsys, *extra)

    assert code == 0
    assert (payload["repo"], payload["repo_source"]) == (repo, source)
    assert broker.requests == [_probe_request(repo)]
    assert store.resolve_repo(flag) == repo  # what a put from here would use

    code, out, _ = _run(["artifact", "preflight", *extra], capsys)
    assert code == 0
    assert out.endswith(f"puts for {repo} (repo from {where})\n")
    assert sorted(p.name for p in checkout.iterdir()) == [".git"]


@needs_git
@pytest.mark.parametrize("output_format", ["text", "json"])
def test_a_refusal_of_the_inferred_repo_says_which_repo_and_why(
    broker, checkout, capsys, output_format
):
    """The report: an ``origin`` that is a local path resolved to a repo the
    fleet does not know. Refused before the run, naming the repo it inferred."""
    broker.refuse["put"] = (
        403,
        "repo_unknown",
        "this repo is not in the fleet manifest",
    )
    message = (
        "acme/local (repo from the git origin remote): artifact broker refused "
        "put (HTTP 403): repo_unknown: this repo is not in the fleet manifest"
    )

    code, out, err = _run(["artifact", "preflight", "--format", output_format], capsys)

    assert code == 1
    assert out == ""
    if output_format == "text":
        assert err == f"klt artifact preflight: {message}\n"
    else:
        assert json.loads(err) == {
            "schema_version": 1,
            "error": {
                "command": "artifact preflight",
                "message": message,
                "code": "broker_refused",
                "broker_status": 403,
                "broker_error": "repo_unknown",
                "broker_message": "this repo is not in the fleet manifest",
                "repo": "acme/local",
                "repo_source": "origin",
            },
        }
    assert broker.requests == [_probe_request("acme/local")]
    assert sorted(p.name for p in checkout.iterdir()) == [".git"]


def test_the_broker_flag_wins_over_the_environment(broker, monkeypatch, capsys):
    monkeypatch.setenv(store.ENV_BROKER, _closed_port_url())

    code, payload, _ = _preflight(capsys, "--repo", REPO, "--broker", broker.base)

    assert code == 0
    assert payload["repo"] == REPO
    assert broker.requests == [_probe_request(REPO)]


# --- refusals ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "error", "message"),
    [
        (403, "repo_unknown", "this repo is not in the fleet manifest"),
        (403, "not_granted", "the caller holds no put grant for this repo"),
        (403, "repo_firewalled", "this repo may not store evidence"),
        (503, "fleet_unavailable", "the fleet manifest cannot be read"),
    ],
    ids=lambda value: value if isinstance(value, str) and " " not in value else None,
)
def test_a_refusal_exits_1_with_the_brokers_code_and_message(
    broker, capsys, status, error, message
):
    broker.refuse["put"] = (status, error, message)

    code, out, err = _run(["artifact", "preflight", "--repo", REPO], capsys)

    assert code == 1
    assert out == ""
    assert err == (
        f"klt artifact preflight: {REPO} (repo from --repo): artifact broker "
        f"refused put (HTTP {status}): {error}: {message}\n"
    )

    code, details, stream = _preflight(capsys, "--repo", REPO)

    assert (code, stream) == (1, "stderr")
    assert details["code"] == "broker_refused"
    assert details["broker_status"] == status
    assert details["broker_error"] == error
    assert details["broker_message"] == message
    assert (details["repo"], details["repo_source"]) == (REPO, "flag")
    assert broker.requests == [_probe_request(REPO)] * 2
    assert broker.objects == {}


def test_a_broker_that_serves_reads_but_denies_puts_fails_the_check(
    broker, report, tmp_path, capsys
):
    """Read access proves nothing about put access: ``stat`` and ``get`` of a
    stored object still succeed, and the check, which asks ``put``, fails."""
    manifest = tmp_path / "m.json"
    assert _put(report, manifest, capsys)[0] == 0  # stored while puts were allowed
    broker.refuse["put"] = (403, "not_granted", "the caller holds no put grant")
    del broker.requests[:]

    code, out, _ = _run(
        ["artifact", "verify", str(manifest), "--format", "json"], capsys
    )
    assert code == 0
    assert json.loads(out)["status"] == "ok"
    assert {op for method, op, _ in broker.requests if method == "POST"} == {
        "stat",
        "get",
    }

    code, details, _ = _preflight(capsys, "--repo", REPO)

    assert code == 1
    assert details["code"] == "broker_refused"
    assert details["broker_error"] == "not_granted"
    assert broker.requests[-1] == _probe_request(REPO)


@pytest.mark.parametrize(
    ("throttled", "code", "error_code"),
    [(2, 0, None), (store.RATE_LIMIT_ATTEMPTS + 2, 1, "broker_rate_limited")],
    ids=["then-accepted", "exhausted"],
)
def test_a_throttled_broker_is_retried_like_a_put_and_never_assumed_to_accept(
    broker, monkeypatch, capsys, sleeps, throttled, code, error_code
):
    _rate_limited_handler(monkeypatch, [429] * throttled)

    got, payload, _ = _preflight(capsys, "--repo", REPO)

    assert got == code
    assert payload.get("code") == error_code
    assert payload["repo"] == REPO
    asked = min(throttled + 1, store.RATE_LIMIT_ATTEMPTS)
    assert broker.requests == [_probe_request(REPO)] * asked


# --- put is unchanged --------------------------------------------------------


def test_put_still_requires_a_file_and_preflight_takes_none(broker, report, capsys):
    for argv in (
        ["artifact", "put"],
        ["artifact", "put", "--repo", REPO],
        ["artifact", "preflight", str(report)],
        ["artifact", "preflight", "--manifest", "m.json"],
    ):
        with pytest.raises(SystemExit) as excinfo:
            main(argv)
        assert excinfo.value.code == 2, argv
    capsys.readouterr()
    assert broker.requests == []


def test_a_put_after_a_preflight_uploads_and_a_second_put_finds_it_present(
    broker, report, tmp_path, capsys
):
    """The check leaves nothing behind for ``put`` to trip over: the first put
    of a new object still uploads it, the second still finds it present, and
    the probe is never among the stored objects."""
    manifest = tmp_path / "m.json"
    assert _preflight(capsys, "--repo", REPO)[0] == 0
    assert broker.objects == {}
    assert not manifest.exists()

    code, payload = _put(report, manifest, capsys)
    assert code == 0
    assert payload["objects"][0]["uploaded"] is True

    code, payload = _put(report, manifest, capsys)
    assert code == 0
    assert payload["objects"][0]["uploaded"] is False

    assert list(broker.objects) == [_key(REPO, _sha(report.read_bytes()))]
    assert [method for method, _, _ in broker.requests] == [
        "POST",
        "POST",
        "PUT",
        "POST",
    ]
