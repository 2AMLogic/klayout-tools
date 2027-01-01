"""Issue #12422: ``klt sim --attach`` on a deck list refuses a job that was
submitted with other deck, input or include files than the local ones.

The attach compared deck ids only, so a file edited after the submit was
collected as the old job's ``pass``. Every test here submits through a fleet
that keeps the submitted bytes (``helpers.frozen_deck_fleet``); without that
the fake worker runs the edited file and the test shows nothing. No test
touches AWS, SSH or S3.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import test_sim_decks
from helpers.frozen_deck_fleet import (
    FILES,
    drop_uploaded,
    edit,
    freeze,
    limit_evidence,
    request_with_own_files,
    run,
    watch_input_downloads,
)
from helpers.subprocess_fakes import fake_completed
from klayout_tools import _provenance, sim_decks_inputs
from klayout_tools import sim_batch as sb
from klayout_tools import sim_decks_attach_files as files
from klayout_tools.sim import SimError
from test_sim_decks_attach_mismatch import _collected_trees, _tree
from test_sim_decks_batch_split import _MultiFleet

_MISMATCH = "attach_request_mismatch"
_UNTOUCHED = "refused before the output directory was modified"
_RECOVER = "Restore the submitted files and attach again"
_NOT_COMPARED = files.FILES_NOT_COMPARED


def _fleet(tmp_path: Path, monkeypatch, fleet=None) -> list[str]:
    """Install a frozen fleet; returns its ``submit`` / ``launch`` / ``poll``
    / ``collect`` call log."""
    fleet = freeze(fleet or _MultiFleet(), tmp_path / "uploaded")
    return test_sim_decks.TestBatchAsync.install(monkeypatch, fleet)


def _submit(tmp_path: Path, monkeypatch, request: dict, **kwargs):
    """Submit ``request`` into ``out``; returns the payload and the call log,
    cleared."""
    calls = _fleet(tmp_path, monkeypatch, kwargs.pop("fleet", None))
    submitted = run(tmp_path, request, submit_only=True, **kwargs)
    calls.clear()
    return submitted, calls


def _codes(unit: dict) -> list[str]:
    return [diagnostic["code"] for diagnostic in unit["diagnostics"]]


@pytest.fixture(params=["out", "fresh"], ids=["submit-outdir", "fresh-outdir"])
def outdir(request) -> str:
    """Attach where the submit left its receipt, and where nothing is."""
    return request.param


class TestJobIdAttach:
    @pytest.mark.parametrize("kind", sorted(FILES))
    def test_a_changed_file_is_refused_before_the_poll(
        self, tmp_path, monkeypatch, kind, outdir
    ):
        request = request_with_own_files(tmp_path)
        submitted, calls = _submit(tmp_path, monkeypatch, request)
        label = edit(tmp_path, kind, 1)
        _collected_trees(tmp_path / outdir, ["d0", "d1"])
        before = _tree(tmp_path / outdir)

        with pytest.raises(SimError) as err:
            run(tmp_path, request, outdir, attach_job_id=submitted["job_id"])

        assert err.value.code == _MISMATCH
        assert calls == []
        assert _tree(tmp_path / outdir) == before
        message = str(err.value)
        assert "the local files of deck(s) d1 differ" in message
        assert f"(d1: {label}, batch job {submitted['job_id']})" in message
        assert _RECOVER in message and _UNTOUCHED in message

    def test_every_differing_deck_is_named(self, tmp_path, monkeypatch, outdir):
        request = request_with_own_files(tmp_path, count=3)
        submitted, _calls = _submit(tmp_path, monkeypatch, request)
        labels = [edit(tmp_path, "deck", 0), edit(tmp_path, "input", 0)]
        labels.append(edit(tmp_path, "include", 2))

        with pytest.raises(SimError) as err:
            run(tmp_path, request, outdir, attach_job_id=submitted["job_id"])

        job = f"batch job {submitted['job_id']}"
        assert "deck(s) d0, d2 differ" in str(err.value)
        assert f"d0: {labels[0]}, {labels[1]}, {job}; " in str(err.value)
        assert f"d2: {labels[2]}, {job})" in str(err.value)

    def test_a_file_only_one_side_has_is_named_as_such(
        self, tmp_path, monkeypatch, outdir
    ):
        """An include the deck gained since the submit, and a declared input
        the request dropped."""
        request = request_with_own_files(tmp_path)
        submitted, calls = _submit(tmp_path, monkeypatch, request)
        (tmp_path / "late.inc").write_text("* added later\n", encoding="utf-8")
        with open(tmp_path / "d0.spice", "a", encoding="utf-8") as handle:
            handle.write('.include "late.inc"\n')
        request["decks"][1]["inputs"] = []

        with pytest.raises(SimError) as err:
            run(tmp_path, request, outdir, attach_job_id=submitted["job_id"])

        assert err.value.code == _MISMATCH and calls == []
        assert "d0: deck d0.spice, include late.inc (not submitted), " in str(err.value)
        assert "d1: input stim1.txt (submitted, not in this request), " in str(
            err.value
        )

    def test_unchanged_files_collect_and_launch_nothing(
        self, tmp_path, monkeypatch, outdir
    ):
        """The receipt's digests vouch for unchanged decks without a download;
        a fresh ``-o`` has none, so the job's inputs are read once."""
        request = request_with_own_files(tmp_path)
        submitted, calls = _submit(tmp_path, monkeypatch, request)
        downloads = watch_input_downloads(monkeypatch)

        report = run(tmp_path, request, outdir, attach_job_id=submitted["job_id"])

        assert report["status"] == "pass"
        assert calls == ["poll", "collect"]
        assert downloads == ([] if outdir == "out" else [submitted["job_id"]])
        assert all(_NOT_COMPARED not in _codes(unit) for unit in report["units"])

    def test_a_restored_file_collects(self, tmp_path, monkeypatch, outdir):
        """The recovery the refusal names."""
        request = request_with_own_files(tmp_path)
        submitted, _calls = _submit(tmp_path, monkeypatch, request)
        original = (tmp_path / "d1.spice").read_bytes()
        edit(tmp_path, "deck", 1)
        with pytest.raises(SimError):
            run(tmp_path, request, outdir, attach_job_id=submitted["job_id"])
        (tmp_path / "d1.spice").write_bytes(original)

        report = run(tmp_path, request, outdir, attach_job_id=submitted["job_id"])

        assert report["status"] == "pass"

    @pytest.mark.parametrize(
        "change",
        [
            lambda request: request["decks"][1].update(timeout_s=45),
            lambda request: request["decks"][1].update(outputs=[]),
            lambda request: request["models"].update(pdk="gf180mcu"),
            lambda request: request["options"].update(ngspice_init=["set x = 1"]),
        ],
        ids=["timeout_s", "outputs", "models", "ngspice_init"],
    )
    def test_a_changed_setting_with_the_same_files_still_collects(
        self, tmp_path, monkeypatch, change
    ):
        """The receipt's digest also covers these settings, so it no longer
        vouches for the deck. The files are then compared one by one, and
        they are the submitted ones. Refusing a changed setting is not this
        check's job."""
        request = request_with_own_files(tmp_path)
        submitted, calls = _submit(tmp_path, monkeypatch, request)
        downloads = watch_input_downloads(monkeypatch)
        change(request)

        report = run(tmp_path, request, attach_job_id=submitted["job_id"])

        assert [unit["status"] for unit in report["units"]] == ["pass", "pass"]
        assert calls == ["poll", "collect"]
        assert downloads == [submitted["job_id"]]

    def test_an_unreadable_job_record_does_not_hide_a_change(
        self, tmp_path, monkeypatch
    ):
        request = request_with_own_files(tmp_path)
        submitted, calls = _submit(tmp_path, monkeypatch, request)
        (tmp_path / "out" / "batch-deck-jobs.json").write_text("{", encoding="utf-8")
        edit(tmp_path, "deck", 0)

        with pytest.raises(SimError) as err:
            run(tmp_path, request, attach_job_id=submitted["job_id"])

        assert err.value.code == _MISMATCH
        assert calls == []

    def test_a_failed_inputs_download_refuses_the_attach(
        self, tmp_path, monkeypatch, outdir
    ):
        request = request_with_own_files(tmp_path)
        submitted, calls = _submit(tmp_path, monkeypatch, request)
        edit(tmp_path, "deck", 0)
        inner = sb._run_subprocess

        def run_aws(argv, timeout_s):
            if "--recursive" in argv:
                return fake_completed(returncode=1, stderr="denied")
            return inner(argv, timeout_s)

        monkeypatch.setattr(sb, "_run_subprocess", run_aws)

        with pytest.raises(SimError) as err:
            run(tmp_path, request, outdir, attach_job_id=submitted["job_id"])

        assert str(err.value).startswith("batch backend failed: ")
        assert "aws s3 cp (submitted inputs) failed" in str(err.value)
        assert calls == []


