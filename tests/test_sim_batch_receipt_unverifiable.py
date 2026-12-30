"""``--attach`` on a receipt whose include closure holds entries this host can
never re-match (issues #8697, #11346).

A receipt's ``netlist_closure`` carries a fresh nonce on every
``host_resolved`` / ``unresolved`` entry, so it matches no later run -- not
even an unchanged one. ``--resume`` still refuses beside such a job while it
may be running (#10652, ``test_sim_batch_resume_worker_include.py``).
``--attach <job_id>`` names the job itself, so it collects an unchanged deck:
everything this host can read is compared as before, and the worker-read
entries are reported as unverified instead of being vouched for. A real
change beside a worker-read entry, an ``unresolved`` closure and a malformed
value still refuse. Offline throughout: the fake batch transport stands in
for the fleet.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_batch_receipt
from klayout_tools import sim_batch as sb
from klayout_tools.sim import SimError
from klayout_tools.sim_batch_netlist import BatchNetlist
from klayout_tools.sim_batch_receipt import AttachCheck, check_attach_receipt
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _sim_report,
    _status,
    _write_request,
)
from test_sim_resume_include_closure import BODY

REFUSED = sb.BATCH_SHARD_MANIFEST_CODE
CANNOT_VERIFY = "cannot verify the submitted include closure on this host"
DIFFERS = ("differs from the submitted one", "supply the original include files")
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
#: How the report names a worker-read entry: the receipt's target and reason,
#: without the nonce that says nothing about the file.
UNVERIFIED_ENV_VAR = {"target": "$PDK_ROOT/load.inc", "unhashed_reason": "env_var"}
UNVERIFIED_PDK_ROOT = {"target": "/pdk/sky130/a.spice", "unhashed_reason": "pdk_root"}
#: A root only the worker has, so the client can never hash the include.
WORKER_PDK = "/runner/only/pdks"


def _again(recorded: list[dict]) -> list[dict]:
    """The same deck keyed on a later run: every unverifiable entry under a
    fresh nonce, the verified bytes unchanged."""
    return [
        {**entry, "nonce": "later"} if "nonce" in entry else entry for entry in recorded
    ]


def _check(tmp_path, recorded, supplied) -> AttachCheck:
    """``check_attach_receipt`` against a receipt for ``job-7`` that records
    ``recorded`` as its closure, offering ``supplied``."""
    request = {"netlist": "body.spice"}
    receipt = {
        "job_id": "job-7",
        **sim_batch_receipt.corner_receipt_identity(request, None, None),
        "netlist_closure": recorded,
    }
    (tmp_path / sb.BATCH_RECEIPT_FILENAME).write_text(json.dumps(receipt))
    return check_attach_receipt(str(tmp_path), "job-7", request, None, supplied)


def _refusal(tmp_path, recorded, supplied) -> SimError:
    with pytest.raises(SimError) as error:
        _check(tmp_path, recorded, supplied)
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
    for phrase in DIFFERS:
        assert phrase not in message


def _assert_edit_refusal(error: SimError) -> None:
    """A change this host can see reads as one, with its remedy."""
    assert error.code == REFUSED
    for phrase in DIFFERS:
        assert phrase in str(error)
    assert CANNOT_VERIFY not in str(error)


@pytest.mark.parametrize("reason", ["env_var", "pdk_root"])
def test_an_unchanged_worker_read_deck_reattaches_with_its_entries_unverified(
    tmp_path, reason
):
    """A deck whose only include is left to the executing host cannot be
    hashed here, so its receipt matches no later run. The request and the
    deck are still compared, the job is collected, and the report names the
    entry the receipt could not vouch for."""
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
    receipt = {
        "job_id": "job-7",
        **sim_batch_receipt.corner_receipt_identity(
            request, None, submitted, corner_points=[object()]
        ),
    }
    (tmp_path / sb.BATCH_RECEIPT_FILENAME).write_text(json.dumps(receipt))
    later = BatchNetlist.capture(request, netlist).closure_key()
    assert later != submitted  # the same deck, keyed again: no match

    checked = check_attach_receipt(str(tmp_path), "job-7", request, None, later)

    assert checked == AttachCheck(
        False, ({"target": target, "unhashed_reason": reason},), True
    )
    # --resume keeps its own rule (#10652): never beside a job that may run.
    assert (
        sim_batch_receipt.resumable_job_id(
            str(tmp_path), request, 1, True, None, netlist_closure=later
        )
        is None
    )


@pytest.mark.parametrize(
    ("recorded", "unverified"),
    [
        pytest.param([ENV_VAR], [UNVERIFIED_ENV_VAR], id="env_var"),
        pytest.param([PDK_ROOT], [UNVERIFIED_PDK_ROOT], id="pdk_root"),
        pytest.param(
            [VERIFIED, ENV_VAR], [UNVERIFIED_ENV_VAR], id="mixed verified and host"
        ),
        pytest.param(
            [ENV_VAR, PDK_ROOT],
            [UNVERIFIED_ENV_VAR, UNVERIFIED_PDK_ROOT],
            id="two targets",
        ),
        pytest.param(
            [ENV_VAR, ENV_VAR], [UNVERIFIED_ENV_VAR] * 2, id="one target twice"
        ),
    ],
)
def test_attach_collects_a_closure_only_nonces_keep_apart(
    tmp_path, recorded, unverified
):
    """Pure and mixed worker-read receipts alike: the verified bytes match and
    the worker-read targets are the same, so only the nonces differ. The
    receipt vouches for nothing, and names what it cannot."""
    assert _check(tmp_path, recorded, _again(recorded)) == AttachCheck(
        False, tuple(unverified), True
    )


@pytest.mark.parametrize(
    "recorded",
    [
        pytest.param([UNRESOLVED], id="unresolved"),
        pytest.param([VERIFIED, UNRESOLVED], id="verified and unresolved"),
    ],
)
def test_an_unresolved_closure_entry_still_refuses(tmp_path, recorded):
    """Nothing was staged for an ``unresolved`` entry, so there is no job to
    match to this deck: it refuses as before, naming the entry."""
    _assert_unverifiable_refusal(
        _refusal(tmp_path, recorded, _again(recorded)), "parts.inc: file not found"
    )


@pytest.mark.parametrize(
    ("recorded", "supplied"),
    [
        pytest.param([VERIFIED, ENV_VAR], [EDITED, ENV_VAR], id="edited include"),
        pytest.param([ENV_VAR], [VERIFIED, ENV_VAR], id="include added"),
        pytest.param([VERIFIED, ENV_VAR], [ENV_VAR], id="include removed"),
        pytest.param([ENV_VAR], [PDK_ROOT], id="another target"),
        pytest.param([ENV_VAR], [ENV_VAR, PDK_ROOT], id="target added"),
        pytest.param([ENV_VAR, PDK_ROOT], [ENV_VAR], id="target removed"),
        pytest.param([ENV_VAR], None, id="no key supplied"),
    ],
)
def test_a_change_beside_a_worker_read_entry_is_still_refused(
    tmp_path, recorded, supplied
):
    """A worker-read entry excuses nothing else: another staged include, or
    another number or set of worker-read targets, is an edit."""
    _assert_edit_refusal(_refusal(tmp_path, recorded, supplied))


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
    _assert_edit_refusal(_refusal(tmp_path, recorded, supplied))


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
    _assert_edit_refusal(_refusal(tmp_path, recorded, []))


# --------------------------------------------------------------------------- #
# End to end: --submit-only, then --attach <job_id> with the same -o.
# --------------------------------------------------------------------------- #


def _worker_deck(
    tmp_path, monkeypatch, reason: str
) -> tuple[_FakeRunner, Path, str, str]:
    """A one-corner ``batch`` request over the fake fleet whose deck reads
    one include the worker has and this host does not."""
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    _install_fake_batch_transport(monkeypatch, runner=runner)
    (tmp_path / "local.inc").write_text("C1 out 0 1n\n")
    target = "$PDK_ROOT/r.inc" if reason == "env_var" else f"{WORKER_PDK}/r.inc"
    (tmp_path / "body.spice").write_text(
        f'* tb\nV1 vdd 0 1\n.include "local.inc"\n.include "{target}"\n'
    )
    request = _batch_request(
        tmp_path, models={"pdk": "sky130A", "pdk_root": WORKER_PDK}
    )
    return runner, _write_request(tmp_path, request), str(tmp_path / "out"), target


def _runner_report(
    staged: tuple[str, list[str]], target: str, reason: str, *, closure: bool
) -> str:
    """The job's own ``klt sim`` report: the staged inputs it hashed, and
    (unless ``closure``, a runner predating #2799) the directive the worker
    read for itself."""
    entries: list[dict] = [
        {"path": None, "scope": "external", "sha256": digest}
        for digest in [staged[0], *staged[1]]
    ]
    if closure:
        entries.append(
            {
                "path": None,
                "scope": "external",
                "target": target,
                "sha256": None,
                "unhashed_reason": reason,
                "runner_sha256": "a" * 64,
            }
        )
    environment = {"netlist_sha256": staged[0]}
    if closure:
        environment["netlist_closure"] = entries
    return _sim_report(("default/novdd/27C",), **environment)


def _submit_worker_deck(
    runner: _FakeRunner,
    path: Path,
    artifacts: str,
    target: str,
    reason: str,
    *,
    closure: bool = True,
) -> str:
    """``--submit-only`` the request, then arm the fake fleet with the
    finished job and its runner's report."""
    job_id = sim.run_sim(str(path), artifacts_dir=artifacts, submit_only=True)["job_id"]
    runner.calls.clear()
    runner.default = fake_completed(_status("done", job_id=job_id))
    staged = BatchNetlist.capture(
        json.loads(path.read_text()), str(path.parent / "body.spice")
    ).staged_digests()
    runner.outputs = {
        "report.json": _runner_report(staged, target, reason, closure=closure)
    }
    return job_id


@pytest.mark.parametrize("reason", ["env_var", "pdk_root"])
@pytest.mark.parametrize(
    "worker_closure", [True, False], ids=["worker", "legacy runner"]
)
def test_submit_only_then_attach_collects_a_worker_read_deck(
    tmp_path, monkeypatch, reason, worker_closure
):
    runner, path, artifacts, target = _worker_deck(tmp_path, monkeypatch, reason)

    job_id = _submit_worker_deck(
        runner, path, artifacts, target, reason, closure=worker_closure
    )
    receipt = json.loads((Path(artifacts) / sb.BATCH_RECEIPT_FILENAME).read_text())
    assert receipt["job_id"] == job_id
    assert [
        {k: v for k, v in e.items() if k != "nonce"} for e in receipt["netlist_closure"]
    ][1:] == [{"host_resolved": target, "reason": reason}]

    report = sim.run_sim(str(path), artifacts_dir=artifacts, attach_job_id=job_id)

    assert [corner["status"] for corner in report["corners"]] == ["pass"]
    assert not runner.argvs_matching("launch")
    assert len(runner.argvs_matching("outputs/", "--recursive")) == 1
    remote = report["environment"]["remote"]
    assert remote["job_id"] == job_id
    assert remote["netlist_closure_unverified"] == [
        {"target": target, "unhashed_reason": reason}
    ]
    # The runner's own digests still outrank the receipt; the receipt itself
    # vouched for nothing, so it is never cited.
    assert remote.get("netlist_closure_verified_by") == (
        "worker" if worker_closure else None
    )
    assert report["environment"]["netlist_closure_scope"] == (
        "staged" if worker_closure else "client-at-collection"
    )


@pytest.mark.parametrize("edited", ["local.inc", "body.spice"])
def test_attach_still_refuses_an_edited_deck_before_any_collection(
    tmp_path, monkeypatch, edited
):
    runner, path, artifacts, target = _worker_deck(tmp_path, monkeypatch, "pdk_root")
    job_id = _submit_worker_deck(runner, path, artifacts, target, "pdk_root")
    with (tmp_path / edited).open("a") as handle:
        handle.write("R9 out 0 1k\n")

    with pytest.raises(SimError) as error:
        sim.run_sim(str(path), artifacts_dir=artifacts, attach_job_id=job_id)

    assert error.value.code == REFUSED
    assert not runner.calls


@pytest.mark.parametrize("digest", [True, False], ids=["recorded", "absent"])
def test_only_a_recorded_request_digest_ties_the_job_to_the_request(tmp_path, digest):
    """A receipt naming only the job says it was submitted from this
    directory, not from this request (#11633)."""
    request = {"netlist": "body.spice"}
    receipt = {"job_id": "job-7"}
    if digest:
        receipt["request_sha256"] = sim_batch_receipt.receipt_request_sha256(request)
    (tmp_path / sb.BATCH_RECEIPT_FILENAME).write_text(json.dumps(receipt))

    checked = check_attach_receipt(str(tmp_path), "job-7", request)

    assert checked.receipt_matched is digest
