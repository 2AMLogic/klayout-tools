"""Unit rows in deck-list and command-list text reports."""

import json

from klayout_tools.cli import main, sim_cmd
from test_sim_decks import deck_request, write_request


def _unit_fields():
    return {
        "exit_code": "0\t",
        "stdout": "café/\nstdout.bin",
        "diagnostics": [
            {"severity": "info\x1b", "code": "a\rb", "message": "one\ntwo"},
            {"severity": "info", "code": "ok", "message": "finished"},
        ],
    }


_DIAGNOSTIC_ROWS = [
    r"    diagnostic: info\x1b a\rb - one\ntwo",
    "    diagnostic: info ok - finished",
]


def test_resumed_deck_keeps_unit_fields_on_their_rows(tmp_path, capsys):
    request = deck_request(tmp_path, decks=[{"id": "u1", "deck": "deck.spice"}])
    outdir = tmp_path / "out"
    args = ["sim", str(write_request(tmp_path, request)), "-o", str(outdir)]
    assert main([*args, "--format", "text"]) == 0
    record_path = outdir / "u1" / "unit.json"
    record = json.loads(record_path.read_text())
    duration = record["result"]["duration_s"]
    assert capsys.readouterr().out.splitlines()[-1] == (
        f"  u1 [pass] exit=0 duration={duration}s  u1/stdout.bin"
    )
    fields = {**_unit_fields(), "duration_s": "0.25\r"}
    record["result"].update(fields)
    record_path.write_text(json.dumps(record))

    assert main([*args, "--resume", "--format", "text"]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "mode: decks",
        "status: pass",
        "units: 1  passed: 1  errored: 0  timed_out: 0",
        "engine: ngspice 46",
        f"outdir: {outdir}",
        "resume: skipped 1 complete unit(s)",
        r"  u1 [pass] (resumed) exit=0\t duration=0.25\rs  café/\nstdout.bin",
        *_DIAGNOSTIC_ROWS,
    ]

    assert main([*args, "--resume", "--format", "json"]) == 0
    (unit,) = json.loads(capsys.readouterr().out)["units"]
    assert unit["resumed"] is True
    assert {key: unit[key] for key in fields} == fields


def test_command_list_unit_rows(tmp_path, capsys, monkeypatch):
    unit = {"id": "u1", "status": "pass", "missing_outputs": [], **_unit_fields()}
    skipped = {
        "id": "u2",
        "status": "error",
        "exit_code": None,
        "stdout": "u2/stdout.bin",
        "missing_outputs": ["a.txt", "b.txt"],
        "diagnostics": [],
    }
    report = {
        "mode": "commands",
        "status": "error",
        "unit_count": 2,
        "passed": 1,
        "errored": 1,
        "timed_out": 0,
        "environment": {"remote": {"provider": "batch", "job_id": "job-1"}},
        "units": [unit, skipped],
    }
    monkeypatch.setattr(sim_cmd, "run_sim", lambda *args, **kwargs: report)
    args = ["sim", str(tmp_path / "request.json"), "-o", str(tmp_path)]
    assert main([*args, "--format", "text"]) == 4
    assert capsys.readouterr().out.splitlines() == [
        "mode: commands",
        "status: error",
        "units: 2  passed: 1  errored: 1  timed_out: 0",
        f"outdir: {tmp_path}",
        "remote: batch job job-1",
        r"  u1 [pass] exit=0\t  café/\nstdout.bin",
        *_DIAGNOSTIC_ROWS,
        "  u2 [error] exit=-  u2/stdout.bin",
        "    missing outputs: a.txt, b.txt",
    ]

    assert main([*args, "--format", "json"]) == 4
    rendered = json.loads(capsys.readouterr().out)["units"][0]
    for key, value in _unit_fields().items():
        assert rendered[key] == value
