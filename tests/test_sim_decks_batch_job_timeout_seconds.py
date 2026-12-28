"""A deck list's ``batch`` job is walled at the bound its ceiling assessed
(issue #8993): ``job.json``'s ``timeout_seconds`` carries the stated
``batch.job_timeout_s`` (issue #5544) when given -- looser or tighter than
the serial bound -- and the serial bound otherwise; in both cases it is the
bound ``environment.remote.job_ceiling.job_bound_s`` reports.

Same fake fleet as ``tests/test_sim_decks.py``: nothing is submitted, no
network is touched, and the fake runs the staged worker request through the
real local worker.
"""

from __future__ import annotations

import pytest

from test_sim_decks import (
    _FakeFleet,
    batch_deck_request,
    install_fake_batch,
    run_local,
    write_stub_engine,
)

_DONE = {"state": "done", "exit_code": "0"}


@pytest.mark.parametrize(
    ("deck_timeout_s", "job_timeout_s", "expected_s"),
    [
        (30, None, 30 + 30 + 120),
        (30, 3400, 3400),
        (30, 100, 100),
        (9000, 3400, 3400),
    ],
    ids=["unset", "stated-looser", "stated-tighter", "serial-over-ceiling"],
)
def test_deck_job_timeout_seconds_is_the_bound_its_ceiling_assessed(
    tmp_path, monkeypatch, deck_timeout_s, job_timeout_s, expected_s
):
    write_stub_engine(tmp_path)
    request = batch_deck_request(tmp_path)
    for unit in request["decks"]:
        unit["timeout_s"] = deck_timeout_s
    if job_timeout_s is not None:
        request["batch"]["job_timeout_s"] = job_timeout_s
    fleet = install_fake_batch(monkeypatch, _FakeFleet(dict(_DONE)))
    report = run_local(tmp_path, request, outdir="out")
    assert report["status"] == "pass"
    assert report["backend"] == "batch"
    ceiling = report["environment"]["remote"]["job_ceiling"]
    assert ceiling["exceeds_ceiling"] is False
    assert ceiling["job_bound_s"] == expected_s
    assert fleet.spec.timeout_seconds == expected_s
    assert fleet.spec.to_job_json()["timeout_seconds"] == expected_s