def _drop_request(directory: Path) -> None:
    (directory / "request.json").unlink()


@pytest.mark.parametrize(
    "damage",
    [
        pytest.param(drop_uploaded("stim1.txt"), id="missing-input"),
        pytest.param(_drop_request, id="missing-recursive-request"),
    ],
)
def test_an_incomplete_upload_does_not_hide_a_known_change(
    tmp_path, monkeypatch, damage, outdir
):
    request = request_with_own_files(tmp_path)
    submitted, calls = _submit(tmp_path, monkeypatch, request)
    edit(tmp_path, "deck", 1)
    watch_input_downloads(monkeypatch, damage)
    limit_evidence(monkeypatch, rows=False, records=False)
    _collected_trees(tmp_path / outdir, ["d0", "d1"])
    before = _tree(tmp_path / outdir)

    with pytest.raises(SimError) as err:
        run(tmp_path, request, outdir, attach_job_id=submitted["job_id"])

    assert err.value.code == _MISMATCH
    assert f"d1: deck d1.spice, batch job {submitted['job_id']}" in str(err.value)
    assert calls == [] and _tree(tmp_path / outdir) == before


@pytest.mark.parametrize("kind", sorted(FILES))
@pytest.mark.parametrize("evidence", ["report", "record"])
def test_missing_upload_is_compared_against_collected_evidence(
    tmp_path, monkeypatch, kind, evidence, outdir
):
    request = request_with_own_files(tmp_path)
    submitted, calls = _submit(tmp_path, monkeypatch, request)
    label = edit(tmp_path, kind, 1)
    watch_input_downloads(monkeypatch, drop_uploaded(FILES[kind][0].format(1)))
    limit_evidence(monkeypatch, rows=evidence == "report", records=evidence == "record")
    _collected_trees(tmp_path / outdir, ["d0", "d1"])
    before = _tree(tmp_path / outdir)

    with pytest.raises(SimError) as err:
        run(tmp_path, request, outdir, attach_job_id=submitted["job_id"])

    assert err.value.code == _MISMATCH
    assert f"d1: {label}, batch job {submitted['job_id']}" in str(err.value)
    assert calls == ["poll", "collect"]
    assert _tree(tmp_path / outdir) == before


