"""``klt artifact verify --presence`` where ``stat`` decides (issue #12599).

The presence check lists each repo, and asks for an entry with ``stat`` where
a listing cannot decide it: a broker with no ``list`` route, a caller the
roster does not grant ``list``, a repo holding far more objects than the
manifest names, one selected entry, and an injected client with ``presign``
alone. The rule is the same either way, and a ``stat`` answer is checked in
full, which a full ``verify`` leaves to the hashed download that follows:
``exists`` true, the entry's own key, an integer size equal to the recorded
one. The fake broker and the helpers are those of
``test_artifact_verify_presence``.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools import artifact_objects as store
from klayout_tools import artifact_presence as presence
from klayout_tools import artifact_verify
from klayout_tools.cli import main
from test_artifact_verify import REPO, FakeClient, _entry, _key, _manifest, _sha
from test_artifact_verify import no_url_leak as no_url_leak
from test_artifact_verify_presence import (
    OTHER_REPO,
    _payload,
    _presence,
    _statuses,
    _stored,
)
from test_artifact_verify_presence import broker as broker


@pytest.mark.parametrize(
    "refusal",
    [
        (404, "not_found", "no such route"),
        (405, "method_not_allowed", ""),
        (501, "not_implemented", ""),
    ],
)
def test_without_list_each_entry_is_asked_for_with_stat(
    broker, tmp_path, capsys, refusal
):
    """A missing route applies to every repo on the broker."""
    broker.refuse["list"] = refusal
    entries = _stored(broker, 3) + _stored(broker, 2, OTHER_REPO, start=10)
    del broker.objects[_key(REPO, entries[1]["sha256"])]
    broker.objects[_key(OTHER_REPO, entries[4]["sha256"])] += b"x"
    manifest = _manifest(tmp_path, entries)

    code, report, _ = _presence(manifest, capsys)

    assert code == 3
    assert report["mode"] == "presence"
    assert _statuses(report) == ["ok", "missing", "ok", "ok", "size_mismatch"]
    assert report["entries"][4]["stored_size"] == entries[4]["size"] + 1
    assert broker.ops() == ["list"] + ["stat"] * 5, "list is not asked for again"


@pytest.mark.parametrize("denied_first", [True, False])
def test_list_grants_are_per_repo(broker, tmp_path, capsys, monkeypatch, denied_first):
    """One repo grants only stat, the other only list. Both orders must work."""
    stat_only = _stored(broker, 2)
    list_only = _stored(broker, 2, OTHER_REPO, start=10)
    entries = stat_only + list_only if denied_first else list_only + stat_only
    answer = broker.answer

    def restricted(op, body):
        if (op, body["repo"]) in {("list", REPO), ("stat", OTHER_REPO)}:
            broker.calls.append((op, body))
            return 403, {"error": "not_granted", "message": "no grant for this repo"}
        return answer(op, body)

    monkeypatch.setattr(broker, "answer", restricted)
    code, report, _ = _presence(_manifest(tmp_path, entries), capsys)

    assert code == 0
    assert _statuses(report) == ["ok"] * 4
    assert [row["uri"] for row in report["entries"]] == [e["uri"] for e in entries]
    assert sorted((op, body["repo"]) for op, body in broker.calls) == sorted(
        [("list", REPO), ("stat", REPO), ("stat", REPO), ("list", OTHER_REPO)]
    )


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        ({"exists": True}, "broker_bad_response"),
        ({"exists": True, "size": None}, "broker_bad_response"),
        ({"exists": True, "size": "19"}, "broker_bad_response"),
        ({"exists": True, "size": True}, "broker_bad_response"),
        ({"exists": True, "size": 19, "key": "other"}, "key_mismatch"),
        ({"exists": False, "key": "other"}, "key_mismatch"),
        ({"exists": False}, "missing"),
        ({"exists": "yes", "size": 19}, "missing"),
        ({"size": 19}, "missing"),
        ({"exists": True, "size": 19}, "ok"),
        ({"exists": True, "size": 20}, "size_mismatch"),
    ],
)
def test_a_stat_answer_is_checked_in_full(broker, tmp_path, capsys, answer, expected):
    """With ``stat`` deciding, an answer with no size, or for another key, is
    never ``ok``: ``exists`` must be true, the key the entry's own, and the
    size an integer equal to the recorded one."""
    broker.refuse["list"] = (404, "not_found", "")
    entries = _stored(broker, 2)
    entries[0]["size"] = entries[1]["size"] = 19
    own = _key(REPO, entries[0]["sha256"])
    broker.stat_answer = {"key": own, **answer}
    if answer.get("key") == "other":
        broker.stat_answer["key"] = _key(OTHER_REPO, entries[0]["sha256"])
    manifest = _manifest(tmp_path, entries[:1])

    code, payload, _ = _presence(manifest, capsys)

    if expected == "broker_bad_response":
        assert code == 1
        assert payload["error"]["code"] == expected
    else:
        assert code == (0 if expected == "ok" else 3)
        assert _statuses(payload) == [expected]


def test_a_repo_is_not_listed_for_more_pages_than_its_entries_would_cost(
    broker, tmp_path, capsys
):
    """A repo that holds far more objects than the manifest names: the listing
    stops one page short of the entry count, and ``stat`` decides the rest."""
    broker.page = 10
    _stored(broker, 200, start=1000)
    wanted = sorted(_stored(broker, 3), key=lambda e: e["sha256"])
    manifest = _manifest(tmp_path, wanted)

    code, report, _ = _presence(manifest, capsys)

    assert code == 0
    assert _statuses(report) == ["ok"] * 3
    assert broker.ops().count("list") <= 2
    assert len(broker.calls) <= 2 * 3 - 1
    assert "get" not in broker.ops()


def test_one_selected_entry_costs_one_stat(broker, tmp_path, capsys):
    entries = _stored(broker, 4)
    del broker.objects[_key(REPO, entries[0]["sha256"])]
    manifest = _manifest(tmp_path, entries)

    code = main(
        [
            "artifact",
            "verify",
            f"{manifest}#{entries[2]['name']}",
            "--presence",
            "--format",
            "json",
        ]
    )

    report = json.loads(capsys.readouterr().out)
    assert code == 0, "the other entries, one of them missing, are not looked at"
    assert report["manifest"] == str(manifest)
    assert (report["entry_count"], report["mode"]) == (1, "presence")
    assert report["entries"][0]["sha256"] == entries[2]["sha256"]
    assert broker.ops() == ["stat"]


def test_two_entries_of_one_object_are_each_reported(broker, tmp_path, capsys):
    entries = _stored(broker, 1)
    twin = {**entries[0], "name": "copy.json"}
    manifest = _manifest(tmp_path, [entries[0], twin])

    code, report, _ = _presence(manifest, capsys)

    assert code == 0
    assert [row["name"] for row in report["entries"]] == ["samples/0.json", "copy.json"]
    assert _statuses(report) == ["ok", "ok"]
    assert broker.ops() == ["stat"], "one object: one stat answers both entries"


def test_an_injected_client_with_presign_alone_is_asked_with_stat(tmp_path):
    """The offline CI seam of ``verify_manifest``: a fake with no ``call``
    method still gets every entry decided, and ``fetch_into`` is never used."""
    data = [_payload(i) for i in range(3)]
    entries = [_entry(_sha(d), len(d)) for d in data]
    entries[2]["size"] += 1
    manifest = _manifest(tmp_path, entries)

    class StatOnly(FakeClient):
        def fetch_into(self, target, sink):
            raise AssertionError("a presence check downloads nothing")

    objects = {_sha(d): d for d in data[1:]}
    report = presence.verify_presence(StatOnly(objects), str(manifest))

    assert _statuses(report) == ["missing", "ok", "size_mismatch"]
    assert (report["mode"], report["rehashed"]) == ("presence", False)
    assert store.verify_manifest(FakeClient(objects), str(manifest))["mode"] == "store"


def test_a_long_stat_pass_writes_the_heartbeat(broker, tmp_path, monkeypatch):
    """Without ``list`` a large manifest is slow again, so the heartbeat of a
    full verify is kept: one line per interval of clock time."""
    now = [0.0]
    monkeypatch.setattr(artifact_verify, "_clock", lambda: now[0])
    data = [_payload(i) for i in range(4)]
    manifest = _manifest(tmp_path, [_entry(_sha(d), len(d)) for d in data])

    class Slow(FakeClient):
        def presign(self, op, kind, repo, sha256, size=None):
            now[0] += 20.0
            return super().presign(op, kind, repo, sha256, size)

    lines: list[str] = []
    client = Slow({_sha(d): d for d in data})
    presence.verify_presence(client, str(manifest), None, lines.append)

    assert lines == [
        "klt artifact verify: 2 of 4 entries checked",
        "klt artifact verify: 4 of 4 entries checked",
    ]
