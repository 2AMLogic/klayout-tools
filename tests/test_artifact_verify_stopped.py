"""A ``klt artifact verify`` that stops early says what it had checked (issue
#12599).

A verify of several thousand objects runs for an hour, and one that was
stopped -- by SIGINT or SIGTERM, or by a broker or transfer error partway
through -- used to report nothing about the entries it had already checked:
stdout empty, and at most one error on stderr. Now the error that ends such a
run carries ``error.partial``: the checked entries and the result of each,
marked ``incomplete``, with the manifest's total. These tests bite on:

- a mid-run broker error and a mid-run transfer error keep their code, their
  message and exit 1, and gain the block;
- SIGINT and SIGTERM end the run with code ``interrupted``, the block, and
  exit ``128 + N`` (``test_artifact_verify_stopped_signals.py``);
- stdout stays empty, so a stopped run is never taken for a report;
- an error before any entry is checked is byte-for-byte what it was;
- ``klt artifact verify`` and the standalone ``artifact_verify.py`` agree.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from klayout_tools import artifact_presence as presence
from klayout_tools import artifact_verify
from klayout_tools.cli import main
from test_artifact_verify import (
    REPO,
    FakeBroker,
    FakeClient,
    Handler,
    _entry,
    _key,
    _manifest,
    _sha,
)
from test_artifact_verify import broker as broker
from test_artifact_verify import no_url_leak as no_url_leak

ENTRY_POINTS = ["klt", "standalone"]
PARTIAL_KEYS = {
    "incomplete",
    "entry_count",
    "checked_count",
    "failed_count",
    "entries",
}


def _payloads(count: int) -> list[bytes]:
    return [json.dumps({"sample": i}).encode() for i in range(count)]


def _four_entries(broker: FakeBroker, tmp_path: Path) -> tuple[Path, list[str]]:
    """Four stored objects, the second then removed: a manifest whose first
    two entries are ``ok`` and ``missing``. Returns it and the digests."""
    payloads = _payloads(4)
    for data in payloads:
        broker.objects[_key(REPO, _sha(data))] = data
    del broker.objects[_key(REPO, _sha(payloads[1]))]
    entries = [_entry(_sha(data), len(data)) for data in payloads]
    for index, entry in enumerate(entries):
        entry["name"] = f"samples/{index}.json"
    return _manifest(tmp_path, entries), [e["sha256"] for e in entries]


def _verify(entry_point: str, manifest: Path, fmt: str = "json") -> int:
    if entry_point == "klt":
        return main(["artifact", "verify", str(manifest), "--format", fmt])
    return artifact_verify.main([str(manifest), "--format", fmt])


def _refuse_from(monkeypatch: pytest.MonkeyPatch, sha256: str, op: str = "stat"):
    """Make the broker refuse ``op`` for ``sha256`` with a 503."""
    real = FakeBroker.answer

    def refusing(self, called, body):
        if called == op and body["sha256"] == sha256:
            return 503, {"error": "fleet_unavailable", "message": "try again"}
        return real(self, called, body)

    monkeypatch.setattr(FakeBroker, "answer", refusing)


def _expected_partial(manifest: Path, checked: int) -> dict[str, Any]:
    entries = json.loads(manifest.read_text())["entries"]
    statuses = ["ok", "missing", "ok", "ok"]
    rows = [
        {
            "sha256": entry["sha256"],
            "name": entry["name"],
            "size": entry["size"],
            "uri": entry["uri"],
            "status": statuses[index],
        }
        for index, entry in enumerate(entries[:checked])
    ]
    return {
        "incomplete": True,
        "entry_count": len(entries),
        "checked_count": checked,
        "failed_count": sum(row["status"] != "ok" for row in rows),
        "entries": rows,
    }


@pytest.mark.parametrize("entry_point", ENTRY_POINTS)
def test_a_mid_run_broker_error_reports_the_entries_already_checked(
    broker, tmp_path, monkeypatch, capsys, entry_point
):
    manifest, digests = _four_entries(broker, tmp_path)
    _refuse_from(monkeypatch, digests[2])

    code = _verify(entry_point, manifest)

    out, err = capsys.readouterr()
    assert code == 1
    assert out == "", "a stopped run is never a report"
    envelope = json.loads(err)
    error = envelope["error"]
    assert envelope["schema_version"] == 1
    assert error["code"] == "broker_refused"
    assert error["broker_status"] == 503
    assert error["message"] == (
        "artifact broker refused stat (HTTP 503): fleet_unavailable: try again"
    )
    assert error["partial"] == _expected_partial(manifest, 2)
    assert set(error["partial"]) == PARTIAL_KEYS
    assert "mode" not in error["partial"] and "status" not in error["partial"]


def test_both_entry_points_write_the_same_stopped_run_error(
    broker, tmp_path, monkeypatch, capsys
):
    manifest, digests = _four_entries(broker, tmp_path)
    _refuse_from(monkeypatch, digests[3])

    codes, envelopes = [], []
    for entry_point in ENTRY_POINTS:
        codes.append(_verify(entry_point, manifest))
        envelopes.append(json.loads(capsys.readouterr().err))

    assert codes == [1, 1]
    assert envelopes[0] == envelopes[1]
    assert envelopes[0]["error"]["partial"]["checked_count"] == 3


@pytest.mark.parametrize(
    "retry_after", ["9" * 400, "9" * 5000, "²"], ids=["overflow", "long", "non-decimal"]
)
def test_an_unusable_retry_after_preserves_the_rate_limit_error_and_partial(
    broker, tmp_path, monkeypatch, capsys, retry_after
):
    manifest, digests = _four_entries(broker, tmp_path)
    answer, send_response = FakeBroker.answer, Handler.send_response

    def throttled(self, op, body):
        if body["sha256"] == digests[1]:
            return 429, {"error": "rate_limited"}
        return answer(self, op, body)

    def with_retry_after(self, status):
        send_response(self, status)
        if status == 429:
            self.send_header("Retry-After", retry_after)

    monkeypatch.setattr(FakeBroker, "answer", throttled)
    monkeypatch.setattr(Handler, "send_response", with_retry_after)
    monkeypatch.setattr(artifact_verify, "_sleep", lambda _: None)
    code = _verify("standalone", manifest)

    out, err = capsys.readouterr()
    assert (code, out) == (1, "")
    error = json.loads(err)["error"]
    assert error["code"] == "broker_rate_limited"
    assert "retry_after_s" not in error
    assert error["partial"] == _expected_partial(manifest, 1)


@pytest.mark.parametrize("entry_point", ENTRY_POINTS)
def test_a_mid_run_transfer_error_reports_the_entries_already_checked(
    broker, tmp_path, monkeypatch, capsys, entry_point
):
    """The download of the third entry fails in transit: ``transfer_failed``
    as before, and the two entries checked ahead of it are kept."""
    manifest, digests = _four_entries(broker, tmp_path)
    real = Handler.do_GET

    def failing(self):
        if self.path.split("?")[0].endswith(digests[2]):
            self._send(500, b"<Error><Code>InternalError</Code></Error>")
            return
        real(self)

    monkeypatch.setattr(Handler, "do_GET", failing)

    code = _verify(entry_point, manifest)

    out, err = capsys.readouterr()
    error = json.loads(err)["error"]
    assert (code, out) == (1, "")
    assert error["code"] == "transfer_failed"
    assert error["http_status"] == 500
    assert error["partial"] == _expected_partial(manifest, 2)


@pytest.mark.parametrize("entry_point", ENTRY_POINTS)
def test_an_error_before_any_entry_is_checked_is_what_it_was(
    broker, tmp_path, monkeypatch, capsys, entry_point
):
    manifest, digests = _four_entries(broker, tmp_path)
    _refuse_from(monkeypatch, digests[0])

    for fmt in ("json", "text"):
        code = _verify(entry_point, manifest, fmt)
        out, err = capsys.readouterr()
        assert (code, out) == (1, "")
        if fmt == "text":
            assert len(err.splitlines()) == 1
            assert "incomplete" not in err
            continue
        assert json.loads(err) == {
            "schema_version": 1,
            "error": {
                "command": "artifact verify",
                "message": (
                    "artifact broker refused stat (HTTP 503): "
                    "fleet_unavailable: try again"
                ),
                "code": "broker_refused",
                "broker_status": 503,
                "broker_error": "fleet_unavailable",
                "broker_message": "try again",
            },
        }


@pytest.mark.parametrize("entry_point", ENTRY_POINTS)
def test_text_names_how_far_a_stopped_run_got(
    broker, tmp_path, monkeypatch, capsys, entry_point
):
    manifest, digests = _four_entries(broker, tmp_path)
    _refuse_from(monkeypatch, digests[2])

    code = _verify(entry_point, manifest, "text")

    out, err = capsys.readouterr()
    assert (code, out) == (1, "")
    first, last = err.splitlines()
    assert first.endswith(
        "artifact verify: artifact broker refused stat (HTTP 503): "
        "fleet_unavailable: try again"
    )
    assert last == (
        "incomplete: 2 of 4 entries checked, 1 failed (--format json lists them)"
    )


def test_one_selected_entry_that_fails_has_nothing_to_report(
    broker, tmp_path, monkeypatch, capsys
):
    manifest, digests = _four_entries(broker, tmp_path)
    _refuse_from(monkeypatch, digests[2])

    code = main(["artifact", "verify", f"{manifest}#{digests[2]}", "--format", "json"])

    error = json.loads(capsys.readouterr().err)["error"]
    assert (code, error["code"]) == (1, "broker_refused")
    assert "partial" not in error


def test_a_library_caller_sees_the_partial_results_on_the_error(tmp_path):
    """``verify_manifest`` itself raises the error with what it had checked:
    the two command lines only print it."""
    payloads = _payloads(3)
    entries = [_entry(_sha(data), len(data)) for data in payloads]
    manifest = _manifest(tmp_path, entries)

    class Refusing(FakeClient):
        def fetch_into(self, target, sink):
            if target.sha256 == entries[2]["sha256"]:
                raise artifact_verify.ArtifactError("refused", "broker_refused")
            return super().fetch_into(target, sink)

    client = Refusing({_sha(d): d for d in payloads})
    with pytest.raises(artifact_verify.ArtifactError) as stopped:
        artifact_verify.verify_manifest(client, str(manifest))

    partial = stopped.value.details["partial"]
    assert (partial["entry_count"], partial["checked_count"]) == (3, 2)
    assert artifact_verify.exit_code(stopped.value) == 1
    assert artifact_verify.error_text(stopped.value).splitlines() == [
        "refused",
        "incomplete: 2 of 3 entries checked, 0 failed (--format json lists them)",
    ]


def test_a_stopped_presence_check_marks_its_results_as_not_rehashed(tmp_path):
    """Without ``list`` a presence check asks for each entry in turn, and one
    that stops reports the same block, marked as the weaker check it is."""
    payloads = _payloads(3)
    entries = [_entry(_sha(data), len(data)) for data in payloads]
    manifest = _manifest(tmp_path, entries)

    class Refusing(FakeClient):
        def presign(self, op, kind, repo, sha256, size=None):
            if sha256 == entries[2]["sha256"]:
                raise artifact_verify.ArtifactError("refused", "broker_refused")
            return super().presign(op, kind, repo, sha256, size)

    client = Refusing({_sha(d): d for d in payloads})
    with pytest.raises(artifact_verify.ArtifactError) as stopped:
        presence.verify_presence(client, str(manifest))

    partial = stopped.value.details["partial"]
    assert set(partial) == PARTIAL_KEYS | {"rehashed"}
    assert partial["rehashed"] is False
    assert (partial["entry_count"], partial["checked_count"]) == (3, 2)
    assert [row["status"] for row in partial["entries"]] == ["ok", "ok"]
