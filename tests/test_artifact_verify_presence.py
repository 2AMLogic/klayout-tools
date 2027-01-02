"""``klt artifact verify --presence`` (issue #12599): is every manifest entry in
the store, under its exact key, with its recorded size?

A full ``verify`` costs two broker calls and a download per entry, and the
broker's per-caller rate limit turns a manifest of several thousand objects
into more than an hour. The presence check asks the broker which objects it
holds, a page at a time. These tests bite on what that must and must not do:

- a 5,000-entry manifest costs a handful of broker calls and no ``get``, and a
  manifest naming two repos is checked completely;
- an absent object is ``missing`` and another size is ``size_mismatch``, each
  exit 3, and an answer with no size, or for another key, is never ``ok``;
- a broker or a caller without ``list`` is asked with ``stat`` instead, under
  the same rule, and any other refusal stops the run (exit 1);
- the report says what it is (``mode: "presence"``, ``rehashed: false``, and a
  line of the text), so it cannot pass for a re-hashed verification;
- a full ``verify`` is unchanged.

The broker here is the fake of ``test_artifact_verify`` with a ``list`` op;
``test_artifact_test_store_list.py`` runs the same check against the packaged
test store.
"""

from __future__ import annotations

import json
import threading
from http.server import ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from klayout_tools import artifact_presence as presence
from klayout_tools import artifact_verify
from klayout_tools.cli import main
from test_artifact_verify import (
    REPO,
    FakeBroker,
    Handler,
    _entry,
    _key,
    _manifest,
    _sha,
)
from test_artifact_verify import no_url_leak as no_url_leak

OTHER_REPO = "acme/gadgets"


