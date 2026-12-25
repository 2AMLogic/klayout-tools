"""A cap turns an over-ceiling deck list from a warning into a refusal
(issue #11105).

Lives beside ``tests/test_sim_decks_batch_ceiling.py`` rather than inside it:
that module sits near the file-size ratchet's hard limit. Same fake fleet as
``tests/test_sim_decks.py`` -- nothing here touches AWS or S3.
"""

from __future__ import annotations

import pytest

from klayout_tools import sim_batch as sb
from klayout_tools.sim import SimError
from test_sim_decks import _FakeFleet
from test_sim_decks_batch_ceiling import _DONE, _deck_batch, _install_async, _run_async

#: ``batch_deck_request`` holds two decks (30 s and the 120 s default), so its
#: bound is 270 s against this 200 s ceiling, and a cap of 2 or more leaves it
#: as that one over-ceiling slice.
_CAPPED_OVER_CEILING = {"job_ceiling_check": "warn", "max_job_seconds": 200}


@pytest.mark.parametrize(
    ("via", "cap"),
    [
        ("none", None),
        ("flag", 2),
        ("flag", 20),
        ("request", 2),
        ("request", 20),
    ],
    ids=[
        "no-cap",
        "flag-cap-equals-decks",
        "flag-cap-above-decks",
        "request-cap-equals-decks",
        "request-cap-above-decks",
    ],
)
def test_an_over_ceiling_deck_list_warns_uncapped_but_a_cap_makes_it_refused(
    tmp_path, monkeypatch, capsys, via, cap
):
    """Issue #11105: under the default ``warn`` an over-ceiling deck list is
    warned about and submitted, but a cap takes the split branch, which
    refuses any over-ceiling slice whatever ``job_ceiling_check`` says -- even
    a cap at least the deck count, which leaves the list as that same single
    slice. A cap slices by count; it never sizes slices by time."""
    request = _deck_batch(tmp_path, **_CAPPED_OVER_CEILING)
    overrides = {}
    if via == "request":
        request["batch"]["max_units_per_job"] = cap
    elif via == "flag":
        overrides["max_units_per_job"] = cap
    fleet = _FakeFleet(dict(_DONE))
    calls = _install_async(monkeypatch, fleet)
    if cap is None:
        report = _run_async(tmp_path, request, **overrides)
        assert report["status"] == "pass"
        assert calls == ["submit", "launch", "poll", "collect"]
        ceiling = report["environment"]["remote"]["job_ceiling"]
        assert ceiling["exceeds_ceiling"] is True
        assert ceiling["check"] == "warn"
        assert "split" not in ceiling
        assert f"klt sim: warning: {ceiling['warning']}" in capsys.readouterr().err
        return
    with pytest.raises(SimError) as err:
        _run_async(tmp_path, request, **overrides)
    assert err.value.code == sb.BATCH_JOB_CEILING_CODE
    assert "refused before submission" in str(err.value)
    assert "whole-job ceiling of 200s" in str(err.value)
    assert fleet.specs == {}
    assert calls == []
    assert not (tmp_path / "out").exists()
