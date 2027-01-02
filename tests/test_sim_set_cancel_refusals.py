"""What ``klt sim --cancel <dir>/set-manifest.json`` refuses before it sends
any cancel (issue #12616): an unusable manifest, a fleet the members' records
do not establish, a conflicting flag and a directory a run still owns.

A member that left no record is in test_sim_set_cancel_unrecorded.py.
"""

from __future__ import annotations

import json
import threading

import pytest

from helpers.cancel_map_fakes import destination, install, row, write_map
from helpers.cancel_set_fakes import cancel, receipt, write_set
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from klayout_tools.output_lock import hold_output_dir
from klayout_tools.sim_set_cancel import SET_DESTINATION_CODE, SET_MANIFEST_CODE
from test_sim_batch_async import _stderr_json


def _refusal(runner, capsys, path, *extra, request=None, code=1):
    """The error envelope of a refused set cancel, which changed nothing."""
    before = path.read_bytes() if path.is_file() else None
    argv = ["sim", *([str(request)] if request else []), "--cancel", str(path)]

    assert main([*argv, "--format", "json", *extra]) == code

    error = _stderr_json(capsys)["error"]
    assert runner.cancelled == []
    assert (path.read_bytes() if path.is_file() else None) == before
    return error


def _edit(path, change):
    document = json.loads(path.read_text())
    change(document)
    path.write_text(json.dumps(document))


def _set(**fields):
    return lambda document: document.update(fields)


def _set_later(**fields):
    """Change the second member: the first is valid and has a job to cancel."""
    return lambda document: document["requests"][1].update(fields)


def _record(**fields):
    return {"job_id": "B", "outcome": "cancelled", **fields}


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (_set(schema_version=2), "unsupported schema_version"),
        (_set(schema_version=True), "unsupported schema_version"),
        (lambda d: d.pop("schema_version"), "schema_version"),
        (_set(requests={}), "requests must be a list"),
        (_set(requests=[1]), "requests must be a list"),
        (_set_later(index=0), "invalid member index"),
        (_set_later(index="1"), "invalid member index"),
        (_set_later(request=""), "names no request"),
        (_set_later(dir=1), "invalid dir"),
        (_set_later(job_ids="B"), "job_ids must be a list"),
        (_set_later(job_ids=["a b"]), "invalid job ID 'a b'"),
        (_set_later(job_ids=[None]), "invalid job ID None"),
        (_set_later(job_id="another-live-job"), "is not in its job_ids"),
        (_set_later(job_id="a/b"), "job_id 'a/b' is not in its job_ids"),
        (_set_later(job_id=""), "job_id '' is not in its job_ids"),
        (_set_later(job_ids=[]), "job_id 'B' is not in its job_ids"),
        (_set_later(job_ids=["B", "B"]), "lists a job ID twice"),
        (_set_later(cancel={}), "invalid cancel record"),
        (_set_later(cancel=["cancelled"]), "invalid cancel record"),
        (_set_later(cancel=[_record(job_id="bad ID")]), "invalid cancel record"),
        (_set_later(cancel=[_record(job_id="A")]), "invalid cancel record"),
        (_set_later(cancel=[_record(outcome="done")]), "invalid cancel record"),
        (_set_later(cancel=[_record(warnings="w")]), "invalid cancel record"),
        (_set_later(cancel=[_record(), _record()]), "two cancel records"),
    ],
)
def test_an_unusable_manifest_is_refused(tmp_path, monkeypatch, capsys, change, reason):
    runner = install(tmp_path, monkeypatch)
    path = write_set(tmp_path, [["A"], ["B"]])
    _edit(path, change)

    error = _refusal(runner, capsys, path)

    assert error["code"] == SET_MANIFEST_CODE
    assert reason in error["message"]
    assert "Nothing was cancelled" in error["message"]


@pytest.mark.parametrize(
    "extra",
    [
        '"job_ids": ["C"]',
        '"cancel": [{"job_id": "B", "outcome": "unknown", "outcome": "finished"}]',
        '"attempts": NaN',
        '"attempts": Infinity',
        '"attempts": -Infinity',
        '"attempts": 1e400',
    ],
)
def test_ambiguous_or_nonfinite_json_in_a_later_member_is_refused(
    tmp_path, monkeypatch, capsys, extra
):
    runner = install(tmp_path, monkeypatch)
    path = write_set(tmp_path, [["A"], ["B"]])
    document = json.loads(path.read_text())
    later = document["requests"][1]
    later["job_id"] = None
    del later["attempts"]
    path.write_text(
        json.dumps(document).replace('"job_ids": ["B"]', f'"job_ids": ["B"], {extra}')
    )

    error = _refusal(runner, capsys, path)

    assert error["code"] == SET_MANIFEST_CODE
    assert runner.calls == []