class ListingBroker(FakeBroker):
    """``FakeBroker`` with the fleet broker's ``list`` op: the keys and sizes
    under a repo's prefix in key order, ``page`` at most per call, and a
    ``next`` cursor while more follow. Every call is recorded."""

    def __init__(self, page: int = 1000) -> None:
        super().__init__()
        self.page = page
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.list_answer: Any = None  # a canned answer, or None for the real one
        self.stat_answer: Any = None

    def answer(self, op: str, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        self.calls.append((op, body))
        if op in self.refuse:
            return super().answer(op, body)
        if op == "stat" and self.stat_answer is not None:
            return 200, self.stat_answer
        if op != "list":
            return super().answer(op, body)
        if self.list_answer is not None:
            return 200, self.list_answer
        prefix = f"evidence/{body['repo'].replace('/', '__')}/"
        keys = sorted(k for k in self.objects if k.startswith(prefix))
        later = [k for k in keys if k > body.get("cursor", "")]
        page = later[: min(self.page, body.get("limit", 100))]
        objects = [{"key": k, "size": len(self.objects[k])} for k in page]
        more = {"next": page[-1]} if len(later) > len(page) else {}
        return 200, {"objects": objects, **more}

    def ops(self) -> list[str]:
        return [op for op, _ in self.calls]


@pytest.fixture
def broker(monkeypatch: pytest.MonkeyPatch):
    fake = ListingBroker()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.fake = fake  # type: ignore[attr-defined]
    fake.base = f"http://127.0.0.1:{server.server_address[1]}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv(artifact_verify.ENV_BROKER, fake.base)
    for name in ("LOOM_SWEEP_ID", "LOOM_REPO"):
        monkeypatch.delenv(name, raising=False)
    try:
        yield fake
    finally:
        server.shutdown()
        server.server_close()


def _payload(index: int) -> bytes:
    return json.dumps({"sample": index}).encode()


def _stored(
    broker: ListingBroker, count: int, repo: str = REPO, start: int = 0
) -> list[dict[str, Any]]:
    """Store ``count`` distinct objects under ``repo``; return their entries."""
    entries = []
    for index in range(start, start + count):
        data = _payload(index)
        sha = _sha(data)
        broker.objects[_key(repo, sha)] = data
        entry = _entry(sha, len(data))
        entry["uri"] = f"artifact:{_key(repo, sha)}"
        entry["name"] = f"samples/{index}.json"
        entries.append(entry)
    return entries


def _presence(
    manifest: Path, capsys, *extra: str, fmt: str = "json"
) -> tuple[int, Any, str]:
    code = main(
        ["artifact", "verify", str(manifest), "--presence", *extra, "--format", fmt]
    )
    out, err = capsys.readouterr()
    assert "fake0secret" not in out + err
    if fmt == "text":
        return code, out, err
    assert bool(out) != bool(err), "one JSON document: a report, or an error"
    return code, json.loads(out or err), err


def _statuses(report: dict[str, Any]) -> list[str]:
    return [row["status"] for row in report["entries"]]


def test_five_thousand_entries_cost_a_handful_of_calls_and_no_download(
    broker, tmp_path, capsys
):
    """The reported case: 5,000 objects of one repo, a broker that lists 1,000
    a page. Every entry is decided from five listing pages."""
    entries = _stored(broker, 5000)
    manifest = _manifest(tmp_path, entries)

    code, report, _ = _presence(manifest, capsys)

    assert code == 0
    assert report["status"] == "ok"
    assert (report["entry_count"], report["failed_count"]) == (5000, 0)
    assert _statuses(report) == ["ok"] * 5000
    assert [row["uri"] for row in report["entries"]] == [e["uri"] for e in entries]
    assert len(broker.calls) == 5, "the issue allows ten"
    assert set(broker.ops()) == {"list"}, "no get, and no stat either"
    assert all(body["limit"] == presence.LIST_LIMIT for _, body in broker.calls)


def test_the_report_says_it_is_a_presence_check(broker, tmp_path, capsys):
    manifest = _manifest(tmp_path, _stored(broker, 3))

    code, report, _ = _presence(manifest, capsys)

    assert code == 0
    assert report["mode"] == "presence"
    assert report["mode"] not in ("store", "local")
    assert report["rehashed"] is False
    assert report["manifest"] == str(manifest)
    assert report["schema_version"] == 1
    assert set(report["entries"][0]) == {"sha256", "name", "size", "uri", "status"}

    code, out, err = _presence(manifest, capsys, fmt="text")
    assert (code, err) == (0, "")
    lines = out.splitlines()
    assert lines[-2] == f"{manifest}: ok (0 of 3 failed)"
    assert lines[-1] == presence.NOT_REHASHED_NOTICE
    assert "contents were not re-hashed" in lines[-1]


def test_a_full_verify_is_unchanged_and_says_nothing_of_rehashing(
    broker, tmp_path, capsys
):
    """The two-step check still stats and fetches each entry, and its report
    and text carry no presence field or line."""
    manifest = _manifest(tmp_path, _stored(broker, 2))

    assert main(["artifact", "verify", str(manifest), "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert broker.ops() == ["stat", "get", "stat", "get"]
    assert set(report) == {
        "schema_version",
        "manifest",
        "status",
        "mode",
        "entry_count",
        "failed_count",
        "entries",
    }
    assert report["mode"] == "store"

    assert main(["artifact", "verify", str(manifest)]) == 0
    assert "re-hashed" not in capsys.readouterr().out


def test_a_manifest_naming_two_repos_is_checked_completely(broker, tmp_path, capsys):
    entries = _stored(broker, 4) + _stored(broker, 3, OTHER_REPO, start=100)
    absent = entries[5]
    del broker.objects[_key(OTHER_REPO, absent["sha256"])]
    manifest = _manifest(tmp_path, entries)

    code, report, _ = _presence(manifest, capsys)

    assert code == 3
    assert report["entry_count"] == 7
    assert _statuses(report) == ["ok"] * 5 + ["missing"] + ["ok"]
    assert [body["repo"] for _, body in broker.calls] == [REPO, OTHER_REPO]
    assert set(broker.ops()) == {"list"}


def test_an_absent_object_is_missing_and_another_size_is_size_mismatch(
    broker, tmp_path, capsys
):
    entries = _stored(broker, 3)
    del broker.objects[_key(REPO, entries[0]["sha256"])]
    broker.objects[_key(REPO, entries[1]["sha256"])] += b"more"
    manifest = _manifest(tmp_path, entries)

    code, report, _ = _presence(manifest, capsys)

    assert code == 3
    assert (report["status"], report["failed_count"]) == ("failed", 2)
    assert _statuses(report) == ["missing", "size_mismatch", "ok"]
    assert report["entries"][1]["stored_size"] == entries[1]["size"] + 4
    assert "stored_size" not in report["entries"][0]

    code, out, _ = _presence(manifest, capsys, fmt="text")
    assert code == 3
    assert out.splitlines()[0].startswith("missing")
    assert out.splitlines()[-1] == presence.NOT_REHASHED_NOTICE


def test_the_entry_must_be_under_its_exact_key(broker, tmp_path, capsys):
    """The same bytes under another repo's key, or under another shard of the
    entry's own repo, are not the entry."""
    entries = _stored(broker, 2, OTHER_REPO)
    for entry in entries:
        entry["uri"] = f"artifact:{_key(REPO, entry['sha256'])}"
    moved = _stored(broker, 2, start=50)
    sha = moved[0]["sha256"]
    moved[0]["uri"] = f"artifact:evidence/acme__widgets/zz/{sha}"
    manifest = _manifest(tmp_path, entries + moved)

    code, report, _ = _presence(manifest, capsys)

    assert code == 3
    assert _statuses(report) == ["missing", "missing", "missing", "ok"]


@pytest.mark.parametrize("split", [False, True], ids=["one-page", "two-pages"])
@pytest.mark.parametrize(
    "wrong_first", [False, True], ids=["right-first", "wrong-first"]
)
def test_conflicting_sizes_do_not_decide_a_key(
    broker, tmp_path, capsys, monkeypatch, split, wrong_first
):
    entries = _stored(broker, 3)
    objects = [{"key": key, "size": len(data)} for key, data in broker.objects.items()]
    right = objects[0]
    wrong = {**right, "size": right["size"] + 1}
    first, second = (wrong, right) if wrong_first else (right, wrong)

    def listing(op, body):
        broker.calls.append((op, body))
        if split and "cursor" not in body:
            return 200, {"objects": [first], "next": "second"}
        pair = [second] if split else [first, second]
        return 200, {"objects": pair + objects[1:]}

    monkeypatch.setattr(broker, "answer", listing)
    code, envelope, _ = _presence(_manifest(tmp_path, entries), capsys)

    assert code == 1
    error = envelope["error"]
    assert error["code"] == "broker_bad_response"
    assert "conflicting sizes" in error["message"]
    checked = error.get("partial", {}).get("entries", [])
    assert entries[0]["uri"] not in [row["uri"] for row in checked]
    assert broker.ops() == ["list"] * (2 if split else 1)


def test_repeated_identical_sizes_are_counted_once(broker, tmp_path, capsys):
    entries = _stored(broker, 2)
    objects = [{"key": key, "size": len(data)} for key, data in broker.objects.items()]
    broker.list_answer = {"objects": objects * 2}

    code, report, _ = _presence(_manifest(tmp_path, entries), capsys)

    assert code == 0
    assert _statuses(report) == ["ok", "ok"]
    assert broker.ops() == ["list"]


@pytest.mark.parametrize("second_repo", [False, True], ids=["next-page", "next-repo"])
def test_a_stopped_listing_keeps_decided_entries_in_manifest_order(
    broker, tmp_path, capsys, monkeypatch, second_repo
):
    broker.page = 2
    if second_repo:
        first, second = _stored(broker, 2)
        pending = _stored(broker, 2, OTHER_REPO, start=10)
    else:
        first, second, *pending = sorted(_stored(broker, 4), key=lambda e: e["uri"])
    twin = {**first, "name": "copy.json", "size": first["size"] + 1}
    entries = [second, pending[0], twin, first, pending[1]]
    manifest = _manifest(tmp_path, entries)
    answer = broker.answer
    now = [0.0]
    monkeypatch.setattr(artifact_verify, "_clock", lambda: now[0])

    def interrupted(op, body):
        if broker.calls:
            return 503, {"error": "unavailable", "message": "try again"}
        now[0] += artifact_verify.PROGRESS_INTERVAL_S
        return answer(op, body)

    monkeypatch.setattr(broker, "answer", interrupted)
    code = main(["artifact", "verify", str(manifest), "--presence", "--format", "json"])

    out, err = capsys.readouterr()
    assert (code, out) == (1, "")
    line, envelope = err.split("\n", 1)
    assert line == "klt artifact verify: 3 of 5 entries checked"
    error = json.loads(envelope)["error"]
    assert (error["code"], error["broker_status"]) == ("broker_refused", 503)
    partial = error["partial"]
    assert partial["incomplete"] is True
    assert partial["rehashed"] is False
    assert (
        partial["entry_count"],
        partial["checked_count"],
        partial["failed_count"],
    ) == (5, 3, 1)
    assert [row["name"] for row in partial["entries"]] == [
        second["name"],
        twin["name"],
        first["name"],
    ]
    assert _statuses(partial) == ["ok", "size_mismatch", "ok"]


@pytest.mark.parametrize(
    "listed",
    [
        {"key": None},
        {"key": None, "size": None},
        {"key": None, "size": "19"},
        {"key": None, "size": True},
        {"key": None, "size": -1},
        {"size": 19},
        "a-key",
    ],
)
def test_a_listed_object_with_no_size_is_never_ok(broker, tmp_path, capsys, listed):
    """An answer the check cannot read is an error (exit 1), not a match and
    not a verdict on the entry."""
    entries = _stored(broker, 2)
    if isinstance(listed, dict) and "key" in listed:
        listed = {**listed, "key": _key(REPO, entries[0]["sha256"])}
    broker.list_answer = {"objects": [listed]}
    manifest = _manifest(tmp_path, entries)

    code, envelope, _ = _presence(manifest, capsys)

    assert code == 1
    assert envelope["error"]["code"] == "broker_bad_response"
    assert "partial" not in envelope["error"]


@pytest.mark.parametrize(
    "answer", [{}, {"objects": {}}, {"objects": [], "next": 7}, {"objects": None}]
)
def test_an_unusable_list_answer_stops_the_run(broker, tmp_path, capsys, answer):
    broker.list_answer = answer
    manifest = _manifest(tmp_path, _stored(broker, 2))

    code, envelope, _ = _presence(manifest, capsys)

    assert code == 1
    assert envelope["error"]["code"] == "broker_bad_response"


@pytest.mark.parametrize(
    "refusal",
    [
        (403, "repo_firewalled", "this repo is firewalled"),
        (403, "unknown_caller", "not in the roster"),
        (503, "fleet_unavailable", "the fleet manifest cannot be read"),
        (502, "store_error", "the object store failed"),
    ],
)
def test_any_other_list_refusal_stops_the_run(broker, tmp_path, capsys, refusal):
    broker.refuse["list"] = refusal
    manifest = _manifest(tmp_path, _stored(broker, 2))

    code, envelope, _ = _presence(manifest, capsys)

    assert code == 1
    assert envelope["error"]["code"] == "broker_refused"
    assert envelope["error"]["broker_status"] == refusal[0]
    assert broker.ops() == ["list"], "a refused repo is not asked about with stat"


def test_a_throttled_list_is_retried_then_fails_the_run(
    broker, tmp_path, capsys, monkeypatch
):
    sleeps: list[float] = []
    monkeypatch.setattr(artifact_verify, "_sleep", sleeps.append)
    broker.refuse["list"] = (429, "rate_limited", "per-caller rate limit")
    manifest = _manifest(tmp_path, _stored(broker, 2))

    code, envelope, _ = _presence(manifest, capsys)

    assert code == 1
    assert envelope["error"]["code"] == "broker_rate_limited"
    assert broker.ops() == ["list"] * artifact_verify.RATE_LIMIT_ATTEMPTS


def test_the_listing_stops_once_every_entry_is_found(broker, tmp_path, capsys):
    broker.page = 2
    entries = sorted(_stored(broker, 40), key=lambda e: e["sha256"])
    manifest = _manifest(tmp_path, entries[:4])

    code, report, _ = _presence(manifest, capsys)

    assert code == 0
    assert broker.ops() == ["list", "list"]


def test_an_empty_manifest_is_ok_and_asks_nothing(broker, tmp_path, capsys):
    code, report, _ = _presence(_manifest(tmp_path, []), capsys)

    assert code == 0
    assert (report["status"], report["entry_count"]) == ("ok", 0)
    assert broker.calls == []


def test_a_bad_manifest_or_selector_fails_before_the_broker(broker, tmp_path, capsys):
    entries = _stored(broker, 1)
    manifest = _manifest(tmp_path, entries)
    code = main(["artifact", "verify", f"{manifest}#nope", "--presence"])
    assert code == 1
    assert "no entry matching 'nope'" in capsys.readouterr().err

    entries[0]["kind"] = "log"
    code, envelope, _ = _presence(_manifest(tmp_path, entries), capsys)
    assert (code, envelope["error"]["code"]) == (1, "bad_kind")
    assert broker.calls == []


def test_presence_takes_no_local(broker, tmp_path, capsys):
    manifest = _manifest(tmp_path, _stored(broker, 1))

    code = main(["artifact", "verify", str(manifest), "--presence", "--local"])

    out, err = capsys.readouterr()
    assert (code, out) == (2, "")
    assert "--presence asks the store; it takes no --local" in err
    assert broker.calls == []
