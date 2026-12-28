"""`crossings_pulse_width` as a batch runner feature (issue #9115).

`crossings.reduce: ["pulse_width"]` and `crossings.value_from:
"pulse_width.max"` reach the worker verbatim, so a fleet runner that
predates them must be refused before anything is launched. The worker-side
probe (a same-release CLI that accepts `period.mean` but rejects the new
selector) is covered beside the other crossings selectors in
``tests/test_sim_batch_runner_features.py``.

A new file (not that one) because it sits at its file-size ratchet ceiling;
every helper is imported from ``tests/test_sim_batch.py``, the way that file
does.
"""

from __future__ import annotations

import pytest

from klayout_tools import sim
from klayout_tools import sim_batch as sb
from test_sim_batch import (
    _config,
    _image,
    _pin_client_version,
    _publish_manifest,
)

_BODY = {"signal": "v(x)", "level": 0.5}


def _request(**crossings) -> dict:
    return {"measurements": [{"name": "d", "crossings": {**_BODY, **crossings}}]}


#: The two spellings that ask a worker for pulse width.
_PULSE_WIDTH_REQUESTS = [
    _request(reduce=["pulse_width"]),
    _request(value_from="pulse_width.max"),
]


@pytest.mark.parametrize("document", _PULSE_WIDTH_REQUESTS)
def test_crossings_pulse_width_is_a_registered_mandatory_runner_feature(document):
    """#9115: `reduce` and the selector alike declare it. Mandatory, since an
    older runner rejects the unknown name; first release segment 0.10.1 --
    v0.10.0 does not have it."""
    assert "crossings_pulse_width" in sb._request_features(document)
    assert "crossings_pulse_width" in sb._MANDATORY_RUNNER_FEATURES
    assert sb._RUNNER_REQUEST_FEATURES["crossings_pulse_width"][0] == (0, 10, 1)
    assert sb._missing_runner_features(["crossings_pulse_width"], "0.10.0") == [
        "crossings_pulse_width"
    ]
    assert sb._missing_runner_features(["crossings_pulse_width"], "0.10.1") == []
    # An older crossings request, and a plain one, declare no pulse width.
    assert sb._request_features(
        _request(reduce=["period"], value_from="period.mean")
    ) == ["crossings_value_from"]
    assert sb._request_features(_request()) == []


@pytest.mark.parametrize("document", _PULSE_WIDTH_REQUESTS)
def test_prelaunch_refuses_crossings_pulse_width_on_a_v0100_image(
    tmp_path, monkeypatch, document
):
    """#9115: a v0.10.0 runner image predates `crossings_pulse_width`, and the
    feature is mandatory -- so the submit path refuses before any S3 write or
    launch, `warn` included, with the nothing-was-submitted text."""
    _pin_client_version(monkeypatch, "0.10.1.dev1+gabc1234")
    _publish_manifest(tmp_path, monkeypatch, [_image(klt_version="0.10.0")])
    for check in ("enforce", "warn"):
        assessment = sb._assess_published_runner(
            document, _config(tmp_path, runner_version_check=check)
        )
        with pytest.raises(sim.SimError) as raised:
            sb._enforce_published_runner_features(document, assessment)
        assert raised.value.code == sb.BATCH_RUNNER_FEATURE_CODE
        message = str(raised.value)
        assert "crossings_pulse_width" in message
        assert "the request was not submitted and no instance was launched" in message
