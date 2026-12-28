"""``klt sim --batch-set --dry-run`` never contacts the fleet (issue #5012)."""

import json

import pytest

from klayout_tools.cli import main
from klayout_tools.sim_errors import SimError
from test_sim_batch import _write_set
from test_sim_batch_set_forwarding import _patch_set_run


def test_batch_set_dry_run_submits_nothing(tmp_path, monkeypatch, capsys):
    calls = []
    _patch_set_run(monkeypatch, lambda path, **kw: calls.append(path))
    paths = _write_set(tmp_path, 2)
    out = tmp_path / "out"

    code = main(
        ["sim", "--batch-set", *paths, "--dry-run", "-o", str(out), "--format", "json"]
    )

    assert code == 0
    assert calls == []
    assert not (out / "set-manifest.json").exists()
    payload = json.loads(capsys.readouterr().out)
    report = payload.get("data", payload)
    assert report["dry_run"] is True
    assert report["submitted"] == 0
    assert [r["status"] for r in report["requests"]] == ["dry_run", "dry_run"]


def test_batch_set_dry_run_runs_preflight(tmp_path, monkeypatch, capsys):
    from klayout_tools import sim_set

    seen = []
    paths = _write_set(tmp_path, 2)
    report = sim_set.run_sim_set(
        paths,
        dry_run=True,
        outdir=str(tmp_path / "out"),
        preflight=lambda path, **kw: seen.append(path),
    )

    assert seen == paths
    assert report["dry_run"] is True


def test_mixed_set_reports_member_plans_in_order(tmp_path, monkeypatch, capsys):
    import jsonschema

    from klayout_tools import sim_batch
    from test_sim_batch import SET_SCHEMA_PATH, _write_body
    from test_sim_batch_set_preflight import _member
    from test_sim_decks import batch_deck_request, write_request

    def unexpected_transport(*args, **kwargs):
        raise AssertionError("dry-run plan contacted the fleet")

    monkeypatch.setattr(sim_batch, "_run_subprocess", unexpected_transport)
    _write_body(tmp_path)
    corner = _member(tmp_path, "corner", timeout_s=1800, hosts=2, check="warn")
    deck_request = batch_deck_request(tmp_path)
    deck_request["batch"].update(job_ceiling_check="warn", max_units_per_job=1)
    deck = str(write_request(tmp_path, deck_request))
    commands = tmp_path / "commands.json"
    commands.write_text(json.dumps({"commands": [{"id": "a"}, {"id": "b"}]}))
    paths = [corner, deck, str(commands)]
    out = tmp_path / "out"
    args = ["sim", "--batch-set", *paths, "--dry-run", "-o", str(out)]

    assert main([*args, "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    jsonschema.validate(report, json.loads(SET_SCHEMA_PATH.read_text()))
    assert (report["status"], report["dry_run"], report["submitted"]) == (
        "pass",
        True,
        0,
    )
    assert [r["request"] for r in report["requests"]] == paths
    assert [r["status"] for r in report["requests"]] == ["dry_run"] * 3
    plans = [r["plan"] for r in report["requests"]]
    assert [(p["unit_count"], p["shard_count"]) for p in plans] == [
        (3, 2),
        (2, 2),
        (2, 1),
    ]
    (warning,) = plans[0]["warnings"]
    assert "3720s" in warning and "3600s" in warning
    assert plans[1]["warnings"] == plans[2]["warnings"] == []

    assert main([*args, "--format", "text"]) == 0
    text = capsys.readouterr().out
    for path, plan in zip(paths, plans, strict=True):
        units, shards = plan["unit_count"], plan["shard_count"]
        assert f"{path}  [dry_run]\n    {units} unit(s) in {shards} shard(s)" in text
    assert f"warning: {warning}" in text
    assert not out.exists()


def test_malformed_members_refuse_entire_dry_run(tmp_path, capsys):
    from test_sim_batch import _write_body
    from test_sim_batch_set_preflight import _member

    _write_body(tmp_path)
    valid = _member(tmp_path, "valid")
    first, second = tmp_path / "first.json", tmp_path / "second.json"
    first.write_text("{")
    second.write_text("{}")
    out = tmp_path / "out"
    args = [
        "sim",
        "--batch-set",
        valid,
        str(first),
        str(second),
        "--dry-run",
        "-o",
        str(out),
        "--format",
        "json",
    ]
    assert main(args) == 1
    captured = capsys.readouterr()
    assert not captured.out
    error = json.loads(captured.err)["error"]
    assert error["code"] == "batch_set_preflight_failed"
    assert str(first) in error["message"] and str(second) in error["message"]
    assert not out.exists()


def test_deck_cap_and_ceiling_warnings(tmp_path):
    from klayout_tools.sim_set import run_sim_set
    from test_sim_decks import batch_deck_request, write_request

    request = batch_deck_request(tmp_path)
    request["batch"].update(max_job_seconds=200, job_ceiling_check="warn")
    for deck in request["decks"]:
        deck["timeout_s"] = 60
    path = str(write_request(tmp_path, request))
    unsplit = run_sim_set([path], dry_run=True)["requests"][0]["plan"]
    assert unsplit["shard_count"] == 1
    (warning,) = unsplit["warnings"]
    assert "240s" in warning

    split = run_sim_set([path], dry_run=True, max_units_per_job=1)
    assert split["requests"][0]["plan"] == {
        "unit_count": 2,
        "shard_count": 2,
        "warnings": [],
    }

    request["batch"].update(job_timeout_s=45, job_ceiling_check="enforce")
    path = str(write_request(tmp_path, request))
    bounded = run_sim_set([path], dry_run=True)["requests"][0]["plan"]
    (advisory,) = bounded["warnings"]
    assert "decks[] unit" in advisory and "45s" in advisory
    # A cap cannot be combined with "enforce". The preflight refuses the
    # member, as its launch does (#10375).
    with pytest.raises(SimError) as refused:
        run_sim_set([path], dry_run=True, max_units_per_job=1)
    assert refused.value.code == "batch_set_preflight_failed"
    assert "batch_max_units_per_job_invalid" in str(refused.value)
