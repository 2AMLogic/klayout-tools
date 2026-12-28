"""Broker POSTs carry the caller-reported run headers (2am#9177); presigned
transfers carry none.

``BrokerClient`` builds ``X-Loom-Artifact-Kind``, ``X-Loom-Sweep-Id`` and
``X-Loom-Run-Repo`` once per client, from ``LOOM_SWEEP_ID`` and ``LOOM_REPO``
alone. An unset or malformed value leaves its header off and never fails the
request. The loopback broker's handler is wrapped to record each request's
headers before delegating, so every assertion below is about the wire. Both
Loom variables are cleared first: a sweep host always carries its own.
"""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import Callable
from typing import Any

import pytest

from klayout_tools import artifact_verify as av
from test_artifact_store import (
    REPO,
    FakeBroker,
    Handler,
    _key,
    _rate_limited_handler,
    _run,
    _stored,
    broker,  # noqa: F401  (pytest fixture)
    report,  # noqa: F401  (pytest fixture)
    sleeps,  # noqa: F401  (pytest fixture)
)

SWEEP = "sweep-issue-8778-1796547061"
RUN_REPO = "runner/tools"
SHA = "a" * 64

_CASES = [
    ("both", SWEEP, RUN_REPO, "both"),
    ("id-without-repo", SWEEP, None, "id"),
    ("repo-without-id", None, RUN_REPO, "kind"),
    ("id-empty", "", RUN_REPO, "kind"),
    ("repo-empty", SWEEP, "", "id"),
    ("id-one-char", "a", RUN_REPO, "both"),
    ("id-128", "a" * 128, RUN_REPO, "both"),
    ("id-129", "a" * 129, RUN_REPO, "kind"),
    ("id-every-class", "7step.builder_1:x-y", RUN_REPO, "both"),
    ("id-leading-hyphen", "-step", RUN_REPO, "kind"),
    ("id-leading-underscore", "_step", RUN_REPO, "kind"),
    ("id-leading-dot", ".step", RUN_REPO, "kind"),
    ("id-leading-colon", ":step", RUN_REPO, "kind"),
    ("id-space", "sweep 1", RUN_REPO, "kind"),
    ("id-tab", "sweep\t1", RUN_REPO, "kind"),
    ("id-slash", "sweep/1", RUN_REPO, "kind"),
    ("id-non-ascii", "sweép", RUN_REPO, "kind"),
    ("id-trailing-newline", SWEEP + "\n", RUN_REPO, "kind"),
    ("id-leading-space", " " + SWEEP, RUN_REPO, "kind"),
    ("repo-dot-in-owner", SWEEP, "acme.widgets/tools", "both"),
    ("repo-every-class", SWEEP, "ACME/tools_v2-beta", "both"),
    ("repo-128-char-owner", SWEEP, "a" * 128 + "/widgets", "both"),
    ("repo-128-char-name", SWEEP, "acme/" + "b" * 128, "both"),
    ("repo-129-char-owner", SWEEP, "a" * 129 + "/widgets", "id"),
    ("repo-129-char-name", SWEEP, "acme/" + "b" * 129, "id"),
    ("repo-three-dots-is-a-name", SWEEP, ".../widgets", "both"),
    ("repo-dot", SWEEP, "./widgets", "id"),
    ("repo-dotdot", SWEEP, "../widgets", "id"),
    ("repo-dot-name", SWEEP, "acme/.", "id"),
    ("repo-dotdot-name", SWEEP, "acme/..", "id"),
    ("repo-three-parts", SWEEP, "acme/widgets/extra", "id"),
    ("repo-one-part", SWEEP, "acme", "id"),
    ("repo-empty-name", SWEEP, "acme/", "id"),
    ("repo-empty-owner", SWEEP, "/widgets", "id"),
    ("repo-space", SWEEP, "acme/two words", "id"),
    ("repo-colon", SWEEP, "acme/wi:gets", "id"),
    ("repo-trailing-newline", SWEEP, RUN_REPO + "\n", "id"),
    ("repo-url", SWEEP, "https://github.com/acme/widgets", "id"),
    ("both-malformed", "-step", "./widgets", "kind"),
]


@pytest.fixture(autouse=True)
def no_ambient_run(monkeypatch: pytest.MonkeyPatch) -> None:
    """A sweep host's own ``LOOM_SWEEP_ID`` must not leak into a case."""
    monkeypatch.delenv("LOOM_SWEEP_ID", raising=False)
    monkeypatch.delenv("LOOM_REPO", raising=False)


@pytest.fixture(autouse=True)
def no_url_leak(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    yield
    assert "fake0secret" not in caplog.text


def _recording(
    original: Callable[[Handler], None], seen: list[dict[str, str]]
) -> Callable[[Handler], None]:
    """A handler method that records the request's headers, then delegates."""

    def handle(self: Handler) -> None:
        seen.append({k.lower(): v for k, v in self.headers.items()})
        original(self)

    return handle


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[dict[str, str]]]:
    """The headers of every request the loopback broker received, by method."""
    seen: dict[str, list[dict[str, str]]] = {"POST": [], "PUT": [], "GET": []}
    for method, headers in seen.items():
        name = f"do_{method}"
        monkeypatch.setattr(Handler, name, _recording(getattr(Handler, name), headers))
    return seen


