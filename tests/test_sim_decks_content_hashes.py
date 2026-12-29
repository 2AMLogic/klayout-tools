"""Runner-time evidence in deck reports, including records from older runners."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

import test_sim_decks_batch_timeout_recovery as timeout_fleet
from helpers.batch_memory_fakes import install_fake_batch
from klayout_tools import (
    remote_transport,
    sim_batch,
    sim_decks,
    sim_decks_collect,
    sim_decks_record,
)
from test_sim_decks import (
    _FakeFleet,
    _resume,
    batch_deck_request,
    deck_request,
    install_fake_remote,
    remote_deck_request,
    run_local,
)

_HASH_FIELDS = sim_decks_record.CONTENT_HASH_FIELDS
_UNAVAILABLE = sim_decks_record.CONTENT_HASHES_UNAVAILABLE


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _age_record(unit_dir: Path) -> None:
    """Make the record beside a unit predate the content hashes: a runner
    that reports none records none either."""
    path = unit_dir / "unit.json"
    record = json.loads(path.read_text())
    for field in _HASH_FIELDS:
        record["result"].pop(field)
    path.write_text(json.dumps(record))


def _aged(**fields):
    """A damage that ages the record, then sets ``fields`` on its result."""

    def damage(unit_dir: Path) -> None:
        _age_record(unit_dir)
        path = unit_dir / "unit.json"
        record = json.loads(path.read_text())
        record["result"].update(fields)
        path.write_text(json.dumps(record))

    return damage


def _no_record(unit_dir: Path) -> None:
    (unit_dir / "unit.json").unlink()


def _replaced_output(unit_dir: Path) -> None:
    (unit_dir / "out" / "measure.raw").write_bytes(b"replaced after completion")


class _OldRunnerFleet(_FakeFleet):
    """A fleet whose runner reports a unit without the content hashes. Once
    the runner has written each unit tree, ``damage(unit_dir)`` leaves its
    record as an older runner would have (default: aged like the report) --
    or none, or one that does not verify."""

    def __init__(self, status: dict, *, damage=_age_record):
        super().__init__(status)
        self.damage = damage

    def collect(self, config, job_id, local_dir, **kwargs):
        super().collect(config, job_id, local_dir, **kwargs)
        report_path = Path(local_dir, "report.json")
        report = json.loads(report_path.read_text())
        for unit in report["units"]:
            for field in _HASH_FIELDS:
                unit.pop(field, None)
            self.damage(Path(local_dir, sim_batch.BATCH_ARTIFACTS_DIRNAME, unit["id"]))
        report_path.write_text(json.dumps(report))


def test_reused_outdir_identifies_replaced_bytes(tmp_path):
    request = deck_request(tmp_path)
    deck = request["decks"][0]
    request["decks"] = [deck]
    deck["outputs"] = ["out/value", "absent"]
    (tmp_path / deck["deck"]).write_text(
        '.include "r.inc"\n* stub-copy-input: r.inc out/value\n'
    )
    include = tmp_path / "r.inc"
    unit_dir = tmp_path / "out" / deck["id"]
    results = []
    for resistance in (b"R1 a b 1k\n", b"R1 a b 2k\n"):
        include.write_bytes(resistance)
        report = run_local(tmp_path, request)
        unit = report["units"][0]
        record = json.loads((unit_dir / "unit.json").read_text())
        assert report["schema_version"] == 4
        assert record["result"] == unit
        assert unit["output_sha256"] == {
            "out/value": digest(resistance),
            "absent": None,
        }
        assert record["output_sha256"] == {"out/value": digest(resistance)}
        assert (
            unit["include_sha256"]
            == record["key"]["includes"]
            == {"r.inc": digest(resistance)}
        )
        assert (
            unit["input_sha256"]
            == record["key"]["inputs"]
            == {"extra.spice": digest((unit_dir / "extra.spice").read_bytes())}
        )
        assert unit["stdout_sha256"] == digest(b"ngspice-46 stub banner\n")
        assert unit["stderr_sha256"] == digest(b"")
        results.append(unit)
    first, second = results
    assert first["deck_sha256"] == second["deck_sha256"]
    assert first["include_sha256"] != second["include_sha256"]
    current = digest((unit_dir / "out/value").read_bytes())
    assert first["output_sha256"]["out/value"] != current
    assert second["output_sha256"]["out/value"] == current


@pytest.mark.parametrize("legacy", [False, True])
def test_resume_returns_only_previously_recorded_hashes(tmp_path, legacy):
    request = deck_request(tmp_path)
    first = run_local(tmp_path, request)["units"][0]
    record_path = tmp_path / "out" / first["id"] / "unit.json"
    if legacy:
        old = json.loads(record_path.read_text())
        for field in _HASH_FIELDS:
            old["result"].pop(field)
        record_path.write_text(json.dumps(old))
        (record_path.parent / "stdout.bin").write_bytes(b"changed later")
    resumed = _resume(tmp_path, request)["units"][0]
    assert resumed["resumed"] is True
    for field in _HASH_FIELDS:
        expected = (
            None
            if legacy and field in ("stdout_sha256", "stderr_sha256")
            else first[field]
        )
        assert resumed[field] == expected


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_changed_recorded_stream_reruns_unit(tmp_path, stream):
    request = deck_request(tmp_path)
    first = run_local(tmp_path, request)["units"][0]
    (tmp_path / "out" / first[stream]).write_bytes(b"changed after completion")
    assert [unit["resumed"] for unit in _resume(tmp_path, request)["units"]] == [
        False,
        True,
    ]


@pytest.mark.parametrize("completed", [True, False])
def test_failed_remote_job_uses_only_verified_completion_hashes(
    tmp_path, monkeypatch, completed
):
    request = remote_deck_request(tmp_path)
    install_fake_remote(monkeypatch, tmp_path)
    run_worker = remote_transport.run_remote_job

    def disconnect(**kwargs):
        report = run_worker(**kwargs)
        if not completed:
            (Path(report["outdir"]) / report["units"][0]["id"] / "unit.json").unlink()
        raise remote_transport.RemoteTransportError("connection closed")

    monkeypatch.setattr(remote_transport, "run_remote_job", disconnect)
    unit = run_local(tmp_path, request)["units"][0]
    assert unit["diagnostics"][0]["code"] == "remote_job_failed"
    assert unit["outputs"] == ["out/measure.raw"]
    unit_dir = tmp_path / "out" / unit["id"]
    if completed:
        recorded = json.loads((unit_dir / "unit.json").read_text())["result"]
        for field in _HASH_FIELDS:
            assert unit[field] == recorded[field]
        assert unit["stderr_sha256"] == digest(bytes(7))
    else:
        assert unit["output_sha256"] == {"out/measure.raw": None}
        assert all(unit[field] is None for field in _HASH_FIELDS[1:])


def test_legacy_fleet_report_without_a_record_keeps_null_hashes(tmp_path, monkeypatch):
    install_fake_batch(
        monkeypatch,
        _OldRunnerFleet({"state": "done", "exit_code": "0"}, damage=_no_record),
    )
    report = run_local(tmp_path, batch_deck_request(tmp_path))
    unit = report["units"][0]
    assert unit["status"] == "pass" and unit["outputs"] == ["out/measure.raw"]
    assert unit["output_sha256"] == {"out/measure.raw": None}
    assert all(unit[field] is None for field in _HASH_FIELDS[1:])
    assert unit["diagnostics"][-1] == {
        "severity": "warning",
        "code": _UNAVAILABLE,
        "message": "the runner reported no content hashes and its unit.json is "
        "missing from the collected tree: output_sha256, input_sha256, "
        "include_sha256, stdout_sha256 and stderr_sha256 are null in this row",
    }
    assert (report["passed"], report["errored"], report["status"]) == (2, 0, "pass")


def test_hashes_follow_staged_copies_when_source_changes(tmp_path, monkeypatch):
    request = deck_request(tmp_path)
    request["decks"] = request["decks"][:1]
    source = tmp_path / "extra.spice"
    staged_bytes = source.read_bytes()
    copy_unit_files = sim_decks._copy_unit_files

    def copy_then_edit_source(*args, **kwargs):
        copy_unit_files(*args, **kwargs)
        source.write_bytes(b"* subsequent revision")

    monkeypatch.setattr(sim_decks, "_copy_unit_files", copy_then_edit_source)
    unit = run_local(tmp_path, request)["units"][0]
    assert unit["input_sha256"] == {"extra.spice": digest(staged_bytes)}
    assert _resume(tmp_path, request)["units"][0]["resumed"] is False


def test_job_that_never_ran_has_no_completion_hashes(tmp_path, monkeypatch):
    fleet = _FakeFleet({"state": "failed", "exit_code": "1"}, fail_collect=True)
    install_fake_batch(monkeypatch, fleet)
    unit = run_local(tmp_path, batch_deck_request(tmp_path))["units"][0]
    assert unit["deck_sha256"] is None and unit["outputs"] == []
    assert unit["output_sha256"] == {"out/measure.raw": None}
    assert all(unit[field] is None for field in _HASH_FIELDS[1:])


@pytest.mark.parametrize("legacy", [False, True])
def test_timeout_recovers_recorded_hashes_and_leaves_partial_streams_unknown(
    tmp_path, monkeypatch, legacy
):
    def legacy_result(record):
        for field in _HASH_FIELDS:
            record["result"].pop(field)

    damage = {"cut": [timeout_fleet._cut_off]}
    if legacy:
        damage["done"] = [timeout_fleet._rewrite(legacy_result)]
    install_fake_batch(monkeypatch, timeout_fleet._KilledFleet(damage))
    report = run_local(tmp_path, timeout_fleet._request(tmp_path, ids=("done", "cut")))
    done, cut = report["units"]
    assert done["status"] == "pass"
    assert done["input_sha256"] == done["include_sha256"] == {}
    assert done["output_sha256"] == {"out/measure.raw": digest(timeout_fleet._RAW)}
    assert done["stdout_sha256"] == (None if legacy else digest(timeout_fleet._BANNER))
    assert done["stderr_sha256"] == (None if legacy else digest(b""))
    assert cut["stdout_partial"] and cut["stderr_partial"]
    assert cut["output_sha256"] == {"out/measure.raw": None}
    assert all(cut[field] is None for field in _HASH_FIELDS[1:])


def test_missing_stream_at_completion_has_null_digest(tmp_path):
    request = deck_request(tmp_path)
    stub = Path(request["options"]["ngspice_binary"])
    stub.write_text(
        "#!/usr/bin/env python3\n"
        "import os, sys\n"
        "if '-b' in sys.argv: os.remove('stdout.bin')\n"
        "print('ngspice-46 stub banner')\n"
    )
    unit = run_local(tmp_path, request)["units"][0]
    assert unit["stdout_sha256"] is None
    assert unit["stderr_sha256"] == digest(b"")
    record = tmp_path / "out" / unit["id"] / "unit.json"
    assert json.loads(record.read_text())["result"] == unit


def test_timeout_discards_malformed_recorded_closure(tmp_path, monkeypatch):
    def damage(record):
        record["key"]["includes"] = ["r.inc"]

    install_fake_batch(
        monkeypatch,
        timeout_fleet._KilledFleet({"done": [timeout_fleet._rewrite(damage)]}),
    )
    unit = run_local(tmp_path, timeout_fleet._request(tmp_path, ids=("done",)))[
        "units"
    ][0]
    assert unit["diagnostics"][0]["code"] == "batch_job_timeout"
    assert unit["include_sha256"] is None and unit["stdout_partial"]


# --------------------------------------------------------------------------- #
# A units[] row and the unit's unit.json (issue #11510)
# --------------------------------------------------------------------------- #

_DOC = Path(__file__).resolve().parents[1] / "docs" / "cli" / "sim.md"


def _row_v_record_section() -> str:
    """The doc's statement of how a report row relates to ``unit.json``,
    from its heading up to the next one."""
    text = _DOC.read_text(encoding="utf-8")
    start = text.index("### A unit's report row and its `unit.json`")
    return text[start : text.index("\n### ", start)]


def _read_record(tmp_path, unit):
    return json.loads((tmp_path / "out" / unit["id"] / "unit.json").read_text())


def _differences(row, record):
    """(fields only the row carries, shared fields whose values differ)."""
    result = record["result"]
    return sorted(set(row) - set(result)), sorted(
        field for field in row.keys() & result.keys() if row[field] != result[field]
    )


def _local_row(tmp_path, monkeypatch):
    return run_local(tmp_path, deck_request(tmp_path))["units"][0]


def _batch_row(tmp_path, monkeypatch, fleet=None):
    install_fake_batch(
        monkeypatch, fleet or _FakeFleet({"state": "done", "exit_code": "0"})
    )
    return run_local(tmp_path, batch_deck_request(tmp_path))["units"][0]


def _older_runner_row(tmp_path, monkeypatch):
    return _batch_row(
        tmp_path, monkeypatch, _OldRunnerFleet({"state": "done", "exit_code": "0"})
    )


def _run_then_age_record(tmp_path):
    """Run one unit locally, then make its record predate the hashes."""
    request = deck_request(tmp_path)
    row = _local_row(tmp_path, None)
    _age_record(tmp_path / "out" / row["id"])
    return request, _read_record(tmp_path, row)


def _resumed_row(tmp_path, monkeypatch, legacy=False):
    if legacy:
        request, _ = _run_then_age_record(tmp_path)
    else:
        request = deck_request(tmp_path)
        _local_row(tmp_path, None)
    return _resume(tmp_path, request)["units"][0]


def _grade(request, row):
    report = {"units": [dict(row)], "status": "pass", "environment": {}}
    sim_decks_collect.grade(report, {**request, "options": {"require_pdk_match": True}})
    return report["units"][0]


def _graded_row(tmp_path, monkeypatch):
    request = deck_request(tmp_path)
    return _grade(request, _local_row(tmp_path, None))


def _failed_remote_row(tmp_path, monkeypatch):
    install_fake_remote(monkeypatch, tmp_path)
    run_worker = remote_transport.run_remote_job

    def disconnect(**kwargs):
        run_worker(**kwargs)
        raise remote_transport.RemoteTransportError("connection closed")

    monkeypatch.setattr(remote_transport, "run_remote_job", disconnect)
    return run_local(tmp_path, remote_deck_request(tmp_path))["units"][0]


#: case -> (row builder, (fields only the row carries, shared fields whose
#: values differ)) against the ``unit.json`` beside the row, as the doc
#: states each. The older-runner fake ages the record too, as a runner that
#: reports no hash fields records none; the digests an aged record still
#: holds are asserted in the older-runner tests.
_ROW_VS_RECORD = {
    "local_run": (_local_row, ([], [])),
    "batch_run": (_batch_row, ([], [])),
    "older_runner": (_older_runner_row, (sorted(_HASH_FIELDS), [])),
    "resumed": (_resumed_row, (["resumed"], [])),
    "resumed_older_record": (
        lambda tmp_path, monkeypatch: _resumed_row(tmp_path, monkeypatch, legacy=True),
        (sorted([*_HASH_FIELDS, "resumed"]), []),
    ),
    "graded": (_graded_row, ([], ["diagnostics", "status"])),
    "failed_remote": (
        _failed_remote_row,
        (
            [],
            [
                "deck_sha256",
                "diagnostics",
                "duration_s",
                "engine_version",
                "exit_code",
                "status",
            ],
        ),
    ),
}


@pytest.mark.parametrize("case", sorted(_ROW_VS_RECORD))
def test_row_v_record_differences_are_the_documented_ones(tmp_path, monkeypatch, case):
    build, expected = _ROW_VS_RECORD[case]
    row = build(tmp_path, monkeypatch)
    assert _differences(row, _read_record(tmp_path, row)) == expected


def test_older_runner_row_carries_its_verified_record_digests(tmp_path, monkeypatch):
    row = _older_runner_row(tmp_path, monkeypatch)
    record = _read_record(tmp_path, row)
    unit_dir = tmp_path / "out" / row["id"]
    assert record["output_sha256"] == {
        "out/measure.raw": digest((unit_dir / "out/measure.raw").read_bytes())
    }
    assert record["key"]["includes"] == {
        name: digest((unit_dir / name).read_bytes())
        for name in record["key"]["includes"]
    }
    assert row["output_sha256"] == {
        name: record["output_sha256"].get(name)
        for name in [*row["outputs"], *row["missing_outputs"]]
    }
    assert row["input_sha256"] == record["key"]["inputs"]
    assert row["include_sha256"] == record["key"]["includes"]
    assert row["stdout_sha256"] is row["stderr_sha256"] is None
    assert _UNAVAILABLE not in [d["code"] for d in row["diagnostics"]]
    assert row["status"] == "pass"


def test_resume_of_an_older_record_projects_its_digests_and_leaves_it_alone(tmp_path):
    request, old = _run_then_age_record(tmp_path)
    row = _resume(tmp_path, request)["units"][0]
    path = tmp_path / "out" / row["id"] / "unit.json"
    assert json.loads(path.read_text()) == old
    assert row["output_sha256"] == old["output_sha256"]
    assert row["input_sha256"] == old["key"]["inputs"]
    assert row["include_sha256"] == old["key"]["includes"]
    assert row["stdout_sha256"] is row["stderr_sha256"] is None


def test_grading_leaves_the_record_as_the_engine_wrote_it(tmp_path):
    request = deck_request(tmp_path)
    row = _local_row(tmp_path, None)
    path = tmp_path / "out" / row["id"] / "unit.json"
    before = path.read_bytes()
    graded = _grade(request, row)
    assert graded["status"] == "error"
    assert graded["diagnostics"][-1]["code"] == "pdk_stamp_not_comparable"
    assert path.read_bytes() == before


def test_doc_names_each_case_and_the_fields_it_changes():
    section = _row_v_record_section()
    for case, (_, (row_only, changed)) in _ROW_VS_RECORD.items():
        for field in (*row_only, *changed):
            assert field in section, f"{case}: {field}"
    for phrase in (
        "**is** that `result`",
        "not a contract",
        "before `0.10.11`",
        "`key.inputs`",
        "`key.includes`",
        "`unverified_files`",
        "`pdk_stamp_mismatch`",
        "`pdk_stamp_not_comparable`",
        "`remote_job_failed`",
        "not rewritten",
        f"`{_UNAVAILABLE}`",
    ):
        assert phrase in section, phrase
