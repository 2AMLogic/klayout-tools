"""Issue #10833: a collected deck report its ``engine_version`` pin refuses
is kept on disk and the refusal names it; a unit killed at ``timeout_s``
records the version of the engine it was launched from.

The submit-side pin check (:func:`sim_pin_settle.settle_deck_engine_version_pin`)
runs after the job is collected, and used to discard the report it refused:
``--attach`` had downloaded every unit tree, then exited
``engine_version_unmet`` with nothing but the exit code -- the caller was left
reading ``<outdir>/<unit>/unit.json``, a runner record that is no documented
contract. The refusal still fails closed (exit ``1``, ``error.code``), and now
keeps the refused report -- the document a satisfied pin would have returned
-- under ``<outdir>/report.unvouched.json``, naming it in ``error.message``
and in the additive ``error.collected_report``.

The cause on the runner side: a unit killed at its ``timeout_s`` has no exit
code, so :func:`sim_decks.run_deck_unit` never asked the binary for its
version and the unit reported ``engine_version: null``. A report whose every
unit timed out therefore carried no version, and the pin refused it.

Same fakes as ``tests/test_sim_decks_engine_pin_async.py`` (no AWS, SSH or
S3): the fake fleet runs the real worker locally against the stub engine.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import sim, sim_pin_settle
from klayout_tools import sim_decks as sd
from klayout_tools.sim import SimError
from klayout_tools.sim_batch_refusal import refusal_fields
from klayout_tools.sim_set_member import raised_fields
from test_sim_decks import (
    _FakeFleet,
    batch_deck_request,
    deck_request,
    run_local,
    write_request,
    write_stub_engine,
)
from test_sim_decks_engine_pin_async import (
    _DONE,
    RUNNER_VERSION,
    _cli,
    _collect_pinned,
    _fleet_reporting,
    _install,
    _pinned,
)

#: The documented name of the kept copy, beside the unit trees under the
#: output directory. A literal on purpose: the name is the contract.
KEPT = "report.unvouched.json"
_KEEP_AT = "the report collected before the refusal was kept at"


def _kept(outdir: Path) -> Path:
    return outdir / KEPT


def _read(path: str | Path) -> dict:
    return json.loads(Path(path).read_text(encoding="utf-8"))


@pytest.mark.parametrize("attach", [False, True], ids=["blocking", "attach"])
@pytest.mark.parametrize(
    ("reported", "detail", "expected_code"),
    [
        (None, "reported no ngspice version", "engine_version_unreported"),
        ("42", "found ngspice 42", "engine_version_unmet"),
    ],
    ids=["missing", "mismatch"],
)
def test_a_refused_report_is_kept_and_the_refusal_names_it(
    tmp_path, monkeypatch, capsys, attach, reported, detail, expected_code
):
    """Both codes fail closed and name the report kept beside the units."""
    code, envelope, calls = _collect_pinned(
        tmp_path, monkeypatch, capsys, reported=reported, attach=attach
    )

    assert code == 1
    error = envelope["error"]
    assert error["code"] == expected_code
    assert detail in error["message"]
    kept = _kept(tmp_path / "collected")
    assert error["collected_report"] == str(kept)
    assert error["message"].endswith(f"{_KEEP_AT} {kept}")
    assert _read(kept.parent / "report.json") == envelope
    report = _read(kept)
    assert report["mode"] == "decks"
    assert report["backend"] == "batch"
    assert [(u["id"], u["status"]) for u in report["units"]] == [
        ("tt_27c", "pass"),
        ("ss_125c", "pass"),
    ]
    assert report["environment"].get("engine_version") == reported
    assert calls[-2:] == ["poll", "collect"]


def test_a_fully_cached_resume_the_pin_refuses_saves_the_refusal(
    tmp_path, monkeypatch, capsys
):
    """Nothing is launched, and the report assembled from the verified
    records replaces the earlier pass with the refusal (issue #11288)."""
    write_stub_engine(tmp_path)
    calls = _install(monkeypatch, _fleet_reporting(RUNNER_VERSION))
    outdir = tmp_path / "out"
    args = ("--backend", "batch", "-o", str(outdir))
    path = str(write_request(tmp_path, _pinned(tmp_path)))
    code, first, _ = _cli(capsys, path, *args)
    assert code == 0 and first["status"] == "pass"
    calls.clear()
    write_request(tmp_path, batch_deck_request(tmp_path, engine_version="99"))

    code, stdout, envelope = _cli(capsys, path, *args, "--resume")

    assert code == 1 and stdout is None
    assert envelope["error"]["code"] == sim.ENGINE_VERSION_UNMET_CODE
    assert calls == []
    assert _read(outdir / "report.json") == envelope
    kept = _read(_kept(outdir))
    assert envelope["error"]["collected_report"] == str(_kept(outdir))
    assert [u["resumed"] for u in kept["units"]] == [True, True]


def test_pinned_collection_reserves_the_unvouched_report(tmp_path, monkeypatch, capsys):
    write_stub_engine(tmp_path)
    calls = _install(monkeypatch, _fleet_reporting(None))
    request = str(write_request(tmp_path, _pinned(tmp_path)))
    outdir = tmp_path / "collected"
    outdir.mkdir()
    kept = _kept(outdir)
    kept.write_bytes(b"previous collection")
    alias = tmp_path / "alias.json"
    alias.symlink_to(kept)

    code, _, envelope = _cli(
        capsys, request, "-o", str(outdir), "--report-out", str(alias)
    )

    assert code == 1
    assert envelope["error"]["code"] == "sim_report_out_collision"
    assert calls == []
    assert kept.read_bytes() == b"previous collection"


def test_the_kept_report_carries_the_outdir_a_returned_report_does(
    tmp_path, monkeypatch, capsys
):
    """The kept document is the report a satisfied pin would have returned,
    scoped the same way -- not the worker's own, whose ``outdir`` names a
    directory on the runner."""
    _, refused, _ = _collect_pinned(
        tmp_path, monkeypatch, capsys, reported="42", attach=False
    )
    _, returned, _ = _collect_pinned(
        tmp_path, monkeypatch, capsys, reported=RUNNER_VERSION, attach=False
    )

    assert set(returned["outdir"]) == {"path", "scope"}
    assert _read(refused["error"]["collected_report"])["outdir"] == (returned["outdir"])


def test_keeping_the_report_leaves_the_callers_document_alone(tmp_path):
    """The retyped copy is a copy: a library caller that catches the refusal
    still holds the document it passed in, and the file carries the retyped
    ``outdir`` and this client's ``schema_version``."""
    report: dict = {
        "schema_version": 1,
        "outdir": str(tmp_path),
        "environment": {"engine_version": None},
        "units": [],
    }

    with pytest.raises(SimError) as exc:
        sim_pin_settle.settle_deck_engine_version_pin(
            (46,), "batch", report, False, False, str(tmp_path)
        )

    assert report["outdir"] == str(tmp_path) and report["schema_version"] == 1
    kept = _read(exc.value.details["collected_report"])
    assert kept["units"] == [] and kept["environment"] == report["environment"]
    assert kept["schema_version"] == sim.SCHEMA_VERSION
    assert set(kept["outdir"]) == {"path", "scope"}


@pytest.mark.parametrize("writable", [True, False], ids=["kept", "write-failed"])
def test_refusal_path_in_text_and_json(tmp_path, monkeypatch, capsys, writable):
    write_stub_engine(tmp_path)
    _install(monkeypatch, _fleet_reporting(None))
    path = str(write_request(tmp_path, _pinned(tmp_path)))
    outdir = tmp_path / "first\nrun"
    kept = _kept(outdir)
    if not writable:
        kept.mkdir(parents=True)
    args = (path, "--backend", "batch", "-o", str(outdir))

    code, stdout, stderr = _cli(capsys, *args, fmt="text")

    assert code == 1
    assert stdout is None
    assert stderr.startswith(
        "klt sim: pinned simulator unverified: request requires ngspice 46; "
        "the batch runner's report reported no ngspice version"
    )
    assert str(kept).replace("\n", r"\n") in stderr
    assert stderr.count("\n") == 1

    code, stdout, envelope = _cli(capsys, *args)
    assert code == 1 and stdout is None
    error = envelope["error"]
    assert error["code"] == sim.ENGINE_VERSION_UNREPORTED_CODE
    assert str(kept) in error["message"]
    if writable:
        assert error["collected_report"] == str(kept)
        assert _read(kept)["mode"] == "decks"
    else:
        assert "could not be kept" in error["message"]
        assert "collected_report" not in error


@pytest.mark.parametrize(
    ("pin", "reported", "expected_code"),
    [
        (RUNNER_VERSION, None, "engine_version_unreported"),
        (">=46", "45.9", "engine_version_unmet"),
    ],
)
def test_without_o_the_report_is_kept_beside_the_units_of_the_request(
    tmp_path, monkeypatch, capsys, pin, reported, expected_code
):
    """``-o`` defaults to ``.klt/sim/`` next to the request, where the unit
    trees went; the kept report follows them."""
    write_stub_engine(tmp_path)
    _install(monkeypatch, _fleet_reporting(reported))
    request = batch_deck_request(tmp_path, engine_version=pin)
    path = str(write_request(tmp_path, request))

    code, _, envelope = _cli(capsys, path, "--backend", "batch")

    assert code == 1
    kept = _kept(tmp_path / ".klt" / "sim")
    assert envelope["error"]["code"] == expected_code
    assert f"requires ngspice {pin};" in envelope["error"]["message"]
    assert envelope["error"]["collected_report"] == str(kept)
    report = _read(kept)
    assert report["environment"].get("engine_version") == reported
    assert [u["id"] for u in report["units"]] == ["tt_27c", "ss_125c"]
    assert (kept.parent / "tt_27c" / "stdout.bin").is_file()


@pytest.mark.parametrize(
    ("pin_fields", "reported", "minimum"),
    [
        ({"engine_version": RUNNER_VERSION}, RUNNER_VERSION, False),
        ({"engine_version": ">=46"}, "47", True),
        ({}, None, False),
    ],
    ids=["exact", "above-minimum", "no-pin"],
)
def test_nothing_is_kept_unless_the_pin_refuses_the_report(
    tmp_path, monkeypatch, capsys, pin_fields, reported, minimum
):
    """A vouched report keeps its place: on stdout, and -- with ``-o`` --
    as ``<outdir>/report.json``. No unvouched copy is written beside it. A
    minimum pin adds only its pre-launch advisory (issue #11264): the fake
    fleet publishes no runner identity, so support for the form cannot be
    verified -- lifted into ``diagnostics[]``, the collected report otherwise
    as before. Its stderr line is ``submit_job``'s, which this fleet fakes."""
    write_stub_engine(tmp_path)
    _install(monkeypatch, _fleet_reporting(reported))
    request = batch_deck_request(tmp_path, **pin_fields)
    path = str(write_request(tmp_path, request))
    outdir = tmp_path / "collected"

    code, report, stderr = _cli(capsys, path, "--backend", "batch", "-o", str(outdir))

    assert code == 0
    assert stderr is None
    assert report["status"] == "pass"
    assert _read(outdir / "report.json") == report
    assert not _kept(outdir).exists()
    if minimum:
        [entry] = [
            d for d in report["diagnostics"] if d["code"].endswith("_unverified")
        ]
        assert entry["engine_version"] == ">=46"
        assert entry["images"] == []


def test_the_refusal_stands_when_the_report_cannot_be_kept(
    tmp_path, monkeypatch, capsys
):
    """A kept copy is a courtesy; the pin's verdict is not. The message says
    the report was not kept, and the envelope carries no path."""
    write_stub_engine(tmp_path)
    _install(monkeypatch, _fleet_reporting(None))
    outdir = tmp_path / "collected"
    _kept(outdir).mkdir(parents=True)
    path = str(write_request(tmp_path, _pinned(tmp_path)))

    code, stdout, envelope = _cli(capsys, path, "--backend", "batch", "-o", str(outdir))

    assert code == 1
    assert stdout is None
    assert envelope["error"]["code"] == sim.ENGINE_VERSION_UNREPORTED_CODE
    assert "could not be kept" in envelope["error"]["message"]
    assert "collected_report" not in envelope["error"]
    assert (outdir / "tt_27c").is_dir()


def test_a_failed_job_report_is_kept_with_the_refusal(tmp_path, monkeypatch, capsys):
    """The runner's own refusal leaves no usable report: the synthesized
    failure report the pin then refuses is kept the same way, so the job's
    failure reaches the caller beside the pin's."""
    write_stub_engine(tmp_path)
    fleet = _FakeFleet({"state": "failed", "exit_code": "1", "detail": "boom"})
    fleet.fail_collect = True
    _install(monkeypatch, fleet)
    path = str(write_request(tmp_path, _pinned(tmp_path)))

    code, _, envelope = _cli(
        capsys, path, "--backend", "batch", "-o", str(tmp_path / "out")
    )

    assert code == 1
    error = envelope["error"]
    assert error["code"] == sim.ENGINE_VERSION_UNREPORTED_CODE
    kept = _kept(tmp_path / "out")
    assert error["collected_report"] == str(kept)
    report = _read(kept)
    assert report["status"] == "error"
    assert [u["diagnostics"][0]["code"] for u in report["units"]] == [
        "batch_job_failed",
        "batch_job_failed",
    ]
    cause = report["units"][0]["diagnostics"][0]["message"]
    assert "boom; job command exited 1" in cause
    assert cause in error["message"]
    assert error["message"].endswith(f"{_KEEP_AT} {kept}")


@pytest.mark.parametrize(
    "request_dir", [None, "given"], ids=["no-request-dir", "report-names-no-outdir"]
)
def test_a_refusal_with_nothing_to_keep_is_the_pins_own_error(
    tmp_path, request_dir: str | None
):
    """A library caller that names no request directory gets the refusal as
    it was, and so does one whose report names no output directory (a plan
    or a receipt shape): the same code and message, nothing attached,
    nothing written."""
    with pytest.raises(SimError) as exc:
        sim_pin_settle.settle_deck_engine_version_pin(
            (46,),
            "batch",
            {"environment": {"engine_version": None}},
            False,
            False,
            *(str(tmp_path),) if request_dir else (),
        )

    assert exc.value.code == sim.ENGINE_VERSION_UNREPORTED_CODE
    assert exc.value.details is None
    assert str(exc.value).endswith("reported no ngspice version")
    assert list(tmp_path.iterdir()) == []


def test_the_kept_report_reaches_the_envelope_of_a_run_and_of_a_set_member():
    """Both sim surfaces that build an ``error`` object read the same
    evidence: the CLI envelope and a ``--batch-set`` member entry."""
    exc = SimError(
        "refused",
        code=sim.ENGINE_VERSION_UNMET_CODE,
        details={"collected_report": "/out/report.unvouched.json"},
    )

    assert refusal_fields(exc) == {"collected_report": "/out/report.unvouched.json"}
    assert raised_fields(exc, [], "/out", "request.json")["error"] == {
        "message": "refused",
        "code": sim.ENGINE_VERSION_UNMET_CODE,
        "collected_report": "/out/report.unvouched.json",
    }
    assert refusal_fields(SimError("plain")) == {}


def test_a_unit_killed_at_its_timeout_records_the_engine_it_ran(tmp_path):
    """The binary a timed-out unit was launched from is the engine that ran
    it, so its version is the unit's -- and, with every unit timed out, the
    report's."""
    request = deck_request(
        tmp_path, decks=[{"id": "u0", "deck": "deck.spice", "timeout_s": 0.5}]
    )
    (tmp_path / "deck.spice").write_text("* stub-sleep: 30\n", encoding="utf-8")

    report = run_local(tmp_path, request)

    unit = report["units"][0]
    assert unit["status"] == "timeout"
    assert unit["exit_code"] is None and unit["timed_out"] is True
    assert unit["engine_version"] == "46"
    assert report["environment"]["engine_version"] == "46"
    record = _read(tmp_path / "out" / "u0" / "unit.json")
    assert record["key"]["engine_version"] == "46"


def test_a_unit_whose_engine_never_spawned_keeps_no_version(tmp_path, monkeypatch):
    write_stub_engine(tmp_path)

    def explode(argv, **kwargs):
        raise FileNotFoundError("no such engine")

    monkeypatch.setattr(sd.subprocess, "Popen", explode)
    monkeypatch.setattr(
        sim,
        "_probe_engine_version",
        lambda *_: pytest.fail("asked a binary that never ran for its version"),
    )

    report = run_local(
        tmp_path, deck_request(tmp_path, decks=[{"id": "u0", "deck": "deck.spice"}])
    )

    unit = report["units"][0]
    assert unit["diagnostics"][0]["code"] == "engine_not_found"
    assert unit["engine_version"] is None
    assert report["environment"]["engine_version"] is None


def test_a_pinned_run_whose_only_unit_timed_out_settles_the_pin_from_the_unit(
    tmp_path, monkeypatch, capsys
):
    """The reported job, on a runner that carries the fix: every unit times
    out, and the collected report now names the engine, so the pin is
    settled and the report is returned (exit ``4``: a unit did not pass)."""
    request = _pinned(
        tmp_path, decks=[{"id": "d0", "deck": "deck.spice", "timeout_s": 1}]
    )
    (tmp_path / "deck.spice").write_text("* stub-sleep: 30\n", encoding="utf-8")
    calls = _install(monkeypatch, _FakeFleet(dict(_DONE)))
    path = str(write_request(tmp_path, request))
    outdir = tmp_path / "out"

    code, report, stderr = _cli(capsys, path, "--backend", "batch", "-o", str(outdir))

    assert code == 4
    assert stderr is None
    assert report["status"] == "error"
    assert report["timed_out"] == 1
    assert report["units"][0]["engine_version"] == "46"
    assert report["environment"]["engine_version"] == "46"
    assert calls == ["submit", "launch", "poll", "collect"]
    assert not _kept(outdir).exists()
