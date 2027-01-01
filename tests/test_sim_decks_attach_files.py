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
    edit,
    freeze,
    request_with_own_files,
    run,
    watch_input_downloads,
)
from helpers.subprocess_fakes import fake_completed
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


def _rewrite_d1(change):
    """Damage that applies ``change`` to deck ``d1`` of the uploaded request."""

    def damage(directory: Path) -> None:
        path = directory / "request.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        change(document["decks"][1], directory)
        path.write_text(json.dumps(document), encoding="utf-8")

    return damage


def _outside(deck: dict, directory: Path) -> None:
    (directory.parent / "elsewhere.spice").write_bytes(
        (directory / deck["deck"]["staged"]).read_bytes()
    )
    deck["deck"]["staged"] = "../elsewhere.spice"


@pytest.mark.parametrize(
    ("damage", "uncompared"),
    [
        pytest.param(_drop_request, ["d0", "d1"], id="no-request-document"),
        pytest.param(
            _rewrite_d1(lambda deck, d: (d / deck["deck"]["staged"]).unlink()),
            ["d1"],
            id="a-file-is-missing",
        ),
        pytest.param(
            _rewrite_d1(lambda deck, d: deck.pop("includes")),
            ["d1"],
            id="no-include-list",
        ),
        pytest.param(_rewrite_d1(_outside), ["d1"], id="a-name-leading-outside"),
        pytest.param(
            _rewrite_d1(lambda deck, d: deck.update(id="other")),
            ["d1"],
            id="deck-not-in-the-upload",
        ),
    ],
)
def test_a_deck_whose_uploaded_files_cannot_be_read_is_collected_with_a_warning(
    tmp_path, monkeypatch, damage, uncompared
):
    """Nothing shows what the job ran for that deck, so nothing is refused.
    The row says that its files were not compared, even though ``d1`` was
    edited here."""
    request = request_with_own_files(tmp_path)
    submitted, calls = _submit(tmp_path, monkeypatch, request)
    edit(tmp_path, "deck", 1)
    watch_input_downloads(monkeypatch, damage)

    report = run(tmp_path, request, "fresh", attach_job_id=submitted["job_id"])

    assert calls == ["poll", "collect"]
    assert report["status"] == "pass"
    assert [u["id"] for u in report["units"] if _NOT_COMPARED in _codes(u)] == (
        uncompared
    )
    warning = next(
        d for d in report["units"][1]["diagnostics"] if d["code"] == _NOT_COMPARED
    )
    assert warning["severity"] == "warning"
    assert submitted["job_id"] in warning["message"]
    assert "were not compared" in warning["message"]
    assert "deck_sha256, input_sha256 and include_sha256" in warning["message"]
    assert [unit["status"] for unit in report["units"]] == ["pass", "pass"]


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
