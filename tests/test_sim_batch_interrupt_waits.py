"""SIGINT/SIGTERM (issue #11158) inside the waits that do not launch anything:
the fleet status read of a capacity backoff (issue #11399) and the wait on a
recorded job that a deck ``--resume`` follows (issue #10669). No cloud call is
made.
"""

from __future__ import annotations

import os
import signal
import threading

import pytest

from klayout_tools import sim_batch as sb
from klayout_tools.sim_batch_contract import BatchClientInterrupted
from test_sim_batch import _config, _FakeClock
from test_sim_batch_headroom import HOLD
from test_sim_batch_headroom import _Fleet as _HeadroomFleet
from test_sim_decks_resume_running_job import (
    DONE,
    _codes,
    _request,
    _run,
    install_fleet,
)

pytestmark = pytest.mark.skipif(os.name != "posix", reason="posix signals")

SIGNALS = [signal.SIGINT, signal.SIGTERM]


@pytest.fixture(autouse=True)
def harmless_signals():
    """A signal that misses the handler under test must not end pytest."""
    previous = {num: signal.signal(num, lambda *_: None) for num in SIGNALS}
    yield
    for num, handler in previous.items():
        signal.signal(num, handler)


@pytest.mark.parametrize("signum", SIGNALS)
def test_a_signal_during_a_headroom_read_ends_the_launch(tmp_path, signum):
    class _Signalled(_HeadroomFleet):
        def __call__(self, argv, timeout_s):
            if argv[1:3] == ["status", "--json"]:
                signal.raise_signal(signum)
            return super().__call__(argv, timeout_s)

    clock = _FakeClock()
    fleet = _Signalled(clock, refused=2, status=[HOLD])

    with pytest.raises(BatchClientInterrupted):
        sb.launch_single_job(
            _config(tmp_path, capacity_wait_s=600.0, image_profile="sim"),
            "job-1",
            runner=fleet,
            sleep=clock.sleep,
            monotonic=clock.monotonic,
            jitter=lambda: 1.0,
        )

    assert fleet.launches["job-1"] == 2  # none after the signal


@pytest.mark.parametrize("signum", SIGNALS)
def test_a_signal_ends_the_wait_on_the_jobs_a_resume_follows(
    monkeypatch, tmp_path, tmp_path_factory, capsys, signum
):
    fleet = install_fleet(monkeypatch, tmp_path_factory.mktemp("uploads"))
    path = _request(tmp_path, max_units_per_job=2)
    fleet.decks = {"d1": "running", "d3": "running"}
    _run(path, resume=False)
    running = list(fleet.launched)
    fleet.new_jobs()
    capsys.readouterr()
    once = threading.Lock()

    def poll(config, job_id, *, sleep=None, **kwargs):
        if sleep is None:  # nothing could end this wait
            return dict(DONE)
        if once.acquire(blocking=False):
            signal.pthread_kill(threading.main_thread().ident, signum)
        for _ in range(200):
            sleep(0.05)
        raise sb.BatchPollTimeout("gave up", last_state="running")

    monkeypatch.setattr(sb, "poll_status", poll)
    report = _run(path)

    assert _codes(report) == {"batch_client_interrupted"}
    assert report["environment"]["remote"]["interrupted"] is True
    assert fleet.new_jobs() == []
    err = capsys.readouterr().err
    for job_id in running:
        assert job_id in err