@pytest.mark.parametrize("content", [None, "{", "[]"])
def test_a_missing_or_unparsable_manifest_is_refused(
    tmp_path, monkeypatch, capsys, content
):
    runner = install(tmp_path, monkeypatch)
    path = tmp_path / "set-manifest.json"
    if content is not None:
        path.write_text(content)

    error = _refusal(runner, capsys, path)

    assert error["code"] == SET_MANIFEST_CODE


def test_a_bare_manifest_name_is_never_sent_as_a_job_id(tmp_path, monkeypatch, capsys):
    runner = install(tmp_path, monkeypatch)
    monkeypatch.chdir(tmp_path)

    assert main(["sim", "--cancel", "set-manifest.json", "--format", "json"]) == 1

    assert _stderr_json(capsys)["error"]["code"] == SET_MANIFEST_CODE
    assert runner.cancelled == []


@pytest.mark.parametrize("component", ["absent", "file", "loop"])
def test_an_unopenable_path_cannot_select_a_nearby_manifest(
    tmp_path, monkeypatch, capsys, component
):
    runner = install(tmp_path, monkeypatch)
    path = write_set(tmp_path, [["A"]])
    before = path.read_bytes()
    entry = path.parent / component
    if component == "file":
        entry.touch()
    elif component == "loop":
        entry.symlink_to(entry)
    argument = entry / ".." / path.name

    error = _refusal(runner, capsys, argument)

    assert error["code"] == SET_MANIFEST_CODE
    assert path.read_bytes() == before
    assert runner.calls == []


@pytest.mark.parametrize(
    ("field", "value"),
    [("jobs_prefix", "other"), ("region", "eu-west-1"), ("region", None)]
    + [("profile", "other"), ("bucket_sha256", "0" * 64)],
)
@pytest.mark.parametrize("record", ["receipt", "shard map", "shard row"])
def test_a_member_record_of_another_fleet_is_refused(
    tmp_path, monkeypatch, capsys, field, value, record
):
    """The conflict is in the second member; the first agrees."""
    runner = install(tmp_path, monkeypatch)
    path = write_set(tmp_path, [["A"], ["B"]])
    member = path.parent / "req1"
    if record == "receipt":
        document = receipt("B", **{field: value})
        (member / sb.BATCH_RECEIPT_FILENAME).write_text(json.dumps(document))
    else:
        where = {field: value}
        if record == "shard row":
            where = {"shards": [row(0, "B", location={**destination(), **where})]}
        write_map(tmp_path, [row(0, "B")], **where).rename(
            member / sb.BATCH_SHARDS_FILENAME
        )

    error = _refusal(runner, capsys, path)

    assert error["code"] == SET_DESTINATION_CODE
    assert "for member 1, " in error["message"]
    assert f"records a different batch {field} from" in error["message"]
    assert "Nothing was cancelled" in error["message"]


@pytest.mark.parametrize(
    "content", ["{", "[]", '{"shards": 1}', '{"shards": [1]}', '{"location": 1}']
)
@pytest.mark.parametrize("name", [sb.BATCH_RECEIPT_FILENAME, sb.BATCH_SHARDS_FILENAME])
def test_a_member_record_that_cannot_be_read_is_refused(
    tmp_path, monkeypatch, capsys, name, content
):
    runner = install(tmp_path, monkeypatch)
    path = write_set(tmp_path, [["A"], ["B"]])
    (path.parent / "req1" / name).write_text(content)

    error = _refusal(runner, capsys, path)

    assert error["code"] == SET_DESTINATION_CODE
    assert "which is unreadable" in error["message"]


