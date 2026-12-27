"""``--resume`` is refused on a detached deck-list run."""

from unittest.mock import Mock

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch as sb
from test_sim_decks_batch_split import _request, _run
from test_sim_decks_split_submit import (
    _no_host_fleet_config,  # noqa: F401
)

pytestmark = pytest.mark.usefixtures("_no_host_fleet_config")


@pytest.mark.parametrize(
    ("detached", "message"),
    [
        ({"submit_only": True}, "--submit-only cannot be combined with --resume"),
        (
            {"attach_job_id": "klt-sim-deadbeef"},
            "--resume/options.resume cannot be combined with --submit-only or --attach",
        ),
    ],
)
def test_resume_is_refused_on_a_detached_run_before_any_command(
    tmp_path, monkeypatch, detached, message
):
    monkeypatch.setattr(sb, "submit_job", Mock(side_effect=AssertionError("upload")))
    monkeypatch.setattr(sb, "_run_subprocess", Mock(side_effect=AssertionError("ran")))

    with pytest.raises(sim.SimError, match=message):
        _run(tmp_path, _request(tmp_path), resume=True, **detached)
