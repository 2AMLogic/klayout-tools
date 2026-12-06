"""``--attach`` refuses an unverifiable include closure without claiming an
edit (issue #8697).

A receipt's ``netlist_closure`` carries a fresh nonce on every
``host_resolved`` / ``unresolved`` entry, so it matches no later run -- not
even an unchanged one. The refusal is right (issue #8400 kept such inputs
non-matching); the diagnostic used to say the closure "differs from the
submitted one" and to "supply the original include files", neither of which is
true, and the named job's results were uncollectable for a reason the operator
could only chase as a phantom edit. Offline throughout: the receipt rules are
driven directly, and the one real capture never reaches the fleet.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_receipt
from klayout_tools.sim import SimError
from klayout_tools.sim_batch_netlist import BatchNetlist
from klayout_tools.sim_batch_receipt import check_attach_receipt
from test_sim_resume_include_closure import BODY

REFUSED = sb.BATCH_SHARD_MANIFEST_CODE
CANNOT_VERIFY = "cannot verify the submitted include closure on this host"
MISLEADING = ("differs from the submitted one", "supply the original include files")
ENV_VAR = {
    "host_resolved": "$PDK_ROOT/load.inc",
    "reason": "env_var",
    "nonce": "submitted",
}
PDK_ROOT = {
    "host_resolved": "/pdk/sky130/a.spice",
    "reason": "pdk_root",
    "nonce": "submitted",
}
UNRESOLVED = {"unresolved": "parts.inc: file not found", "nonce": "submitted"}
VERIFIED = {"sha256": "0" * 64}
EDITED = {"sha256": "1" * 64}


def _again(recorded: list[dict]) -> list[dict]:
    """The same deck keyed on a later run: every unverifiable entry under a
    fresh nonce, the verified bytes unchanged."""
    return [
        {**entry, "nonce": "later"} if "nonce" in entry else entry for entry in recorded
    ]


def _refusal(tmp_path, recorded, supplied) -> SimError:
    """``check_attach_receipt`` against a receipt for ``job-7`` that records
    ``recorded`` as its closure, offering ``supplied``."""
    request = {"netlist": "body.spice"}
    receipt = {
        "job_id": "job-7",
        **sim_batch_receipt.corner_receipt_identity(request, None, None),
        "netlist_closure": recorded,
    }
    (tmp_path / sb.BATCH_RECEIPT_FILENAME).write_text(json.dumps(receipt))
    with pytest.raises(SimError) as error:
        check_attach_receipt(str(tmp_path), "job-7", request, None, supplied)
    return error.value


def _assert_unverifiable_refusal(error: SimError, *named: str) -> None:
    """The refusal keeps the fail-closed code, states that the closure cannot
    be verified on this host, cites the receipt and names each unverifiable
    entry -- and does not read as an edit with a restore-the-files remedy."""
    message = str(error)
    assert error.code == REFUSED
    assert CANNOT_VERIFY in message
    assert sb.BATCH_RECEIPT_FILENAME in message
    for detail in named:
        assert detail in message
    for phrase in MISLEADING:
        assert phrase not in message


@pytest.mark.parametrize("reason", ["env_var", "pdk_root"])
def test_unverifiable_closure_entries_never_reattach(tmp_path, reason):
    """A deck whose only include is left to the executing host cannot be
    hashed here, so a receipt for it matches no later run -- not even an
    unchanged one. The refusal says so and names the target."""
    pdk = tmp_path / "pdk"
    pdk.mkdir()
    (pdk / "load.inc").write_text("R2 out 0 1000\n")
    target = "$PDK_ROOT/load.inc" if reason == "env_var" else f"{pdk}/load.inc"
    (tmp_path / "body.spice").write_text(
        BODY.replace('.include "parts.inc"', f'.include "{target}"')
    )
    request = {"netlist": "body.spice", "models": {"pdk_root": str(pdk)}}
    netlist = str(tmp_path / "body.spice")
    submitted = BatchNetlist.capture(request, netlist).closure_key()
    assert [set(entry) for entry in submitted] == [{"host_resolved", "reason", "nonce"}]
    assert submitted[0]["reason"] == reason
    identity = {
        "job_id": "job-7",
        **sim_batch_receipt.corner_receipt_identity(request, None, submitted),
    }
    (tmp_path / sb.BATCH_RECEIPT_FILENAME).write_text(json.dumps(identity))
    later = BatchNetlist.capture(request, netlist).closure_key()
    assert later != submitted  # the same deck, keyed again: no match

    with pytest.raises(SimError) as error:
        check_attach_receipt(str(tmp_path), "job-7", request, None, later)

    _assert_unverifiable_refusal(error.value, target, reason)
    assert (
        sim_batch_receipt.resumable_job_id(
            str(tmp_path), request, 1, True, None, netlist_closure=later
        )
        is None
    )


@pytest.mark.parametrize(
    ("recorded", "named"),
    [
        pytest.param([ENV_VAR], ["$PDK_ROOT/load.inc", "env_var"], id="env_var"),
        pytest.param([PDK_ROOT], ["/pdk/sky130/a.spice", "pdk_root"], id="pdk_root"),
        pytest.param([UNRESOLVED], ["parts.inc: file not found"], id="unresolved"),
        pytest.param(
            [VERIFIED, ENV_VAR], ["$PDK_ROOT/load.inc"], id="mixed verified and host"
        ),
        pytest.param(
            [ENV_VAR, PDK_ROOT],
            ["$PDK_ROOT/load.inc", "/pdk/sky130/a.spice"],
            id="two targets",
        ),
    ],
)
def test_attach_refusal_names_the_unverifiable_entries(tmp_path, recorded, named):
    """Pure and mixed unverifiable receipts alike: restoring files on disk can
    never satisfy the nonce, so the refusal reports what cannot be verified
    rather than an edit."""
    error = _refusal(tmp_path, recorded, _again(recorded))

    _assert_unverifiable_refusal(error, *named)


@pytest.mark.parametrize(
    ("recorded", "supplied"),
    [
        pytest.param([VERIFIED], [EDITED], id="edited include"),
        pytest.param([], [VERIFIED], id="include added"),
        pytest.param([VERIFIED], [], id="include removed"),
    ],
)
def test_verifiable_closure_mismatch_keeps_the_edit_diagnostic(
    tmp_path, recorded, supplied
):
    """Only verified bytes on record: a mismatch is a real edit, and the
    refusal still says so with its restore-the-files remedy."""
    error = _refusal(tmp_path, recorded, supplied)

    assert error.code == REFUSED
    for phrase in MISLEADING:
        assert phrase in str(error)
    assert CANNOT_VERIFY not in str(error)


@pytest.mark.parametrize(
    "recorded",
    [
        pytest.param("not-a-list", id="str"),
        pytest.param({"host_resolved": "$PDK_ROOT/x"}, id="dict"),
        pytest.param(None, id="none"),
        pytest.param([123], id="int element"),
        pytest.param([None], id="none element"),
        pytest.param([VERIFIED, 123], id="mixed element"),
        pytest.param(
            [{"host_resolved": "$PDK_ROOT/x", "nonce": "submitted"}], id="no reason"
        ),
    ],
)
def test_malformed_recorded_closure_fails_closed(tmp_path, recorded):
    """A receipt whose closure is not a list of well-formed entries verifies
    nothing: it refuses like any other mismatch, without crashing on shape."""
    error = _refusal(tmp_path, recorded, [])

    assert error.code == REFUSED