@pytest.mark.parametrize(
    "kind", ["no files", "no destination", "no dir", "another directory"]
)
def test_a_set_with_no_member_record_is_refused(tmp_path, monkeypatch, capsys, kind):
    """Nothing on disk then says which fleet a version 1 manifest's jobs are on."""
    runner = install(tmp_path, monkeypatch)
    path = write_set(tmp_path, [["A", "B"], ["C"]], receipts=kind != "no files")
    if kind == "no destination":  # receipts that name a job and nothing else
        for member in ("req0", "req1"):
            record = path.parent / member / sb.BATCH_RECEIPT_FILENAME
            record.write_text(json.dumps({"job_id": "A", "state": None}))
    elif kind == "no dir":  # a manifest written before klt 0.8.0
        _edit(path, lambda d: [member.pop("dir") for member in d["requests"]])
    elif kind == "another directory":  # relative paths, read from elsewhere
        _edit(
            path,
            lambda d: [m.update(dir=f"out/req{m['index']}") for m in d["requests"]],
        )
        monkeypatch.chdir(path.parent)

    error = _refusal(runner, capsys, path)

    assert error["code"] == SET_DESTINATION_CODE
    assert "does not establish which fleet" in error["message"]
    assert "--cancel JOB_ID" in error["message"]


def test_a_member_shard_map_establishes_the_fleet(tmp_path, monkeypatch, capsys):
    runner = install(tmp_path, monkeypatch)
    path = write_set(tmp_path, [["A", "B"]], receipts=False)
    rows = [row(0, "A", location=destination()), row(1, "B")]
    write_map(tmp_path, rows).rename(path.parent / "req0" / sb.BATCH_SHARDS_FILENAME)

    assert cancel(path, capsys)[0] == 0
    assert runner.cancelled == ["A", "B"]


def test_a_duplicate_profile_in_a_member_request_is_refused(
    tmp_path, monkeypatch, capsys
):
    runner = install(tmp_path, monkeypatch)
    path = write_set(tmp_path, [["A"], ["B"]])
    (tmp_path / "req1.request.json").write_text(
        '{"batch": {"profile": "other", "profile": ""}}'
    )

    error = _refusal(runner, capsys, path)

    assert error["code"] == SET_DESTINATION_CODE
    assert "duplicate JSON key" in error["message"]
    assert runner.calls == []


def test_one_region_must_be_established(tmp_path, monkeypatch, capsys):
    runner = install(tmp_path, monkeypatch)
    monkeypatch.delenv(sb.REGION_ENV)
    path = write_set(tmp_path, [["A"]])

    error = _refusal(runner, capsys, path)

    assert error["code"] == SET_DESTINATION_CODE
    assert "needs one region for all its cancels" in error["message"]


def test_a_request_resolving_another_fleet_is_refused(tmp_path, monkeypatch, capsys):
    runner = install(tmp_path, monkeypatch)
    path = write_set(tmp_path, [["A"]])
    request = tmp_path / "other.json"
    request.write_text(
        json.dumps(
            {
                "netlist": "amp.spice",
                "analysis": {"type": "op"},
                "batch": {"region": "eu-west-1"},
            }
        )
    )

    error = _refusal(runner, capsys, path, request=request)

    assert error["code"] == SET_DESTINATION_CODE
    assert "records a different batch region" in error["message"]


def test_the_fleet_job_store_check_still_applies(tmp_path, monkeypatch, capsys):
    runner = install(tmp_path, monkeypatch)
    path = write_set(tmp_path, [["A"]])
    (tmp_path / "batch-fleet.env").write_text("BATCH_JOB_BUCKET=other-store\n")

    error = _refusal(runner, capsys, path)

    assert "the job store must match" in error["message"]


@pytest.mark.parametrize(
    "flags",
    [
        ["--dry-run"],
        ["--submit-only"],
        ["--wait-for-capacity", "600"],
        ["--attach", "x"],
        ["--job-status", "x"],
        ["--backend", "local"],
        ["--batch-set", "member.json"],
    ],
)
def test_the_single_job_flag_conflicts_apply(tmp_path, monkeypatch, capsys, flags):
    runner = install(tmp_path, monkeypatch)
    path = write_set(tmp_path, [["A"]])

    _refusal(runner, capsys, path, *flags, code=2)


@pytest.mark.parametrize("owned_dir", ["manifest", "member"])
def test_a_set_a_run_still_owns_is_refused(tmp_path, monkeypatch, capsys, owned_dir):
    """A live set holds each running member's directory."""
    runner = install(tmp_path, monkeypatch)
    path = write_set(tmp_path, [["A"]])
    directory = path.parent if owned_dir == "manifest" else path.parent / "req0"
    owned, release = threading.Event(), threading.Event()

    def run():
        with hold_output_dir(directory):
            owned.set()
            release.wait(30)

    thread = threading.Thread(target=run)
    thread.start()
    try:
        assert owned.wait(30)
        error = _refusal(runner, capsys, path)
    finally:
        release.set()
        thread.join()

    assert error["code"] == "outdir_locked"