@pytest.mark.parametrize("kind", sorted(FILES))
def test_matching_report_resolves_missing_files(tmp_path, monkeypatch, kind):
    request = request_with_own_files(tmp_path)
    submitted, calls = _submit(tmp_path, monkeypatch, request)
    watch_input_downloads(monkeypatch, drop_uploaded(FILES[kind][0].format(1)))
    limit_evidence(monkeypatch, records=False)

    report = run(tmp_path, request, "fresh", attach_job_id=submitted["job_id"])

    assert calls == ["poll", "collect"]
    assert report["status"] == "pass"
    assert all(_NOT_COMPARED not in _codes(u) for u in report["units"])
    assert (tmp_path / "fresh" / report["units"][1]["stdout"]).is_file()


def test_only_a_deck_without_evidence_is_collected_with_a_warning(
    tmp_path, monkeypatch
):
    request = request_with_own_files(tmp_path)
    submitted, calls = _submit(tmp_path, monkeypatch, request)
    edit(tmp_path, "deck", 1)
    watch_input_downloads(monkeypatch, drop_uploaded("d1.spice"))
    limit_evidence(monkeypatch, rows=False, records=False)

    report = run(tmp_path, request, "fresh", attach_job_id=submitted["job_id"])

    assert calls == ["poll", "collect"]
    assert report["status"] == "pass"
    assert _NOT_COMPARED not in _codes(report["units"][0])
    warning = next(
        d for d in report["units"][1]["diagnostics"] if d["code"] == _NOT_COMPARED
    )
    assert warning["severity"] == "warning"
    assert submitted["job_id"] in warning["message"]
    assert "were not compared" in warning["message"]
    assert [unit["status"] for unit in report["units"]] == ["pass", "pass"]


def test_a_receipt_from_another_bucket_cannot_vouch_for_the_job(tmp_path, monkeypatch):
    request = request_with_own_files(tmp_path)
    _first, calls = _submit(tmp_path, monkeypatch, request)
    original = (tmp_path / "d1.spice").read_bytes()
    edit(tmp_path, "deck", 1)
    request["batch"]["bucket"] = "second-bucket"
    second = run(tmp_path, request, "second", submit_only=True)
    (tmp_path / "d1.spice").write_bytes(original)
    # Bucket A happened to assign the same ID as bucket B.
    path = tmp_path / "out" / sb.BATCH_RECEIPT_FILENAME
    receipt = json.loads(path.read_text())
    receipt["job_id"] = second["job_id"]
    path.write_text(json.dumps(receipt))
    before = _tree(tmp_path / "out")
    downloads = watch_input_downloads(monkeypatch)
    calls.clear()

    with pytest.raises(SimError) as err:
        run(tmp_path, request, attach_job_id=second["job_id"])

    assert err.value.code == _MISMATCH and "d1: deck d1.spice" in str(err.value)
    assert downloads == [second["job_id"]] and calls == []
    assert _tree(tmp_path / "out") == before


