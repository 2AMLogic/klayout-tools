"""How a collected batch job attributes include-closure evidence."""

import pytest

from klayout_tools.sim_batch_receipt import (
    check_collected_netlist,
    note_closure_verification,
)


def test_unhashed_worker_target_is_reported_without_verifying_the_closure():
    deck_digest = "a" * 64
    target = "$PDK_ROOT/" + "a" * 300
    report = {
        "environment": {
            "netlist_sha256": deck_digest,
            "netlist_closure": [
                None,
                {
                    "target": target,
                    "sha256": deck_digest,
                    "unhashed_reason": "env_var",
                    "path": "/worker/models.lib",
                },
            ],
        }
    }

    evidence = check_collected_netlist("job-1", report, lambda: (deck_digest, []))

    # The runner's `sha256` for a directive is never taken, and it reported no
    # `runner_sha256` of its own (issue #10544), so that reads `None` too.
    assert evidence == {
        "runner_netlist_closure": [
            {
                "target": target[:300],
                "sha256": None,
                "unhashed_reason": "env_var",
                "runner_sha256": None,
            }
        ]
    }


@pytest.mark.parametrize(
    ("environment", "expected"),
    [
        (None, None),
        ({}, {"netlist_closure_verified_by": "receipt"}),
        (
            {"netlist_closure_verified_by": "worker"},
            {"netlist_closure_verified_by": "worker"},
        ),
    ],
    ids=["no-environment", "receipt-only", "worker-takes-precedence"],
)
def test_record_receipt_verification(environment, expected):
    note_closure_verification(environment, "receipt")

    assert environment == expected
