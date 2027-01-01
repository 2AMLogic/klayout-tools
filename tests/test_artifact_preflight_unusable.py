"""``klt artifact preflight``: nothing but an accepting answer is success
(issue #12545).

The check exists to be believed before a long run, so it must not say
``accepted`` when it could not ask, or when it was answered with something no
upload could use. These are the ways that happens: no broker or an invalid
one, no repo or an unstorable one, a broker that cannot be reached, and a 200
whose body a real ``put`` would stop on before it sent a byte. Each exits 1.

The acceptance, repo-selection and refusal cases, and the helpers, are in
``test_artifact_preflight``; the broker is the loopback fake of
``test_artifact_store``.
"""

from __future__ import annotations

import base64
import json
import subprocess
from collections.abc import Callable
from typing import Any

import pytest

from klayout_tools import artifact_objects as store
from test_artifact_preflight import (
    _closed_port_url,
    _preflight,
    _probe_request,
    needs_git,
)
from test_artifact_store import REPO, SECRET, _key, _run

# Fixtures pytest must find in *this* module's namespace (see test_artifact_put_retry).
from test_artifact_store import broker as broker
from test_artifact_store import no_url_leak as no_url_leak
from test_artifact_store import report as report


def test_no_broker_configured_is_refused(broker, monkeypatch, capsys):
    monkeypatch.delenv(store.ENV_BROKER)

    code, details, _ = _preflight(capsys, "--repo", REPO)

    assert code == 1
    assert details["code"] == "broker_unconfigured"
    assert broker.requests == []


@pytest.mark.parametrize(
    "url",
    [
        "ftp://broker.example",
        "http://user:hunter2@127.0.0.1:9",
        "http://127.0.0.1:9/?token=hunter2",
        "http://127.0.0.1:notaport",
    ],
    ids=["scheme", "credentials", "query", "port"],
)
def test_an_invalid_broker_url_is_refused_without_being_printed(broker, capsys, url):
    code, out, err = _run(
        ["artifact", "preflight", "--repo", REPO, "--broker", url, "--format", "json"],
        capsys,
    )

    assert code == 1
    assert out == ""
    assert json.loads(err)["error"]["code"] == "bad_url"
    assert "hunter2" not in err and "notaport" not in err
    assert broker.requests == []


def test_an_unreachable_broker_is_refused_and_names_the_repo(broker, capsys):
    code, details, _ = _preflight(
        capsys, "--repo", REPO, "--broker", _closed_port_url()
    )

    assert code == 1
    assert details["code"] == "broker_unreachable"
    assert (details["repo"], details["repo_source"]) == (REPO, "flag")
    assert details["message"].startswith(f"{REPO} (repo from --repo): cannot reach")
    assert broker.requests == []


@pytest.mark.parametrize("how", ["flag", "env"])
def test_a_repo_that_cannot_be_stored_under_is_refused_before_the_broker(
    broker, monkeypatch, capsys, how
):
    extra = ["--repo", "not-an-owner-name"] if how == "flag" else []
    if how == "env":
        monkeypatch.setenv(store.ENV_REPO, "owner/has__dunder")

    code, details, _ = _preflight(capsys, *extra)

    assert code == 1
    assert details["code"] == "bad_repo"
    assert broker.requests == []


@needs_git
def test_no_repo_to_resolve_is_refused_before_the_broker(
    broker, tmp_path, monkeypatch, capsys
):
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True, capture_output=True)
    monkeypatch.chdir(tmp_path)  # a checkout with no origin remote

    code, details, _ = _preflight(capsys)

    assert code == 1
    assert details["code"] == "repo_unconfigured"
    assert "--repo" in details["message"] and store.ENV_REPO in details["message"]
    assert broker.requests == []


# --- an answer no upload could use is not success ----------------------------

Tweak = Callable[[dict[str, Any]], Any]


def _set(**fields: Any) -> Tweak:
    return lambda payload: {**payload, **fields}


def _drop(name: str) -> Tweak:
    return lambda payload: {k: v for k, v in payload.items() if k != name}


def _respaced_key(payload: dict[str, Any]) -> dict[str, Any]:
    digest = payload["key"].rsplit("/", 1)[-1]
    return {**payload, "key": f"evidence/a b/{digest}"}


UNUSABLE_ANSWERS: list[tuple[str, Tweak, str]] = [
    ("not-an-object", lambda payload: [payload], "broker_bad_response"),
    ("no-key", _drop("key"), "broker_bad_response"),
    ("another-digests-key", _set(key=_key(REPO, "0" * 64)), "key_mismatch"),
    ("key-no-uri-can-carry", _respaced_key, "broker_bad_response"),
    ("no-url", _drop("url"), "broker_bad_response"),
    ("presigned-get", _set(method="GET"), "broker_bad_response"),
    ("malformed-url", _set(url=f"http://127.0.0.1:notaport/s3/x?{SECRET}"), "bad_url"),
    (
        "headers-not-a-mapping",
        _set(headers=["x-amz-checksum-sha256"]),
        "broker_bad_response",
    ),
    (
        "invalid-header-name",
        _set(headers={"Bad:Name": SECRET}),
        "broker_bad_response",
    ),
    (
        "newline-in-header",
        _set(headers={"X-Probe": f"{SECRET}\nnext"}),
        "broker_bad_response",
    ),
    (
        "unencodable-header",
        _set(headers={"X-Probe": f"{SECRET}\u2603"}),
        "broker_bad_response",
    ),
    (
        "another-documents-checksum",
        _set(headers={"x-amz-checksum-sha256": base64.b64encode(b"\0" * 32).decode()}),
        "key_mismatch",
    ),
]


def _answer_put_with(broker, monkeypatch, tweak: Tweak) -> None:
    original = broker.answer

    def answer(op: str, body: dict[str, Any]) -> tuple[int, Any]:
        status, payload = original(op, body)
        return status, tweak(payload) if op == "put" else payload

    monkeypatch.setattr(broker, "answer", answer)


@pytest.mark.parametrize(
    ("tweak", "error_code"),
    [case[1:] for case in UNUSABLE_ANSWERS],
    ids=[case[0] for case in UNUSABLE_ANSWERS],
)
def test_an_answer_no_upload_could_use_fails_the_check_as_it_fails_a_put(
    broker, report, monkeypatch, capsys, tweak, error_code
):
    """A 200 is not acceptance on its own. Each answer here stops a real
    ``put`` before it sends a byte; the check refuses it with the same code,
    so it never reports a repo ready that the upload could not use."""
    _answer_put_with(broker, monkeypatch, tweak)

    code, details, _ = _preflight(capsys, "--repo", REPO)

    assert code == 1
    assert details["code"] == error_code
    assert (details["repo"], details["repo_source"]) == (REPO, "flag")
    assert details["message"].startswith(f"{REPO} (repo from --repo): ")
    assert broker.requests == [_probe_request(REPO)]

    code, _, err = _run(
        ["artifact", "put", str(report), "--repo", REPO, "--format", "json"], capsys
    )

    assert code == 1
    assert json.loads(err)["error"]["code"] == error_code
    assert [method for method, _, _ in broker.requests] == ["POST", "POST"]
    assert broker.objects == {}
