"""Deck thread-pin evidence in the outputs of a batch job."""

from pathlib import Path

import pytest

from helpers.batch_memory_fakes import install_fake_batch
from klayout_tools import sim_decks_thread_pin as pin
from klayout_tools.sim_decks_collect_outputs import read_job_identity
from test_sim_decks import _FakeFleet, batch_deck_request, run_local


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        ('{"status": "forwarded", "reason": null}', ("forwarded", None)),
        ('{"status": "unpinned", "reason": "made up"}', ("unpinned", None)),
        ('{"status": "made up", "reason": null}', None),
        ('{"status": "forwarded"}', None),
        ("[1]", None),
        ("not json", None),
    ],
)
def test_the_marker_file_is_read_as_untrusted(tmp_path, content, expected):
    (tmp_path / pin.MARKER_FILENAME).write_text(content, encoding="utf-8")
    read = read_job_identity(str(tmp_path), {"decks": []}).get("deck_thread_pin")
    assert (read and (read["status"], read["reason"])) == expected


def test_old_runner_killed_after_forwarding_leaves_only_its_pin_marker(
    tmp_path, monkeypatch
):
    class TimedOutFleet(_FakeFleet):
        def collect(self, config, job_id, local_dir, **kwargs):
            (Path(local_dir) / pin.MARKER_FILENAME).write_text(
                '{"status": "forwarded", "reason": null}', encoding="utf-8"
            )

    install_fake_batch(
        monkeypatch, TimedOutFleet({"state": "timeout", "exit_code": "124"})
    )
    report = run_local(tmp_path, batch_deck_request(tmp_path))
    remote = report["environment"]["remote"]
    assert remote["state"] == "timeout"
    assert remote["deck_thread_pin"] == {"status": "forwarded", "reason": None}
    assert remote["worker_environment"]["threads_per_worker"] is None
    assert remote["worker_environment"]["ngspice_init"] is None