def _correlation(headers: dict[str, str]) -> dict[str, str]:
    """Only the ``x-loom-*`` headers of one request, as an exact set."""
    return {k: v for k, v in headers.items() if k.startswith("x-loom-")}


def _expected(sweep_id: str | None = None, repo: str | None = None) -> dict[str, str]:
    """The correlation headers the wire must carry, and no others."""
    expected = {"x-loom-artifact-kind": "evidence"}
    if sweep_id is not None:
        expected["x-loom-sweep-id"] = sweep_id
    if repo is not None:
        expected["x-loom-run-repo"] = repo
    return expected


def _stat(fake: FakeBroker) -> dict[str, Any]:
    """One broker call through a client built under the current environment."""
    return av.BrokerClient(fake.base).call(
        "stat", {"kind": "evidence", "repo": REPO, "sha256": SHA}
    )


@pytest.mark.parametrize(
    ("sweep_id", "repo", "expected"),
    [case[1:] for case in _CASES],
    ids=[case[0] for case in _CASES],
)
def test_a_post_carries_exactly_the_run_headers_the_environment_allows(
    request, wire, monkeypatch, sweep_id, repo, expected
):
    """Each ``_CASES`` row is (id, ``LOOM_SWEEP_ID``, ``LOOM_REPO``, headers sent):
    ``None`` leaves a variable unset and ``""`` sets it empty; ``"both"``, ``"id"``
    and ``"kind"`` name the run headers the POST carries on top of the kind. A
    malformed sweep ID takes the run repo with it and a malformed repo costs only
    itself; either way the request succeeds with its JSON headers intact."""
    for name, value in (("LOOM_SWEEP_ID", sweep_id), ("LOOM_REPO", repo)):
        if value is not None:
            monkeypatch.setenv(name, value)

    fake = request.getfixturevalue("broker")

    assert _stat(fake) == {"key": _key(REPO, SHA), "exists": False, "size": 0}

    (post,) = wire["POST"]
    sent_id = sweep_id if expected in ("id", "both") else None
    sent_repo = repo if expected == "both" else None
    assert _correlation(post) == _expected(sent_id, sent_repo)
    assert post["content-type"] == "application/json"
    assert post["accept"] == "application/json"


def test_a_standalone_call_reports_the_kind_alone(request, wire, monkeypatch):
    """No ``LOOM_SWEEP_ID`` names no run: neither ``LOOM_TERMINAL_ID`` nor a
    populated ``LOOM_REPO`` is a fallback (issue #8778)."""
    monkeypatch.setenv("LOOM_TERMINAL_ID", "daemon-example")
    monkeypatch.setenv("LOOM_REPO", RUN_REPO)
    fake = request.getfixturevalue("broker")

    assert _stat(fake)["exists"] is False

    (post,) = wire["POST"]
    assert _correlation(post) == _expected()


def test_the_run_repo_and_the_object_repo_are_reported_separately(
    request, wire, monkeypatch, tmp_path, capsys
):
    """A run in ``RUN_REPO`` stores, verifies and deletes an object of ``REPO``:
    the run repo rides every broker POST, the object repo stays in each JSON
    body, and the presigned PUT and GET keep their signing and checksum headers
    and carry no correlation header."""
    monkeypatch.setenv("LOOM_SWEEP_ID", SWEEP)
    monkeypatch.setenv("LOOM_REPO", RUN_REPO)
    fake = request.getfixturevalue("broker")
    report_path = request.getfixturevalue("report")
    manifest, sha = _stored(fake, report_path, tmp_path, capsys)
    code, out, _ = _run(
        ["artifact", "verify", str(manifest), "--format", "json"], capsys
    )
    assert code == 0 and json.loads(out)["status"] == "ok"
    code, out, _ = _run(
        ["artifact", "delete", sha, "--repo", REPO, "--yes", "--format", "json"], capsys
    )
    assert code == 0 and json.loads(out)["status"] == "deleted"

    posts = [r for r in fake.requests if r[0] == "POST"]
    assert [op for _, op, _ in posts] == ["put", "stat", "get", "stat", "delete"]
    assert {body["repo"] for _, _, body in posts} == {REPO}
    assert {body["kind"] for _, _, body in posts} == {"evidence"}
    assert [_correlation(h) for h in wire["POST"]] == [_expected(SWEEP, RUN_REPO)] * 5

    (upload,), (fetch,) = wire["PUT"], wire["GET"]
    assert (
        upload["x-amz-checksum-sha256"] == base64.b64encode(bytes.fromhex(sha)).decode()
    )
    assert upload["content-length"] == str(report_path.stat().st_size)
    assert _correlation(upload) == {} and _correlation(fetch) == {}


def test_a_retry_repeats_the_run_headers(request, wire, monkeypatch):
    """A 429 is answered by a second POST carrying the same headers."""
    monkeypatch.setenv("LOOM_SWEEP_ID", SWEEP)
    monkeypatch.setenv("LOOM_REPO", RUN_REPO)
    fake = request.getfixturevalue("broker")
    slept = request.getfixturevalue("sleeps")
    _rate_limited_handler(monkeypatch, [429])

    assert _stat(fake)["exists"] is False

    assert len(slept) == 1 and len(wire["POST"]) == 2
    assert [_correlation(h) for h in wire["POST"]] == [_expected(SWEEP, RUN_REPO)] * 2
