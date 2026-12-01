"""End-to-end wiring of the XSPICE bridge width pre-flight (issue #8279):
both ``klt sim`` request paths refuse an over-wide bridge card before any
engine spawn or S3 write, on every backend, ``--dry-run``, ``--submit-only``
and the ``--batch-set`` preflight included. The scan itself is covered by
``tests/test_sim_xspice_bridge.py``; no engine ever runs here.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_decks as sd
from klayout_tools import sim_xspice_bridge as xb
from klayout_tools.cli import main
from klayout_tools.sim import SimError
from klayout_tools.sim_batch_plan import preflight_batch_request
from test_sim_decks import batch_deck_request, deck_request, write_request

FAKE_BUCKET = "fake-batch-jobs-000000000000"
CORNERS = {"process": ["TYP"]}


def _nodes(prefix: str, count: int) -> str:
    return " ".join(f"{prefix}{index}" for index in range(count))


def _card(count: int) -> str:
    return (
        f".model d2a dac_bridge(out_low=0 out_high=1.8)\n"
        f"adac [{_nodes('d', count)}] [{_nodes('a', count)}] d2a\n"
    )


def _wide_deck(count: int = 160) -> str:
    return "* caller-composed deck\n" + _card(count)


def _write(path: Path, text: str) -> str:
    path.write_text(text, encoding="utf-8")
    return str(path)


# --------------------------------------------------------------------------- #
# End to end: corner requests refuse before any engine call or S3 write
# --------------------------------------------------------------------------- #


@pytest.fixture(autouse=True)
def _batch_env(monkeypatch):
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    monkeypatch.delenv(sb.PROVISION_SCRIPT_ENV, raising=False)
    monkeypatch.delenv(sb.BUCKET_ENV, raising=False)
    monkeypatch.delenv(sim.BACKEND_ENV, raising=False)


def _corner_request(tmp_path: Path, netlist: str, **extra) -> str:
    _write(tmp_path / "body.spice", netlist)
    _write(tmp_path / "corner.lib", "* lib\n")
    (tmp_path / "prov.sh").write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    (tmp_path / "prov.sh").chmod(0o755)
    request: dict = {
        "netlist": "body.spice",
        "analysis": {"kind": "op"},
        "models": {"lib": "corner.lib"},
        "corners": CORNERS,
        "batch": {
            "bucket": FAKE_BUCKET,
            "region": "us-east-1",
            "provision_script_path": str(tmp_path / "prov.sh"),
        },
    }
    request.update(extra)
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    return str(path)


@pytest.fixture
def no_spawn(monkeypatch):
    def explode(*args, **kwargs):
        raise AssertionError("the pre-flight must refuse before any engine call")

    monkeypatch.setattr(sim.subprocess, "run", explode)
    monkeypatch.setattr(sim.subprocess, "Popen", explode)
    monkeypatch.setattr(sd.subprocess, "run", explode)
    monkeypatch.setattr(sd.subprocess, "Popen", explode)


@pytest.fixture
def no_batch_calls(monkeypatch):
    calls: list[str] = []
    for name in ("submit_job", "launch_job", "poll_status", "collect_outputs"):
        monkeypatch.setattr(sb, name, lambda *a, _n=name, **k: calls.append(_n))
    return calls


@pytest.mark.parametrize(
    "invoke",
    [
        pytest.param(lambda path: sim.run_sim(path, backend="local"), id="local"),
        pytest.param(lambda path: sim.run_sim(path, dry_run=True), id="dry-run"),
        pytest.param(
            lambda path: sim.run_sim(path, backend="batch", submit_only=True),
            id="submit-only",
        ),
        pytest.param(preflight_batch_request, id="batch-set-preflight"),
    ],
)
def test_corner_request_is_refused_before_any_engine_or_batch_call(
    tmp_path, no_spawn, no_batch_calls, invoke
):
    path = _corner_request(tmp_path, _card(160))
    with pytest.raises(SimError) as raised:
        invoke(path)
    assert raised.value.code == xb.XSPICE_BRIDGE_WIDTH_CODE
    message = str(raised.value)
    assert str(tmp_path / "body.spice") in message
    assert "A-card 'adac' uses dac_bridge model 'd2a' with a 160-node vector" in message
    assert no_batch_calls == []


def test_corner_request_at_the_bound_dry_runs_clean(tmp_path, no_spawn):
    path = _corner_request(tmp_path, _card(128))
    assert sim.run_sim(path, dry_run=True)["status"] == "valid"


def test_corner_request_with_xyce_is_not_refused(tmp_path, no_spawn):
    path = _corner_request(tmp_path, _card(456), engine="xyce")
    assert sim.run_sim(path, dry_run=True)["status"] == "valid"


def test_cli_dry_run_emits_the_coded_error_envelope(tmp_path, capsys, no_spawn):
    path = _corner_request(tmp_path, _card(160))
    code = main(["sim", path, "--dry-run", "--format", "json"])
    assert code == 1
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == xb.XSPICE_BRIDGE_WIDTH_CODE
    assert "'adac'" in payload["error"]["message"]


# --------------------------------------------------------------------------- #
# End to end: deck-list requests refuse before any engine call or S3 write
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "invoke",
    [
        pytest.param(lambda path: sim.run_sim(path, backend="local"), id="local"),
        pytest.param(lambda path: sim.run_sim(path, dry_run=True), id="dry-run"),
        pytest.param(
            lambda path: sim.run_sim(path, backend="batch", submit_only=True),
            id="submit-only",
        ),
        pytest.param(preflight_batch_request, id="batch-set-preflight"),
    ],
)
def test_deck_request_is_refused_before_any_engine_or_batch_call(
    tmp_path, no_spawn, no_batch_calls, invoke
):
    request = batch_deck_request(tmp_path)
    (tmp_path / "deck.spice").write_text(_wide_deck(456), encoding="utf-8")
    path = str(write_request(tmp_path, request))
    with pytest.raises(SimError) as raised:
        invoke(path)
    assert raised.value.code == xb.XSPICE_BRIDGE_WIDTH_CODE
    assert "deck unit 'tt_27c', deck.spice: A-card 'adac'" in str(raised.value)
    assert "456-node vector" in str(raised.value)
    assert no_batch_calls == []


def test_deck_request_at_the_bound_still_dry_runs(tmp_path, no_spawn):
    request = deck_request(tmp_path)
    (tmp_path / "deck.spice").write_text(
        "* caller-composed deck\n" + _card(128), encoding="utf-8"
    )
    report = sim.run_sim(str(write_request(tmp_path, request)), dry_run=True)
    assert report["status"] == "valid"
    assert report["unit_count"] == len(request["decks"])


def test_deck_request_via_plan_deck_units_is_refused(tmp_path):
    request = deck_request(tmp_path)
    (tmp_path / "deck.spice").write_text(_wide_deck(160), encoding="utf-8")
    with pytest.raises(SimError) as raised:
        sd.plan_deck_units(request, request_dir=str(tmp_path))
    assert raised.value.code == xb.XSPICE_BRIDGE_WIDTH_CODE


def test_cli_deck_dry_run_emits_the_coded_error_envelope(tmp_path, capsys, no_spawn):
    request = deck_request(tmp_path)
    (tmp_path / "deck.spice").write_text(_wide_deck(160), encoding="utf-8")
    path = str(write_request(tmp_path, request))
    code = main(["sim", path, "--dry-run", "--format", "json"])
    assert code == 1
    payload = json.loads(capsys.readouterr().err)
    assert payload["error"]["code"] == xb.XSPICE_BRIDGE_WIDTH_CODE