@pytest.mark.parametrize("same_job", [True, False])
def test_a_malformed_location_falls_back_to_the_upload(tmp_path, monkeypatch, same_job):
    request = request_with_own_files(tmp_path)
    submitted, calls = _submit(tmp_path, monkeypatch, request)
    path = tmp_path / "out" / sb.BATCH_RECEIPT_FILENAME
    receipt = json.loads(path.read_text())
    receipt["location"] = "unknown"
    if not same_job:
        receipt["job_id"] = "other"
    path.write_text(json.dumps(receipt))
    downloads = watch_input_downloads(monkeypatch)

    report = run(tmp_path, request, attach_job_id=submitted["job_id"])

    assert report["status"] == "pass"
    assert downloads == [submitted["job_id"]] and calls == ["poll", "collect"]


def test_a_target_the_worker_reads_is_not_compared(tmp_path, monkeypatch):
    """``$PDK_ROOT/...`` is read in place on the worker: it is not staged, so
    an attach neither refuses over it nor lists it among the files it
    compared."""
    target = "$PDK_ROOT/sky130A/libs.tech/ngspice/sky130.lib.spice"
    local = tmp_path / "pdk" / "sky130A" / "libs.tech" / "ngspice"
    local.mkdir(parents=True)
    (local / "sky130.lib.spice").write_text("* one revision\n", encoding="utf-8")
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "pdk"))
    request = request_with_own_files(tmp_path)
    with open(tmp_path / "d1.spice", "a", encoding="utf-8") as handle:
        handle.write(f".include {target}\n")
    submitted, calls = _submit(tmp_path, monkeypatch, request)
    (local / "sky130.lib.spice").write_text("* another one\n", encoding="utf-8")

    report = run(tmp_path, request, "fresh", attach_job_id=submitted["job_id"])

    assert calls == ["poll", "collect"]
    assert report["units"][1]["host_resolved"] == [target]
    assert all(_NOT_COMPARED not in _codes(unit) for unit in report["units"])

    label = edit(tmp_path, "include", 1)
    with pytest.raises(SimError) as err:
        run(tmp_path, request, "fresh", attach_job_id=submitted["job_id"])
    assert f"(d1: {label}, batch job" in str(err.value)
    assert "sky130.lib.spice" not in str(err.value)


def test_a_shared_include_is_hashed_once_per_comparison(tmp_path, monkeypatch):
    request = request_with_own_files(tmp_path, count=8)
    shared = tmp_path / "shared.inc"
    shared.write_text("* shared model\n")
    for deck in request["decks"]:
        with (tmp_path / deck["deck"]).open("a") as handle:
            handle.write('.include "shared.inc"\n')
    submitted, calls = _submit(tmp_path, monkeypatch, request)
    edit(tmp_path, "deck", 1)
    reads = []
    digest = _provenance.sha256_file

    def count(path):
        if path and str(path).endswith("shared.inc"):
            reads.append(Path(path))
        return digest(path)

    def unexpected(*args):
        pytest.fail("no recorded digest to compare")

    monkeypatch.setattr(_provenance, "sha256_file", count)
    monkeypatch.setattr(sim_decks_inputs, "input_digest", unexpected)
    with pytest.raises(SimError) as err:
        run(tmp_path, request, "fresh", attach_job_id=submitted["job_id"])

    assert err.value.code == _MISMATCH and calls == []
    # Staging deduplicates by content first. The comparison then reads a
    # single local copy and one uploaded copy, independent of deck count.
    assert reads.count(shared) == 2
    assert len(reads) == 3 and reads[-1] != shared


def test_cli_preserves_the_previous_report_on_a_late_refusal(
    tmp_path, monkeypatch, capsys
):
    from klayout_tools.cli import main

    request = request_with_own_files(tmp_path)
    submitted, calls = _submit(tmp_path, monkeypatch, request)
    edit(tmp_path, "deck", 1)
    watch_input_downloads(monkeypatch, drop_uploaded("d1.spice"))
    outdir = tmp_path / "out"
    (outdir / "report.json").write_text("previous report")
    before = _tree(outdir)
    code = main(
        [
            "sim",
            str(tmp_path / "request.json"),
            "--backend",
            "batch",
            "--attach",
            submitted["job_id"],
            "-o",
            str(outdir),
            "--format",
            "json",
        ]
    )

    assert code != 0
    captured = capsys.readouterr()
    assert _MISMATCH in captured.out + captured.err
    assert calls == ["poll", "collect"] and _tree(outdir) == before
